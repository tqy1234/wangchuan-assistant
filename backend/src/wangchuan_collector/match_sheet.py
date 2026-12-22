"""One display/export projection. Screen positions alone never establish a ban actor."""
from wangchuan_replay.records import digest
from wangchuan_replay.reporting import display_time

BAN_STATES = {'missing': '没拍到', 'unclear': '看不清', 'none': '明确无禁用', 'visible': '已记录'}
SIDES = ('left', 'right')


def validate_fields(fields, record):
    def shape(obj, *keys):
        if not isinstance(obj, dict) or set(obj) != set(keys):
            raise ValueError('invalid review fields')

    def text(value):
        if not isinstance(value, str) or len(value) > 40 or (value and not value.isprintable()):
            raise ValueError('invalid label')

    def names(items):
        if not isinstance(items, list) or len(items) > 6:
            raise ValueError('invalid names')
        for name in items:
            text(name)
            if not name.strip():
                raise ValueError('blank name')

    if fields is None:  # Explicit withdrawal.
        return
    shape(fields, 'left', 'right', 'our_screen_side', 'mode', 'version', 'ban_state', 'events')
    for key in ('mode', 'version'):
        text(fields[key])
    for side in SIDES:
        player = fields[side]
        shape(player, 'name', 'server', 'lineup')
        text(player['name'])
        text(player['server'])
        names(player['lineup'])
    if fields['our_screen_side'] not in (*SIDES, 'unknown') or fields['ban_state'] not in tuple(BAN_STATES):
        raise ValueError('invalid side or ban state')
    events = fields['events']
    if not isinstance(events, list) or len(events) > 48:
        raise ValueError('invalid events')
    frames = {e['sequence'] for e in record['evidence']}
    for event in events:
        shape(event, 'phase', 'left', 'right', 'turn_no', 'frame')
        turn, frame = event['turn_no'], event['frame']
        if event['phase'] not in ('pick', 'ban', 'bench') or not (event['left'] or event['right']):
            raise ValueError('invalid phase')
        if turn is not None and (type(turn) is not int or not 1 <= turn <= 48 or event['phase'] != 'pick'):
            raise ValueError('invalid turn')
        if frame is not None and (type(frame) is not int or frame not in frames):
            raise ValueError('unrelated frame')
        for side in SIDES:
            names(event[side])
    if any(e['phase'] == 'ban' for e in events) != (fields['ban_state'] == 'visible'):
        raise ValueError('inconsistent bans')


def match_sheets(report):
    return [_sheet(report, r, i) for i, r in enumerate(report['records'], 1)]


def frame_times(row):
    """Keep each frame paired with its capture time, even when the time is unknown."""
    if row.get('evidence'):
        return [(ref['sequence'], display_time(ref.get('captured_at')) or '待核') for ref in row['evidence']]
    return [(row['frame'], display_time(row['time']))] if row['frame'] is not None else []


def _sheet(report, record, number):
    fields = record.get('review') or {}
    side = fields.get('our_screen_side', record.get('our_screen_side', 'unknown'))
    if side not in SIDES:
        side = 'unknown'
    screens = SIDES[::-1] if side == 'right' else SIDES
    roles = ('our', 'opponent')
    players = {}
    for role, screen in zip(roles, screens):
        original = record['players'].get(role) or {}
        lineup = [item['name'] for item in record['lineup'][role] if isinstance(item, dict) and item.get('name')]
        players[role] = fields.get(screen) or dict(name=original.get('name') or '',
            server=original.get('server') or '', lineup=lineup)
    refs = {e['sequence']: e for e in record['evidence']}
    events = list(fields.get('events', []))
    for phase in ('ban', 'pick'):
        for item in record[phase + 's']:
            screen = item.get('screen_side')
            if screen in SIDES and item.get('name'):
                event = dict(phase=phase, left=[], right=[], frame=None, turn_no=None)
                event[screen] = [item['name']]
                events.append(event)

    rows = {}
    for event in events:
        phase, turn, frame = event['phase'], event['turn_no'], event['frame']
        key = (phase, turn, frame if turn is None else None)
        reason = ''
        if phase == 'ban':
            reason = '仅知画面侧，禁用方待核'
        elif phase == 'pick' and turn is None:
            reason = '手次未知，仅记录可见名士'
        ref = refs.get(frame, {})
        row = rows.setdefault(key, dict(phase=phase, turn_no=turn, frame=None, our=[], opponent=[],
            action_by=None, blocked_for=None, time='',
            status='人工核对', reason=reason, evidence=[]))
        if ref and ref not in row['evidence']:
            if not row['evidence']:
                row['frame'], row['time'] = frame, ref.get('captured_at') or ''
            row['evidence'].append(ref)
        for role, screen in zip(roles, screens):
            for name in event[screen]:
                if name not in row[role]:
                    row[role].append(name)
    ordered = sorted(rows.values(), key=lambda row: (
        ('ban', 'pick', 'bench').index(row['phase']), row['turn_no'] or 99, row['frame'] or 0))
    for row in ordered:
        if row['phase'] == 'ban':
            row['reason'] += '（' + '、'.join('左' if screen == 'left' else '右'
                for role, screen in zip(roles, screens) if row[role]) + '）'
    for index, phase in enumerate(('ban', 'pick')):
        if not any(row['phase'] == phase for row in ordered):
            reason = BAN_STATES[fields.get('ban_state', 'missing')] if phase == 'ban' else '缺少选人记录'
            ordered.insert(index if phase == 'ban' else len([r for r in ordered if r['phase'] == 'ban']),
                dict(phase=phase, turn_no=None, frame=None, time='', our=[], opponent=[], reason=reason,
                     status='人工核对' if phase == 'ban' and fields.get('ban_state') == 'none' else '待核'))
    known = all(players[role]['lineup'] for role in roles)
    ordered.append(dict(phase='lineup', turn_no=None, frame=None, time='',
        our=players['our']['lineup'], opponent=players['opponent']['lineup'],
        status='人工记录' if known else '待核', reason='' if known else '阵容待补录'))
    result = record['result']
    status = '已补录 · 局界待核' if fields else '待核对'
    if record.get('review_stale') or record.get('human_result_needs_recheck'):
        status = '证据变化，需重新核对'
    return dict(session_id=report['session_id'], record_key=record['record_key'], revision=record['revision'],
        report_revision=report['revision'], evidence_sha256=record.get('source_fingerprint') or digest(record['evidence']),
        number=number, time=record.get('observed_start') or '', mode=fields.get('mode') or record['mode'].get('value') or '',
        version=fields.get('version', ''), result=result.get('value') or 'unknown',
        result_source='人工补录' if result.get('manual_input') else ('原记录' if result.get('value') else '待补录'),
        review_status=status, our_screen_side=side, rows=ordered, **players)
