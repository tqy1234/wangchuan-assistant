"""Ten isolated collector checks: temp directories, fake ADB/HTTP, no live services."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sqlite3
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from PIL import Image
from wangchuan.capture_adb import AdbProblem
from wangchuan_collector import store as store_module
from wangchuan_collector.__main__ import main
from wangchuan_collector.capture import LimitReached, Policy, Recorder
from wangchuan_collector.store import Store, instance_lock
from wangchuan_collector.transport import HttpTransport, NoRedirect, SyncWorker, TransferError

START = "2026-11-28T10:00:00+00:00"
LATER = "2026-11-28T10:01:00+00:00"


def png(gray=0):
    output = io.BytesIO()
    Image.new("RGB", (128, 72), (gray, gray, gray)).save(output, "PNG")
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
            gui = SimpleNamespace(run_gui=lambda *args: None)
            with patch.dict(sys.modules, {"wangchuan_collector.gui": gui}):
                self.assertEqual(main(args + ["--gui"]), 0)
        self.assertTrue((self.root / "cli.zip").exists())
        self.assertFalse(any(name in sys.modules for name in ("fastapi", "sqlalchemy", "wangchuan.capture",
                                                              "wangchuan.capture_pages")))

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
