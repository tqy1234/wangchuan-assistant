"""Role-scoped weekly evidence. All records are synthetic."""
import pytest

from wangchuan_research.workspace import ResearchWorkspace
from wangchuan_research.coach import Coach
from wangchuan_research.versions import VersionBook


@pytest.fixture
def ws(tmp_path):
    workspace = ResearchWorkspace(tmp_path / 'research')
    yield workspace
    workspace.close()


def frame(when, sequence=1, sha='a'):
    return dict(page_hint='bp', captured_at=when, sequence=sequence,
                frame_id=f'f{sequence}', image_sha256=sha * 64)


def record(key, role, when, *, mode='five_of_five', device='d', end=None):
    def checked(value):
        return dict(value=value, status='confirmed')
    fields = dict(mode=checked('target'), result=checked('win'))
    for side, names in [('left', ['李白', '杜甫', '武则天', '勾践', '王昭君']),
                        ('right', ['苏轼', '李清照', '嬴政', '韩非', '项羽'])]:
        fields['lineup_' + side] = checked([dict(name=n, status='manual') for n in names])
        fields['pick_' + side] = checked([dict(name=n, pick_no=i, order_status='confirmed')
                                         for i, n in enumerate(names, 1)])
        fields['ban_' + side] = checked([])
    return dict(match_id=key, batch_id='b', session_id=key, collector_id=device, role_id=role,
                revision=1, fields=fields, our_screen_side='right', draft_mode=mode,
                source_frames=[frame(when)], observed_interval=dict(first_captured_at=when,
                                                                    last_captured_at=end or when))


def load(ws, *rows):
    ws.cases.import_records(dict(kind='match-records', schema_version=1, batch_id='b',
                                 revision=1, records=list(rows)), 'e' * 64)
    return {row['match_id']: row['case_id'] for row in ws.cases.list_cases()}


def test_binding_checks_source_role_evidence_and_history_consent(ws):
    when = '2026-12-21T12:00:00+08:00'
    ids = load(ws, record('main', 'A', when), record('other', 'B', when),
               record('elsewhere', 'A', when, device='x'))
    VersionBook(ws.directory).confirm('国服', 'target', when, 'test')
    ws.register_bp_clip('clip', collector_id='d', role_id='A', frame_count=1,
                        frames=[frame(when)], manifest_sha256='c' * 64)
    ws.set_active_role('A', collector_id='d')
    assert [row['case_id'] for row in ws.role_cases()] == [ids['main']]
    for key in ('other', 'elsewhere'):
        with pytest.raises(ValueError):
            ws.bind_bp_clip('clip', ids[key], expected_revision=1)
    Coach(ws).confirm_case(ids['main'], expected_revision=1)
    ws.register_bp_clip('wrong', collector_id='d', role_id='A', frame_count=1,
                        frames=[frame(when, sha='b')], manifest_sha256='b' * 64)
    with pytest.raises(ValueError):
        ws.bind_bp_clip('wrong', ids['main'], expected_revision=1)
    assert ws.bind_bp_clip('clip', ids['main'], expected_revision=1)['status'] == 'ready'
    with pytest.raises(ValueError):
        ws.analyze_bp_clip('clip', include_history=True)
    preview = Coach(ws).preview(ids['main'])
    for changed in (dict(request=dict(case_id=ids['other'])), dict(context=dict(revision=2)),
                    dict(context_sha256='9' * 64)):
        with pytest.raises(ValueError, match='预览'):
            ws.analyze_bp_clip('clip', expected_preview=preview | changed)
    trace = ws.analyze_bp_clip('clip', expected_preview=preview)
    assert trace['input_fingerprint'] == Coach(ws).preview(ids['main'])['context_sha256']


