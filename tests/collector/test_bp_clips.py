"""Continuous BP recording at the recorder / exported bundle boundary."""
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import os
from unittest.mock import patch
import threading
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend/src"))

from PIL import Image
from wangchuan_collector.capture import Policy
from wangchuan_collector.keyframes import KeyframeRecorder
from wangchuan_collector.store import Store


def png(color):
    with BytesIO() as stream:
        Image.new("RGB", (720, 405), color).save(stream, "PNG")
        return stream.getvalue()


class NoTemplates:
    def ready(self):
        return set()

    def classify_details(self, image):
        return "unknown", 0., {}


class ClipTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / "collector")
        self.addCleanup(self.store.close)
        self.image = png("red")

    def recorder(self, device, **options):
        return KeyframeRecorder(self.store, device, pages=NoTemplates(),
                                policy=Policy(timeline_bytes=0, **options), clock=lambda: self.seconds)

    def record_one_frame(self):
        self.seconds = 0.

        class Device:
            def screenshot(_, device):
                if not self.seconds:
                    recorder.start_clip()
                elif self.seconds == .5:
                    recorder.stop()
                self.seconds += .25
                return self.image

        recorder = self.recorder(Device())
        recorder.start("synthetic")
        recorder.thread.join(2)
        session, = recorder.clips.sessions()
        return recorder.clips, session["session_id"]

    def test_redirected_clip_root_blocks_recovery_recording_export_and_sync(self):
        from wangchuan_collector.bp_cloud import upload_once

        clips, sid = self.record_one_frame()
        outside = self.root / "external"
        clips.directory.rename(outside)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(clips.directory), str(outside)], check=True)
            self.addCleanup(clips.directory.rmdir)
        else:
            clips.directory.symlink_to(outside, target_is_directory=True)
        entered, resume = threading.Event(), threading.Event()

        class Device:
            def screenshot(_, device):
                entered.set()
                resume.wait(3)
                return self.image

        recorder = self.recorder(Device())
        self.assertEqual(recorder.clips.sessions(), [])
        recorder.start("synthetic")
        try:
            self.assertTrue(entered.wait(2))
            with self.assertRaises(RuntimeError):
                recorder.start_clip()
        finally:
            recorder.stop()
            resume.set()
            recorder.thread.join(2)
        with self.assertRaises(ValueError):
            clips.export(sid, self.root / "external.zip")
        with self.assertRaises(ValueError):
            upload_once(clips.directory, object())
        self.assertEqual(list(outside.iterdir()), [outside / sid])

    def test_stop_returns_while_disk_is_busy_then_seals_on_capture_thread(self):
        self.seconds = 0.
        blocked, resume, stopped = threading.Event(), threading.Event(), threading.Event()

        class Device:
            def screenshot(_, device):
                if not self.seconds:
                    recorder.start_clip()
                self.seconds += .25
                return self.image

        def slow_disk(fd):
            blocked.set()
            resume.wait(3)

        recorder = self.recorder(Device())
        with patch("os.fsync", side_effect=slow_disk):
            recorder.start("synthetic")
            try:
                self.assertTrue(blocked.wait(2))
                stopper = threading.Thread(target=lambda: (recorder.stop(), stopped.set()))
                stopper.start()
                self.assertTrue(stopped.wait(.5))
                self.assertTrue(recorder.active)
            finally:
                resume.set()
                recorder.thread.join(3)
        self.assertEqual(recorder.clips.sessions()[0]["frames"], 1)

    def test_invalid_frame_is_rejected_by_history_and_export(self):
        clips, sid = self.record_one_frame()
        path = clips.directory / sid / "manifest.json"
        data = json.loads(path.read_bytes())
        data["frames"][0]["page_hint"] = "result"
        path.write_text(json.dumps(data))
        self.assertEqual(self.recorder(None).clips.sessions(), [])
        with self.assertRaises(ValueError):
            clips.export(sid, self.root / "bad.zip")

    def test_shared_feed_preserves_repeated_originals_and_real_intervals(self):
        self.seconds = 0.
        calls = []
        first = self.image
        last = png("blue")

        class Device:
            def screenshot(_, device):
                calls.append(self.seconds)
                if len(calls) == 1:
                    recorder.start_clip()
                if len(calls) == 5:
                    self.assertEqual(feed.get_nowait()[0], last)
                    recorder.stop_clip()
                    recorder.stop()
                self.seconds += [.21, .21, .60, .601, .21][len(calls) - 1]
                return last if len(calls) == 4 else first

        recorder = self.recorder(Device())
        feed = recorder.subscribe_live()
        recorder.start("synthetic")
        recorder.thread.join(2)
        self.assertFalse(recorder.active)
        self.assertEqual(len(calls), 5, recorder.status)
        self.assertEqual(self.store.pending_count(), 0)
        self.assertEqual(recorder.clips.status(), dict(active=False, frames=3, gaps=1,
                                                      bytes=len(first) + len(last), error=""))
        session, = recorder.clips.sessions()
        self.assertNotEqual(session["session_id"], recorder.session_id)
        path = self.root / "test.zip"
        recorder.clips.export(session["session_id"], path)
        with zipfile.ZipFile(path) as bundle:
            self.assertEqual(len(bundle.namelist()), 3)
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(manifest["expected_frames"], 3)
            self.assertEqual(manifest["collector_id"], self.store.collector_id)
            self.assertEqual(manifest["kind"], "wangchuan-capture-bundle")
            self.assertEqual(manifest["schema_version"], 1)
            frames = manifest["frames"]
            self.assertEqual([f["elapsed_ms"] for f in frames], [420, 1020, 1621])
            self.assertEqual(len({f["frame_id"] for f in frames}), 3)
            for seq, raw in enumerate([first, first, last], 1):
                digest = hashlib.sha256(raw).hexdigest()
                metadata = frames[seq - 1]
                self.assertEqual(metadata["image_sha256"], digest)
                self.assertEqual(metadata["page_hint"], "bp")
                self.assertEqual(metadata["sequence"], seq)
                self.assertEqual(bundle.read(f"images/{digest}.png"), raw)

    def test_abrupt_exit_recovers_once_and_export_is_independent_of_keyframe_store(self):
        code = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from test_bp_clips import KeyframeRecorder, Store, NoTemplates, png
