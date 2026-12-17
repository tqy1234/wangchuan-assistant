"""The optional read-only feed must not accelerate durable capture."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from PIL import Image
from wangchuan_collector.capture import Policy
from wangchuan_collector.keyframes import KeyframeRecorder
from wangchuan_collector.store import Store


class CaptureFeedTests(unittest.TestCase):
    def test_subscribing_wakes_a_sleeping_recorder_without_waiting_for_storage_interval(self):
        with tempfile.TemporaryDirectory() as folder, BytesIO() as stream:
            store = Store(Path(folder))
            Image.new('RGB', (160, 90)).save(stream, 'PNG')
            first = threading.Event()

            class Device:
                def screenshot(self, device):
                    first.set()
                    return stream.getvalue()

            recorder = KeyframeRecorder(store, Device(), policy=Policy(observe_seconds=30))
            recorder.start('device')
            try:
                self.assertTrue(first.wait(1))
                time.sleep(.1)
                feed = recorder.subscribe_live()
                self.assertEqual(feed.get(timeout=.8)[0], stream.getvalue())
            finally:
                recorder.stop()
                recorder.thread.join(2)
                store.close()

    def test_slow_consumer_sees_only_latest_image_without_extra_bp_tail_writes(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            BytesIO() as stream,
            closing(Store(Path(folder))) as store,
        ):
            Image.new('RGB', (160, 90)).save(stream, 'PNG')
            frames = [stream.getvalue() + bytes([i]) for i in range(4)]
            observed = []
            counter = iter(frames)
            now = [0.]

            class Device:
                def screenshot(self, device):
                    raw = next(counter)
                    now[0] += .25
                    if raw == frames[-1]:
                        observed.append(feed.get_nowait())
                        recorder.stop()
                    return raw

            class BP:
                def ready(self):
                    return set()

                def classify_details(self, image):
                    return 'bp', .99, {}

            recorder = KeyframeRecorder(store, Device(), pages=BP(), clock=lambda: now[0],
                                        policy=Policy(timeline_bytes=0))
            feed = recorder.subscribe_live()
            recorder.run('synthetic')
            self.assertEqual(observed, [(frames[2], .5)])
            self.assertIsNone(feed.get_nowait()[0])
            self.assertEqual(store.pending_count(), 1)
            saved, = (Path(folder) / 'images').rglob('*.png')
            self.assertEqual(saved.read_bytes(), frames[0])


if __name__ == '__main__':
    unittest.main()
