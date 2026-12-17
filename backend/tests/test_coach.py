"""Public workbench operations with synthetic records only."""
import json
import pytest

from wangchuan_research.providers import OfflineProvider
from wangchuan_research.workspace import ResearchWorkspace


@pytest.fixture
def workspace(tmp_path):
    workspace = ResearchWorkspace(tmp_path)
    yield workspace
    workspace.close()


def test_offline_fact_count_ignores_empty_and_unconfirmed_slots():
    roster = [{'name': '甲'}, {'name': '乙', 'status': 'proposed'}, {}, {}, {}]
    match = dict(record_key='x', result={}, lineup={'our': roster, 'opponent': []})
    def summary():
        return OfflineProvider().analyze({'matches': [match]}, [], request_id='x')['claims'][0]['text']
    assert '我方已确认 1/5，未知 4' in summary()
    match['missing'] = ['our_screen_side']
    assert '我方已确认' not in summary()


def test_demo_compares_only_earlier_same_version_matches_without_import(workspace):
    from wangchuan_research.coach import Coach
    c = Coach(workspace)
    p = c.preview('demo')
    assert p['ready'] and p['demo'] and not p['context']['comparisons']
    assert p['groups']['near'] == {'win': 2, 'loss': 1, 'unknown': 1}
    assert p['groups']['exact']['loss'] == 1
    assert p['excluded']['版本不同'] == 2
    assert len(c.preview('demo', include_history=True)['context']['comparisons']) == 3
    assert not c.preview('demo-3')['comparisons']
    c.review_demo(result='loss')
    assert p['context_sha256'] != c.preview('demo')['context_sha256']
    assert not workspace.cases.list_cases()


def test_real_manual_identity_confirmation_old_results_and_revisions(workspace):
    from wangchuan_research.coach import Coach
    def resolve(server, mode, start, end, *, current):
        return dict(status='verified', version_id=start[:7], fingerprint='timeline')
    c = Coach(workspace, resolver=resolve)
    def wrap(value):
        return {'status': 'confirmed', 'value': value}
    rows = []
    for day in ['11-01', '12-02', '12-03']:
        when = f'2026-{day}T12:00:00+08:00'
        fields = dict(mode=wrap('target'), result=wrap('loss'))
        for side in ('left', 'right'):
            fields['lineup_' + side] = wrap([{'name': n, 'status': 'manual'} for n in ['李白', '杜甫', '武则天', '勾践', '王昭君']])
        rows.append(dict(batch_id='a', match_id=day, revision=1, fields=fields, our_screen_side='right',
                         observed_interval=dict(first_captured_at=when, last_captured_at=when)))
    workspace.cases.import_records(dict(kind='match-records', schema_version=1, batch_id='a', revision=1,
                                        records=rows), 'a'*64)
    old, recent, target = [r['case_id'] for r in workspace.cases.list_cases()]
    assert not c.preview(target)['ready']
    for cid in (old, recent, target):
        c.confirm_case(cid, expected_revision=1)
    p = c.preview(target, include_history=True)
    assert p['groups']['near'] == {'win': 0, 'loss': 1, 'unknown': 0}
    draft = c.draft(pool=['李白'], include_history=True, as_of='2026-12-03T12:00:00+08:00')
    assert draft['comparisons'] == []
    for cid in (old, recent):
        workspace.review_case(cid, expected_revision=1, changes={'result': 'win'}, reviewer='test')
        c.confirm_case(cid, expected_revision=2)
        assert (p['context_sha256'] == c.preview(target, include_history=True)['context_sha256']) == (cid == old)


@pytest.fixture
def model():
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from threading import Thread
    calls, patch = [], {}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            ctx = json.loads(body['messages'][1]['content'])
            calls.append(ctx)
            claim = dict(record_key='R1', kind='inference', text='仅作假设', fact_ids=['F1'],
                         comparison_ids=[], evidence_frame_ids=[], knowledge_fact_ids=[], conditions=['需复核'])
            answer = dict(context_sha256=ctx['context_sha256'], claims=[claim])
            if ctx['purpose'] == 'bp_advice':
                answer.update(claims=[], candidates=patch['candidates'])
                if 'on_receive' in patch:
                    patch['on_receive']()
            else:
                claim.update(patch)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({'choices':[{'message':{'content':json.dumps(answer)}}]}).encode())
    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(.01,))
        thread.start()
        yield dict(endpoint=f'http://127.0.0.1:{server.server_port}', model='test'), calls, patch
        server.shutdown()
        thread.join()


def test_scoped_model_calls_and_cache(workspace, model):
    from wangchuan_research.coach import Coach, CoachError
    c = Coach(workspace)
    p = c.preview('demo')
    args, calls, patch = model
    for invalid in ({'fact_ids': []}, {'record_key':'OTHER'}, {'comparison_ids':['C1']},
                    {'knowledge_fact_ids':['other']}, {'evidence_frame_ids':['fake']}):
        patch.clear()
        patch.update(invalid)
        with pytest.raises(CoachError):
            c.run(p, **args)
    patch.clear()
    first = c.run(p, **args, api_key='ephemeral')
    cached = c.run(p, **args)
    assert not first['cached'] and cached['cached']
    assert first['generated_at'] <= first['arrived_at'] and first['model'] == 'test'
    assert first['request_id'] and first['run_id']
    assert cached == first | {'cached': True}
    assert 'ephemeral' not in json.dumps(cached)
    assert len(calls) == 6 and calls[-1] == p['context']
    c.review_demo(result='loss')
    with pytest.raises(CoachError):
        c.run(p, **args)
    assert len(calls) == 6


