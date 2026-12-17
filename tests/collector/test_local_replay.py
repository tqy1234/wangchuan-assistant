"""Windows local replay chain: keyframes -> durable queue -> candidate reports -> views/export.

Synthetic PNGs and fictional identifiers only. No MuMu, network or model involved.
"""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
from pathlib import Path
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from io import BytesIO


from PIL import Image  # noqa: E402

from wangchuan_collector.keyframes import KeyframeRecorder  # noqa: E402
from wangchuan_collector.local_replay import LocalReplay  # noqa: E402
from wangchuan_collector.replay_server import ReplayServer  # noqa: E402
from wangchuan_collector.replay_store import ReplayStore  # noqa: E402
from wangchuan_collector.store import Store  # noqa: E402
from wangchuan_replay.analysis import analysis_context, validate_analysis  # noqa: E402
from wangchuan_replay.reporting import markdown  # noqa: E402


def png(color=(40, 120, 200)):
    output = BytesIO()
    Image.new("RGB", (256, 144), color).save(output, "PNG")
    return output.getvalue()


class FixedPages:
    """Scripted page hints in place of calibrated templates. Battle needs two hits."""
    def __init__(self, script):
        self.page = "unknown"

    def classify_details(self, image):
        return self.page, 0.9 if self.page != "unknown" else 0.0, {}

    def active(self):
        return set()

    def ready(self):
        return set()

    message = "synthetic test pages"


class LocalReplayChainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.replay_store = ReplayStore(self.root / "replay.sqlite3")
        self.replay = LocalReplay(self.store, self.replay_store, self.root)
        self.clock_ms = 0

    def tearDown(self):
        self.replay.stop()
        if self.replay.thread:
            self.replay.thread.join(timeout=3)
        self.replay_store.close()
        self.store.close()
        self.tmp.cleanup()

    def capture(self, script, *, end=True, policy=None):
        recorder = KeyframeRecorder(self.store, None, pages=FixedPages(script), policy=policy)
        recorder.session_id = self.store.start_session("2026-12-03T00:00:00+00:00")
        self.recorder = recorder
        for page in script:
            self.append(page)
        if end:
            self.store.end_session(recorder.session_id, "2026-12-03T00:10:00+00:00")
        return recorder.session_id

    def append(self, page):
        self.clock_ms += 2000
        self.recorder.pages.page = page
        self.recorder.observe(png(), self.clock_ms, "2026-12-03T00:00:00+00:00")

    def frames(self, session_id):
        with self.store.lock:
            rows = self.store.db.execute("SELECT * FROM frames WHERE session_id=? ORDER BY sequence",
                                         (session_id,)).fetchall()
        return [dict(r) for r in rows]

    def test_only_formal_pages_are_kept_and_report_lists_every_run(self):
        session = self.capture(["unknown"] * 20 + ["bp", "bp", "unknown", "versus", "battle", "battle", "result"])
        pages = [f["page_hint"] for f in self.frames(session)]
        self.assertNotIn("unknown", pages)
        self.assertEqual(pages.count("battle"), 1)
        self.assertEqual(pages, ["bp", "versus", "battle", "result"])
        self.assertTrue(self.replay.rebuild())
        report = self.replay.report(session)
        self.assertEqual(len(report["records"]), 1)
        record = report["records"][0]
        self.assertEqual((record["lifecycle"], record["result"]["status"]), ("unknown", "unknown"))
        self.assertIn("confirmed_boundary", record["missing"])
        self.assertTrue(all(e["available"] for e in record["evidence"]))
        self.assertFalse(self.replay.rebuild(), "unchanged queue is a no-op")

    def test_new_bp_after_battle_starts_new_run_and_history_stays_supplement(self):
        session = self.capture(["bp", "versus", "battle", "battle", "bp", "versus", "result", "history"])
        self.replay.rebuild()
        report = self.replay.report(session)
        self.assertEqual(len(report["records"]), 2)
        self.assertEqual(len(report["history_supplements"]), 1)
        self.assertEqual([r["page_coverage"]["result"] for r in report["records"]], [False, True])
        self.assertIn("result_page_missing", report["records"][0]["warnings"])

    def test_in_progress_session_keeps_last_run_updating(self):
        session = self.capture(["bp", "versus", "battle", "battle"], end=False)
        self.replay.rebuild()
        record = self.replay.report(session)["records"][0]
        self.assertEqual((record["lifecycle"], record["report_status"]), ("in_progress", "updating"))
        self.store.end_session(session, "2026-12-03T00:10:00+00:00")
        self.replay.rebuild()
        record = self.replay.report(session)["records"][0]
        self.assertEqual((record["lifecycle"], record["report_status"]), ("unknown", "needs_review"))

    def test_rebuild_is_idempotent_and_keeps_record_identity(self):
        session = self.capture(["bp", "versus", "battle", "battle"], end=False)
        self.assertTrue(self.replay.rebuild())
        first = self.replay.report(session)
        self.assertEqual(first["revision"], 1)
        self.append("result")
        self.assertFalse(self.replay.rebuild(), "a held candidate is not published evidence yet")
        self.append("unknown")
        self.append("unknown")
        self.append("unknown")
        self.assertTrue(self.replay.rebuild())
        newer = self.replay.report(session)
        self.assertEqual(newer["revision"], 2)
        self.assertEqual(newer["records"][0]["record_key"], first["records"][0]["record_key"])
        self.assertEqual(newer["records"][0]["revision"], 2)
        self.assertEqual([r["revision"] for r in self.replay.replay.list_reports()], [2])
        self.store.end_session(session, "2026-12-03T00:10:00+00:00")
        self.assertTrue(self.replay.rebuild(), "stopping promotes the held result frame")
        self.assertEqual(self.replay.report(session)["records"][0]["page_coverage"]["result"], True)

    def test_replay_pins_block_ack_reclaim(self):
        session = self.capture(["bp", "versus", "battle", "battle"])
        self.replay.rebuild()
        self.assertTrue(self.store.replay_preserved())
        metadata, _ = self.store.pending_frame()
        self.store.ack_frame(metadata, {"stored": True, "frame_id": metadata["frame_id"],
                                       "image_sha256": metadata["image_sha256"]})
        self.assertEqual(self.store.reclaim(10**9), 0)
        self.assertTrue((self.root / self.frames(session)[0]["path"]).exists())

    def test_http_views_are_loopback_without_capture_control(self):
        session = self.capture(["bp", "versus", "battle", "battle"])
        self.replay.rebuild()
        server = ReplayServer(self.replay, self.root)
        try:
            base = server.url("/")
            self.assertTrue(base.startswith("http://127.0.0.1:"))
            html = urllib.request.urlopen(base, timeout=5).read().decode("utf-8")
            self.assertIn("本次对局复盘", html)
            self.assertIn(f'src="/{server.token}/preview/images/', html)
            self.assertIn(f'href="/{server.token}/media/images/', html)
            data = json.loads(urllib.request.urlopen(server.url("/api/report") + "?session=" + session, timeout=5).read())
            self.assertEqual(data["report"]["session_id"], session)
            self.assertTrue(all(p.startswith("images/") for p in data["media"].values()))
            for probe in ("/media/replay.sqlite3", "/media/%2e%2e/replay.sqlite3", "/api/session"):
                with self.assertRaises(urllib.error.HTTPError) as blocked:
                    urllib.request.urlopen(server.url(probe), timeout=5)
                self.assertEqual(blocked.exception.code, 404)
            first_frame = self.frames(session)[0]["path"]
            image = urllib.request.urlopen(server.url("/media/" + first_frame), timeout=5)
            self.assertEqual((image.status, image.headers["Content-Type"]), (200, "image/png"))
        finally:
            server.stop()

    def test_lightweight_report_round_trip_keeps_collector_and_frame_references(self):
        session = self.capture(['bp', 'versus', 'battle', 'battle'])
        with tempfile.TemporaryDirectory() as out:
            destination = Path(out) / 'report.json'
            self.replay.export_records(session, destination)
            report = json.loads(destination.read_text('utf-8'))
            self.assertEqual(report, self.replay.report(session))
            self.assertEqual(report['collector_id'], self.store.collector_id)
            self.assertEqual([p.name for p in Path(out).iterdir()], ['report.json'])
            self.assertEqual(report['records'][0]['evidence'][0]['sha256'], self.frames(session)[0]['sha256'])
            with self.assertRaises(ValueError):
                self.replay.export_records(session, self.root / 'report.json')

    def test_export_and_analysis_round_trip(self):
        session = self.capture(["bp", "versus", "battle", "battle"], end=False)
        self.replay.rebuild()
        import zipfile
        target = self.root / "exports" / "report.zip"
        self.replay.export(session, target)
        with zipfile.ZipFile(target) as archive:
            html = archive.read("report.html").decode("utf-8")
            report = json.loads(archive.read("report.json"))
            context = json.loads(archive.read("analysis-context.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertTrue(manifest["media"])
            self.assertTrue(all(x["path"] in archive.namelist() for x in manifest["media"]))
        self.assertIn("<img", html)
        self.assertNotIn('http-equiv="refresh"', html)
        self.assertIn('src="media/', html, "media live inside the portable archive")
        self.assertEqual(context["source_report_sha256"], report["content_sha256"])
        self.assertNotIn('"path"', json.dumps(context))
        self.assertNotIn("captured_at", json.dumps(context))
        self.assertIn("record_key", json.dumps(context))
        self.assertIn("本地对局报告", markdown(report))
        result = {"session_id": session, "context_sha256": context["context_sha256"], "provider": "fictional",
                  "claims": [{"record_key": report["records"][0]["record_key"], "text": "虚构分析"}]}
        path = self.root / "analysis.json"
        path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.replay.import_analysis(path), {"stored": True, "applied_to_records": False})
        self.assertEqual(self.replay.analysis_results(session)["claims"][0]["text"], "虚构分析")
        self.append("history")
        self.store.end_session(session, "2026-12-03T00:10:00+00:00")
        self.assertTrue(self.replay.rebuild())
        self.assertIsNone(self.replay.analysis_results(session), "new revision makes the old analysis stale")
        with self.assertRaises(ValueError):
            validate_analysis(result, analysis_context(self.replay.report(session)))
        forged = dict(result, context_sha256=analysis_context(self.replay.report(session))["context_sha256"],
                      claims=[{"record_key": "not-a-record", "text": "x"}])
        with self.assertRaises(ValueError):
            validate_analysis(forged, analysis_context(self.replay.report(session)))


    def test_restart_keeps_reports_and_pins(self):
        session = self.capture(['bp', 'versus', 'battle', 'battle'])
        self.replay.rebuild()
        before = self.replay.report(session)
        self.replay_store.close()
        self.store.close()
        self.store = Store(self.root)
        self.store.recover()
        self.replay_store = ReplayStore(self.root / 'replay.sqlite3')
        self.replay = LocalReplay(self.store, self.replay_store, self.root)
        self.assertEqual(self.replay.report(session), before)
        self.assertFalse(self.replay.rebuild())
        self.assertTrue(self.store.replay_preserved())

    def test_background_drains_the_final_promoted_frame(self):
        import threading
        session = self.capture(['bp', 'versus', 'battle', 'battle'], end=False)
        built = threading.Event()
        original = self.replay.rebuild
        def rebuild():
            changed = original()
            built.set()
            return changed
        self.replay.rebuild = rebuild
        self.replay.start()
        self.assertTrue(built.wait(3))
        self.append('result')
        self.store.end_session(session, '2026-12-03T00:10:00+00:00')
        self.replay.stop()
        self.replay.thread.join(timeout=3)
        self.assertFalse(self.replay.thread.is_alive())
        report = self.replay.report(session)
        self.assertEqual(report['session_state'], 'stopped')
        self.assertTrue(report['records'][0]['page_coverage']['result'])

    def test_portable_export_failure_preserves_previous_bundle(self):
        import zipfile
        session = self.capture(['bp', 'versus', 'battle', 'battle'])
        self.replay.rebuild()
        target = self.root / 'report.zip'
        self.replay.export(session, target)
        previous = target.read_bytes()
        source = self.root / self.frames(session)[0]['path']
        source.write_bytes(b'corrupted image')
        with self.assertRaisesRegex(ValueError, 'SHA'):
            self.replay.export(session, target)
        self.assertEqual(target.read_bytes(), previous)
        self.assertFalse(list(self.root.glob('.replay-*.zip')))
        with zipfile.ZipFile(target) as archive:
            self.assertNotIn('config.json', archive.namelist())
            self.assertNotIn('queue.sqlite3', archive.namelist())

    def test_empty_view_and_capability(self):
        server = ReplayServer(self.replay, self.root)
        try:
            page = urllib.request.urlopen(server.url(), timeout=5).read().decode('utf-8')
            self.assertIn('尚未取得', page)
            bare = server.url().split('/' + server.token + '/')[0] + '/'
            with self.assertRaises(urllib.error.HTTPError) as blocked:
                urllib.request.urlopen(bare, timeout=5)
            self.assertEqual(blocked.exception.code, 404)
            request = urllib.request.Request(server.url(), headers={'Host': 'other.invalid'})
            with self.assertRaises(urllib.error.HTTPError) as blocked:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(blocked.exception.code, 403)
        finally:
            server.stop()


    def test_default_entry_wires_capture_replay_and_legacy_fallback(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from wangchuan_collector.__main__ import main
        calls = []
        gui = SimpleNamespace(run_gui=lambda *args, **kwargs: calls.append((args, kwargs)))
        with patch.dict(sys.modules, {'wangchuan_collector.gui': gui}), patch('wangchuan_collector.__main__.MuMuAdb', return_value=object()):
            self.assertEqual(main(['--data-dir', str(self.root / 'new-client')]), 0)
            self.assertIsInstance(calls[-1][0][2], KeyframeRecorder)
            self.assertTrue(calls[-1][1]['keyframes'])
            self.assertIsNotNone(calls[-1][1]['replay_server'])
            self.assertEqual(main(['--data-dir', str(self.root / 'legacy-client'), '--legacy']), 0)
            self.assertFalse(calls[-1][1]['keyframes'])
            self.assertIsNone(calls[-1][1]['replay'])
        self.assertFalse((self.root / 'legacy-client' / 'replay.sqlite3').exists())

    def test_knowledge_and_inference_ports_only_use_reviewed_versioned_facts(self):
        from wangchuan_replay.analysis import KnowledgeFact, prepare_analysis, run_analysis
        session = self.capture(['bp', 'versus', 'battle', 'battle'])
        self.replay.rebuild()
        report = self.replay.report(session)
        class Knowledge:
            def retrieve(self, query, *, knowledge_version, limit):
                return [KnowledgeFact('ok', '已审知识', 'source/example', 'v1', True),
                        KnowledgeFact('draft', '草稿', 'source/example', 'v1', False),
                        KnowledgeFact('old', '旧版本', 'source/example', 'v0', True)]
        context = prepare_analysis(report, knowledge=Knowledge(), knowledge_version='v1')
        self.assertEqual([f['fact_id'] for f in context['knowledge_facts']], ['ok'])
        class Inference:
            def analyze(self, data, facts, *, request_id):
                data['matches'].clear()  # Provider mutations must not alter the supplied context.
                return {'context_sha256': request_id, 'claims': [{'record_key': context['matches'][0]['record_key'],
                    'text': '引用已审核知识', 'knowledge_fact_ids': ['ok']}]}
        before = json.dumps(report, sort_keys=True)
        result = run_analysis(context, Inference())
        self.assertTrue(context['matches'])
        self.assertEqual(json.dumps(report, sort_keys=True), before)
        result['claims'][0]['knowledge_fact_ids'] = ['draft']
        with self.assertRaises(ValueError):
            validate_analysis(result, context)


    def test_new_and_legacy_defaults_use_separate_directories(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from wangchuan_collector.__main__ import main
        gui = SimpleNamespace(run_gui=lambda *args, **kwargs: None)
        with patch.dict(sys.modules, {'wangchuan_collector.gui': gui}), \
                patch('wangchuan_collector.__main__.MuMuAdb', return_value=object()), \
                patch('wangchuan_collector.__main__.default_workbench_dir', return_value=self.root / 'workbench'), \
                patch('wangchuan_collector.__main__.default_data_dir', return_value=self.root / 'old-collector'):
            self.assertEqual(main([]), 0)
            self.assertEqual(main(['--legacy']), 0)
        self.assertTrue((self.root / 'workbench' / 'replay.sqlite3').exists())
        self.assertFalse((self.root / 'old-collector' / 'replay.sqlite3').exists())

    def test_report_cli_exports_without_gui_or_adb_access(self):
        import contextlib
        import io
        import zipfile
        from unittest.mock import patch
        from wangchuan_collector.__main__ import main
        session = self.capture(['bp', 'versus', 'battle', 'battle'])
        output = self.root / 'cli-report.zip'
        with patch('wangchuan_collector.__main__.MuMuAdb', return_value=object()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--data-dir', str(self.root), '--report', session, str(output)]), 0)
        with zipfile.ZipFile(output) as archive:
            report = json.loads(archive.read('report.json'))
            self.assertEqual(report['session_id'], session)
            self.assertEqual(len(report['records']), 1)


if __name__ == "__main__":
    unittest.main()
