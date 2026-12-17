"""Acceptance through the hand clock, visible result and outbound HTTP contract."""
import pytest

from wangchuan_research.coach import Coach
from wangchuan_research.live import LiveEngine


FIELDS = dict(demo=True, actor='our', stage='pick', side='left',
              pool=['勾践', '刘禹锡', '王羲之'], our=['李白', '杜甫', '王昭君', '武则天'],
              opponent=['苏轼', '李清照', '嬴政', '韩非'])


@pytest.fixture
def session():
    now = [100.0]
    return LiveEngine(Coach(None), clock=lambda: now[0]), now


def test_late_capture_and_refresh_never_extend_absolute_expiry(session):
    engine, now = session
    token = engine.observe('one', 7, FIELDS, observed_at=99.5)
    assert engine.view(token)['remaining'] == 6.5
    now[0] += 1
    assert engine.observe('one', 10, FIELDS) == token
    assert engine.displayed(token)
    assert engine.metrics()[0]['local_ms'] == 4500
    now[0] = 106.5
    assert engine.view(token) is None
    assert not engine.observe('one', 10, FIELDS)
    assert not engine.displayed(token)


def test_rank_only_legal_candidates_with_verified_same_version_wins(session):
    engine, _ = session
    token = engine.observe('one', 9, FIELDS)
    view = engine.view(token)
    assert view['legal'] == FIELDS['pool']
    assert view['candidates'] == ['刘禹锡']
    assert '2 胜' in view['summary']
    assert 'history' not in view['context'] and not view['context']['comparisons']
    token = engine.observe('two', 10, FIELDS | dict(banned_our=['刘禹锡']))
    view = engine.view(token)
    assert view['legal'] == ['勾践', '王羲之'] and not view['candidates']
    assert not view['context'] and view['metrics']['local'] == 'unsupported'
    assert not engine.observe('one', 10, FIELDS)
    assert engine.view(token)


def test_revision_between_computation_and_first_paint_withdraws_view(tmp_path):
    from wangchuan_research.versions import VersionBook
    from wangchuan_research.workspace import ResearchWorkspace

    workspace = ResearchWorkspace(tmp_path)
    try:
        book = VersionBook(tmp_path)
        scope = ('国服', 'target', '2020-01-01T12:00:00+08:00')
        vid = book.confirm(*scope, '游戏内')
        engine = LiveEngine(Coach(workspace))
        token = engine.observe('one', 10, FIELDS | dict(demo=False))
        assert token
        book.confirm(*scope, '热修更正', version_id=vid)
        assert engine.view(token) is None
        assert not engine.displayed(token)
        assert '版本' in engine.metrics()[0]['revoked']
    finally:
        workspace.close()


@pytest.fixture
def provider():
    import json
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    calls, settings = [], {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            ctx = json.loads(body['messages'][1]['content'])
            calls.append(ctx)
            answer = dict(name='刘禹锡', reason='我方已锁4人，选入后可补齐5人', risk='未核实手序',
                          conditions=['局面不变'], fact_ids=['F1', 'F2'], comparison_ids=[])
            answer.update(settings.get('patch', {}))
            result = dict(context_sha256=ctx['context_sha256'], claims=[], candidates=[answer])
            if 'short' in settings:
                result = dict(context_sha256=ctx['context_sha256'], claims=[], choice_id='S1') | settings['short']
            if 'receive' in settings:
                settings['receive']()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({'choices': [{'message': {'content': json.dumps(result)}}]}).encode())

    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(.01,))
        thread.start()
        yield dict(endpoint=f'http://127.0.0.1:{server.server_port}', model='test'), calls, settings
        server.shutdown()
        thread.join()


def test_single_consent_bound_explanation_cannot_arrive_on_screen_at_four_seconds(session, provider):
    engine, now = session
    args, calls, _ = provider
    token = engine.observe('one', 8, FIELDS)
    view = engine.view(token)
    assert engine.displayed(token)
    assert not engine.explain(token, **args)
    assert not calls
    assert engine.explain(token, consent=True, **args)
    assert not engine.explain(token, consent=True, **args)
    assert calls == [view['context']]
    assert '未核实手序' in engine.view(token)['explanation']
    now[0] += 2
    assert not engine.displayed(token, explanation=True)
    assert not engine.view(token)['explanation']
    assert engine.view(token)['candidates'] == view['candidates']
    row, = engine.metrics()
    assert row['response_ms'] == row['validated_ms'] == 2000
    assert row['explanation_ms'] is None and row['remote'] == 'timeout'


def test_tick_uses_shortened_clock_and_does_not_revive_changed_hand(session):
    engine, now = session
    token = engine.observe('one', 10, FIELDS)
    now[0] += 1
    assert engine.observe('one', 7, FIELDS) == token
    remaining, record = engine.tick(token)
    assert remaining == 7 and record['recognized_ms'] == 2000
    assert not engine.observe('one', 8, FIELDS | dict(our=['李白']))
    assert not engine.tick(token)
    assert not engine.observe('one', 10, FIELDS)


