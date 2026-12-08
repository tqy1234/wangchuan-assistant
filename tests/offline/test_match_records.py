"""Evidence limits for assembled records: positions never silently become pick order."""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/offline'))
import copy
import json
from pathlib import Path
import tempfile
import unittest
from build_match_records import assemble_lineups, infer_right_picks, fingerprint, verify, reveal_snapshot, build_pick_proposals


def item(cid, side='left', slot=1, role='bp', supported=True):
    return dict(item_id=f'{role}-{side}-{slot}-{cid}',frame_id='f',source_sha256='source',role=role,
                screen_side=side,slot_index=slot,bbox_px=[0,0,10,10],crop_sha256='crop',
                joint_proposed_character_id=cid if supported else None,
                candidates=[dict(character_id=cid,character_name=cid,geometry_supported=supported,geometry_score=10)])


def person(cid):
    return dict(character_id=cid,name=cid,source={'frame_id':cid})


def snapshot(fid,names,usable=True):
    return dict(frame_id=fid,people=[person(n) for n in names],revealed_count=len(names),usable=usable)


class MatchRecordTests(unittest.TestCase):
    def test_single_reveals_have_temporal_sources(self):
        values=infer_right_picks([snapshot('empty',[]),snapshot('first',['a']),snapshot('bad',['a','b'],False),snapshot('second',['a','b'])],{'a','b'})
        self.assertEqual(values[0]['name'],'a')
        self.assertEqual(values[1]['name'],'b')
        self.assertEqual(values[1]['previous_frame_id'],'first')
        self.assertEqual(values[2]['order_status'],'unknown')

    def test_multiple_reveals_do_not_get_sorted_by_screen_slot(self):
        values=infer_right_picks([snapshot('empty',[]),snapshot('gap',['b','a']),snapshot('next',['b','a','c'])],{'a','b','c'})
        self.assertIsNone(values[0]['name'])
        self.assertIsNone(values[1]['name'])
        self.assertEqual(values[0]['missing_reason'],'multiple_reveals_between_saved_frames')
        self.assertEqual(values[2]['name'],'c')
        self.assertEqual({p['name'] for p in values[0]['order_candidates']},{'a','b'})
        self.assertEqual(values[0]['order_candidates'][0]['possible_pick_nos'],[1,2])

    def test_shadow_geometric_match_is_not_a_reveal(self):
        shadow=dict(item('false','right'),color_fraction=.06)
        real=dict(item('a','right',2),color_fraction=.4)
        s=reveal_snapshot([shadow,real],'f',2,{'a'})
        self.assertTrue(s['usable'])
        self.assertEqual([p['name'] for p in s['people']],['a'])
        shadow['color_fraction']=.4
        self.assertFalse(reveal_snapshot([shadow,real],'f',2,{'a'})['usable'])
        real['color_fraction']=.08
        self.assertFalse(reveal_snapshot([real],'pale',3,{'a'})['usable'],
                         'a possibly real pale portrait must not be counted as an empty slot')

    def test_refresh_picks_preserves_frozen_record_and_fills_unique_remainder(self):
        items=[];sources=[];fids=[]
        for n in range(5):
            fid=str(n);fids.append(fid);sources.append(dict(frame_id=fid,sequence=n))
            for i in range(5):
                it=item(str(i),'right',i+1,role='bp_process',supported=i<n)
                it.update(match_id='m',frame_id=fid,color_fraction=.4 if i<n else .04)
                items.append(it)
        people=[person(str(i)) for i in range(5)]
        unknown=[dict(pick_no=i+1,name=None,order_status='unknown') for i in range(5)]
        packet=dict(fingerprint='frozen',items=items,sources=sources,records=[dict(match_id='m',process_frames=fids,
                    teams={'left':dict(picks=unknown),'right':dict(final_lineup=people)})])
        before=copy.deepcopy(packet)
        result=build_pick_proposals(packet)
        self.assertEqual(packet,before)
        picks=result['records'][0]['teams']['right']['picks']
        self.assertEqual([p['name'] for p in picks],list('01234'))
        self.assertEqual(picks[4]['order_basis'],'sole_remaining_final_identity')
        self.assertTrue(all(p['name'] is None for p in result['records'][0]['teams']['left']['picks']))

    def test_starting_after_selection_does_not_invent_first_hand(self):
        values=infer_right_picks([snapshot('late',['a','b'])],{'a','b'})
        self.assertTrue(all(v['name'] is None for v in values))
        self.assertEqual(values[0]['missing_reason'],'capture_started_after_reveal')

    def test_identity_replacement_is_not_a_new_pick(self):
        values=infer_right_picks([snapshot('first',['a']),snapshot('replacement',['b'])],{'a','b'})
        self.assertTrue(all(v['name'] is None for v in values))

    def test_versus_completes_roster_by_identity_not_matching_positions(self):
        main=[item(f'l{i}','left',i) for i in range(1,6)]+[item(f'r{i}','right',i,supported=i<5) for i in range(1,6)]
        versus=[item(f'l{i}','left',6-i,'versus') for i in range(1,6)]+[item(f'r{i}','right',6-i,'versus') for i in range(1,6)]
        teams,basis,notes=assemble_lineups(main,versus,[])
        self.assertEqual(basis,'bp')
        self.assertEqual(teams['right'][4]['name'],'r5')
        self.assertEqual(teams['right'][4]['source']['slot_index'],1)
        self.assertEqual(teams['right'][4]['placement'],'roster_set_completion_not_pick_order')

    def test_adjustment_fills_only_missing_opponent(self):
        main=[item(f'l{i}','left',i) for i in range(1,6)]+[item(f'r{i}','right',i,supported=i<5) for i in range(1,6)]
        teams,_,_=assemble_lineups(main,[],[item('r5','right',1,'adjust_opponent')])
        self.assertEqual(teams['right'][4]['name'],'r5')
        self.assertEqual(teams['right'][4]['identity_basis'],'opponent_strip_completion')

    def test_only_versus_has_final_roster_but_not_a_bp_order(self):
        versus=[item(str(i),'left' if i<5 else 'right',i%5+1,'versus') for i in range(10)]
        teams,basis,_=assemble_lineups([],versus,[])
        self.assertEqual(basis,'versus')
        self.assertEqual(sum(bool(p['name']) for team in teams.values() for p in team),10)

    def test_frozen_packet_rejects_modified_crop(self):
        from build_capture_candidates import digest
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'crop.png').write_bytes(b'crop')
            data=dict(sources=[],items=[dict(crop_path='crop.png',crop_sha256=digest(root/'crop.png'))],records=[])
            data['fingerprint']=fingerprint(data);verify(data,root,root)
            (root/'crop.png').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'crop SHA256'):verify(data,root,root)

if __name__=='__main__':unittest.main()
