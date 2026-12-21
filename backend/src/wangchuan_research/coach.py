"""Read-only, version-scoped comparisons. Synthetic records never enter personal stores."""
from collections import Counter
from datetime import datetime, timezone
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

from wangchuan_replay.records import digest
from .providers import confirmed_name

RESULT = {'win': '胜', 'loss': '负', 'unknown': '未知'}
RULE = 'same-side-4+4-or-5-v1'
ROLES = ('our', 'opponent')


class CoachError(ValueError):
    """Safe to display. Excludes personal data, endpoints and server responses."""


@lru_cache(maxsize=1)
def character_ids():
    """Use the same stable identities as the backend without its database dependencies."""
    path = Path(__file__).resolve().parents[1] / 'wangchuan/data/catalog.json'
    bundle = json.loads(path.read_text(encoding='utf-8'))
    counts = Counter(item['name'] for item in bundle['items'])
    return {item['name']: str(uuid5(NAMESPACE_URL, f"{bundle['source']['url']}#{item['source_id']}"))
            for item in bundle['items'] if counts[item['name']] == 1}


def _instant(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _demo(day, revision=1, result='win'):
    names = ['李白', '杜甫', '王昭君', '武则天', '勾践']
    rivals = ['苏轼', '李清照', '嬴政', '韩非', '项羽']
    if day in (3, 4):
        names[-1] = '刘禹锡'
    if day == 5:
        rivals[-1] = '刘邦'
    when = f'2026-12-{day:02}T11:00:00+08:00'
    return dict(case_id='demo' if day == 8 else f'demo-{day}', revision=revision,
                source=str(day), start=when, end=when, mode='target', side='left',
                confirmed=True, server='虚构服', our=names, opponent=rivals,
                ids={'our': names, 'opponent': rivals},
                bans=['我方禁用王羲之（作用于对方）', '对方禁用曹操（作用于我方）'],
                order='提案，手序待核' if day == 3 else '未知',
                result={5: 'loss', 6: 'unknown', 8: result}.get(day, 'win'),
                origin='虚构人工填报', frames={}, demo=True)


def _demo_version(when):
    vid = '虚构版乙' if _instant(when) >= _instant('2026-12-03T00:00:00+08:00') else '虚构版甲'
    return dict(status='verified', version_id=vid, fingerprint=digest(vid), reason='仅供演示', changes=[])


def _counts(rows):
    return {r: sum(row['result'] == r for row in rows) for r in RESULT}


def _counts_text(counts):
    return f"{counts['win']} 胜、{counts['loss']} 负、{counts['unknown']} 未知"


def _complete(row):
    return all(len(row['ids'][r]) == len(set(row['ids'][r])) == 5
               and all(row['ids'][r]) for r in ROLES)


def _difference(target, row):
    counts, diff = {}, []
    for r, label in zip(ROLES, ('我方', '对方')):
        here = dict(zip(target['ids'][r], target[r]))
        there = dict(zip(row['ids'][r], row[r]))
        counts[r] = len(here.keys() & there.keys())
        added = '、'.join(v for k, v in there.items() if k not in here)
        removed = '、'.join(v for k, v in here.items() if k not in there)
        diff.append(f"{label} {counts[r]}/5" + (f"（本局 {removed}，历史 {added}）" if added else ''))
    if min(counts.values()) < 4 and counts['our'] != 5:
        return None
    diff += ['Ban（历史）' + ('、'.join(row['bans']) or '待核'), '手序（历史）' + row['order']]
    return dict(overlap=counts, differences=diff, near=min(counts.values()) >= 4,
                exact=counts['our'] == 5, result=row['result'], origin=row['origin'],
                case_id=row['case_id'], revision=row['revision'], end=row['end'])


def _facts(row):
    facts = []
    for role in ROLES if row['side'] else ('left', 'right'):
        for i, name in enumerate(row[role]):
            if name:
                key = f'{role}[{i+1}]'
                facts.append(dict(field=key, value=name, source='虚构示例' if row['demo'] else '已审阵容'))
    if row['result'] != 'unknown':
        facts.append(dict(field='result', value=row['result'], source=row['origin']))
    for ban in row['bans']:
        facts.append(dict(field='ban', value=ban, source='虚构示例' if row['demo'] else '已审禁用'))
    for i, fact in enumerate(facts, 1):
        fact.update(fact_id=f'F{i}', status='confirmed', evidence_frame_ids=row['frames'].get(fact['field'], []))
    return facts


def _finish(context, request, summary, version, **extras):
    if version.get('effective_at'):
        summary.insert(1, '实际生效　' + version['effective_at'])
    if version['status'] == 'verified':
        for i, text in enumerate(version.get('changes', [])[:8], 1):
            context['knowledge_facts'].append(dict(fact_id=f'K{i}', text=text, source='本版已核实调整'))
            summary.append(f'K{i} 本版已核实调整　{text}')
    context['context_sha256'] = digest(context)
    return dict(context=context, context_sha256=context['context_sha256'], request=request,
                version=version, demo=context['demo'], summary='\n'.join(summary),
                missing=list(context.get('missing', [])),
                ready=version['status'] == 'verified' and bool(context['facts']), **extras)


class Coach:
    def __init__(self, workspace, *, resolver=None):
        self.workspace = workspace
        self.resolver = resolver
        self._demo_rows = [_demo(day) for day in (1, 2, 3, 4, 5, 6, 8, 9)]
        self._demo_cache = {}

    def review_demo(self, *, result='win'):
        if result not in RESULT:
            raise CoachError('请选择胜、负或未知')
        self._demo_rows[-2] = _demo(8, self._demo_rows[-2]['revision'] + 1, result)

    def _version(self, row, *, current=False):
        if row['demo']:
            return _demo_version(row['start'])
        if self.resolver is None:
            from .versions import VersionBook
            self.resolver = VersionBook(self.workspace.directory).resolve
        return self.resolver(row['server'], row['mode'], row['start'], row['end'], current=current)

    def _rows(self, demo):
        if demo:
            yield from self._demo_rows
        else:
            for item in self.workspace.cases.list_cases():
                yield self._real(item['case_id'])

    def _earlier(self, target, version, excluded):
        seen = {target['source']}
        for row in self._rows(target['demo']):
            if row['case_id'] == target['case_id']:
                continue
            if not row['demo'] and (row['scoped'] or target.get('scoped')):
                if (not target.get('role_id') or not target.get('collector_id')
                        or any(row.get(k) != target.get(k) for k in ('role_id', 'collector_id', 'draft_mode'))
                        or row['draft_mode'] != 'five_of_five' or row['order'] != '已核对'
                        or not row['ban_reviewed'] or row['result'] == 'unknown'):
                    excluded['角色、模式或审核不符'] += 1
                    continue
            end = _instant(row['end'])
            if not row['confirmed'] or not end or not _instant(row['start']) or _instant(row['start']) > end:
                excluded['局界、区服或时间待核'] += 1
            elif row['server'] != target['server'] or row['mode'] != target['mode']:
                excluded['区服或玩法不同'] += 1
            elif end >= _instant(target['start']):
                excluded['不早于截止时间'] += 1
            elif (target['case_id'] is None and not row['demo'] and
                  (not row['confirmed_at'] or row['confirmed_at'] > _instant(target['start']))):
                excluded['截止时间后核实'] += 1
            elif row['source'] in seen:
                excluded['重复来源'] += 1
            else:
                v = self._version(row)
                if v['status'] != 'verified' or v['version_id'] != version['version_id']:
                    excluded['版本不同' if v['status'] == 'verified' else '版本待核'] += 1
                elif not row['side'] or not _complete(row):
                    excluded['阵容或身份待核'] += 1
                else:
                    seen.add(row['source'])
                    yield row

    def preview(self, case_id, *, server='国服', include_history=False):
        target = next((r for r in self._demo_rows if r['case_id'] == case_id), None)
        if target is None:
            target = self._real(case_id)
            if ((self.workspace.active_role and self.workspace.active_role != target['role_id'])
                    or (self.workspace.active_collector and self.workspace.active_collector != target['collector_id'])):
                raise CoachError('请核对当前角色和来源设备')
        demo = target['demo']
        request = dict(case_id=case_id, server=server, include_history=include_history)
        if target['confirmed'] and (demo or server == target['server']) and target['mode'] == 'target':
            version = self._version(target)
        else:
            version = dict(status='pending', reason='请先核实玩法、区服、局界、时间及名士身份', version_id='', fingerprint='')
        facts = _facts(target)
        lines = [('虚构示例 · ' if demo else '') + '历史版本 · ' + (version.get('version_id') or version['reason']),
                 f"本局 r{target['revision']} · {target['start'] or '时间待核'} · {RESULT[target['result']]}（{target['origin']}）"]
        missing = []
        if target.get('scoped'):
            if not target['role_id'] or not target['collector_id']:
                missing.append('角色及来源设备')
            if target['draft_mode'] != 'five_of_five':
                missing.append('五选五规则证据')
        if target.get('proposals'):
            lines.append('尚待逐名核实（未计入事实）　' + '、'.join(target['proposals']))
        if target.get('unmapped'):
            lines.append('名士身份待映射　' + '、'.join(target['unmapped']))
        if not target['side']:
            missing.append('我方侧')
        for r, label in (zip(ROLES, ('我方', '对方')) if target['side'] else [('left', '左侧'), ('right', '右侧')]):
            names = [s for s in target[r] if s]
            lines.append(f"{label}已确认 {len(names)}/5，未知 {5-len(names)}　" + '、'.join(names))
            if len(names) != 5:
                missing.append(label + '阵容')
        lines.append('本局 Ban ' + ('、'.join(target['bans']) or '待核') + ' · 手序' + target['order'])
        if not target.get('ban_reviewed', bool(target['bans'])):
            missing.append('Ban 及作用侧')
        if target['order'] != '已核对' or not target.get('pick_reviewed', target['order'] == '已核对'):
            missing.append('可靠逐手记录')
        if target['result'] == 'unknown':
            missing.append('胜负')
        excluded, rows = Counter(), []
        if version['status'] == 'verified' and target['side'] and _complete(target):
            for row in self._earlier(target, version, excluded):
                match = _difference(target, row)
                if match:
                    rows.append(match)
                else:
                    excluded['重合不足'] += 1
        elif version['status'] == 'verified':
            missing.append('双方各五个不同的已核实名士身份')
        rows.sort(key=lambda r: (-sum(r['overlap'].values()), -_instant(r['end']).timestamp(), r['case_id']))
        groups = {k: _counts([r for r in rows if r[k]]) for k in ('near', 'exact')}
        for i, row in enumerate(rows, 1):
            row['comparison_id'] = f'C{i}'
            row['summary'] = (f"C{i} · {RESULT[row['result']]}（{row['origin']}）· {row['end']} r{row['revision']} · "
                              + ' · '.join(row['differences']))
        lines += (['双方各至少 4/5　' + _counts_text(groups['near']),
                   '我方完全相同　' + _counts_text(groups['exact']) + '（分组可重叠）']
                  if rows else ['本版本暂无可比对局' if version['status'] == 'verified' else '版本待核，仅查看原始事实'])
        if excluded:
            lines.append('排除　' + '、'.join(f'{k} {n}' for k, n in excluded.items()))
        if missing:
            lines.append('待核　' + '、'.join(missing))
        lines.extend(r['summary'] for r in rows)
        lines += [f"{f['fact_id']}  {f['field']}  {f['value']}（{f['source']}）" for f in facts]
        comparison_sha = digest([RULE, version.get('fingerprint'), target['start'], rows])
        context = dict(purpose='post_match_review', schema_version=2, prompt_version=1, demo=demo,
                       record_key='R1', revision=target['revision'], facts=facts, missing=missing,
                       battle_version_id=version.get('version_id'), timeline=version.get('fingerprint'),
                       snapshot=digest([case_id, target['revision'], target['server'], target['start'], target['end'],
                                        target.get('role_id'), target.get('collector_id'), target.get('draft_mode')]),
                       comparisons=[], knowledge_facts=[])
        if include_history:
            context.update(comparison_sha256=comparison_sha, groups=groups, rule=RULE,
                           comparisons=[{k: v for k, v in row.items() if k not in ('case_id', 'summary', 'end')}
                                        for row in rows[:3]])
        result = _finish(context, request, lines, version, groups=groups, comparisons=rows,
                         comparison_sha256=comparison_sha, excluded=dict(excluded))
        if target.get('scoped') and missing:
            result['ready'] = False
        return result

    def confirm_case(self, case_id, *, expected_revision, server='国服'):
        row = self._real(case_id)
        if expected_revision != row['revision']:
            raise CoachError('案例修订已变化，请重新核对')
        if not server.strip() or row['mode'] != 'target' or not row['side']:
            raise CoachError('请先确认区服、玩法和我方侧')
        start, end = _instant(row['start']), _instant(row['end'])
        if not start or not end or start > end:
            raise CoachError('缺少可信的带时区采集起止时间')
        self.workspace._set(f'coach-confirm:{case_id}:{expected_revision}',
                            dict(server=server, confirmed_at=datetime.now(timezone.utc).isoformat()))

    def _real(self, case_id):
        case = self.workspace.cases.get(case_id)
        raw, rev = case['raw_record'], case['revision']
        proof = self.workspace._setting(f'coach-confirm:{case_id}:{rev}', {})
        interval = raw.get('observed_interval', {})
        side = raw.get('our_screen_side')
        if side not in ('left', 'right'):
            side = None
        def read(key):
            f = raw['fields'].get(key, {})
            return f.get('value') if f.get('status') == 'confirmed' else None
        result = read('result')
        manual = False
        if isinstance(result, dict):
            manual = result.get('manual_input') or result.get('origin') in ('human_reported', 'manual_input')
            result = result.get('value')
        if result not in ('win', 'loss'):
            result = 'unknown'
        row = dict(case_id=case_id, revision=rev, demo=False, result=result,
                   origin='待核' if result == 'unknown' else '人工填报' if manual else '已审记录',
                   source=digest([raw.get('session_id'), raw.get('record_key') or case['match_id'], interval]),
                   start=interval.get('first_captured_at'), end=interval.get('last_captured_at'),
                   confirmed_at=_instant(proof.get('confirmed_at')),
                   side=side, mode=read('mode'), confirmed=bool(proof), server=proof.get('server'), proposals=[], unmapped=[],
                   bans=[], order='未知', frames={}, ids={}, ban_reviewed=False, pick_reviewed=False)
        row.update(role_id=raw.get('role_id'), collector_id=raw.get('collector_id'),
                   draft_mode=read('draft_mode') or raw.get('draft_mode') or 'unknown',
                   scoped=bool(raw.get('session_id') or raw.get('role_id') or raw.get('collector_id')
                               or raw.get('draft_mode') or read('draft_mode')))
        roles = {'left': 'left', 'right': 'right'} if not side else {
            side: 'our', 'left' if side == 'right' else 'right': 'opponent'}
        labels = {'our': '我方', 'opponent': '对方', 'left': '左侧', 'right': '右侧', 'both': '双方'}
        picks = []
        for screen, role in roles.items():
            roster = read('lineup_' + screen) or []
            row[role] = []
            for index, slot in enumerate(roster[:5], 1):
                name = confirmed_name(slot)
                if isinstance(slot, dict) and slot.get('status') == 'proposed':
                    proposed = confirmed_name(slot | dict(status='confirmed'))
                    if proposed:
                        row['proposals'].append(f'{labels[role]} {index} {proposed}')
                row[role].append(name)
            ids = []
            for i, (name, slot) in enumerate(zip(row[role], roster)):
                cid = slot.get('character_id') if name else None
                if name and not cid and proof and slot.get('status') in ('manual', 'confirmed'):
                    cid = character_ids().get(name)
                if name and not cid:
                    row['unmapped'].append(f'{labels[role]} {i+1} {name}')
                    row[role][i] = None
                ids.append(cid if isinstance(cid, str) and cid.strip() else None)
                src = slot.get('source') if name else None
                if isinstance(src, dict) and src.get('frame_id'):
                    row['frames'][f'{role}[{i+1}]'] = ['frame-' + digest(src['frame_id'])[:12]]
            row['ids'][role] = ids if len(roster) <= 5 else []
            for ban in read('ban_' + screen) or []:
                name = confirmed_name(ban)
                blocked = ban.get('blocked_for')
                scope = labels.get(roles.get(blocked, blocked), '待核')
                if name:
                    row['bans'].append(f'{labels[role]}禁用{name}（作用于{scope}）')
            picks.extend(read('pick_' + screen) or [])
        raw_fields = self.workspace.cases.get(case_id)['raw_record'].get('fields', {})
        row['ban_reviewed'] = all(raw_fields.get('ban_' + screen, {}).get('status') == 'confirmed'
                                  for screen in ('left', 'right'))
        row['pick_reviewed'] = all(raw_fields.get('pick_' + screen, {}).get('status') == 'confirmed'
                                   for screen in ('left', 'right'))
        if picks:
            row['order'] = ('已核对' if row['pick_reviewed'] and len(picks) >= 5
                            and all(p.get('order_status') == 'confirmed' and p.get('pick_no') for p in picks)
                            else '提案或部分手序待核')
        elif row['pick_reviewed']:
            row['order'] = '已核对'
        if row['scoped']:
            for screen in ('left', 'right'):
                hand = read('pick_' + screen) or []
                if (len(hand) != 5 or len({p.get('pick_no') for p in hand}) != 5
                        or {p.get('name') for p in hand} != set(row[roles[screen]])):
                    row['order'] = '提案或部分手序待核'
                bans = read('ban_' + screen)
                if not isinstance(bans, list) or any(not confirmed_name(b) or b.get('blocked_for')
                        not in ('left', 'right', 'both') for b in bans):
                    row['ban_reviewed'] = False
        return row

    def draft(self, *, server='国服', mode='target', side='left', actor='our', stage='pick',
              pool=(), our=(), opponent=(), banned_our=(), banned_opponent=(), replies=(),
              unavailable=(), unknown=(), as_of=None, demo=False, include_history=False, _frozen=None):
        """Manual hypothesis. The pool is a declaration of playable identities for this scope."""
        def blocked(reason):
            return dict(ready=False, status='needs_input', summary=reason, context_sha256='',
                        context={}, version=dict(status='pending', reason=reason), demo=demo,
                        comparisons=[], groups={}, request={})
        if mode != 'target' or side not in ('left', 'right') or actor != 'our' or stage != 'pick':
            return blocked('请核对玩法、我方侧和行动阶段。目前只比较我方选人。')
        values = dict(pool=pool, our=our, opponent=opponent, banned_our=banned_our,
                      banned_opponent=banned_opponent, replies=replies, unavailable=unavailable, unknown=unknown)
        for key, seq in values.items():
            if (not isinstance(seq, (list, tuple)) or len(seq) > 250
                    or any(not isinstance(v, str) or not v.strip() or len(v) > 50 for v in seq)):
                return blocked('请按侧填写已确认的名士')
            values[key] = [v.strip() for v in seq]
            if len(set(values[key])) != len(seq):
                return blocked('同一列表不能重复填写名士')
        own, other = values['our'], values['opponent']
        if (len(own) >= 5 or len(other) > 5 or not pool
                or set(own) & set(values['banned_our']) or set(other) & set(values['banned_opponent'])):
            return blocked('请核对锁定人数、常用池及禁用作用侧')
        current = as_of is None
        when = as_of or _frozen or ('2026-12-08T11:00:00+08:00' if demo else datetime.now(timezone.utc).isoformat())
        if not _instant(when):
            return blocked('请填写带时区的决策时间')
        target = dict(server='虚构服' if demo else server, mode=mode, start=when, end=when, demo=demo,
                      source=None, case_id=None)
        if not demo:
            target.update(role_id=self.workspace.active_role, collector_id=self.workspace.active_collector,
                          scoped=True, draft_mode='five_of_five')
        version = self._version(target, current=current)
        if version['status'] != 'verified':
            return blocked('暂停比较。' + version['reason'])
        forbidden = set(own + values['banned_our'] + values['unavailable'] + values['unknown'])
        legal = [name for name in values['pool'] if name not in forbidden]
        if not legal:
            return blocked('没有已确认可执行的选项，请核对常用池和禁用范围')
        responses = [v for v in values['replies'] if v not in other + values['banned_opponent'] and len(other) < 5]
        request = dict(server=server, mode=mode, side=side, actor=actor, stage=stage,
                       as_of=as_of, demo=demo, include_history=include_history, _frozen=when, **values)
        facts = [dict(fact_id=f'F{i}', field=k, value=v, source='手工假设', evidence_frame_ids=[])
                 for i, (k, v) in enumerate(values.items(), 1)]
        rows = []
        for row in self._earlier(target, version, Counter()):
            if not set(own) <= set(row['our']) or not set(other) <= set(row['opponent']):
                continue
            choices = [v for v in legal if v in row['our']]
            if choices:
                rows.append(dict(case_id=row['case_id'], end=row['end'], revision=row['revision'],
                                 result=row['result'], choices=choices, origin=row['origin']))
        rows.sort(key=lambda r: (-_instant(r['end']).timestamp(), r['case_id']))
        history = {v: _counts([r for r in rows if v in r['choices']]) for v in legal}
        lines = [('虚构示例 · ' if demo else '') + ('当前版本' if current else '历史版本') + ' · ' + version['version_id'],
                 '手工假设 · 以已确认可用池为限 · ' + when, '① 合法选项　' + '、'.join(legal),
                 '② 同版终局包含已见双方名士，不代表相同手序。']
        if not rows:
            lines.append('本版本暂无可比对局')
        lines.extend(v + '　' + _counts_text(history[v]) for v in legal)
        lines.append('③ 对方可能回应（假设）　' + ('、'.join(responses) or '未提供可用回应'))
        followups = {v: [w for w in legal if w != v and len(own) < 4] for v in legal}
        lines.extend(f"选 {v} 后我方仍可选　" + ('、'.join(nexts) or '无') for v, nexts in followups.items())
        for i, row in enumerate(rows, 1):
            row['comparison_id'] = f'C{i}'
            row['summary'] = f"C{i} · {RESULT[row['result']]} · " + '、'.join(row['choices'])
        lines.extend(row['summary'] for row in rows[:3])
        lines.extend(f"{f['fact_id']} {f['field']}　" + '、'.join(f['value']) for f in facts)
        context = dict(purpose='bp_advice', schema_version=2, prompt_version=1, demo=demo,
                       battle_version_id=version['version_id'], timeline=version['fingerprint'], as_of=when,
                       mode=mode, actor=actor, side=side, stage=stage, current=current, record_key='R1',
                       facts=facts, legal=legal, replies=responses, followups=followups, history=history,
                       comparison_sha256=digest(rows), knowledge_facts=[],
                       comparisons=[{k:v for k,v in r.items() if k not in ('case_id','end','summary')} for r in rows[:3]])
        if not demo:
            context['snapshot'] = digest([target['role_id'], target['collector_id'], when, values])
        if not include_history:
            context.pop('comparison_sha256')
            context.pop('history')
            context['comparisons'] = []
        return _finish(context, request, lines, version, groups=history, comparisons=rows, status='ready')

    def revalidate(self, p):
        request = p['request']
        latest = self.preview(**request) if 'case_id' in request else self.draft(**request)
        if (not latest['ready'] or latest['context'] != p['context']
                or latest['context_sha256'] != p['context_sha256']):
            raise CoachError('版本、证据或预览已变化，请重新核对后再试')
        return True

    def run(self, p, *, endpoint='', model='', api_key=''):
        from .providers import CompatibleModelProvider
        p = deepcopy(p)
        self.revalidate(p)
        ctx = p['context']
        metadata = dict(generated_at=datetime.now(timezone.utc).isoformat(),
                        request_id=uuid4().hex, run_id=uuid4().hex)
        if not any((endpoint, model, api_key)):
            return dict(summary=p['summary'], claims=[], candidates=[], cached=False, model_used=False,
                        context_sha256=p['context_sha256'], model='offline',
                        response_ms=None, arrived_at=datetime.now(timezone.utc).isoformat(), **metadata)
        try:
            provider = CompatibleModelProvider(endpoint, model, api_key)
        except (ValueError, TypeError):
            raise CoachError('请核对模型名称、HTTPS 地址及本次密钥。本机服务允许 HTTP。') from None
        if api_key and api_key in provider.model:
            raise CoachError('请核对模型名称和密钥')
        key = 'coach-result:v2:' + digest([ctx['context_sha256'], provider.endpoint, provider.model])
        result = self._demo_cache.get(key) if ctx['demo'] else self.workspace._setting(key)
        cached = result is not None
        if not cached:
            try:
                raw = provider.analyze(ctx, [], request_id=metadata['request_id'])
                metadata.update(arrived_at=datetime.now(timezone.utc).isoformat(), model=provider.model)
            except (ValueError, RuntimeError, OSError):
                raise CoachError('模型请求未完成，请核对权限、超时、请求大小与返回格式。未自动重试。') from None
            result = _validated(ctx, raw) | metadata
            budget = raw.get('request_budget', {}) if isinstance(raw, dict) else {}
            if isinstance(budget.get('elapsed_ms'), (int, float)):
                result['response_ms'] = budget['elapsed_ms']
            self.revalidate(p)
            if ctx['demo']:
                self._demo_cache[key] = deepcopy(result)
            else:
                self.workspace._set(key, result)
        self.revalidate(p)
        return deepcopy(result) | dict(cached=cached, model_used=True)


def _strings(value):
    return isinstance(value, list) and all(isinstance(v, str) and 0 < len(v.strip()) <= 1000 for v in value)


def _validated(ctx, raw):
    failure = CoachError('模型返回的快照、依据、条件或候选无效，已拒绝展示')
    if raw.get('context_sha256') != ctx['context_sha256']:
        raise failure
    facts = {r['fact_id']: r for r in ctx['facts']}
    comparisons = {r['comparison_id'] for r in ctx['comparisons']}
    knowledge = {r['fact_id'] for r in ctx['knowledge_facts']}
    draft = ctx['purpose'] == 'bp_advice'
    claims, candidates = raw.get('claims'), raw.get('candidates', [])
    if (not isinstance(candidates, list) or len(candidates) > 3
            or (draft and claims) or (not draft and (candidates or not claims))):
        raise failure
    lines, seen = [], set()
    for c in candidates if draft else claims:
        keys = {'conditions', 'fact_ids', 'comparison_ids'}
        keys |= ({'name', 'reason', 'risk'} if draft else
                 {'record_key', 'text', 'kind', 'knowledge_fact_ids', 'evidence_frame_ids'})
        if not isinstance(c, dict) or set(c) != keys:
            raise failure
        if (any(not _strings(c[k]) for k in ('conditions', 'fact_ids', 'comparison_ids'))
                or not set(c['fact_ids']) <= facts.keys() or not set(c['comparison_ids']) <= comparisons):
            raise failure
        if (draft or c['kind'] != 'question') and (not c['fact_ids'] or not c['conditions']):
            raise failure
        if draft:
            if (not _strings([c['name'], c['reason'], c['risk']]) or c['name'] not in ctx['legal']
                    or c['name'] in seen or not any(facts[k]['value'] for k in c['fact_ids'])):
                raise failure
            seen.add(c['name'])
            lines.append(f"{c['name']}　{c['reason']}　风险：{c['risk']}")
        else:
            frames = {f for key in c['fact_ids'] for f in facts[key]['evidence_frame_ids']}
            if (c['record_key'] != ctx['record_key'] or c['kind'] not in ('inference', 'comparison', 'question')
                    or not c['text'].strip() or not _strings(c['knowledge_fact_ids'])
                    or not _strings(c['evidence_frame_ids']) or not set(c['knowledge_fact_ids']) <= knowledge
                    or not set(c['evidence_frame_ids']) <= frames
                    or (c['kind'] == 'comparison') != bool(c['comparison_ids'])):
                raise failure
            lines.append(('待核问题　' if c['kind'] == 'question' else '条件推断　') + c['text'])
        refs = c['fact_ids'] + c['comparison_ids'] + c.get('knowledge_fact_ids', []) + c.get('evidence_frame_ids', [])
        lines.append('条件　' + ('、'.join(c['conditions']) or '待核') + '　依据　' + ('、'.join(refs) or '待补'))
    return dict(context_sha256=ctx['context_sha256'], claims=claims, candidates=candidates,
                summary='\n'.join(lines) or '依据不足，本次未推荐。', applied_to_records=False)
