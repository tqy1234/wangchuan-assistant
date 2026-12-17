"""Keyframe regression checks: real temporary Store and synthetic Pillow images only."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


from PIL import Image, ImageDraw
from wangchuan_collector.capture import LimitReached, Policy, Recorder
from wangchuan_collector.keyframes import (
    BP_INTERVAL_MS, BP_MAX_CANDIDATES, BP_REGIONS, DIAGNOSTIC_BYTES, KeyframeRecorder,
)
from wangchuan_collector.pages import Pages, REGIONS, decode
from wangchuan_collector.store import Store

START = "2026-11-28T10:00:00+00:00"


def png(gray=40, roi=None, texture=False):
    image = Image.new("RGB", (640, 360), (gray, gray, gray))
    draw = ImageDraw.Draw(image)
    if texture:
        for x in range(0, 640, 40):
            draw.rectangle((x, 0, x + 19, 359), fill=(220, 50, 100))
    if roi is not None:
        x1, y1, x2, y2 = BP_REGIONS[0]
        draw.rectangle((round(x1 * 640), round(y1 * 360), round(x2 * 640), round(y2 * 360)),
                       fill=(roi, roi, roi))
    output = io.BytesIO()
    image.save(output, "PNG")
    image.close()
    return output.getvalue()


class Hints:
    page = "unknown"
    score = .9

    def classify_details(self, image):
        return self.page, self.score, {}

    def ready(self):
        return set()


class KeyframeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "queue")
        self.addCleanup(lambda: self.store.close())
        self.pages = Hints()
        self.recorder = KeyframeRecorder(self.store, None, pages=self.pages)
        self.recorder.session_id = self.store.start_session(START)

    def observe(self, page, elapsed, raw=None, score=.9):
        self.pages.page, self.pages.score = page, score
        return self.recorder.observe(raw if raw is not None else png(), elapsed, START)

    def rows(self):
        return self.store.db.execute("SELECT * FROM frames ORDER BY sequence").fetchall()

    def held(self):
        return self.store.db.execute("SELECT * FROM held").fetchone()

    def raw(self, row):
        return (self.store.directory / row["path"]).read_bytes()

    def finish(self):
        self.store.end_session(self.recorder.session_id, START)

    def test_long_unknown_and_idle_never_create_formal_png(self):
        raw = png(texture=True)
        for t in range(0, 3 * 3600 * 1000, 2000):
            self.observe(("unknown", "lobby", "friends")[t // 2000 % 3], t, raw)
        self.finish()
        self.assertEqual(self.rows(), [])
        self.assertIsNone(self.held())
        self.assertEqual(list((self.store.directory / "images").rglob("*.png")), [])
        folder = self.recorder.timeline.directory / self.recorder.session_id
        images = list(folder.glob("*.jpg"))
        self.assertEqual(len(images), 360)
        with Image.open(images[0]) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (320, 180)))
        self.assertLessEqual(sum(p.stat().st_size for p in folder.iterdir()), DIAGNOSTIC_BYTES)
        self.assertEqual(self.recorder.timeline.budget, DIAGNOSTIC_BYTES)

    def test_diagnostic_budget_is_best_effort_and_clamped(self):
        self.recorder = KeyframeRecorder(self.store, None, pages=self.pages,
                                        policy=Policy(timeline_bytes=10))
        self.recorder.session_id = self.store.sessions()[0]["id"]
        self.observe("unknown", 0)
        self.assertFalse(self.recorder.timeline.enabled)
        self.assertFalse(self.observe("battle", 2000))
        self.assertTrue(self.observe("battle", 4000))
        self.assertEqual(len(self.rows()), 1)

    def test_battle_consecutive_confirmation_then_one_per_long_segment(self):
        self.assertFalse(self.observe("battle", 0))
        self.assertFalse(self.observe("unknown", 1000))
        self.assertFalse(self.observe("battle", 2000))
        self.assertTrue(self.observe("battle", 4000))
        for t in range(6000, 600001, 2000):
            self.assertFalse(self.observe("battle", t))
        self.observe("unknown", 602000)
        self.observe("unknown", 604000)
        self.observe("battle", 606000)
        self.observe("battle", 608000)
        self.assertEqual([(r["page_hint"], r["elapsed_ms"]) for r in self.rows()], [("battle", 4000)])
        for t in (610000, 612000, 614000):
            self.observe("unknown", t)
        self.assertFalse(self.observe("battle", 616000))
        self.assertTrue(self.observe("battle", 618000))
        self.assertEqual(len(self.rows()), 2)

    def test_bp_latest_tail_is_durable_and_promoted_on_exit(self):
        originals = [png(gray) for gray in (40, 90, 140)]
        for t, raw in zip((0, 1000, 2000), originals):
            self.assertFalse(self.observe("bp", t, raw))
            self.assertEqual(self.raw(self.held()), raw)
        self.assertEqual(self.rows(), [])
        self.assertEqual(len(list((self.store.directory / "images").rglob("*.png"))), 1)
        self.assertTrue(self.observe("versus", 3000))
        self.assertEqual(self.raw(self.rows()[0]), originals[-1])
        self.assertEqual(self.rows()[0]["elapsed_ms"], 2000)

    def test_bp_roi_candidates_limited_and_not_full_screen_flashes(self):
        self.observe("bp", 0, png())
        for i in range(1, 21):
            # Broad animation changes all four regions and is never an ROI candidate.
            self.observe("bp", i * 1000, png(180 if i % 2 else 40))
        self.assertEqual(self.rows(), [])
        for i in range(1, BP_MAX_CANDIDATES + 5):
            t = 20000 + i * BP_INTERVAL_MS
            raw = png(40, roi=200 if i % 2 else 40)
            self.observe("bp", t, raw)
            self.observe("bp", t + 1000, raw)
        self.assertEqual(len(self.rows()), BP_MAX_CANDIDATES)
        times = [r["elapsed_ms"] for r in self.rows()]
        self.assertTrue(all(b - a >= BP_INTERVAL_MS for a, b in zip(times, times[1:])))
        final = png(40, roi=123)
        self.observe("bp", 200000, final)
        self.finish()
        self.assertEqual(len(self.rows()), BP_MAX_CANDIDATES + 1)
        self.assertEqual(self.raw(self.rows()[-1]), final)
        self.assertIn("不是锁定确认", self.recorder._running())

    def test_bp_local_change_requires_persistence_and_spacing(self):
        self.observe("bp", 0, png())
        self.observe("bp", 10000, png(roi=200))
        self.observe("bp", 11000, png())
        self.assertEqual(self.rows(), [])
        self.observe("bp", 12000, png(roi=200))
        self.observe("bp", 13000, png(roi=200))
        self.assertEqual(len(self.rows()), 1)
        self.observe("bp", 14000, png())
        self.observe("bp", 15000, png())
        self.assertEqual(len(self.rows()), 1)
        self.observe("unknown", 16000)
        self.observe("bp", 23000, png())
        self.assertEqual(len(self.rows()), 1)
        self.observe("bp", 24000, png())
        self.assertEqual(len(self.rows()), 2)

    def test_best_score_per_page_run_and_sequences_across_held(self):
        expected = []
        for index, page in enumerate(("versus", "result", "history", "versus")):
            base = index * 10000
            best = png(100 + index)
            self.observe(page, base, png(40), score=.90)
            self.observe(page, base + 1000, best, score=.99)
            self.observe("unknown", base + 2000)
            self.observe(page, base + 3000, png(50), score=.95)
            self.assertEqual(self.raw(self.held()), best)
            expected.append((page, best))
        self.finish()
        rows = self.rows()
        self.assertEqual([r["sequence"] for r in rows], [1, 2, 3, 4])
        self.assertEqual([(r["page_hint"], self.raw(r)) for r in rows], expected)
        for row in rows:
            metadata, path = self.store.pending_frame()
            self.assertEqual(metadata["sequence"], row["sequence"])
            self.assertEqual(path.read_bytes(), self.raw(row))
            self.store.ack_frame(metadata, {"stored": True, "frame_id": metadata["frame_id"],
                                            "image_sha256": metadata["image_sha256"]})
        self.assertEqual(self.store.pending_finish()["expected_frames"], 4)
        self.assertIn("不判定新局", self.recorder._running())

    def test_stop_run_promotes_held_and_uses_inherited_lifecycle(self):
        self.finish()
        self.assertIs(KeyframeRecorder.run, Recorder.run)
        self.assertIs(KeyframeRecorder.stop, Recorder.stop)
        raw = png(texture=True)
        for page in ("bp", "versus", "result", "history"):
            with self.subTest(page=page):
                self.pages.page = page
                recorder = KeyframeRecorder(self.store, None, pages=self.pages, now=lambda: START,
                                            policy=Policy(observe_seconds=0, key_observe_seconds=0))
                def screenshot(device):
                    recorder.stop()
                    return raw
                recorder.adb = SimpleNamespace(screenshot=screenshot)
                recorder.run("synthetic-device")
                self.assertEqual(self.store.sessions()[0]["state"], "stopped")
                self.assertEqual(self.rows()[-1]["page_hint"], page)
                self.assertEqual(self.raw(self.rows()[-1]), raw)
                self.assertIsNone(self.held())

    def test_crash_reopen_promotes_latest_held_with_contiguous_sequence(self):
        self.observe("versus", 0)
        self.observe("bp", 1000, png(60))
        tail = png(120)
        self.observe("bp", 2000, tail)
        self.store.close()
        self.store = Store(self.root / "queue")
        self.store.recover()
        self.assertEqual([r["sequence"] for r in self.rows()], [1, 2])
        self.assertEqual(self.raw(self.rows()[-1]), tail)
        self.assertEqual(self.store.sessions()[0]["state"], "interrupted")
        self.assertIsNone(self.held())
        self.store.recover()
        self.assertEqual(len(self.rows()), 2)

    def test_run_exception_promotes_held(self):
        self.finish()
        self.pages.page = "result"
        recorder = KeyframeRecorder(self.store, None, pages=self.pages, now=lambda: START,
                                    policy=Policy(observe_seconds=0, key_observe_seconds=0))
        calls = iter([png(texture=True), b"invalid"])
        recorder.adb = SimpleNamespace(screenshot=lambda _: next(calls))
        recorder.run("synthetic-device")
        self.assertEqual(self.store.sessions()[0]["state"], "interrupted")
        self.assertEqual(self.rows()[-1]["page_hint"], "result")
        self.assertIsNone(self.held())

    def test_space_warning_counts_retained_and_pending_png_but_excludes_other_pools(self):
        self.assertEqual(self.recorder.policy.budget_bytes, 4 * 1024**3)
        store = self.store
        sid = self.recorder.session_id
        raw = png()
        first = store.save_frame(sid, raw, START, 1)
        budget = 5 * len(raw)
        for elapsed in (2, 3):
            store.save_frame(sid, raw, START, elapsed)
        self.assertFalse(store.storage_usage(budget)['warning'])
        store.hold_frame(sid, raw, START, 4, 'bp')
        before = store.storage_usage(budget)
        self.assertTrue(before['warning'])
        self.assertEqual(before['pending'], 3 * len(raw))
        self.assertEqual(before['staged'], len(raw))
        store.ack_frame(first, dict(stored=True, frame_id=first['frame_id'], image_sha256=first['image_sha256']))
        for path, size in [('reports/previews/sample.jpg', 11), ('keyframe-timeline/frame.jpg', 12),
                           ('timeline/old.jpg', 13), ('research/demo.sqlite3-wal', 19), ('export.zip', 17)]:
            target = store.directory / path
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(bytes(size))
        (self.root / 'external.zip').write_bytes(bytes(70))
        usage = store.storage_usage(budget)
        self.assertTrue(usage['warning'])
        self.assertEqual(usage['images'], 4 * len(raw))
        self.assertEqual(usage['pending'], 2 * len(raw))
        self.assertEqual(usage['retained'], len(raw))
        self.assertEqual(usage['previews'], 11)
        self.assertEqual(usage['diagnostics'], 25)
        self.assertEqual(usage['exports'], 17)
        self.assertGreaterEqual(usage['database'], 19 + (store.directory / 'queue.sqlite3').stat().st_size)

    def test_budget_stops_run_keeps_acked_png_and_promotes_held(self):
        self.observe("versus", 0, png(70))
        self.observe("lobby", 1000)
        metadata, path = self.store.pending_frame()
        self.store.ack_frame(metadata, {"stored": True, "frame_id": metadata["frame_id"],
                                        "image_sha256": metadata["image_sha256"]})
        self.finish()
        first, replacement = png(100), png(200)
        self.assertTrue(self.store.release_acked())
        self.pages.page = "bp"
        recorder = KeyframeRecorder(self.store, None, pages=self.pages, now=lambda: START,
                                    policy=Policy(observe_seconds=0, key_observe_seconds=0,
                                                  budget_bytes=self.store.image_bytes + len(first)))
        calls = iter([first, replacement])
        recorder.adb = SimpleNamespace(screenshot=lambda _: next(calls))
        with patch.object(self.store, "reclaim", side_effect=AssertionError("must never reclaim")):
            recorder.run("synthetic-device")
        self.assertIn("容量上限", recorder.status)
        self.assertEqual(path.read_bytes(), png(70))
        self.assertTrue(all(not r["released"] for r in self.rows()))
        self.assertEqual(self.raw(self.rows()[-1]), first)
        self.assertEqual(self.store.sessions()[0]["state"], "stopped")
        self.assertIsNone(self.held())

    def test_formal_whitelist_and_no_unknown_held_on_exit(self):
        self.observe("battle", 0)
        self.observe("battle", 1000)
        for index, page in enumerate(("unknown", "lobby", "friends", "unsupported")):
            self.observe(page, (index + 1) * 60000)
            self.assertIsNone(self.held())
        self.assertEqual([r["page_hint"] for r in self.rows()], ["battle"])

    def test_result_history_calibration_roundtrip_and_status(self):
        self.assertIn("未本机校准", self.recorder._running())
        self.assertIn("result/history 无内置模板", self.recorder._running())
        self.assertIn("不代表 BP 过程完整", self.recorder._running())
        for index, page in enumerate(("result", "history")):
            with self.subTest(page=page):
                directory = self.root / page
                pages = Pages(directory, defaults=False)
                raw = png(40 + index * 20, texture=True)
                pages.calibrate(raw, page)
                restored = Pages(directory, defaults=False)
                self.assertFalse(restored.broken)
                self.assertEqual(restored.ready(), {page})
                with decode(raw) as image:
                    self.assertEqual(restored.classify(image), (page, 1.))
                self.recorder.pages = restored
                self.observe(page, index * 1000, raw)
                self.assertEqual(self.held()["page_hint"], page)
                restored.clear(page)
                self.assertEqual(Pages(directory, defaults=False).ready(), set())

    def test_profile_limit_allows_two_templates_for_all_seven_pages(self):
        directory = self.root / "profiles"
        directory.mkdir()
        profiles = [{"page_type": page, "aspect": 16 / 9,
                     "features": [i] * (len(regions) * 800)}
                    for page, regions in REGIONS.items() for i in (0, 1)]
        (directory / "page-profiles.json").write_text(json.dumps({
            "version": "collector_pages_v1", "profiles": profiles}), "utf-8")
        pages = Pages(directory, defaults=False)
        self.assertFalse(pages.broken)
        self.assertEqual(pages.ready(), set(REGIONS))

    def test_default_recorder_still_saves_unknown(self):
        ordinary = Recorder(self.store, None, pages=Pages(self.root / "none", defaults=False))
        ordinary.session_id = self.recorder.session_id
        self.assertTrue(ordinary.observe(png(), 0, START))
        self.assertEqual(self.rows()[0]["page_hint"], "unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)