class Device:
    calls = 0
    def screenshot(self, device):
        self.calls += 1
        if self.calls == 1:
            recorder.start_clip()
        if self.calls == 4:
            os._exit(45)
        return png("blue")
recorder = KeyframeRecorder(Store(Path(sys.argv[2])), Device(), pages=NoTemplates())
recorder.start("synthetic")
recorder.thread.join(4)
"""
        location = self.root / "interrupted"
        child = subprocess.run([sys.executable, "-I", "-c", code, str(Path(__file__).parent), str(location)],
                               timeout=8)
        self.assertEqual(child.returncode, 45)
        store = Store(location)
        self.addCleanup(store.close)
        recorder = KeyframeRecorder(store, None, pages=NoTemplates())
        session, = recorder.clips.sessions()
        self.assertEqual(session["frames"], 2)
        output = self.root / "recovered.zip"
        recorder.clips.export(session["session_id"], output)
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(len(archive.namelist()), 2)
            self.assertEqual(json.loads(archive.read("manifest.json"))["expected_frames"], 2)
        self.assertEqual(KeyframeRecorder(store, None).clips.sessions(), [session])

    def test_clip_quota_only_stops_recording_and_counts_past_sessions(self):
        self.seconds = 0.
        calls = []
        other = png("black")

        class Device:
            def screenshot(_, device):
                calls.append(self.seconds)
                if len(calls) == 1:
                    recorder.start_clip()
                if len(calls) == 5:
                    recorder.stop()
                self.seconds += .25
                return self.image if len(calls) <= 3 else other

        recorder = self.recorder(Device(), clip_budget_bytes=len(self.image), observe_seconds=.25)
        recorder.start("synthetic")
        recorder.thread.join(2)
        self.assertEqual(len(calls), 5)
        self.assertIn("容量", recorder.clips.status()["error"])
        session, = recorder.clips.sessions()
        self.assertEqual(session["frames"], 2)
        self.assertEqual(self.recorder(None).clips.used_bytes, len(self.image))

    def test_manifest_write_failure_does_not_interrupt_capture_or_lose_recoverable_frames(self):
        self.seconds = 0.
        calls = []

        class Device:
            def screenshot(_, device):
                calls.append(self.seconds)
                if len(calls) == 1:
                    recorder.start_clip()
                if len(calls) == 3:
                    recorder.stop_clip()
                if len(calls) == 4:
                    recorder.stop()
                self.seconds += .25
                return self.image

        recorder = self.recorder(Device(), observe_seconds=.25)
        replace = os.replace

        def fail_publish(src, dest):
            if Path(dest).name == "manifest.json":
                raise OSError("disk full")
            replace(src, dest)

        with patch("os.replace", side_effect=fail_publish):
            recorder.start("synthetic")
            recorder.thread.join(2)
        self.assertEqual(len(calls), 4)
        self.assertTrue(recorder.clips.status()["error"])
        self.assertEqual(recorder.clips.sessions(), [])
        self.assertEqual(self.recorder(None).clips.sessions()[0]["frames"], 1)

    def test_restart_ignores_inflight_image_and_damaged_export_keeps_previous_zip(self):
        self.seconds = 0.
        calls = []
        blocked = threading.Event()
        resume = threading.Event()

        class Device:
            def screenshot(_, device):
                calls.append(self.seconds)
                if len(calls) == 1:
                    recorder.start_clip()
                if len(calls) == 3:
                    blocked.set()
                    resume.wait(2)
                    return png("blue")
                if len(calls) == 5:
                    recorder.stop()
                self.seconds += .25
                return self.image

        recorder = self.recorder(Device())
        with self.assertRaises(RuntimeError):
            recorder.start_clip()
        recorder.start("synthetic")
        try:
            self.assertTrue(blocked.wait(2))
            recorder.stop_clip()
            recorder.stop_clip()
            latest = recorder.start_clip()
        finally:
            resume.set()
            recorder.thread.join(2)
        self.assertFalse(recorder.active)
        new, old = recorder.clips.sessions()
        self.assertEqual(new["session_id"], latest)
        self.assertEqual([new["frames"], old["frames"]], [1, 1])
        path = self.root / "previous.zip"
        recorder.clips.export(old["session_id"], path)
        previous = path.read_bytes()
        folder = recorder.clips.directory / latest
        image, = (folder / "images").glob("*.png")
        self.assertEqual(image.read_bytes(), self.image)
        image.write_bytes(png("blue"))
        with self.assertRaises(ValueError):
            recorder.clips.export(latest, path)
        manifest = folder / "manifest.json"
        data = json.loads(manifest.read_bytes())
        data["frames"][0]["image_sha256"] = "../outside"
        manifest.write_text(json.dumps(data), "utf-8")
        with self.assertRaises(ValueError):
            recorder.clips.export(latest, path)
        self.assertEqual(path.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
