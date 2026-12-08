"""Evidence-integrity and false-fact prevention checks for offline assembly."""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/offline'))
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

from build_capture_proposals import assemble, capture_decision, read_lines


class CaptureDecisionTest(unittest.TestCase):
    def test_unknown_mode_or_page_cannot_be_formal_evidence(self):
        self.assertEqual(capture_decision('battle', 'unknown', True)[0], 'review')
        self.assertEqual(capture_decision('unknown', 'target', False)[0], 'review')

    def test_non_target_battle_and_redundant_target_frame_are_not_selected(self):
        self.assertEqual(capture_decision('battle', 'non_target', False)[0], 'no')
        self.assertEqual(capture_decision('result', 'target', False)[0], 'no')
        self.assertEqual(capture_decision('result', 'target', True)[0], 'yes')


class AssemblyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        self.output = self.data / 'output'
        self.output.mkdir()
        (self.output / 'manifest.json').write_text(json.dumps({'fingerprint': 'frozen'}))
        self.frames = [dict(session_id='s1', sequence=i, frame_id=f'f{i}', sha256=f'h{i}',
                            relative_path=f'evidence/{i}.png', draft_label=None,
                            full_model={'page_type': page})
                       for i, page in enumerate(('bp', 'versus', 'battle', 'result', 'other'), 1)]
        self.frames += [dict(self.frames[-1], session_id='s2', frame_id='other-session')]
        (self.output / 'predictions.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in self.frames))
        self.proposal = dict(manifest_fingerprint='frozen', frames=[
            dict(session_id='s1', sequence=r['sequence'], sha256=r['sha256'],
                 page_type=r['full_model']['page_type'], mode='target') for r in self.frames[:4]],
            matches=[dict(match_id='m1', session_id='s1', first_sequence=1, last_sequence=4,
                          selected=dict(bp=1, versus=2, battle=3, result=4), result_proposal='win')])

    def run_assembly(self, proposal):
        path = self.data / 'proposal.json'
        path.write_text(json.dumps(proposal))
        assemble(self.data, self.output, path)
        folders = list((self.output / 'assemblies').iterdir())
        return folders[-1]

    def test_all_frames_accounted_for_and_draft_win_never_becomes_confirmed_result(self):
        folder = self.run_assembly(self.proposal)
        packet = json.loads((folder / 'matches.json').read_text())
        match = packet['matches'][0]
        self.assertEqual(match['result_proposal'], 'win')
        self.assertIsNone(match['result'])
        self.assertIsNone(match['our_side'])
        self.assertFalse(match['confirmed_four_roles_complete'])
        self.assertEqual(len(match['bp_slots']), 10)
        self.assertTrue(all(s['character_id'] is None for s in match['bp_slots']))
        self.assertEqual(packet['ungrouped_frame_ids'], ['f5', 'other-session'])
        frames = read_lines(folder / 'frames.jsonl')
        self.assertEqual(len(frames), 6)
        self.assertEqual(sum(r['should_capture'] == 'yes' for r in frames), 4)

    def test_overlapping_matches_and_wrong_session_ranges_fail(self):
        for kind in ('overlap', 'session'):
            p = copy.deepcopy(self.proposal)
            if kind == 'overlap':
                p['matches'].append(dict(p['matches'][0], match_id='m2'))
            else:
                p['matches'][0]['session_id'] = 's2'
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.run_assembly(p)

    def test_wrong_source_hash_or_input_batch_cannot_be_imported(self):
        for field in ('sha', 'manifest'):
            p = copy.deepcopy(self.proposal)
            if field == 'sha':
                p['frames'][0]['sha256'] = 'incorrect'
            else:
                p['manifest_fingerprint'] = 'incorrect'
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.run_assembly(p)

    def test_wrong_role_non_target_evidence_and_win_without_result_fail(self):
        for kind in ('role', 'mode', 'result', 'human'):
            p = copy.deepcopy(self.proposal)
            if kind == 'role':
                p['matches'][0]['selected']['bp'] = 2
            elif kind == 'mode':
                p['frames'][0]['mode'] = 'non_target'
            elif kind == 'result':
                del p['matches'][0]['selected']['result']
            else:
                p['frames'][0]['user_confirmed'] = True
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.run_assembly(p)


if __name__ == '__main__':
    unittest.main()
