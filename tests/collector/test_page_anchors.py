"""Isolated anchor classification, calibration, and BP-tail recovery checks."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/experiments'))

import hashlib
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


from PIL import Image, ImageDraw
from wangchuan_collector.anchors import ANCHORS, classify, ncc, score, signature
from wangchuan_collector.anchors_builtin import BUILTIN_ANCHORS
from wangchuan_collector.capture import Policy, Recorder
from wangchuan_collector.pages import PageProblem, Pages, VERSION
from wangchuan_collector.store import Store
from eval_page_anchors import load_frames, references_for

START = "2026-11-29T10:00:00+00:00"


def png(gray):
    with Image.new("RGB", (128, 72), (gray, gray, gray)) as image:
        output = io.BytesIO()
        image.save(output, "PNG")
        return output.getvalue()


def anchor_image(page):
    image = Image.new("RGB", (640, 360), (80, 80, 80))
    anchor = ANCHORS[page]
    left, top, right, bottom = [round(value * (640 if index % 2 == 0 else 360))
                               for index, value in enumerate(anchor.box)]
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 80, 160, 180), fill=(240, 240, 240))
    for position in range(left, right, 6):
        draw.rectangle((position, top, position + 2, bottom - 1), fill=(150, 150, 150))
    return image


class MappedPages:
    def active(self):
        return {"bp", "versus", "battle"}

    def classify_details(self, image):
        value = image.getpixel((0, 0))[0]
        page = ("bp" if value in {10, 11, 12, 13, 200, 201} else
                {30: "versus", 50: "battle"}.get(value, "unknown"))
        return page, .99, {"bp": .99 if page == "bp" else 0.}


class AnchorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(self.root / "queue")
        self.addCleanup(lambda: self.store.close())

    def recorder(self):
        recorder = Recorder(self.store, None, pages=MappedPages(), policy=Policy(timeline_bytes=0))
        recorder.session_id = self.store.start_session(START)
        return recorder

    def rows(self):
        return [(row["sequence"], row["page_hint"], row["elapsed_ms"])
                for row in self.store.db.execute("SELECT * FROM frames ORDER BY sequence")]

    def test_ncc_brightness_scale_zero_variance_and_margin(self):
        self.assertAlmostEqual(ncc((1, 2, 5, 8), (12, 14, 20, 26)), 1.)
        self.assertEqual(ncc((2, 2), (1, 3)), 0.)
        self.assertEqual(ncc((1, 2), (1,)), 0.)
        self.assertEqual(classify({"bp": .90, "versus": .80})[0], "unknown")
        self.assertEqual(classify({"bp": .90, "battle": .50})[0], "bp")
        for page, anchor in ANCHORS.items():
            with anchor_image(page) as image:
                original = signature(image, anchor)
                with image.point(lambda value: value + 20) as brighter:
                    self.assertGreater(ncc(original, signature(brighter, anchor)), .99)
                self.assertTrue(all(-127 <= value <= 127 for value in original))
                references = [{"page_type": page, "signature": original}]
                self.assertGreater(score(image, references)[page], .99)
                with Image.new("RGB", (100, 100), (80, 80, 80)) as square:
                    self.assertEqual(score(square, references), {})
            with Image.new("RGB", (640, 360)) as flat:
                self.assertEqual(set(signature(flat, anchor)), {0})

    def test_calibration_persistence_clear_and_wrong_family_guard(self):
        for page in ("bp", "versus", "battle"):
            pages = Pages(self.root / page, defaults=False)
            with anchor_image(page) as image:
                output = io.BytesIO()
                image.save(output, "PNG")
                pages.calibrate(output.getvalue(), page)
                self.assertEqual(pages.classify(image)[0], page)
            self.assertEqual(Pages(self.root / page, defaults=False).ready(), {page})
        pages = Pages(self.root / "versus", defaults=False)
        restored = Pages(self.root / "versus", defaults=False)
        with anchor_image("versus") as image:
            output = io.BytesIO()
            image.save(output, "PNG")
            before = pages.path.read_bytes()
            with self.assertRaises(PageProblem):
                restored.calibrate(output.getvalue(), "bp")
            self.assertEqual(pages.path.read_bytes(), before)
        Pages(self.root / "bp", defaults=False).clear("bp")
        self.assertNotIn("bp", Pages(self.root / "bp", defaults=False).ready())
        value = json.loads(pages.path.read_text())
        value["anchors"][0]["signature"] = [0]
        pages.path.write_text(json.dumps(value))
        invalid = Pages(self.root / "versus")
        self.assertTrue(invalid.broken)
        self.assertEqual(invalid.active(), set())

    def test_legacy_profile_file_remains_usable(self):
        pages = Pages(self.root, defaults=False)
        with anchor_image("versus") as image:
            output = io.BytesIO()
            image.save(output, "PNG")
            pages.calibrate(output.getvalue(), "versus")
            value = json.loads(pages.path.read_text())
            pages.path.write_text(json.dumps({"version": VERSION, "profiles": value["profiles"]}))
            restored = Pages(self.root, defaults=False)
            self.assertFalse(restored.broken)
            self.assertEqual(restored.anchor_profiles, [])
            self.assertEqual(restored.classify(image)[0], "versus")
        self.assertEqual({reference["page_type"] for reference in BUILTIN_ANCHORS}, set(ANCHORS))

    def test_bp_tail_replaced_and_promoted_before_versus_battle(self):
        recorder = self.recorder()
        for gray, elapsed in [(10, 0), (11, 1000), (12, 2000), (30, 3000), (50, 4000), (50, 10000)]:
            recorder.observe(png(gray), elapsed, START)
        self.assertEqual(self.rows(), [(1, "bp", 0), (2, "bp", 2000), (3, "versus", 3000), (4, "battle", 10000)])
        self.assertIsNone(recorder.held)
        self.assertFalse(recorder.bp_active)
        self.assertEqual(self.store.image_bytes, sum(path.stat().st_size
                         for path in (self.store.directory / "images").rglob("*") if path.is_file()))

    def test_regular_bp_save_replaces_tail_without_double_publish(self):
        recorder = self.recorder()
        for gray, elapsed in [(10, 0), (11, 1000), (200, 6000)]:
            recorder.observe(png(gray), elapsed, START)
        self.assertEqual(self.rows(), [(1, "bp", 0), (2, "bp", 6000)])
        self.assertIsNone(recorder.held)
        self.assertTrue(recorder.bp_active)
        self.store.end_session(recorder.session_id, START)
        self.assertEqual(len(self.rows()), 2)

    def test_two_unknowns_flush_tail_and_one_unknown_allows_resume(self):
        recorder = self.recorder()
        for gray, elapsed in [(10, 0), (11, 1000), (60, 2000), (12, 3000), (60, 4000)]:
            recorder.observe(png(gray), elapsed, START)
        self.assertEqual(self.rows(), [(1, "bp", 0)])
        self.assertTrue(recorder.bp_active)
        recorder.observe(png(61), 5000, START)
        self.assertEqual(self.rows(), [(1, "bp", 0), (2, "bp", 3000)])
        self.assertFalse(recorder.bp_active)

    def test_unknown_regular_save_flushes_tail_without_stale_state(self):
        recorder = self.recorder()
        for gray, elapsed in [(10, 0), (11, 1000), (60, 8000), (61, 10000)]:
            recorder.observe(png(gray), elapsed, START)
        self.assertEqual(self.rows(), [(1, "bp", 0), (2, "bp", 1000), (3, "unknown", 8000)])
        self.assertIsNone(recorder.held)
        self.assertEqual(recorder.last_saved_ms, 8000)

    def test_exit_candidate_to_bp_uses_one_slot_in_source_order(self):
        recorder = self.recorder()
        for gray, elapsed in [(50, 0), (50, 2000), (60, 8000), (10, 9000), (11, 10000)]:
            recorder.observe(png(gray), elapsed, START)
        self.assertEqual(self.rows(), [(1, "battle", 0), (2, "unknown", 8000)])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM held").fetchone()[0], 1)
        self.store.end_session(recorder.session_id, START)
        self.assertEqual(self.rows()[-1], (3, "bp", 10000))

    def test_stop_and_restart_recover_tail_once(self):
        recorder = self.recorder()
        recorder.observe(png(10), 0, START)
        recorder.observe(png(11), 1000, START)
        self.store.close()
        self.store = Store(self.root / "queue")
        self.store.recover()
        self.store.recover()
        self.assertEqual(self.rows(), [(1, "bp", 0), (2, "bp", 1000)])
        self.assertEqual(self.store.sessions()[0]["state"], "interrupted")
        recorder = self.recorder()
        recorder.observe(png(10), 0, START)
        recorder.observe(png(12), 1000, START)
        self.store.end_session(recorder.session_id, START)
        self.assertEqual(self.store.sessions()[0]["frames"], 2)

    def test_failed_replacement_keeps_previous_durable_tail(self):
        recorder = self.recorder()
        recorder.observe(png(10), 0, START)
        recorder.observe(png(11), 1000, START)
        with patch("wangchuan_collector.store.atomic_write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                recorder.observe(png(12), 2000, START)
        self.store.end_session(recorder.session_id, START)
        self.assertEqual(self.rows(), [(1, "bp", 0), (2, "bp", 1000)])

    def test_bp_run_observes_at_key_interval_even_after_regular_save(self):
        recorder = Recorder(self.store, None, pages=MappedPages(), now=lambda: START, clock=lambda: 0.)
        class Adb:
            def screenshot(self, device):
                return png(10)
        recorder.adb = Adb()
        with patch.object(recorder.stop_event, "wait", side_effect=lambda timeout: recorder.stop()) as waiting:
            recorder.run("test-device")
        self.assertEqual(waiting.call_args.args, (1.,))
        self.assertEqual(self.store.sessions()[0]["state"], "stopped")

    def test_timeline_records_per_anchor_scores(self):
        recorder = self.recorder()
        recorder.timeline.enabled = True
        recorder.timeline.budget = 100000
        recorder.observe(png(10), 0, START)
        path = self.store.directory / "timeline" / recorder.session_id / "index.jsonl"
        entry = json.loads(path.read_text())
        self.assertEqual(entry["anchor_scores"], {"bp": .99})

    def test_evaluation_checks_hash_and_label_coverage(self):
        image_path = self.root / "original.png"
        raw = png(10)
        image_path.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        with closing(sqlite3.connect(self.root / "assistant.db")) as connection, connection:
            connection.execute("CREATE TABLE capture_frames (session_id TEXT,position INT,data_json TEXT)")
            connection.execute("INSERT INTO capture_frames VALUES (?,?,?)",
                               ("session", 1, json.dumps({"relative_path": "original.png", "sha256": digest})))
        labels = self.root / "labels.jsonl"
        label = {"session_id": "session", "sequence": 1, "label": "bp", "image_sha256": digest}
        labels.write_text(json.dumps(label))
        self.assertEqual(len(load_frames(self.root, labels)), 1)
        with self.assertRaises(ValueError):
            references_for(load_frames(self.root, labels))
        image_path.write_bytes(png(11))
        with self.assertRaises(ValueError):
            load_frames(self.root, labels)


if __name__ == "__main__":
    unittest.main(verbosity=2)
