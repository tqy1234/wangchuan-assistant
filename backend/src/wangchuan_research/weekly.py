"""Read-only projection of candidate matches and independently captured BP clips."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from .coach import Coach, _instant, _complete

# Windows builds may have no system IANA database. Beijing has used UTC+8 since 1991.
SHANGHAI = timezone(timedelta(hours=8), 'Asia/Shanghai')


def _period(value):
    day = date.fromisoformat(str(value)[:10])
    start = datetime.combine(day - timedelta(days=day.weekday()), datetime.min.time(), SHANGHAI)
    return start, start + timedelta(days=7)


def _bounds(frames, interval, pending, continuous=False):
    times = [_instant(f.get('captured_at')) for f in frames if continuous or f.get('page_hint') == 'bp']
    valid = [v for v in times if v]
    if not valid or len(valid) != len(times):
        pending.append('BP 时间待核')
    start = valid[0] if valid else _instant(interval.get('first_captured_at'))
    end = _instant(interval.get('last_captured_at')) or (valid[-1] if valid else start)
    if start and end and (start > end or valid != sorted(valid) or valid and valid[-1] > end):
        pending.append('时间冲突')
    return start, end


def _place(item, start, end, week, undated):
    if not start:
        undated.append(item)
        return False
    if not week[0] <= start < week[1]:
        return False
    item['start'] = start.astimezone(SHANGHAI).isoformat()
    if end:
        item['end'] = end.astimezone(SHANGHAI).isoformat()
        if end >= week[1]:
            item['pending'].append('跨周')
    return True


def _match(coach, case_id, raw, owner, server, pending):
    def value(name):
        field = raw['fields'].get(name, {})
        return field.get('value') if field.get('status') == 'confirmed' else None
    row = coach._real(case_id) if case_id else {}
    side = raw.get('our_screen_side')
    sides = {side: 'our', 'right' if side == 'left' else 'left': 'opponent'} if side in (
        'left', 'right') else {'left': 'left', 'right': 'right'}
    if not owner:
        pending.append('归属')
    if not row.get('confirmed'):
        pending.append('局界及区服')
    if not row.get('side'):
        pending.append('我方侧')
    if not row.get('side') or not _complete(row):
        pending.append('阵容及变体')
    if not row.get('ban_reviewed'):
        pending.append('Ban')
    if row.get('order') != '已核对':
        pending.append('逐手')
    if row.get('draft_mode') != 'five_of_five':
        pending.append('五选五规则')
    if server and row.get('server') and server != row['server']:
        pending.append('区服冲突')
    version = coach._version(row) if row.get('confirmed') else {}
    if version.get('status') != 'verified':
        pending.append('版本')
    outcome = value('result')
    if not isinstance(outcome, dict):
        outcome = dict(value=outcome or 'unknown', origin=row.get('origin', '待核'))
    if outcome.get('value') not in ('win', 'loss'):
        pending.append('赛果')
    data = dict(case_id=case_id, record_key=raw.get('record_key') or raw['match_id'],
                session_id=raw.get('session_id'), collector_id=raw.get('collector_id'),
                server=row.get('server') or server or None, mode=row.get('draft_mode', 'unknown'),
                version=version.get('version_id'), our_screen_side=side, result=outcome,
                revision=row.get('revision', raw.get('revision')), pending=pending, linked_clips=[],
                evidence=raw.get('source_frames', []))
    for kind in ('lineup', 'pick', 'ban'):
        data[kind] = {role: value(kind + '_' + physical) for physical, role in sides.items()}
    for bans in data['ban'].values():
        for ban in bans or []:
            ban['blocked_for'] = sides.get(ban.get('blocked_for'), ban.get('blocked_for'))
    return data


def weekly_report(workspace, start_date, role_id, *, store=None, collector_id=None):
    week = _period(start_date)
    coach = Coach(workspace)
    rows, clips, undated, problems = {}, {}, [], []
    servers = {}
    if store is not None:
        from .weekly_local import read_local
        rows, clips, problems = read_local(store)
        servers = {r['role_id']: r['server'] for r in store.list_roles()}
    for case in workspace.cases.list_cases():
        raw = workspace.cases.get(case['case_id'])['raw_record']
        if not raw.get('collector_id'):
            raw = dict(raw, collector_id=(raw.get('inputs') or {}).get('collector_id'))
        key = (raw.get('collector_id'), raw.get('session_id'), raw.get('record_key') or raw['match_id'])
        if key in rows:
            local = rows[key][0]
            if local.get('role_id') != raw.get('role_id') or local.get('revision') != case['source_revision']:
                continue
        rows[key] = raw, case['case_id']
    for entry in workspace.list_bp_analysis_entries():
        key = entry.get('collector_id'), entry['session_id']
        if key not in clips:
            clips[key] = entry
        elif (entry.get('manifest_sha256') == clips[key]['manifest_sha256']
              and entry.get('role_id') == clips[key]['role_id']):
            clips[key] = entry | clips[key]

    def selected(row):
        return row.get('role_id') == role_id and (not collector_id or row.get('collector_id') == collector_id)

    matches, segments = [], []
    for raw, cid in rows.values():
        if not selected(raw):
            continue
        pending = []
        start, end = _bounds(raw.get('source_frames', []), raw.get('observed_interval', {}), pending)
        if start and not week[0] <= start < week[1]:
            continue
        item = _match(coach, cid, raw, role_id, servers.get(role_id), pending)
        if _place(item, start, end, week, undated):
            matches.append(item)
    for entry in clips.values():
        if not selected(entry):
            continue
        pending = []
        frames = entry.get('frames', [])
        start, end = _bounds(frames, {}, pending, True)
        item = {k: entry.get(k) for k in ('session_id', 'collector_id', 'frame_count', 'manifest_sha256')}
        item.update(pending=pending, evidence=frames, received=bool(entry.get('received')),
                    published=bool(entry.get('published') or entry.get('received')),
                    missing_sequences=0, long_intervals=[], linked_cases=[], candidates=[])
        if not _place(item, start, end, week, undated):
            continue
        for prev, cur in zip(frames, frames[1:]):
            item['missing_sequences'] += max(0, cur['sequence'] - prev['sequence'] - 1)
            a, b = _instant(prev.get('captured_at')), _instant(cur.get('captured_at'))
            if a and b and b - a > timedelta(milliseconds=600):
                item['long_intervals'].append(dict(after=prev['sequence'], ms=round((b-a).total_seconds()*1000)))
        for match in matches:
            if match['collector_id'] != item['collector_id']:
                continue
            cid = match['case_id']
            binding = entry.get('bindings', {}).get(cid)
            if binding and binding['revision'] == match['revision']:
                match['linked_clips'].append(entry['session_id'])
                item['linked_cases'].append(cid)
            elif start <= _instant(match['end']) + timedelta(minutes=2) and end >= _instant(match['start']) - timedelta(minutes=2):
                item['candidates'].append(match['record_key'])
        if not item['linked_cases']:
            pending.append('片段未关联')
        segments.append(item)
    def linked_count(status):
        return len({cid for clip in segments if clip[status] for cid in clip['linked_cases']})

    groups = Counter((m['collector_id'], m['server'], m['mode'], m['version']) for m in matches)
    return dict(start=week[0].isoformat(), end_exclusive=week[1].isoformat(), role_id=role_id,
                as_of=datetime.now(SHANGHAI).isoformat(), matches=matches, clips=segments,
                undated=undated, source_issues=problems,
                groups=[dict(collector_id=k[0], server=k[1], mode=k[2], version=k[3], count=n)
                        for k, n in groups.items()],
                counts=dict(recorded=len(matches), clips=len(segments),
                            published=sum(c['published'] for c in segments),
                            received=sum(c['received'] for c in segments),
                            published_matches=linked_count('published'),
                            received_matches=linked_count('received'),
                            linked=sum(bool(m['linked_clips']) for m in matches),
                            eligible=sum(not m['pending'] for m in matches)))


def scopes(workspace):
    pairs = {(e.get('collector_id'), e.get('role_id')) for e in workspace.list_bp_analysis_entries()}
    for item in workspace.cases.list_cases():
        raw = workspace.cases.get(item['case_id'])['raw_record']
        pairs.add((raw.get('collector_id'), raw.get('role_id')))
    return sorted((key for key in pairs if key[1]), key=str) + [(None, None)]


def summary(report):
    c = report['counts']
    lines = [f"北京时间 {report['start'][:10]} 起 7 天　整理于 {report['as_of'][:19]}",
             f"候选局 {c['recorded']}　已关联 {c['linked']}　可推理 {c['eligible']}",
             f"已关联局中有发布凭据 {c['published_matches']}　Mac 已收 {c['received_matches']}",
             f"连续片段 {c['clips']}　有发布凭据 {c['published']}　Mac 已收 {c['received']}",
             '仅列本机可见凭据，未见回执时仍需核对。时间相近仅提示候选。']
    lines.extend(report['source_issues'])
    for m in report['matches']:
        result = {'win': '胜', 'loss': '负'}.get(m['result'].get('value'), '赛果未知')
        lines.append(f"{m['start'][:19]}　局 {m['record_key'][:15]}　{result}　"
                     + ('、'.join(m['pending']) or '已审核'))
    for clip in report['clips']:
        lines.append(f"{clip['start'][:19]}　片段 {clip['session_id'][:8]}　{clip['frame_count']} 帧　"
                     f"序号缺口 {clip['missing_sequences']}　长间隔 {len(clip['long_intervals'])}　"
                     + ('、'.join(clip['pending']) or '已关联'))
    if report['undated']:
        lines.append(f"另有 {len(report['undated'])} 项无可靠时间，未计入本周。")
    return '\n'.join(lines)


def export_report(report, path):
    import json
    from wangchuan_collector.store import atomic_write
    atomic_write(path, json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8'))


def main(argv=None):
    import argparse
    from contextlib import closing
    from pathlib import Path
    import sqlite3
    from tempfile import TemporaryDirectory
    from wangchuan_replay.records import digest
    from .workspace import ResearchWorkspace

    parser = argparse.ArgumentParser(description='按来源设备及角色导出本机自然周资料，不联网上传')
    parser.add_argument('--workspace', type=Path, required=True, help='研究工作台目录')
    parser.add_argument('--week', required=True, help='北京时间周内任一日期 YYYY-MM-DD')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--report', action='append', type=Path, default=[], help='额外本地报告 JSON，可重复指定')
    args = parser.parse_args(argv)
    if not args.workspace.is_dir():
        parser.error('工作台目录不存在')
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp:
        for name in ('cases.sqlite3', 'jobs.sqlite3', 'versions.sqlite3'):
            source = args.workspace / name
            if source.is_file():
                with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as src, \
                        closing(sqlite3.connect(Path(temp) / name)) as dst:
                    src.backup(dst)
        with closing(ResearchWorkspace(temp)) as workspace:
            for path in args.report:
                workspace.import_cases(path)
            for device, role in scopes(workspace):
                report = workspace.weekly_report(args.week, role, collector_id=device)
                report['collector_id'] = device
                suffix = digest([device, role])[:12] if role else 'unknown'
                path = args.output / f"{report['start'][:10]}-{suffix}.json"
                export_report(report, path)
                print(path.name, report['counts'], '时间待核', len(report['undated']))


if __name__ == '__main__':
    main()
