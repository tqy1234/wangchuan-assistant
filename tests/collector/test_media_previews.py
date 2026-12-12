"""Bounded derived images: original identity, cache behavior and actual HTTP routes."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))
import hashlib
import http.client
import io
import tempfile
import unittest
from types import SimpleNamespace
from urllib.parse import urlparse
from unittest.mock import patch
from PIL import Image
from wangchuan_collector.media_previews import MediaPreviews
from wangchuan_collector.local_replay import LocalReplay
from wangchuan_collector.replay_store import ReplayStore
from wangchuan_collector.replay_server import ReplayServer


class PreviewTests(unittest.TestCase):
    def test_small_preview_reuses_cache_and_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = root / 'original.png'
            Image.new('RGB', (2560, 1440), 'navy').save(original)
            before = original.read_bytes()
            cache = MediaPreviews(root / 'previews')
            result = cache.get(original)
            with Image.open(io.BytesIO(result)) as image:
                self.assertEqual(image.format, 'JPEG')
                self.assertEqual(image.size, (640, 360))
            with patch('wangchuan_collector.media_previews.Image.open', side_effect=AssertionError('decoded twice')):
                self.assertEqual(cache.get(original), result)
            self.assertEqual(original.read_bytes(), before)

    def test_cache_evicts_only_derived_files_and_cleans_interrupted_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); folder = root / 'previews'; folder.mkdir()
            (folder / '.writing-interrupted').write_bytes(b'partial')
            cache = MediaPreviews(folder)
            originals = []
            for number, color in enumerate(('red', 'green', 'blue', 'white')):
                file = root / f'{number}.png'; Image.new('RGB', (1280, 720), color).save(file)
                originals.append((file, file.read_bytes()))
            size = len(cache.get(originals[0][0]))
            cache.max_bytes = size * 2 + 100
            for file, _ in originals[1:]: cache.get(file)
            self.assertLessEqual(sum(p.stat().st_size for p in folder.iterdir()), cache.max_bytes)
            self.assertLess(len(list(folder.glob('*.jpg'))), 4)
            for file, before in originals: self.assertEqual(file.read_bytes(), before)
            self.assertFalse((folder / '.writing-interrupted').exists())

    def test_live_http_preview_is_jpeg_original_route_stays_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'images').mkdir()
            source = root / 'images/one.png'; Image.new('RGB', (2560, 1440), 'gray').save(source)
            raw = source.read_bytes()
            session = dict(id='preview-session', state='stopped', started_at='2026-12-12T00:00:00Z')
            frames = [dict(session_id=session['id'], frame_id='frame-1', sequence=1,
                sha256=hashlib.sha256(raw).hexdigest(), captured_at=session['started_at'],
                elapsed_ms=0, path='images/one.png', page_hint='versus', released=False)]
            queue = SimpleNamespace(directory=root, replay_snapshots=lambda: [(session, frames)])
            repo = ReplayStore(root / 'replay.sqlite3'); local = LocalReplay(queue, repo, root)
            server = ReplayServer(local, root)
            try:
                local.rebuild(); url = urlparse(server.url()); prefix = url.path
                client = http.client.HTTPConnection('127.0.0.1', url.port, timeout=5)
                client.request('GET', prefix); response = client.getresponse(); html = response.read().decode()
                self.assertIn('preview/images/one.png', html)
                self.assertIn('media/images/one.png', html)
                client.request('GET', prefix + 'preview/images/one.png'); response = client.getresponse()
                preview = response.read(); self.assertEqual(response.getheader('Content-Type'), 'image/jpeg')
                with Image.open(io.BytesIO(preview)) as image: self.assertEqual(image.size, (640, 360))
                client.request('GET', prefix + 'media/images/one.png'); response = client.getresponse()
                self.assertEqual(response.read(), raw); self.assertEqual(response.getheader('Content-Type'), 'image/png')
                client.close(); self.assertEqual(source.read_bytes(), raw)
            finally:
                server.stop(); repo.close()


if __name__ == '__main__':
    unittest.main()
