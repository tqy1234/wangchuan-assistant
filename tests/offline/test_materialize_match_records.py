"""Source-file integrity checks for the G27 adapter, including prior BP frames."""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/offline'))
from pathlib import Path
import hashlib
import sys
import tempfile
import unittest
from materialize_match_records import verify_images


class SourceIntegrityTest(unittest.TestCase):
    def test_prior_lock_frame_is_verified_too(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frames = []
            for index, content in enumerate((b'before', b'after')):
                path = root / f'{index}.png'
                path.write_bytes(content)
                frames.append({'frame_id': f'f{index}', 'sha256': hashlib.sha256(content).hexdigest(),
                               'relative_path': path.name})
            record = {'fields': {'pick': {'source': {'frame_id': 'f1', 'sha256': frames[1]['sha256']},
                                         'previous_frame_id': 'f0'}}, 'result_proposals': []}
            packet = {'frames': frames}
            self.assertEqual(verify_images([record], packet, root), 2)
            (root / '0.png').write_bytes(b'edited before frame')
            with self.assertRaisesRegex(ValueError, 'content SHA mismatch'):
                verify_images([record], packet, root)

    def test_source_paths_stay_inside_data_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frame = {'frame_id': 'f', 'sha256': 'hash', 'relative_path': '../outside.png'}
            record = {'fields': {'result': {'source': {'frame_id': 'f', 'sha256': 'hash'}}},
                      'result_proposals': []}
            with self.assertRaisesRegex(ValueError, 'escapes'):
                verify_images([record], {'frames': [frame]}, root)


if __name__ == '__main__':
    unittest.main()