@pytest.mark.parametrize('patch', [dict(name='勾践'), dict(comparison_ids=['C1']), dict(fact_ids=[]),
                                   dict(reason='长' * 41), dict(conditions=[]),
                                   dict(reason='引用 F1', risk='引用 F1'),
                                   dict(reason='技能可以沉默对面并提升伤害'),
                                   dict(risk='敌方技能会降低防御'),
                                   dict(conditions=['可提升暴击'])])
def test_refused_explanation_preserves_local_ranking(session, provider, patch):
    engine, _ = session
    args, calls, settings = provider
    settings['patch'] = patch
    token = engine.observe('one', 10, FIELDS)
    engine.displayed(token)
    assert not engine.explain(token, consent=True, **args)
    assert len(calls) == 1 and engine.metrics()[0]['remote'] == 'refused'
    assert engine.view(token)['candidates'] == ['刘禹锡']


@pytest.mark.parametrize('event', ['late', 'new', 'shown'])
def test_in_flight_response_obeys_current_hand_and_reading_period(session, provider, event):
    engine, now = session
    args, calls, settings = provider
    token = engine.observe('one', 10, FIELDS | dict(include_history=True))
    assert engine.displayed(token)
    if event == 'late':
        settings['receive'] = lambda: now.__setitem__(0, 104.0)
    if event == 'new':
        settings['receive'] = lambda: engine.observe('two', 10, FIELDS)
    assert engine.explain(token, consent=True, **args) == (event == 'shown')
    assert len(calls[0]['comparisons']) == 2
    if event == 'shown':
        assert engine.displayed(token, explanation=True)
        now[0] += 9
        assert engine.view(token)['explanation']
    elif event == 'late':
        assert not engine.view(token)['explanation']
        assert engine.metrics()[0]['remote'] == 'timeout'
    else:
        assert not engine.view(token)
        assert engine.metrics()[0]['remote'] == 'cancelled'


def test_synthetic_benchmark_counts_failures_in_denominator():
    from wangchuan_research.live_benchmark import benchmark

    result = benchmark('mock', 10)
    assert result['hands'] == 10 and result['coverage'] == .8
    assert result['local'] == {'ranked': 8, 'unsupported': 1, 'unrecognized': 1}
    assert result['remote'] == {'shown': 6, 'refused': 1, 'timeout': 1, 'offline': 2}
    assert result['explained_by_4s'] == .6
    assert result['latency']['response_ms']['n'] == 8
    assert result['latency']['response_ms']['p95'] >= 4000
    assert result['latency']['explanation_ms']['n'] == 6
    assert sum(bool(row['displayed_text']) for row in result['records']) == 6
    assert '我方已锁4人' in result['records'][0]['displayed_text']


def test_out_of_order_capture_cannot_replace_a_newer_hand(session):
    engine, _ = session
    token = engine.observe('current', 9, FIELDS)
    assert not engine.observe('stale', 7, FIELDS, observed_at=99)
    assert engine.tick(token)


@pytest.mark.parametrize('hand, seconds, fields', [
    (None, 8, FIELDS), ('a', None, FIELDS), ('b', float('nan'), FIELDS),
    ('c', 11, FIELDS), ('d', 8, FIELDS | dict(actor='opponent')),
    ('e', 8, FIELDS | dict(stage=None)), ('f', 8, FIELDS | dict(as_of='2020-01-02T12:00+08:00')),
])
def test_uncertain_or_historical_observation_never_enters_live_mode(session, hand, seconds, fields):
    engine, _ = session
    assert not engine.observe(hand, seconds, fields)
    assert engine.metrics()[0]['local'] == 'unrecognized'


def test_real_benchmark_denied_without_explicit_consent():
    from wangchuan_research.live_benchmark import benchmark
    with pytest.raises(ValueError, match='allow-real'):
        benchmark('real', 1)


def test_live_counts_require_explicit_sharing_and_match_first_choice(session):
    engine, _ = session
    for flag in (False, 1, True):
        token = engine.observe(str(flag), 10, FIELDS | dict(include_history=flag))
        ctx = engine.view(token)['context']
        if flag is True:
            assert ctx['history'] == {'刘禹锡': {'win': 2, 'loss': 0, 'unknown': 0}}
            assert {row['comparison_id'] for row in ctx['comparisons']} == {'C3', 'C4'}
        else:
            assert 'history' not in ctx and not ctx['comparisons']
            assert '2胜' not in str(ctx)


@pytest.mark.parametrize('update', [{}, {'choice_id': 'S9'}, {'context_sha256': '0'*64},
                                    {'claims': [{}]}, {'unexpected': True}])
def test_short_choice_is_bound_to_exact_snapshot_and_option(session, provider, update):
    engine, _ = session
    args, calls, settings = provider
    settings['short'] = update
    token = engine.observe('one', 10, FIELDS)
    assert engine.displayed(token)
    assert engine.explain(token, consent=True, **args) == (not update)
    shown = engine.view(token)['explanation']
    if update:
        assert not shown
    else:
        assert '我方已锁4人' in shown and '对方还剩1个空位' in shown
        assert 'F1、F2、F3' in shown


def test_benchmark_records_only_displayed_synthetic_explanations():
    from wangchuan_research.live_benchmark import benchmark

    rows = benchmark('offline', 2)['records']
    assert all(row['displayed_text'] == '' for row in rows)
