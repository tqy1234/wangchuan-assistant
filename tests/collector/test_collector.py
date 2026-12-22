"""Isolated collector checks: temp directories, fake ADB/HTTP, no live services."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))

import contextlib
import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID


from PIL import Image, ImageDraw
from wangchuan.capture_adb import AdbProblem
from wangchuan_collector import store as store_module
from wangchuan_collector.__main__ import main
from wangchuan_collector.capture import LimitReached, Policy, Recorder
from wangchuan_collector.pages import PageProblem, Pages, decode
from wangchuan_collector.store import Store, instance_lock
from wangchuan_collector.transport import HttpTransport, NoRedirect, SyncWorker, TransferError

START = "2026-11-28T10:00:00+00:00"
LATER = "2026-11-28T10:01:00+00:00"


def png(gray=0):
    output = io.BytesIO()
    Image.new("RGB", (128, 72), (gray, gray, gray)).save(output, "PNG")
    return output.getvalue()


def scene(kind, block=0, mark=False):
    """Synthetic page: stripes fill the template regions; the block changes only the centre."""
    image = Image.new("RGB", (128, 72), (40, 40, 40))
    draw = ImageDraw.Draw(image)
    if kind == "battle":
        for x in range(0, 128, 8):
            draw.rectangle((x, 0, x + 3, 71), fill=(220, 60, 60))
    elif kind == "versus":
        for y in range(0, 72, 6):
            draw.rectangle((0, y, 127, y + 2), fill=(60, 60, 220))
    elif kind == "lobby":
        for x in range(64, 128, 6):
            draw.rectangle((x, 0, x + 2, 71), fill=(60, 190, 90))
    elif kind == "friends":
        for y in range(0, 72, 5):
            draw.rectangle((0, y, 62, y + 2), fill=(210, 170, 50))
    if block:
        draw.rectangle((30, 24, 53, 47), fill=(block, block, block))
    if mark:
        draw.rectangle((0, 0, 5, 3), fill=(255, 255, 255))
        draw.rectangle((59, 29, 60, 31), fill=(255, 255, 255))
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


class FakeTransport:
    def __init__(self):
        self.frames, self.finishes = [], []
        self.fail = False

    def frame(self, metadata, path):
        self.frames.append(dict(metadata))
        if self.fail:
            raise OSError("fake confidential URL/token must never be displayed")
        return {"stored": True, "frame_id": metadata["frame_id"],
                "image_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def finish(self, body):
        self.finishes.append(dict(body))
        return {"stored": True, "session_id": body["session_id"]}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "data")
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(lambda: self.store.close())

    def session(self):
        return self.store.start_session(START)

    def save(self, session, raw=None, elapsed=0):
        return self.store.save_frame(session, raw if raw is not None else png(), START, elapsed)

    def test_01_mae_intervals_and_original_png(self):
        recorder = Recorder(self.store, None)
        recorder.session_id = self.session()
        self.assertTrue(recorder.observe(png(0), 0, START))
        self.assertFalse(recorder.observe(png(255), 5999, START))
        self.assertTrue(recorder.observe(png(255), 6000, START))
        self.assertFalse(recorder.observe(png(255), 35999, START))
        self.assertTrue(recorder.observe(png(255), 36000, START))
        rows = self.store.db.execute("SELECT * FROM frames ORDER BY sequence").fetchall()
        self.assertEqual([r["sequence"] for r in rows], [1, 2, 3])
        self.assertEqual((self.store.directory / rows[1]["path"]).read_bytes(), png(255))
        self.assertEqual(recorder.last_small.size, (64, 36))
        self.assertEqual(recorder.last_small.mode, "L")

    def test_02_disk_before_queue_identity_and_clock_regression(self):
        session = self.session()
        original = store_module.atomic_write
        def write(path, raw):
            self.assertEqual(self.store.pending_count(), 0)
            original(path, raw)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(self.store.pending_count(), 0)
        with patch.object(store_module, "atomic_write", side_effect=write):
            first = self.save(session, elapsed=10)
        self.store.save_frame(session, png(4), "2026-11-27T10:00:00+00:00", 1)
        collector_id = self.store.collector_id
        self.store.close()
        self.store = Store(self.root / "data")
        self.assertEqual(self.store.collector_id, collector_id)
        self.assertEqual(self.store.pending_count(), 2)
        row = self.store.db.execute("SELECT * FROM frames WHERE sequence=2").fetchone()
        self.assertEqual((row["captured_at"], row["elapsed_ms"]), (START, 10))
        for key in ("collector_id", "session_id", "frame_id"):
            UUID(first[key])
        self.assertIsNotNone(datetime.fromisoformat(first["captured_at"]).utcoffset())

    def test_03_limits_and_orphan_retention(self):
        session = self.session()
        self.store.db.execute("CREATE TRIGGER simulate_crash BEFORE INSERT ON frames BEGIN "
                              "SELECT RAISE(ABORT, 'fake queue failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(session)
        self.assertEqual(self.store.pending_count(), 0)
        paths = list((self.store.directory / "images").rglob("*.png"))
        self.assertEqual(len(paths), 1)
        (self.store.directory / "images" / ".writing-crash").write_bytes(b"partial PNG")
        self.store.close()
        self.store = Store(self.root / "data")
        self.assertEqual(self.store.image_bytes, len(png()) + len(b"partial PNG"))
        recorder = Recorder(self.store, None, policy=Policy(budget_bytes=self.store.image_bytes))
        recorder.session_id = session
        with self.assertRaises(LimitReached):
            recorder.observe(png(), 0, START)
        with self.assertRaises(LimitReached):
            recorder.observe(png(), 4 * 3600 * 1000, START)
        self.assertTrue(paths[0].exists())
        self.assertEqual(self.store.pending_count(), 0)

    def test_04_interrupted_export_strict_manifest_no_secrets(self):
        session = self.session()
        metadata = self.save(session)
        self.save(session)  # Repeated PNG gets one ZIP image, two observations.
        self.store.save_config("http://192.168.1.2:8766", "DO-NOT-EXPORT-THIS-SECRET")
        self.store.recover()
        row = self.store.sessions()[0]
        self.assertEqual((row["state"], row["ended_at"]), ("interrupted", START))
        archive_path = self.root / "capture.zip"
        # ZIP export must stream via ZipFile.write rather than read_bytes on all PNGs.
        with patch.object(Path, "read_bytes", side_effect=AssertionError("non-streaming export")):
            self.store.export(session, archive_path)
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", f"images/{metadata['image_sha256']}.png"})
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(set(manifest), {"kind", "schema_version", "collector_id", "session_id",
                                            "session_started_at", "session_ended_at", "frames", "expected_frames"})
            self.assertEqual(set(manifest["frames"][0]), {"kind", "schema_version", "collector_id", "session_id",
                "frame_id", "sequence", "session_started_at", "captured_at", "elapsed_ms", "image_sha256", "page_hint"})
            self.assertEqual(manifest["expected_frames"], 2)
            self.assertEqual(manifest["session_ended_at"], START)
        self.assertNotIn(b"DO-NOT-EXPORT-THIS-SECRET", archive_path.read_bytes())
        transport = FakeTransport()
        self.assertTrue(SyncWorker(self.store, transport).once())
        self.assertEqual(transport.finishes, [])
        with self.assertRaises(ValueError):
            self.store.export(session, self.store.directory / "bad.zip")

    def test_05_ack_exact_match_and_finish_only_after_explicit_stop(self):
        session = self.session()
        metadata = self.save(session)
        good = {"stored": True, "frame_id": metadata["frame_id"], "image_sha256": metadata["image_sha256"]}
        for field, wrong in (("stored", 1), ("frame_id", "wrong"), ("image_sha256", "0" * 64)):
            with self.assertRaises(ValueError):
                self.store.ack_frame(metadata, {**good, field: wrong})
        self.assertEqual(self.store.pending_count(), 1)
        self.store.end_session(session, LATER)
        self.assertIsNone(self.store.pending_finish())
        self.store.ack_frame(metadata, good)
        finish = self.store.pending_finish()
        self.assertEqual(finish, {"collector_id": self.store.collector_id, "session_id": session,
                                  "expected_frames": 1, "ended_at": LATER})
        with self.assertRaises(ValueError):
            self.store.ack_finish(finish, {"stored": True, "session_id": "wrong"})
        self.store.ack_finish(finish, {"stored": True, "session_id": session})
        self.assertIsNone(self.store.pending_finish())
        live = self.session()
        item = self.save(live)
        self.store.ack_frame(item, {**good, "frame_id": item["frame_id"]})
        self.assertIsNone(self.store.pending_finish())
        with self.assertRaises(ValueError):
            self.store.export(live, self.root / "live.zip")

    def test_06_network_thread_does_not_block_capture(self):
        session = self.session()
        self.save(session)
        entered, release = threading.Event(), threading.Event()
        transport = FakeTransport()
        original = transport.frame
        def blocked(metadata, path):
            entered.set()
            if not release.wait(3):
                raise TimeoutError
            return original(metadata, path)
        transport.frame = blocked
        sync = SyncWorker(self.store, transport)
        sync.start()
        try:
            self.assertTrue(entered.wait(2))
            recorder = Recorder(self.store, None)
            recorder.session_id = session
            self.assertTrue(recorder.observe(png(5), 1000, START))
            self.assertEqual(self.store.pending_count(), 2)
        finally:
            sync.stop()
            release.set()
            sync.thread.join(3)
        self.assertFalse(sync.thread.is_alive())
        self.assertEqual(len(transport.frames), 1)

    def test_07_retry_bad_ack_network_failure_and_finish_after_restart(self):
        session = self.session()
        metadata = self.save(session)
        self.store.end_session(session, LATER)
        transport = FakeTransport()
        transport.fail = True
        sync = SyncWorker(self.store, transport)
        self.assertFalse(sync.once())
        self.assertNotIn("confidential", sync.last_error)
        transport.fail = False
        original = transport.frame
        transport.frame = lambda m, p: {**original(m, p), "frame_id": "bad"}
        self.assertFalse(sync.once())
        self.assertEqual(self.store.pending_count(), 1)
        transport.frame = original
        def lost_finish(body):
            transport.finishes.append(dict(body))
            raise OSError("lost acknowledgement")
        transport.finish = lost_finish
        self.assertFalse(sync.once())
        self.assertEqual(self.store.pending_count(), 0)
        self.store.close()
        self.store = Store(self.root / "data")
        self.store.recover()
        retry = FakeTransport()
        self.assertTrue(SyncWorker(self.store, retry).once())
        self.assertEqual(retry.frames, [])
        self.assertEqual(retry.finishes[0]["expected_frames"], 1)
        self.assertTrue(all(f["frame_id"] == metadata["frame_id"] for f in transport.frames))
        self.assertIsNone(self.store.pending_finish())

    def test_08_http_contract_timeout_private_address_and_no_redirect(self):
        session = self.session()
        metadata = self.save(session)
        _, path = self.store.pending_frame()
        client = HttpTransport("https://192.168.1.2:8766/", "SECRET", timeout=3)
        calls = []
        replies = [{"collector_id": self.store.collector_id, "token": "NEW-SECRET"},
                   {"stored": True, "frame_id": metadata["frame_id"], "image_sha256": metadata["image_sha256"]},
                   {"stored": True, "session_id": session}]
        class Response(io.BytesIO):
            status = 200
        def open_fake(request, timeout):
            calls.append((request, timeout))
            return Response(json.dumps(replies.pop(0)).encode())
        private_dns = [(2, 1, 6, "", ("192.168.1.2", 8766))]
        with patch("socket.getaddrinfo", return_value=private_dns), patch.object(client.opener, "open", side_effect=open_fake):
            self.assertEqual(client.pair("CODE", self.store.collector_id), "NEW-SECRET")
            client.frame(metadata, path)
            client.finish({"collector_id": self.store.collector_id, "session_id": session,
                           "expected_frames": 1, "ended_at": LATER})
        self.assertNotIn("Authorization", calls[0][0].headers)
        self.assertEqual(json.loads(calls[0][0].data), {"code": "CODE", "collector_id": self.store.collector_id,
                                                      "name": "Windows MuMu"})
        frame = calls[1][0]
        self.assertTrue(frame.full_url.endswith("/v1/frames"))
        self.assertIn(b'name="metadata"', frame.data)
        self.assertIn(b'name="image"', frame.data)
        self.assertIn(path.read_bytes(), frame.data)
        self.assertEqual(frame.headers["Authorization"], "Bearer SECRET")
        self.assertTrue(all(timeout == 3 for _, timeout in calls))
        self.assertTrue(any(isinstance(handler, NoRedirect) for handler in client.opener.handlers))
        for status in (301, 302, 303, 307, 308):
            self.assertIsNone(NoRedirect().redirect_request(frame, None, status, "", {}, "https://other.invalid"))
        with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 80))]), \
                patch.object(client.opener, "open") as opener:
            with self.assertRaises(TransferError):
                client.finish({})
            opener.assert_not_called()
        for address in ("http://user:SECRET@192.168.1.2", "http://192.168.1.2/path", "ftp://localhost"):
            with self.assertRaises(TransferError):
                HttpTransport(address)

    def test_09_cli_lock_atomic_config_and_minimal_imports(self):
        directory = self.root / "locked"
        with instance_lock(directory):
            with self.assertRaises(RuntimeError):
                with instance_lock(directory):
                    self.fail("second process lock must fail")
        self.store.save_config("http://192.168.1.2:8766", "FIRST")
        with patch.object(store_module.os, "replace", side_effect=OSError("fake failure")):
            with self.assertRaises(OSError):
                self.store.save_config("http://192.168.1.3:8766", "SECOND")
        self.assertEqual(self.store.config()["token"], "FIRST")
        self.assertEqual(list(self.store.directory.glob(".writing-*")), [])
        session = self.session()
        self.save(session)
        self.store.end_session(session, LATER)
        self.store.close()
        self.store = Store(self.root / "other")  # CLI gets exclusive ownership of original data.
        args = ["--data-dir", str(self.root / "data")]
        fake_adb = SimpleNamespace(discover=lambda: {"devices": [{"state": "device", "id": "emulator-5554"}]})
        with contextlib.redirect_stdout(io.StringIO()), patch("wangchuan_collector.__main__.MuMuAdb", return_value=fake_adb):
            self.assertEqual(main(["--discover"]), 0)
            self.assertEqual(main(args + ["--export", session, str(self.root / "cli.zip")]), 0)
            with patch("wangchuan_collector.__main__.HttpTransport", return_value=FakeTransport()):
                self.assertEqual(main(args + ["--sync-once"]), 0)
            gui = SimpleNamespace(run_gui=lambda *args, **kwargs: None)
            with patch.dict(sys.modules, {"wangchuan_collector.gui": gui}):
                self.assertEqual(main(args + ["--gui"]), 0)
        self.assertTrue((self.root / "cli.zip").exists())
        self.assertFalse(any(name in sys.modules for name in ("fastapi", "sqlalchemy", "wangchuan.capture",
                                                              "wangchuan.capture_pages", "numpy", "cv2",
                                                              "wangchuan_offline.page_models")))

    def test_standalone_smoke_ignores_user_data_directory(self):
        user_data = self.root / "个人数据"
        self.assertEqual(main(["--data-dir", str(user_data), "--smoke-standalone"]), 0)
        self.assertFalse(user_data.exists())

    def test_10_capture_stop_failure_recovery_and_adb_retry(self):
        recorder = Recorder(self.store, None, now=lambda: START)
        class FakeAdb:
            calls = 0
            discovered = False
            def discover(self):
                self.discovered = True
            def screenshot(self, device_id):
                self.calls += 1
                if self.calls == 1:
                    raise AdbProblem("fake disconnected")
                self.assert_device = device_id
                recorder.stop()
                return png()
        adb = FakeAdb()
        recorder.adb = adb
        recorder.policy = Policy(observe_seconds=0)
        recorder.run("emulator-5554")
        self.assertTrue(adb.discovered)
        self.assertEqual(self.store.sessions()[0]["state"], "stopped")
        self.assertEqual(self.store.pending_count(), 1)
        failure = Recorder(self.store, SimpleNamespace(screenshot=lambda device: b"invalid"), now=lambda: START)
        failure.run("emulator-5554")
        self.assertEqual(self.store.sessions()[0]["state"], "interrupted")
        self.assertIsNone(self.store.pending_finish())  # First session still has unacked frame.
        self.assertIn("中断", failure.status)

    def calibrated(self, **policy):
        pages = Pages(self.store.directory)
        pages.calibrate(scene("battle"), "battle")
        pages.calibrate(scene("versus"), "versus")
        recorder = Recorder(self.store, None, pages=pages, policy=Policy(**policy))
        recorder.session_id = self.session()
        return recorder

    def hints(self, session):
        return [(r["sequence"], r["page_hint"], r["elapsed_ms"]) for r in self.store.db.execute(
            "SELECT * FROM frames WHERE session_id=? ORDER BY sequence", (session,))]

    def test_11_only_recognised_battle_frames_are_thinned(self):
        recorder = self.calibrated()
        steps = [("plain", 0, True),
                 ("battle", 2000, False), ("battle", 4000, True),  # Second hit confirms; one opening frame.
                 ("battle", 10000, False), ("battle", 40000, False), ("battle", 63999, False),
                 ("battle", 64000, True),  # One frame per minute while the battle lasts.
                 ("plain", 66000, False), ("battle", 68000, False),  # Too soon to hold; battle continues.
                 # Mid-battle skill cutscene / damage spike (1-2 unknown frames) is held, then dropped when battle resumes.
                 ("plain", 70000, False), ("plain", 71500, False), ("battle", 73000, False),
                 # Real battle exit: 3 consecutive non-battle frames promote the first post-battle frame (74000) in order.
                 ("plain", 74000, False), ("plain", 76000, False), ("plain", 78000, False),
                 ("battle", 79000, False), ("battle", 81000, True)]  # A new run keeps its opening frame again.
        for index, (kind, elapsed, saved) in enumerate(steps):
            self.assertEqual(recorder.observe(scene(kind, block=1 + 254 * (index % 2)), elapsed, START), saved, elapsed)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM held").fetchone()[0], 0)
        self.assertEqual(self.hints(recorder.session_id), [
            (1, "unknown", 0), (2, "battle", 4000), (3, "battle", 64000), (4, "unknown", 74000),
            (5, "battle", 81000)])
        self.assertEqual(self.store.image_bytes, sum(
            p.stat().st_size for p in (self.store.directory / "images").rglob("*") if p.is_file()))
        # Without templates the same battle frames follow the unchanged change policy.
        plain = Recorder(self.store, None, pages=Pages(self.root / "none", defaults=False))
        self.store.end_session(recorder.session_id, LATER)
        plain.session_id = self.session()
        self.assertEqual([plain.observe(scene("battle", block=1 + 254 * (i % 2)), i * 6000, START) for i in range(4)],
                         [True] * 4)
        self.assertEqual({hint for _, hint, _ in self.hints(plain.session_id)}, {"unknown"})

    def test_12_key_page_slot_best_frame_order_stop_and_crash(self):
        recorder = self.calibrated()
        session = recorder.session_id
        best, weak = scene("versus"), scene("versus", mark=True)
        page, score = recorder.pages.classify(decode(weak))
        self.assertEqual(page, "versus")
        self.assertLess(score, 1)
        self.assertTrue(recorder.observe(scene("plain", block=1), 0, START))
        self.assertFalse(recorder.observe(weak, 2000, START))  # Durable on disk, not queued or sequenced.
        self.assertEqual(self.store.pending_count(), 1)
        held = self.store.db.execute("SELECT * FROM held").fetchall()
        self.assertEqual([(self.store.directory / r["path"]).read_bytes() for r in held], [weak])
        self.assertFalse(recorder.observe(best, 3000, START))
        self.assertFalse(recorder.observe(weak, 4000, START))  # A worse later frame does not replace the best.
        held = self.store.db.execute("SELECT * FROM held").fetchall()
        self.assertEqual([(r["elapsed_ms"], (self.store.directory / r["path"]).read_bytes()) for r in held],
                         [(3000, best)])
        images = [p for p in (self.store.directory / "images").rglob("*") if p.is_file()]
        self.assertEqual(len(images), 2)
        self.assertEqual(self.store.image_bytes, sum(p.stat().st_size for p in images))
        self.assertFalse(recorder.observe(scene("plain", block=255), 5000, START))  # Page ended: promote first.
        self.assertTrue(recorder.observe(scene("plain", block=1), 9000, START))
        self.assertEqual(self.hints(session), [(1, "unknown", 0), (2, "versus", 3000), (3, "unknown", 9000)])
        row = self.store.db.execute("SELECT * FROM frames WHERE sequence=2").fetchone()
        self.assertEqual((self.store.directory / row["path"]).read_bytes(), best)
        self.assertEqual(self.store.pending_frame()[0]["page_hint"], "unknown")
        self.assertFalse(recorder.observe(best, 20000, START))
        self.store.end_session(session, LATER)  # Stopping queues the provisional frame.
        self.assertEqual(self.hints(session)[-1], (4, "versus", 20000))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM held").fetchone()[0], 0)
        ordered = self.session()
        self.store.hold_frame(ordered, best, START, 500, "versus")
        self.store.save_frame(ordered, png(), START, 900)  # The store itself keeps source order.
        self.assertEqual(self.hints(ordered), [(1, "versus", 500), (2, "unknown", 900)])
        self.store.hold_frame(ordered, weak, LATER, 1500, "versus")
        self.store.close()
        self.store = Store(self.root / "data")  # Crash: the provisional frame is recovered, not lost.
        self.store.recover()
        self.assertEqual(self.hints(ordered)[-1], (3, "versus", 1500))
        crashed = self.store.sessions()[0]
        self.assertEqual((crashed["state"], crashed["ended_at"], crashed["frames"]), ("interrupted", LATER, 3))
        with self.assertRaises(RuntimeError):
            self.store.hold_frame(ordered, best, LATER, 2000, "versus")

    def test_13_budget_releases_only_acknowledged_images(self):
        session = self.session()
        first, second, third = (self.save(session, png(gray), gray) for gray in (1, 2, 3))
        for item in (first, second):
            self.store.ack_frame(item, {"stored": True, "frame_id": item["frame_id"],
                                        "image_sha256": item["image_sha256"]})
        paths = {r["sequence"]: self.store.directory / r["path"] for r in self.store.db.execute("SELECT * FROM frames")}
        recorder = Recorder(self.store, None, policy=Policy(budget_bytes=self.store.image_bytes))
        recorder.session_id = session
        self.assertTrue(recorder.observe(png(4), 10, START))  # Oldest confirmed image makes room.
        self.assertFalse(paths[1].exists())
        self.assertTrue(paths[3].exists())
        self.assertLessEqual(self.store.image_bytes, recorder.policy.budget_bytes)
        remaining = paths[2].stat().st_size if paths[2].exists() else 0
        self.assertEqual(self.store.reclaim(10**9), remaining)
        self.assertEqual([r["released"] for r in self.store.db.execute("SELECT * FROM frames ORDER BY sequence")],
                         [1, 1, 0, 0])
        self.assertEqual(self.store.reclaim(10**9), 0)
        full = Recorder(self.store, None, policy=Policy(budget_bytes=self.store.image_bytes))
        full.session_id = session
        with self.assertRaises(LimitReached):
            full.observe(png(5), 20, START)  # Unconfirmed images are never deleted to continue.
        self.assertTrue(paths[3].exists())
        self.assertEqual(self.store.pending_count(), 2)
        metadata, path = self.store.pending_frame()
        self.assertEqual((metadata["sequence"], path.read_bytes()), (3, png(3)))
        self.store.end_session(session, LATER)
        self.assertEqual(self.store.sessions()[0]["released"], 2)
        with self.assertRaises(ValueError):
            self.store.export(session, self.root / "released.zip")
        self.assertFalse((self.root / "released.zip").exists())
        self.store.close()
        self.store = Store(self.root / "data")
        self.assertEqual(self.store.image_bytes, len(png(3)) + len(png(4)))

    def test_14_timeline_templates_and_calibrate_cli(self):
        old = self.store.directory / "timeline" / "old-session"
        old.mkdir(parents=True)
        (old / "000000000.jpg").write_bytes(b"x" * 4000)
        recorder = Recorder(self.store, None, policy=Policy(timeline_bytes=4500))
        recorder.session_id = session = self.session()
        self.assertTrue(recorder.observe(scene("plain", block=200), 0, START))
        self.assertFalse(recorder.observe(scene("plain", block=200), 2000, START))
        folder = self.store.directory / "timeline" / session
        self.assertFalse(old.exists())  # Oldest other session made room; nothing else is touched.
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["000000000.jpg", "000002000.jpg", "index.jsonl"])
        with Image.open(folder / "000000000.jpg") as small:
            self.assertEqual((small.format, small.size), ("JPEG", (128, 72)))
        lines = [json.loads(line) for line in (folder / "index.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual([(line["elapsed_ms"], line["page"], line["action"]) for line in lines],
                         [(0, "unknown", "saved"), (2000, "unknown", "skipped")])
        tiny = Recorder(self.store, None, policy=Policy(timeline_bytes=10))
        tiny.session_id = session
        self.assertTrue(tiny.observe(scene("plain", block=1), 9000, START))  # Diagnostics never stop capture.
        self.assertFalse(tiny.timeline.enabled)
        self.assertEqual(len(list(folder.glob("*.jpg"))), 2)
        self.store.end_session(session, LATER)
        self.store.export(session, self.root / "plain.zip")
        with zipfile.ZipFile(self.root / "plain.zip") as archive:
            self.assertTrue(all(name == "manifest.json" or name.startswith("images/") for name in archive.namelist()))
        directory = self.root / "cli"
        source = self.root / "battle.png"
        source.write_bytes(scene("battle"))
        flat = self.root / "flat.png"
        flat.write_bytes(png())
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--data-dir", str(directory), "--calibrate", "battle", str(source)]), 0)
            self.assertEqual(main(["--data-dir", str(directory), "--calibrate", "versus", str(flat)]), 1)
            self.assertEqual(main(["--data-dir", str(directory), "--calibrate", "bp", str(source)]), 1)
        self.assertIn("纹理太少", output.getvalue())
        pages = Pages(directory)
        self.assertEqual(pages.ready(), {"battle"})
        self.assertEqual(pages.classify(decode(scene("battle", block=9)))[0], "battle")
        self.assertEqual(pages.classify(decode(scene("versus")))[0], "unknown")
        self.assertEqual(pages.classify(decode(scene("plain", block=9)))[0], "unknown")
        with self.assertRaises(PageProblem):
            pages.calibrate(b"not a PNG", "battle")
        pages.clear("battle")
        self.assertEqual(Pages(directory).ready(), set())
        (directory / "page-profiles.json").write_text('{"version":"collector_pages_v1","profiles":[{}]}', "utf-8")
        broken = Pages(directory)
        self.assertEqual((broken.ready(), broken.classify(decode(scene("battle")))), (set(), ("unknown", 0.)))
        self.assertIn("无效", broken.message)

    def acked_session(self, count=1):
        session = self.session()
        for _ in range(count):
            item = self.save(session)
            self.store.ack_frame(item, {"stored": True, "frame_id": item["frame_id"],
                                        "image_sha256": item["image_sha256"]})
        self.store.end_session(session, LATER)
        return session

    def released(self, session):
        return [r["released"] for r in self.store.db.execute(
            "SELECT released FROM frames WHERE session_id=? ORDER BY sequence", (session,))]

    def test_15_export_in_progress_is_not_reclaimed(self):
        exporting, spare = self.acked_session(2), self.acked_session()
        live = self.session()
        size = len(png())
        entered, release, outcome = threading.Event(), threading.Event(), []
        original = zipfile.ZipFile.write
        def paused(archive, *args, **kwargs):
            entered.set()  # Preflight passed and the lock is released; no PNG has been opened yet.
            if not release.wait(5):
                raise TimeoutError
            return original(archive, *args, **kwargs)
        def export():
            try:
                self.store.export(exporting, self.root / "old.zip")
                outcome.append("exported")
            except Exception as exc:
                outcome.append(type(exc).__name__)
        thread = threading.Thread(target=export)
        with patch.object(zipfile.ZipFile, "write", paused):
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                recorder = Recorder(self.store, None, policy=Policy(budget_bytes=self.store.image_bytes))
                recorder.session_id = live
                self.assertTrue(recorder.observe(png(), 0, START))  # Capture continues: another session gives room.
                self.assertEqual((self.released(exporting), self.released(spare)), ([0, 0], [1]))
                full = Recorder(self.store, None, policy=Policy(budget_bytes=self.store.image_bytes))
                full.session_id = live
                with self.assertRaises(LimitReached):
                    full.observe(png(), 10, START)  # Only the exporting session is left: stop, do not break it.
                self.assertEqual(self.released(exporting), [0, 0])
            finally:
                release.set()
                thread.join(5)
        self.assertEqual(outcome, ["exported"])
        with zipfile.ZipFile(self.root / "old.zip") as archive:
            self.assertEqual(len(json.loads(archive.read("manifest.json"))["frames"]), 2)
            self.assertEqual(archive.read(f"images/{hashlib.sha256(png()).hexdigest()}.png"), png())
        self.assertTrue(full.observe(png(), 20, START))  # Protection ends with the export.
        self.assertEqual(self.released(exporting), [1, 0])
        self.assertEqual(self.store.image_bytes, 3 * size)
        self.store.end_session(live, LATER)
        with patch.object(zipfile.ZipFile, "write", side_effect=OSError("fake full disk")):
            with self.assertRaises(OSError):
                self.store.export(live, self.root / "failed.zip")
        self.assertFalse((self.root / "failed.zip").exists())
        self.assertEqual(self.store.reclaim(1), size)  # A failed export leaves nothing protected.
        self.assertEqual(self.released(exporting), [1, 1])

    def test_16_abrupt_exit_during_release_is_reconciled(self):
        session = self.session()
        frames = [self.save(session, png(gray), gray) for gray in (1, 2, 3)]
        for item in frames[:2]:
            self.store.ack_frame(item, {"stored": True, "frame_id": item["frame_id"],
                                        "image_sha256": item["image_sha256"]})
        self.store.end_session(session, LATER)
        paths = [self.store.directory / r["path"] for r in self.store.db.execute("SELECT * FROM frames ORDER BY sequence")]
        self.store.close()
        crash = ("import os, sys\nsys.path.insert(0, sys.argv[1])\n"
                 "from wangchuan_collector.store import Store\n"
                 "store = Store(sys.argv[2])\n"
                 "store._remove_image = lambda relative: os._exit(73)\n"  # Dies before the file is removed.
                 "store.reclaim(1)\n")
        source = str(Path(__file__).resolve().parents[2] / "backend" / "src")
        exited = subprocess.run([sys.executable, "-I", "-c", crash, source, str(self.root / "data")], timeout=60)
        self.assertEqual(exited.returncode, 73)
        paths[1].unlink()  # A confirmed image lost outside the collector, e.g. cleaned up by hand.
        paths[2].unlink()  # An unconfirmed image lost: must never be reported as released.
        self.store = Store(self.root / "data")
        self.assertEqual(self.released(session), [1, 0, 0])  # The release intent survived the exit.
        self.assertTrue(paths[0].exists())
        self.store.recover()
        self.assertFalse(paths[0].exists())
        self.assertEqual(self.released(session), [1, 1, 0])
        self.assertEqual(self.store.image_bytes, 0)
        self.assertEqual(self.store.image_bytes, sum(
            p.stat().st_size for p in (self.store.directory / "images").rglob("*") if p.is_file()))
        row = self.store.sessions()[0]
        self.assertEqual((row["state"], row["frames"], row["released"]), ("stopped", 3, 2))
        with self.assertRaises(ValueError):  # Refused up front, not a missing-file error half way.
            self.store.export(session, self.root / "partial.zip")
        self.assertEqual(self.store.pending_count(), 1)
        self.assertIsNone(self.store.pending_finish())
        self.store.recover()  # Idempotent.
        self.assertEqual(self.released(session), [1, 1, 0])

    def test_17_release_of_confirmed_images_can_be_switched_off(self):
        synced, live = self.acked_session(), self.session()
        self.assertTrue(self.store.release_acked())  # On unless the user switches it off.
        self.store.set_release_acked(False)
        self.store.close()
        self.store = Store(self.root / "data")
        self.assertFalse(self.store.release_acked())  # The choice survives a restart.
        recorder = Recorder(self.store, None, policy=Policy(budget_bytes=self.store.image_bytes))
        recorder.session_id = live
        with self.assertRaises(LimitReached) as stopped:
            recorder.observe(png(), 0, START)
        self.assertIn("已关闭", str(stopped.exception))
        self.assertEqual((self.released(synced), self.store.image_bytes), ([0], len(png())))
        self.store.export(synced, self.root / "kept.zip")  # Nothing was released, so it still exports.
        with zipfile.ZipFile(self.root / "kept.zip") as archive:
            self.assertEqual(archive.read(f"images/{hashlib.sha256(png()).hexdigest()}.png"), png())
        self.store.set_release_acked(True)
        self.assertTrue(recorder.observe(png(), 10, START))  # Takes effect without a restart.
        self.assertEqual(self.released(synced), [1])

    def test_18_disable_returning_before_reclaim_prevents_deletion(self):
        synced, live = self.acked_session(), self.session()
        old_path = self.store.directory / self.store.db.execute(
            "SELECT path FROM frames WHERE session_id=?", (synced,)).fetchone()["path"]
        recorder = Recorder(self.store, None, policy=Policy(budget_bytes=self.store.image_bytes))
        recorder.session_id = live
        entered, proceed, outcomes = threading.Event(), threading.Event(), []
        original = self.store.reclaim
        def paused(needed):
            entered.set()  # Recorder already read True, but Store has not acquired its release lock.
            if not proceed.wait(5):
                raise TimeoutError
            return original(needed)
        def capture():
            try:
                recorder.observe(png(), 0, START)
                outcomes.append("saved")
            except LimitReached:
                outcomes.append("stopped")
            except Exception as exc:
                outcomes.append(type(exc).__name__)
        worker = threading.Thread(target=capture)
        with patch.object(self.store, "reclaim", paused):
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                self.store.set_release_acked(False)  # Must return successfully before release begins.
                self.assertFalse(self.store.release_acked())
                self.assertTrue(old_path.exists())
            finally:
                proceed.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(outcomes, ["stopped"])
        self.assertTrue(old_path.exists())
        self.assertEqual(self.released(synced), [0])
        self.assertEqual(self.store.reclaim(1), 0)  # Direct callers obey the same policy.
        self.store.set_release_acked(True)
        self.assertEqual(self.store.reclaim(1), len(png()))
        self.assertEqual(self.released(synced), [1])

    def test_19_cleanup_failure_still_removes_export_protection(self):
        session = self.acked_session()
        original_unlink = Path.unlink
        def cleanup_denied(path, *args, **kwargs):
            if path.name.startswith(".export-"):
                raise PermissionError("fake cleanup denied")
            return original_unlink(path, *args, **kwargs)
        try:
            with patch.object(zipfile.ZipFile, "write", side_effect=OSError("fake write failure")):
                with patch.object(Path, "unlink", cleanup_denied):
                    with self.assertRaises(PermissionError):
                        self.store.export(session, self.root / "failed-cleanup.zip")
            self.assertNotIn(session, self.store.exporting)
            self.assertEqual(self.store.reclaim(1), len(png()))
            self.assertFalse((self.root / "failed-cleanup.zip").exists())
        finally:
            for temporary in self.root.glob(".export-*.zip"):
                temporary.unlink(missing_ok=True)

    def test_20_idle_family_builtin_defaults_and_calibration_guard(self):
        pages = Pages(self.root / "idle", defaults=False)
        pages.calibrate(scene("lobby"), "lobby")
        pages.calibrate(scene("friends"), "friends")
        pages.calibrate(scene("versus"), "versus")
        # Binding a lobby screen as 'battle' must be rejected before writing page-profiles.json.
        with self.assertRaises(PageProblem) as wrong:
            pages.calibrate(scene("lobby"), "battle")
        self.assertIn("大厅页", str(wrong.exception))
        self.assertNotIn("battle", pages.ready())
        # Overlaying the friend drawer on the lobby hall triggers both idle strips without margin self-cancellation.
        both = Image.new("RGB", (128, 72), (40, 40, 40))
        draw = ImageDraw.Draw(both)
        for y in range(0, 72, 5):
            draw.rectangle((0, y, 62, y + 2), fill=(210, 170, 50))
        for x in range(64, 128, 6):
            draw.rectangle((x, 0, x + 2, 71), fill=(60, 190, 90))
        buf = io.BytesIO()
        both.save(buf, "PNG")
        self.assertIn(pages.classify(decode(buf.getvalue()))[0], {"lobby", "friends"})
        # Lobby -> friends stays in the same idle family: one opening frame, wire hint stays v1 'unknown'.
        recorder = Recorder(self.store, None, pages=pages)
        recorder.session_id = session = self.session()
        self.assertTrue(recorder.observe(scene("lobby", block=10), 0, START))
        self.assertFalse(recorder.observe(scene("lobby", block=200), 2000, START))
        self.assertFalse(recorder.observe(scene("friends", block=10), 8000, START))
        self.assertFalse(recorder.observe(scene("friends", block=200), 20000, START))
        self.assertTrue(recorder.observe(scene("friends", block=50), 60000, START))  # 60s keepalive.
        self.assertTrue(recorder.observe(scene("plain", block=250), 68000, START))   # Leaving lobby saves immediately.
        self.store.end_session(session, LATER)
        self.assertEqual(self.hints(session), [(1, "unknown", 0), (2, "unknown", 60000), (3, "unknown", 68000)])
        # Built-in 16:9 defaults are active out of the box and skip non-16:9 screens.
        default_pages = Pages(self.root / "fresh")
        self.assertEqual(default_pages.ready(), set())
        self.assertEqual(default_pages.active(), {"bp", "battle", "versus", "lobby", "friends"})
        square = io.BytesIO()
        Image.new("RGB", (100, 100), (80, 90, 100)).save(square, "PNG")
        self.assertEqual(default_pages.classify(decode(square.getvalue())), ("unknown", 0.))


if __name__ == "__main__":
    unittest.main(verbosity=2)