def test_frozen_draft_uses_side_specific_bans_and_no_future_result(workspace):
    from wangchuan_research.coach import Coach
    c = Coach(workspace)
    request = dict(demo=True, include_history=True, pool=['勾践', '刘禹锡', '杜甫', '韩非'], our=['杜甫'], opponent=['韩非'],
                   banned_our=['刘禹锡'], banned_opponent=['勾践'], replies=['勾践', '刘禹锡', '韩非'])
    p = c.draft(**request)
    assert p['context']['legal'] == ['勾践', '韩非']
    assert p['context']['replies'] == ['刘禹锡']
    assert p['context']['history']['勾践']['loss'] == 1
    local = c.draft(**(request | dict(include_history=False)))
    assert not local['context']['comparisons'] and 'history' not in local['context']
    assert local['groups'] == p['groups']
    assert c.draft(**request, stage='unknown')['status'] == 'needs_input'
    c.review_demo(result='loss')
    assert p['context_sha256'] == c.draft(**request)['context_sha256']
    assert c.run(p)['candidates'] == []


def test_current_draft_requires_fresh_scope_before_display(workspace):
    from wangchuan_research.coach import Coach, CoachError
    version = dict(status='verified', version_id='a', fingerprint='v1')
    def resolve(*args, current):
        assert current
        return version.copy()
    c = Coach(workspace, resolver=resolve)
    p = c.draft(pool=['甲'])
    assert c.revalidate(p)
    version['version_id'] = 'b'
    with pytest.raises(CoachError):
        c.revalidate(p)


def test_draft_rejects_illegal_duplicate_and_late_results(workspace, model):
    from wangchuan_research.coach import Coach, CoachError
    version = dict(status='verified', version_id='a', fingerprint='v1')
    c = Coach(workspace, resolver=lambda *a, **kw: version.copy())
    p = c.draft(pool=['甲', '乙'], unavailable=['乙'])
    args, calls, patch = model
    candidate = dict(name='甲', reason='可选', risk='待核', conditions=['假设对方不变'],
                     fact_ids=['F1'], comparison_ids=[])
    for candidates in ([candidate, candidate], [dict(candidate, name='乙')], [dict(candidate, fact_ids=['F2'])]):
        patch['candidates'] = candidates
        with pytest.raises(CoachError):
            c.run(p, **args)
    patch.update(candidates=[candidate], on_receive=lambda: version.update(version_id='b'))
    with pytest.raises(CoachError):
        c.run(p, **args)
    assert len(calls) == 4


def test_manual_balance_extracts_are_version_bound_and_bounded(workspace):
    from wangchuan_research.coach import Coach
    version = dict(status='verified', version_id='a', fingerprint='v1', changes=['已核对调整'] * 9,
                   effective_at='2026-12-01T00:00:00+08:00', basis='内部说明')
    p = Coach(workspace, resolver=lambda *a, **kw: version).draft(pool=['甲'])
    assert len(p['context']['knowledge_facts']) == 8
    assert '内部说明' not in json.dumps(p['context'], ensure_ascii=False)
    assert '已核对调整' in p['summary'] and '2026-12-01' in p['summary']


def test_assignment_requires_revision_bound_scope(workspace):
    from wangchuan_research.coach import Coach
    from wangchuan_research.versions import VersionBook
    when = '2025-12-01T12:00:00+08:00'
    row = dict(batch_id='a', match_id='1', revision=1, our_screen_side='left',
               fields={'mode': dict(status='confirmed', value='target')},
               observed_interval=dict(first_captured_at=when, last_captured_at=when))
    workspace.cases.import_records(dict(kind='match-records', schema_version=1, batch_id='a',
                                        revision=1, records=[row]), 'a'*64)
    book = VersionBook(workspace.directory)
    book.confirm('国服', 'target', when, '核实')
    def assignment():
        return book.preview(workspace.cases, '国服', 'target')[0]
    cid = assignment()['case_id']
    assert assignment()['status'] == 'pending'
    coach = Coach(workspace)
    coach.confirm_case(cid, expected_revision=1, server='其他服')
    assert assignment()['status'] == 'pending'
    coach.confirm_case(cid, expected_revision=1)
    assert assignment()['status'] == 'verified'
    workspace.review_case(cid, expected_revision=1, changes={'result': 'win'}, reviewer='test')
    assert assignment()['status'] == 'pending'


def test_scope_does_not_accept_proposals_but_explicit_roster_review_preserves_id(workspace):
    from wangchuan_research.coach import Coach
    when = '2025-12-01T12:00:00+08:00'
    names = ['李白', '杜甫', '武则天', '勾践', '不存在的姓名']
    roster = [dict(name=n, status='manual') for n in names]
    roster[0].update(status='proposed', character_id='original-id')
    row = dict(batch_id='a', match_id='1', revision=1, our_screen_side='left',
               fields={'mode': dict(status='confirmed', value='target'),
                       'lineup_left': dict(status='confirmed', value=roster)},
               observed_interval=dict(first_captured_at=when, last_captured_at=when))
    workspace.cases.import_records(dict(kind='match-records', schema_version=1, batch_id='a',
                                        revision=1, records=[row]), 'a'*64)
    cid = workspace.cases.list_cases()[0]['case_id']
    coach = Coach(workspace, resolver=lambda *a, **kw: dict(status='verified', version_id='a', fingerprint='v'))
    coach.confirm_case(cid, expected_revision=1)
    p = coach.preview(cid)
    assert '李白' not in [f['value'] for f in p['context']['facts']]
    assert '待映射' in p['summary']
    workspace.review_case(cid, expected_revision=1, changes={'lineup_left': names}, reviewer='test')
    case = workspace.cases.get(cid)
    assert case['revision'] == 2
    slot = case['raw_record']['fields']['lineup_left']['value'][0]
    assert slot['character_id'] == 'original-id' and slot['status'] == 'confirmed'
    assert slot['origin'] == 'human_reported'