def test_revoke_invalidates_old_analysis_and_allows_reassignment(ws, tmp_path):
    from wangchuan_collector.store import Store
    from wangchuan_collector.bp_clips import BPClips
    when = '2026-12-21T01:00:00Z'
    store = Store(tmp_path / 'collector')
    try:
        clips = BPClips(store, lambda: 1, lambda: when, 10000)
        sid = clips.start()
        clips.append(sid, b'frame', when, 1)
        clips.stop()
        a, b = [store.register_role(name)['role_id'] for name in ('甲', '乙')]
        store.claim_records([sid], a)
        ws.attach_collector(store)
        ids = load(ws, record('main', a, when, device=store.collector_id))
        VersionBook(ws.directory).confirm('国服', 'target', when, 'test')
        Coach(ws).confirm_case(ids['main'], expected_revision=1)
        evidence = dict(collector_id=store.collector_id, frame_count=1, frames=[frame(when)])
        ws.register_bp_clip(sid, role_id=a, **evidence)
        ws.bind_bp_clip(sid, ids['main'], expected_revision=1)
        ws.analyze_bp_clip(sid)
        store.claim_records([sid], None)
        entry, = ws.list_bp_analysis_entries()
        assert entry['role_id'] is None and 'bindings' not in entry and 'analysis' not in entry
        with pytest.raises(ValueError):
            ws.bind_bp_clip(sid, ids['main'], expected_revision=1)
        store.claim_records([sid], b)
        assert ws.register_bp_clip(sid, role_id=b, **evidence)['role_id'] == b
        with pytest.raises(ValueError):
            ws.register_bp_clip(sid, role_id=a, **evidence)
    finally:
        store.close()


def test_only_reviewed_same_role_device_variant_and_version_are_history(ws):
    rows = [record(key, role, f'2026-12-21T{hour:02}:00:00+08:00', **kw)
            for hour, (key, role, kw) in enumerate([
                ('old', 'A', {}), ('ok', 'A', {}), ('other', 'B', {}), ('unknown', None, {}),
                ('mode', 'A', dict(mode='five_of_six')), ('device', 'A', dict(device='x')),
                ('pending', 'A', {}), ('target', 'A', {})], 1)]
    rows[-2]['fields'].pop('ban_right')
    ids = load(ws, *rows)
    book = VersionBook(ws.directory)
    for idx in range(2):
        book.confirm('国服', 'target', rows[idx]['observed_interval']['first_captured_at'], str(idx))
    coach = Coach(ws)
    for cid in ids.values():
        coach.confirm_case(cid, expected_revision=1)
    ws.set_active_role('A', collector_id='d')
    preview = coach.preview(ids['target'], include_history=True)
    assert [r['case_id'] for r in preview['comparisons']] == [ids['ok']]
    assert 'role_id' not in preview['context']
    ws.set_active_role('B', collector_id='d')
    with pytest.raises(ValueError):
        coach.revalidate(preview)


