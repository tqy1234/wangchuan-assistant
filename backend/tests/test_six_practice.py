"""Public replay operations on invented manual observations."""
import pytest

from wangchuan_research.six_practice import Event, replay

OUR = ('李白', '杜甫', '武则天', '王昭君', '勾践', '李白@乙')
OTHER = ('项羽', '苏轼', '李清照', '嬴政', '刘邦', '韩非')
POOL = OUR + ('王羲之', '李世民', '白起', '谢安')


def picks(side, names):
    return [Event(side, 'pick', (name,), i, f'F{i}') for i, name in enumerate(names, 1)]


def session(events, **kwargs):
    return replay(events, mode='five_of_six', evidence='手工练习', pool=POOL, **kwargs)


def test_sixth_pick_uses_only_visible_evidence_and_own_pool_in_order():
    events = [Event('our', 'ban', ('王羲之',), 0, 'F0'), *picks('our', OUR)]
    before = session(events, at=5)
    assert before['options'] == ['李白@乙', '李世民', '白起']
    assert before['opponent']['picks'] == [] and before['opponent']['ban'] is None
    events += [Event('opponent', 'pick', ('白起',), None, 'hidden'),
               Event('opponent', 'final', OTHER[:5], 20, 'postgame')]
    assert session(events, at=5) == before


def full():
    return [
        Event('our', 'ban', (), 0, 'F0'), Event('opponent', 'ban', (), 0, 'F0'),
        *picks('our', OUR), *picks('opponent', OTHER),
        Event('our', 'drop', ('李白',), 7, 'F7'), Event('opponent', 'drop', ('韩非',), 8, 'F8'),
        Event('our', 'final', OUR[1:], 9, 'F9'), Event('opponent', 'final', OTHER[:5], 9, 'F9'),
    ]


def test_six_combinations_and_both_independently_reviewed_finals():
    draft = session(full(), at=6)
    assert not draft['complete'] and draft['opponent']['drop'] is None
    assert len(draft['lineups']) == 6 and draft['lineups']['李白'] == list(OUR[1:])
    assert draft['lineups']['李白@乙'] == list(OUR[:5])
    assert session(full(), at=9)['complete']
    assert not session(full()[1:], at=9)['complete']
    assert not session(full()[:-1], at=9)['complete']
    with pytest.raises(ValueError, match='己方'):
        session(full()[:-3] + [Event('opponent', 'drop', ('李白',), 8, 'F8')], at=8)
    with pytest.raises(ValueError, match='终局'):
        session(full()[:-2] + [Event('our', 'final', OUR[:5], 9, 'F9')], at=9)


def test_other_modes_unknown_bans_results_and_illegal_selections_cannot_supply_advice():
    for mode, evidence in [('five_of_five', '五选五'), ('unknown', ''), ('five_of_six', '')]:
        result = replay(full(), at=9, mode=mode, evidence=evidence, pool=POOL)
        assert not result['options'] and not result['lineups'] and not result['complete']
    assert not session(picks('our', OUR), at=5)['options']
    assert not session(full()[:-4] + [Event('our', 'final', OUR[:5], 5, 'F5')], at=5)['options']
    for name in ('李白', '王羲之', '李白@甲', '李白@'):
        with pytest.raises(ValueError):
            session([Event('our', 'ban', ('王羲之',), 0, 'F0'),
                     *picks('our', OUR[:5] + (name,))], at=6)


def test_manual_new_character_is_available_only_as_unverified_practice():
    draft = replay(full(), at=5, mode='five_of_six', evidence='演练', pool=OUR[:5] + ('新名士',))
    assert draft['options'] == ['新名士']
    assert '新名士' in draft['unverified'] and not draft['complete']


def test_hand_expires_at_ten_seconds_and_edits_revoke_previous_result():
    from wangchuan_research.six_practice import PracticeHand
    hand = PracticeHand(session(full(), at=5), started=1)
    assert hand.view(4)['remaining'] == 7
    assert hand.view(5)['local_only']
    assert hand.view(11)['expired'] and hand.view(11)['result']['options'][0] == '李白@乙'
    hand.cancel()
    assert hand.view(12) is None
