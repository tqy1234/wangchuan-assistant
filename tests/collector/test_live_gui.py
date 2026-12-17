"""Native countdown and visibility checks with an isolated workspace."""
import gc
from io import BytesIO
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from wangchuan_collector.keyframes import KeyframeRecorder
from wangchuan_collector.store import Store
from wangchuan_collector.gui_layout import ScrollPage, setup_style
from wangchuan_research.trial_gui import TrialPanel
from wangchuan_research.workspace import ResearchWorkspace


class LiveWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            if os.name == 'nt':
                raise
            self.skipTest('Native Tk needs a display')
        self.root.geometry('650x510')
        setup_style(self.root)
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = ResearchWorkspace(self.tmp.name)
        self.jobs, self.errors = [], []
        self.root.report_callback_exception = lambda *args: self.errors.append(args[1])
        self.now = 50.
        self.store = Store(Path(self.tmp.name) / 'collector')
        self.recorder = KeyframeRecorder(self.store, None, clock=lambda: self.now)
        page = ScrollPage(self.root)
        page.pack(fill='both', expand=True)
        self.trial = TrialPanel(page.body, self.workspace, self.job, lambda _: None, recorder=self.recorder,
                                clock=lambda: self.now)
        self.trial.tabs.select(3)
        self.root.update()
        self.live = self.trial.live

    def job(self, key, work):
        thread = threading.Thread(target=work, name=key)
        self.jobs.append(thread)
        thread.start()

    def wait(self, done):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if done():
                return
            time.sleep(.01)
        self.fail(self.live.status.get())

    def tearDown(self):
        self.trial.close()
        for thread in self.jobs:
            thread.join(4)
        self.recorder.stop()
        if self.recorder.thread:
            self.recorder.thread.join(3)
        self.store.close()
        self.workspace.close()
        self.root.destroy()
        self.tmp.cleanup()
        del self.live, self.trial
        gc.collect()
        self.assertFalse(self.errors)

    def test_read_screen_never_uses_the_demo_pool_or_an_unavailable_capture(self):
        panel = self.live
        panel.start.invoke()
        self.assertIn('可用池', panel.status.get())
        self.assertFalse(panel.headline.get())
        panel.pool.set('李白、杜甫')
        panel.start.invoke()
        self.assertIn('采集', panel.status.get())
        self.assertFalse(panel.headline.get())

    def test_real_capture_with_calibrated_frames_filters_bans_and_hides_on_stall(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_live_vision import frame
        from wangchuan_collector.live_vision import calibrate

        image = frame()
        calibrate(self.workspace.directory / 'live-vision.json', image, remaining=9,
                  our=['李白'], opponent=['杜甫'], left_ban='刘邦', right_ban='刘禹锡',
                  left_applies_to='opponent')
        self.trial.versions.book.confirm('国服', 'target', '2025-09-30T00:00:00+08:00', '测试核实')
        self.trial.versions.render()
        stream = BytesIO()
        image.save(stream, 'PNG')
        gate = threading.Event()
        panel = self.live

        class Device:
            def screenshot(device, _):
                gate.wait(2)
                gate.clear()
                self.now += .2
                return stream.getvalue()

        self.recorder.adb = Device()
        self.recorder.start('test')
        try:
            panel.pool.set('李白、刘禹锡、刘邦')
            panel.start.invoke()
            gate.set()
            self.wait(lambda: '下一帧' in panel.status.get())
            self.assertFalse(panel.headline.get())
            gate.set()
            self.wait(lambda: '刘邦' in panel.summary.get())
            self.assertNotIn('刘禹锡', panel.summary.get())
            self.assertNotIn('李白', panel.summary.get())
            self.assertIn('实战', panel.mode.get())
            self.assertIn('第 2 手', panel.mode.get())
            self.assertIn('我方已锁定 李白', panel.observation.get())
            self.assertIn('我方禁选 刘禹锡', panel.observation.get())
            self.assertNotIn('虚构', panel.summary.get())
            self.assertIn('7.6', panel.countdown.get())
            self.now += 1.1
            self.wait(lambda: not panel.summary.get())
            self.assertFalse(panel.headline.get())
            self.assertFalse(panel.observation.get())
            self.assertTrue(panel.send.instate(['disabled']))
            self.trial.tabs.select(0)
            self.wait(lambda: panel.start.instate(['!disabled']))
            self.trial.tabs.select(3)
            self.root.update()
            panel.start.invoke()
            for _ in range(3):
                gate.set()
                self.wait(lambda: '下一帧' in panel.status.get() or '重复' in panel.status.get()
                          or panel.headline.get())
                if '下一帧' not in panel.status.get():
                    break
                panel.status.set('')
            self.assertIn('重复', panel.status.get())
            self.assertFalse(panel.headline.get())
        finally:
            self.recorder.stop()
            gate.set()

    def test_hotfix_while_first_view_waits_for_tk_never_paints(self):
        panel = self.live
        book = self.trial.versions.book
        book.confirm('国服', 'target', '2025-09-30T00:00:00+08:00', '旧版本')
        self.trial.sandbox.set(False)
        self.trial.fields['pool'].set('李白')
        painted = []
        panel.headline.trace_add('write', lambda *_: painted.append(panel.headline.get()))
        panel.simulate.invoke()
        self.jobs[-1].join(3)
        book.confirm('国服', 'target', '2025-10-01T00:00:00+08:00', '热修')
        self.wait(lambda: panel.start.instate(['!disabled']) or panel.headline.get())
        self.assertFalse(any(painted), painted)
        self.assertFalse(panel.summary.get())

    def test_confirmed_explanation_is_single_use_and_cannot_change_the_ranking(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                ctx = json.loads(body['messages'][1]['content'])
                calls.append(ctx)
                answer = dict(context_sha256=ctx['context_sha256'], claims=[], candidates=[
                    dict(name='刘禹锡', reason='我方已锁4人，选入后可补齐5人', risk='未核实手序', fact_ids=['F1', 'F2'],
                         comparison_ids=[], conditions=['局面不变'])])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({'choices': [{'message': {'content': json.dumps(answer)}}]}).encode())

        panel = self.live
        with HTTPServer(('127.0.0.1', 0), Handler) as server:
            self.job('local-model', lambda: server.serve_forever(.01))
            try:
                panel.endpoint.set(f'http://127.0.0.1:{server.server_port}/v1')
                panel.model.set('test')
                panel.key.set('unused-secret')
                panel.simulate.invoke()
                self.wait(lambda: panel.send.instate(['!disabled']))
                expected = json.loads(panel.payload.get('1.0', 'end'))
                self.assertEqual(calls, [])
                before = panel.headline.get()
                panel.send.invoke()
                panel.send.invoke()
                self.assertFalse(panel.key.get())
                self.wait(lambda: '未核实手序' in panel.explanation.get())
                self.assertEqual(panel.headline.get(), before)
                self.assertEqual(calls, [expected])
                self.trial.tabs.select(0)
                self.wait(lambda: not panel.explanation.get())
                self.assertFalse(panel.headline.get())
                self.assertFalse(panel.payload.get('1.0', 'end').strip())
                self.now += 1
                self.trial.tabs.select(3)
                self.root.update()
                panel.simulate.invoke()
                self.wait(lambda: bool(panel.headline.get()))
                self.assertIn('9.0', panel.countdown.get())
                self.assertTrue(panel.send.instate(['disabled']))
                self.assertEqual(calls, [expected])
            finally:
                server.shutdown()

    def test_no_send_after_four_seconds_or_when_hidden(self):
        panel = self.live
        panel.endpoint.set('http://127.0.0.1:1/v1')
        panel.model.set('test')
        panel.key.set('unused-secret')
        panel.simulate.invoke()
        self.wait(lambda: panel.send.instate(['!disabled']))
        self.now += 4
        self.wait(lambda: panel.send.instate(['disabled']))
        self.assertFalse(panel.key.get())
        self.assertIn('刘禹锡', panel.headline.get())
        self.trial.set_visible(False)
        self.assertFalse(panel.headline.get())

    def test_one_click_offline_demo_ranks_then_clears_on_both_displays(self):
        panel = self.live
        panel.pin.invoke()
        panel.simulate.invoke()
        self.wait(lambda: '刘禹锡' in panel.headline.get())
        self.assertIn('虚构', panel.mode.get())
        self.assertIn('2 胜', panel.summary.get())
        self.assertTrue(panel.overlay.winfo_viewable())
        self.assertTrue(panel.simulate.instate(['disabled']))
        self.assertIn('首屏', panel.diagnostics.get())
        self.now += 10
        self.wait(lambda: not panel.headline.get())
        self.assertEqual(panel.summary.get(), '')
        self.assertTrue(panel.send.instate(['disabled']))
        self.assertIn('结束', panel.status.get())


if __name__ == '__main__':
    unittest.main()
