"""Optional-vision checks: run with NumPy, OpenCV and Pillow already available."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/experiments'))

import contextlib
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
import cv2
import numpy as np
from PIL import Image, ImageDraw
from wangchuan.bp_frame_layout import completed_bp_boxes
from wangchuan.wiki_vector_index import build_index, load_index, read_wiki_assets, CONFIG
from wangchuan.wiki_vector_match import WikiMatcher
import run_wiki_vector_experiment


def texture(seed):
    rng = np.random.default_rng(seed)
    image = Image.new('RGB', (640, 520), '#dddddd')
    draw = ImageDraw.Draw(image)
    for _ in range(150):
        x, y = rng.integers(0, 580), rng.integers(0, 460)
        size = int(rng.integers(8, 55))
        color = tuple(int(v) for v in rng.integers(0, 256, 3))
        draw.rectangle((int(x), int(y), int(x)+size, int(y)+size), fill=color, outline='black', width=2)
    return image


class WikiVectorTests(unittest.TestCase):
    def setUp(self):
        cv2.setNumThreads(1)
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        folder = self.root / 'assets/wiki'
        folder.mkdir(parents=True)
        self.connection = sqlite3.connect(self.root/'assistant.db')
        self.connection.execute('CREATE TABLE characters (id TEXT PRIMARY KEY,name TEXT)')
        self.connection.execute('CREATE TABLE visual_assets (id TEXT,character_id TEXT,asset_kind TEXT,skin_name TEXT,source_url TEXT,relative_path TEXT,sha256 TEXT,width INT,height INT,status TEXT,verification_status TEXT)')
        self.images = [texture(7), texture(42)]
        for index, image in enumerate(self.images):
            path=folder/f'{index}.png';image.save(path)
            sha=hashlib.sha256(path.read_bytes()).hexdigest()
            self.connection.execute('INSERT INTO characters VALUES (?,?)',(str(index),'合成角色'+str(index)))
            self.connection.execute('INSERT INTO visual_assets VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                ('asset'+str(index),str(index),'portrait',None,'https://wcbk.top/images/test.png',
                 path.relative_to(self.root).as_posix(),sha,640,520,'downloaded','decoded'))
        self.connection.commit()

    def tearDown(self):
        self.connection.close();self.temporary.cleanup()

    def make_index(self):
        with contextlib.redirect_stdout(io.StringIO()):
            metadata=build_index(self.root)
        return metadata,load_index(self.root,metadata)

    def test_index_requires_no_game_label_tables(self):
        metadata,index=self.make_index()
        self.assertEqual(metadata['character_count'],2)
        self.assertFalse(metadata['game_annotations_used'])
        self.assertEqual(index['descriptors'].shape[1],128)
        self.assertTrue(index['descriptors'].shape[0]>100)

    def test_partial_same_art_is_supported_by_local_vectors(self):
        _,index=self.make_index()
        result=WikiMatcher(index).match(self.images[0].crop((100,80,500,440)))
        self.assertEqual(result['candidates'][0]['character_id'],'0')
        self.assertTrue(result['candidates'][0]['geometry_supported'])
        self.assertIsNone(result['assigned_character_id'])

    def test_blank_query_remains_unknown(self):
        _,index=self.make_index()
        result=WikiMatcher(index).match(Image.new('RGB',(200,400),'white'))
        self.assertEqual(result['decision'],'unknown')
        self.assertEqual(result['candidates'],[])

    def test_changed_wiki_image_is_rejected(self):
        (self.root/'assets/wiki/0.png').write_bytes(b'changed')
        with self.assertRaises(ValueError):read_wiki_assets(self.root)

    def test_ambiguous_identity_mapping_is_excluded(self):
        self.connection.execute("INSERT INTO characters VALUES ('other','另一个角色')")
        row=self.connection.execute("SELECT * FROM visual_assets WHERE id='asset0'").fetchone()
        values=list(row);values[0]='ambiguous';values[1]='other'
        self.connection.execute('INSERT INTO visual_assets VALUES (?,?,?,?,?,?,?,?,?,?,?)',values)
        self.connection.commit()
        assets,ambiguous=read_wiki_assets(self.root)
        self.assertEqual(len(assets),1);self.assertEqual(len(ambiguous),2)

    def test_bad_feature_cache_is_rebuilt(self):
        metadata,_=self.make_index()
        cache=self.root/metadata['assets'][0]['feature_path'];cache.write_bytes(b'invalid cache')
        rebuilt,index=self.make_index()
        self.assertEqual(len(rebuilt['assets']),2)
        self.assertTrue(np.isfinite(index['descriptors']).all())

    def test_geometry_profile_is_independent_of_identity_labels(self):
        boxes=completed_bp_boxes(2193,1234)
        self.assertEqual(len(boxes),10)
        self.assertFalse(any('character_id' in box for box in boxes))
        self.assertEqual(boxes[0]['bbox_px'],[6,142,208,716])
        with self.assertRaises(ValueError):completed_bp_boxes(648,299)

    def test_profiles_have_separate_caches(self):
        original = dict(CONFIG)
        try:
            standard,_ = self.make_index()
            CONFIG.update({'features':400,'max_edge':1000})
            compact,_ = self.make_index()
            self.assertEqual(standard['config']['features'],1200)
            self.assertEqual(compact['config']['features'],400)
            self.assertNotEqual(standard['config_id'],compact['config_id'])
            self.assertNotEqual(standard['assets'][0]['feature_path'],compact['assets'][0]['feature_path'])
        finally:
            CONFIG.clear();CONFIG.update(original)

    def test_predictions_are_saved_before_truth_is_read(self):
        source=self.root/'game.png';self.images[0].resize((640,360)).save(source)
        truth=self.root/'invalid-truth.json';truth.write_text('not valid json')
        output=self.root/'results'
        argv=['run_wiki_vector_experiment.py','--data-dir',str(self.root),'--image',str(source),
              '--ground-truth',str(truth),'--output-dir',str(output)]
        with patch.object(sys,'argv',argv), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(json.JSONDecodeError):run_wiki_vector_experiment.main()
        frozen=json.loads((output/'predictions.before-evaluation.json').read_text())
        self.assertFalse(frozen['predictions'][0]['labels_used_for_matching'])
        self.assertEqual(len(frozen['predictions'][0]['slots']),10)
        self.assertNotIn('evaluation_only',json.dumps(frozen))


if __name__=='__main__':
    unittest.main()
