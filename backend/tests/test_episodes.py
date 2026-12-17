"""Manual BP records are hypotheses, never labels on actual matches."""
import pytest

from wangchuan_research.episodes import EpisodeLog
from wangchuan_research.workspace import ResearchWorkspace


def draft(demo=False):
    ctx = dict(context_sha256='a' * 64, purpose='bp_advice', demo=demo, prompt_version=1,
               battle_version_id='乙', as_of='2026-12-08T11:00:00+08:00', legal=['李白', '杜甫'])
    preview = dict(ready=True, demo=demo, context=ctx, context_sha256='a' * 64, api_key='SECRET')
    result = dict(context_sha256='a' * 64, model_used=True, cached=False, model='test',
                  generated_at='2026-12-08T11:00:01+08:00', arrived_at='2026-12-08T11:00:02+08:00',
                  raw='SECRET', endpoint='SECRET', candidates=[
                      dict(name='杜甫', reason='可用', risk='手序待核', conditions=['未被禁用'],
                           fact_ids=['F1'], comparison_ids=['C1'], extra='SECRET')])
    return preview, result


@pytest.fixture
def log(tmp_path):
    workspace = ResearchWorkspace(tmp_path)
    store = EpisodeLog(workspace)
    yield store
    store.close()
    workspace.close()


def test_display_survives_restart_without_raw_payload_or_provider_credentials(tmp_path):
    workspace = ResearchWorkspace(tmp_path)
    store = EpisodeLog(workspace)
    key = store.record_display(*draft())
    store.close()
    workspace.close()
    workspace = ResearchWorkspace(tmp_path)
    store = EpisodeLog(workspace)
    try:
        row, = store.recent()
        assert row['episode_id'] == key and row['context_sha256'] == 'a' * 64
        assert row['displayed_at'] and row['generated_at'] != row['arrived_at']
        assert row['kind'] == 'hypothesis' and row['events'] == []
        assert row['candidates'][0]['comparison_ids'] == ['C1']
        assert 'SECRET' not in repr(row)
    finally:
        store.close()
        workspace.close()


def test_matching_action_is_not_adoption_and_followup_keeps_original_snapshot(log):
    key = log.record_display(*draft())
    before, = log.recent()
    log.append(key, choice='杜甫')
    after, = log.recent()
    action, = after['events']
    assert action['source'] == 'manual' and action['choice'] == '杜甫'
    assert action.get('adopted') is None
    log.append(key, adopted=False, reason='原本就计划选他')
    log.append(key, result='loss', evaluation='手序有误')
    final, = log.recent()
    events = final.pop('events')
    assert events[0] == action and events[1]['adopted'] is False
    assert events[2]['result'] == 'loss' and events[2]['evaluation'] == '手序有误'
    assert final == {k: v for k, v in before.items() if k != 'events'}


def test_demo_is_session_only_and_never_marks_empty_advice_as_adopted(log):
    preview, result = draft(demo=True)
    for model_used in (True, False):
        key = log.record_display(preview, result | dict(model_used=model_used, candidates=[]))
        with pytest.raises(ValueError):
            log.append(key, choice='李白', adopted=True)
        log.append(key, result='win')
    assert log.recent() == []
    rows = log.recent(demo=True)
    assert [r['model_used'] for r in rows] == [False, True]
    assert all(len(r['events']) == 1 and not r['candidates'] for r in rows)


def test_stale_result_and_mismatched_adoption_cannot_be_recorded(log):
    preview, result = draft()
    with pytest.raises(ValueError):
        log.record_display(preview, result | dict(context_sha256='b' * 64))
    assert log.recent() == []
    key = log.record_display(preview, result)
    with pytest.raises(ValueError):
        log.append(key, choice='李白', adopted=True)
    log.append(key, choice='杜甫', adopted=True)
    row, = log.recent()
    assert len(row['events']) == 1 and row['events'][0]['adopted'] is True


def test_trial_feedback_panel(tmp_path):
    import time
    tk = pytest.importorskip('tkinter')
    from wangchuan_research.episodes_gui import EpisodePanel

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Native Tk needs a display')
    workspace = ResearchWorkspace(tmp_path)
    panel = EpisodePanel(root, workspace, lambda key, work: work())

    def wait(text):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            root.update()
            if text in panel.status.get():
                return
            time.sleep(.01)
        pytest.fail(panel.status.get())

    try:
        panel.show(*draft(demo=True))
        wait('杜甫')
        panel.choice.set('杜甫')
        panel.save.invoke()
        wait('实际选了杜甫')
        assert '已采纳' not in panel.status.get()
        panel.invalidate()
        assert panel.save.instate(['disabled']) and not panel.choice.get()
        panel.history.invoke()
        wait('实际选了杜甫')
        panel.outcome.set('负')
        panel.save.invoke()
        wait('赛果负')
    finally:
        panel.close()
        workspace.close()
        root.destroy()