def test_week_is_shanghai_half_open_and_keeps_unlinked_clips_separate(ws):
    monday = '2026-12-20T16:00:00Z'
    ids = load(ws, record('sun', 'A', '2026-12-20T15:59:59Z'), record('mon', 'A', monday),
               record('next', 'A', '2026-12-27T16:00:00Z'), record('alt', 'B', monday),
               record('cross', 'A', '2026-12-27T15:59:59Z', end='2026-12-27T16:00:01Z'),
               record('unknown', None, monday))
    ws.review_case(ids['mon'], expected_revision=1, changes={'ban_left': ['王羲之']}, reviewer='test')
    VersionBook(ws.directory).confirm('国服', 'target', monday, 'test')
    Coach(ws).confirm_case(ids['mon'], expected_revision=2)
    for _ in range(2):
        ws.register_bp_clip('clip', collector_id='d', role_id='A', received=True,
                            frame_count=2, manifest_sha256='a' * 64,
                            frames=[frame(monday), frame('2026-12-20T16:00:01Z', 3)])
    report = ws.weekly_report('2026-12-21', 'A')
    assert len(report['matches']) == 2
    assert report['counts']['linked'] == 0
    assert report['counts']['received'] == 1
    assert report['clips'][0]['missing_sequences'] == 1
    assert len(report['clips'][0]['long_intervals']) == 1
    cases = {m['session_id']: m for m in report['matches']}
    assert '跨周' in cases['cross']['pending']
    assert cases['mon']['lineup']['our'][0]['name'] == '苏轼'
    assert cases['mon']['ban']['opponent'][0]['blocked_for'] == 'our'
    assert cases['mon']['ban']['our'] == []
    assert len(ws.weekly_report('2026-12-21', None)['matches']) == 1
    ws.bind_bp_clip('clip', ids['mon'], expected_revision=2)
    report = ws.weekly_report('2026-12-21', 'A')
    assert report['counts']['linked'] == 1
    assert report['counts']['eligible'] == 1
    ws.register_bp_clip('second', collector_id='d', role_id='A', received=True,
                        frame_count=1, frames=[frame(monday)])
    ws.bind_bp_clip('second', ids['mon'], expected_revision=2)
    counts = ws.weekly_report('2026-12-21', 'A')['counts']
    assert counts['received'] == 2
    assert counts['published_matches'] == counts['received_matches'] == 1


def test_local_claim_and_revoke_are_visible_without_rebuilding_or_importing(ws, tmp_path):
    from wangchuan_collector.store import Store
    from wangchuan_collector.bp_clips import BPClips
    from wangchuan_collector.replay_store import ReplayStore
    store = Store(tmp_path / 'collector')
    replay = ReplayStore(store.directory / 'replay.sqlite3')
    when = '2026-12-21T01:00:00Z'
    try:
        sid = store.start_session(when)
        store.save_frame(sid, b'frame', when, 1, 'bp')
        store.end_session(sid, when)
        replay.update(*store.replay_snapshots()[0])
        clips = BPClips(store, lambda: 1, lambda: when, 10000)
        clip = clips.start()
        clips.append(clip, b'frame', when, 1)
        clips.stop()
        owner = store.register_role('测试')['role_id']
        store.claim_records([sid, clip], owner)
        report = ws.weekly_report('2026-12-21', owner, store=store)
        assert report['counts']['recorded'] == report['counts']['clips'] == 1
        assert report['matches'][0]['ban'] == {'left': None, 'right': None}
        assert not ws.cases.list_cases()
        store.claim_records([sid, clip], None)
        assert not ws.weekly_report('2026-12-21', owner, store=store)['matches']
        assert ws.weekly_report('2026-12-21', None, store=store)['counts']['clips'] == 1
    finally:
        replay.close()
        store.close()


def test_export_snapshots_workspace_into_separate_files(ws, tmp_path):
    from wangchuan_research.weekly import main
    import json
    when = '2026-12-21T01:00:00Z'
    load(ws, record('main', 'A', when), record('other', 'B', when))
    out = tmp_path / 'out'
    main(['--workspace', str(ws.directory), '--week', '2026-12-21', '--output', str(out)])
    files = [json.loads(p.read_text(encoding='utf-8')) for p in out.glob('*.json')]
    assert {r['role_id'] for r in files} == {'A', 'B', None}
    assert all(len(r['matches']) == 1 for r in files if r['role_id'])


def test_review_distinguishes_unknown_from_no_ban_and_requires_mode_evidence(ws):
    raw = record('m', 'A', '2026-12-21T01:00:00Z', mode='unknown')
    cid = load(ws, raw)['m']
    ws.review_case(cid, expected_revision=1, reviewer='t',
                   changes={'ban_right': None, 'draft_mode': 'five_of_five'})
    row, = ws.weekly_report('2026-12-21', 'A')['matches']
    assert row['ban'] == {'our': None, 'opponent': []}
    assert row['mode'] == 'five_of_five'
    assert 'Ban' in row['pending']
