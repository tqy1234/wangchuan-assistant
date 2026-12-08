"""G27 regressions with fictional identities and synthetic evidence."""
from copy import deepcopy
import json
import pytest
from wangchuan.match_records import materialize, fingerprint
from wangchuan.match_record_store import save_snapshot


def fixture():
    source = {"frame_id": "f", "sha256": "sha", "role": "bp"}
    people = [{"character_id": f"c{i}", "name": f"Scholar{i}", "source": source,
               "pick_no": i, "order_status": "manual", "order_basis": "human_assigned_from_roster"}
              for i in range(1, 6)]
    human = {"mode": "target", "result": {"value": "win", "source": None,
             "origin": "human_reported", "reported_by": "human_reviewer"}}
    for side in ("left", "right"):
        human["lineup_" + side] = deepcopy(people)
        human["pick_" + side] = deepcopy(people)
        human["ban_" + side] = [{"ban_state": "none", "action_by": side,
                                "origin": "human_reported", "source": None}]
    entry = {"match_id": "m", "human_record": human,
             "field_verdicts": {k: "correct" for k in human},
             "review": {"association": "confirmed",
                        "association_binding": fingerprint(["field-v1", "s", "m", 1, 2]),
                        "fields": {k: {"binding": "b"} for k in human}},
             "players": {s: {"name": name, "server": None, "confirmed_by": "human_reviewer",
                              "confirmed_at": "2026-12-03T00:00:00Z", "origin": "manual"}
                         for s, name in (("left", "Alpha"), ("right", "Beta"))},
             "review_complete": True}
    review = {"kind": "capture-review", "schema_version": 3, "record_binding_version": "field-v1",
              "revision": 5, "batch_id": "b", "manifest_fingerprint": "mf",
              "assembly_fingerprint": "af", "record_fingerprint": "rf",
              "frame_reviews": [{"frame_id": "f", "sha256": "sha", "session_id": "s", "sequence": 2}],
              "assembled_matches": [entry], "structured_matches": [{"match_id": "m", "session_id": "s",
                 "our_side": "left", "first_sequence": 1, "last_sequence": 2}], "matches": {"m": {}}}
    store = {"kind": "player-identities", "schema_version": 1, "players": []}
    for side, name, role in (("left", "Alpha", "self"), ("right", "Beta", "opponent")):
        store["players"].append({"player_key": "p_" + side, "sightings": [{"batch_id": "b",
            "match_id": "m", "screen_side": side, "role": role, "identity_key": name + "|",
            "revision": 5, "export_sha256": "review-sha", "confirmed_by": "human_reviewer",
            "confirmed_at": "2026-12-03T00:00:00Z"}]})
    return review, store


def build(review=None, store=None, evidence=None):
    r, s = fixture()
    return materialize(review or r, s if store is None else store, evidence,
                       review_sha256="review-sha", identity_sha256="store-sha")


def test_all_matches_unknown_results_and_privacy():
    r, s = fixture()
    r['assembled_matches'][0]['human_record']['result'] = {'value': None, 'explicit_unknown': True}
    out = build(r, s)
    assert len(out['records']) == 1
    record = out['records'][0]
    assert record['fields']['result']['status'] == 'unknown'
    assert not record['completeness']['basic_record_ready']
    assert 'Alpha' not in json.dumps(out) and 'Beta' not in json.dumps(out)
    assert record['outcome_type']['status'] == 'unknown'


@pytest.mark.parametrize('change', ['stale', 'removed_confirmation', 'old_store', 'wrong_side'])
def test_confirmation_and_identity_never_inherited(change):
    r, s = fixture()
    if change == 'stale':
        r['assembled_matches'][0]['field_verdicts']['lineup_left'] = 'stale'
    elif change == 'removed_confirmation':
        del r['assembled_matches'][0]['players']['left']
    elif change == 'old_store':
        s['players'][0]['sightings'][0]['revision'] = 4
    else:
        s['players'][0]['sightings'][0]['role'] = 'opponent'
    out = build(r, s)['records'][0]
    assert not out['completeness']['basic_record_ready']


@pytest.mark.parametrize('kind', ['lineup', 'pick', 'ban'])
def test_empty_arrays_cannot_pass_completeness(kind):
    r, s = fixture()
    r['assembled_matches'][0]['human_record'][kind + '_left'] = []
    out = build(r, s)['records'][0]
    flag = {'lineup': 'lineup_complete', 'pick': 'picks_complete', 'ban': 'bans_complete'}[kind]
    assert not out['completeness'][flag]


def test_mirror_picks_allowed_but_order_is_not_event_proof():
    record = build()['records'][0]
    assert record['completeness']['bp_facts_complete']
    assert not record['completeness']['lock_events_proven']
    assert not record['completeness']['image_evidence_sufficient']


@pytest.mark.parametrize('bad', ['hash', 'session', 'range'])
def test_bad_sources_rejected(bad):
    r, s = fixture()
    frame = r['frame_reviews'][0]
    frame[{'hash': 'sha256', 'session': 'session_id', 'range': 'sequence'}[bad]] = 9 if bad == 'range' else 'wrong'
    with pytest.raises(ValueError):
        build(r, s)


def test_history_rows_outside_match_stay_proposals_until_adopted():
    r, s = fixture()
    r['frame_reviews'].append({'frame_id': 'hist', 'sha256': 'hsha', 'session_id': 's', 'sequence': 9})
    r['result_evidence_fingerprint'] = 'ef'
    e = {'batch_id': 'b', 'manifest_fingerprint': 'mf', 'inputs': {'fingerprint': 'ef'},
         'automatic_confirmation': False, 'proposals': [{'match_id': 'm', 'evidence': [{
             'level': 'history_row', 'result': 'win', 'frame_id': 'hist', 'sha256': 'hsha', 'row_index': 0}]}]}
    out = build(r, s, e)['records'][0]
    assert out['fields']['result']['value']['source'] is None
    assert out['review_tasks'][-1]['kind'] == 'bind_known_result'
    r['assembled_matches'][0]['human_record']['result'] = {'value': 'win', 'origin': 'image_review',
        'source': {'frame_id': 'hist', 'sha256': 'hsha', 'evidence_level': 'history_row',
                   'row_index': 0, 'result_evidence_fingerprint': 'ef'}}
    assert build(r, s, e)['records'][0]['fields']['result']['value']['source']['row_index'] == 0
    r['assembled_matches'][0]['human_record']['result']['source']['row_index'] = 1
    with pytest.raises(ValueError, match='not in frozen'):
        build(r, s, e)


def test_revision_idempotence_conflicts_and_identity_update(tmp_path):
    path = tmp_path / 'records.json'
    one = build()
    assert save_snapshot(path, one)
    before = path.read_bytes()
    assert not save_snapshot(path, one)
    assert path.read_bytes() == before
    changed = deepcopy(one)
    changed['inputs']['identity_sha256'] = 'merged-store'
    changed['fingerprint'] = 'changed'
    assert save_snapshot(path, changed)
    assert len(json.loads(path.read_bytes())['revisions']) == 1
    fork = deepcopy(changed)
    fork['inputs']['review_sha256'] = 'edited-same-revision'
    with pytest.raises(ValueError, match='same review revision'):
        save_snapshot(path, fork)
    fork['revision'] = 4
    with pytest.raises(ValueError, match='older'):
        save_snapshot(path, fork)
    assert json.loads(path.read_bytes())['records'][0]['record_key'] == one['records'][0]['record_key']


def test_newer_review_updates_same_record_and_failed_replace_preserves_file(tmp_path, monkeypatch):
    import wangchuan.match_record_store as storage
    path = tmp_path / 'records.json'
    one = build()
    save_snapshot(path, one)
    newer = deepcopy(one)
    newer['revision'] = 6
    newer['inputs']['review_sha256'] = 'new-review'
    newer['fingerprint'] = 'new-fingerprint'
    prior = path.read_bytes()
    def fail_replace(*args):
        raise OSError('simulated interrupted replace')
    with monkeypatch.context() as m:
        m.setattr(storage.os, 'replace', fail_replace)
        with pytest.raises(OSError):
            save_snapshot(path, newer)
    assert path.read_bytes() == prior
    assert not list(tmp_path.glob('.match-records-*'))
    assert save_snapshot(path, newer)
    assert json.loads(path.read_bytes())['records'][0]['record_key'] == one['records'][0]['record_key']


def test_duplicate_match_and_wrong_pick_set_rejected_or_incomplete():
    r, s = fixture()
    r['assembled_matches'].append(deepcopy(r['assembled_matches'][0]))
    with pytest.raises(ValueError, match='duplicate'):
        build(r, s)
    r, s = fixture()
    r['assembled_matches'][0]['human_record']['pick_left'][0]['character_id'] = 'different'
    record = build(r, s)['records'][0]
    assert not record['completeness']['picks_complete']
    assert not record['completeness']['bp_facts_complete']
