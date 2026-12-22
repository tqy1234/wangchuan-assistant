"""Single-match review, synthetic sheets and loopback chat service only."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from wangchuan_collector import replay_ai
from wangchuan_replay.human_results import StaleOutcome


def sheet():
    return dict(session_id='local-device', record_key='record-private', revision=2,
                report_revision=3, evidence_sha256='e' * 64, number=1, version='',
                result='loss', result_source='人工填写', our_screen_side='right',
                our=dict(name='虚构昵称', server='虚构服', lineup=['李白', '杜甫']),
                opponent=dict(name='对面昵称', server='虚构服', lineup=['项羽']),
                rows=[dict(phase='lineup', turn_no=None, our=['李白', '杜甫'], opponent=['项羽'],
                           reason='C:/private/path', status='待核', time='12:34', frame=42)])


class OfflineReview(unittest.TestCase):
    def test_final_screen_only_never_implies_turn_order_or_strength(self):
        panel = replay_ai.ai_panel(sheet(), 'demo')
        for label in ('本局事实', '我方负', '李白、杜甫', '待补', '手序待核',
                      '版本待核', '无同版可比记录', 'AI 辅助分析'):
            self.assertIn(label, panel)
        self.assertNotIn('第 1 手', panel)
        self.assertNotIn('虚构昵称', panel)


def action(current, op='preview', **extra):
    return {k: current[k] for k in ('session_id', 'record_key', 'revision', 'report_revision',
                                    'evidence_sha256')} | dict(op=op, **extra)


class Preview(unittest.TestCase):
    def test_untrusted_text_and_private_identifiers_are_excluded_even_without_a_model(self):
        current = sheet()
        current['version'] = '本机设备-7'
        current['our']['lineup'].append('昵称/图.png')
        current['rows'] += [dict(phase='ban', our=['韩非'], opponent=[], turn_no=None),
                            dict(phase='pick', our=['李白', '杜甫'], opponent=[], turn_no=2),
                            dict(phase='pick', our=[], opponent=['嬴政'], turn_no=None)]
        res = replay_ai.ai_request(action(current), lambda: current)
        self.assertFalse(res['ready'])
        self.assertIn('本次 AI 设置', res['notice'])
        preview = str(res['context'])
        for private in ('local-device', 'record-private', '虚构', '昵称', '图.png', '本机设备',
                        'private/path', '韩非', '12:34', current['evidence_sha256']):
            self.assertNotIn(private, preview)
        self.assertIn('第 2 手', preview)
        self.assertIn('李白、杜甫', preview)
        self.assertIn('手序待核', preview)
        current['our_screen_side'] = 'unknown'
        self.assertNotIn('李白', str(replay_ai.ai_request(action(current), lambda: current)))

class ConfirmedReview(unittest.TestCase):
    def setUp(self):
        self.current = sheet()
        self.requests = []
        self.claim = dict(kind='双方阵容对照', fact_ids=['F2', 'F3'])
        self.delay = 0
        self.on_request = lambda: None
        test = self

        class Chat(BaseHTTPRequestHandler):
            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                context = json.loads(data['messages'][1]['content'])
                test.requests.append((self.path, data, self.headers.get('Authorization')))
                test.on_request()
                time.sleep(test.delay)
                result = dict(context_sha256=context['context_sha256'], claims=[test.claim])
                envelope = dict(choices=[dict(message=dict(content=json.dumps(result)))])
                self.send_response(200)
                self.end_headers()
                try:
                    self.wfile.write(json.dumps(envelope).encode())
                except OSError:
                    pass  # Client may have timed out.

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Chat)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f'http://127.0.0.1:{server.server_port}/v1'
        replay_ai.configure_model(self.url, 'demo-model', 'temporary-token', timeout=1)
        self.addCleanup(replay_ai.configure_model, '', '', '')

    def preview(self):
        return replay_ai.ai_request(action(self.current), lambda: self.current)

    def submit(self, preview, **extra):
        body = action(self.current, 'send', preview_id=preview['preview_id'], consent=True) | extra
        return replay_ai.ai_request(body, lambda: self.current)

    def test_only_a_confirmed_preview_is_sent_once_and_shows_cited_improvements(self):
        preview = self.preview()
        self.assertNotIn('temporary-token', str(preview) + replay_ai.ai_panel(self.current, 'nonce'))
        with self.assertRaises(ValueError):
            self.submit(preview, consent=False)
        with self.assertRaises(ValueError):
            self.submit(preview, context={'overridden': True})
        self.assertFalse(self.requests)
        result = self.submit(preview)
        path, data, authorization = self.requests[0]
        self.assertEqual(path, '/v1/chat/completions')
        self.assertEqual(authorization, 'Bearer temporary-token')
        self.assertEqual(json.loads(data['messages'][1]['content']), preview['context'])
        self.assertIn(self.claim, preview['context']['review_options'])
        self.assertIn('我方李白、杜甫和对方项羽', result['improvements'][0])
        self.assertIn('F2、F3', result['improvements'][0])
        self.assertIn('李白、杜甫', str(result['evidence']))
        self.assertIn('版本待核', str(result['unknown']))
        with self.assertRaises(StaleOutcome):
            self.submit(preview)
        self.assertEqual(len(self.requests), 1)

    def test_final_lineups_cannot_ground_free_text_even_with_valid_ids(self):
        for text in ('李白比杜甫胜场更多，所以优先李白', '李白一选后再考虑杜甫', '李白过去几季表现一直占优'):
            self.claim = dict(record_key='current', kind='inference', fact_ids=['F2', 'F3'],
                              conditions=['如果李白和杜甫均在场'], comparison_ids=[],
                              knowledge_fact_ids=[], evidence_frame_ids=[], text=text)
            with self.subTest(text=text):
                result = self.submit(self.preview())
                self.assertNotIn('improvements', result)
                self.assertNotIn(text, str(result))

    def test_rejects_unverifiable_claims_and_key_echo(self):
        claim = self.claim
        for override in [dict(fact_ids=['F99']), dict(record_key='other'), dict(conditions=[]),
                         dict(text='李白历来胜率更高'), dict(text='首抢李白后再选杜甫'),
                         dict(text='第 3 手选李白会更合适'), dict(text='李白搭配嬴政'),
                         dict(text='李白 temporary-token'), dict(comparison_ids=['historical']),
                         dict(kind='comparison'), dict(fact_ids=['F1']),
                         dict(kind='复查选人轮次', fact_ids=['F2']), dict(fact_ids=['F3', 'F2'])]:
            with self.subTest(override=override):
                self.claim = claim | override
                response = self.submit(self.preview())
                self.assertIn('notice', response)
                self.assertNotIn('improvements', response)
                self.assertNotIn('temporary-token', str(response))

    def test_late_results_and_changed_evidence_cannot_be_reused(self):
        for change in [dict(record_key='different'), dict(revision=3), dict(evidence_sha256='a' * 64)]:
            with self.subTest(change=change):
                self.current = sheet()
                self.on_request = lambda: self.current.update(change)
                with self.assertRaises(StaleOutcome):
                    self.submit(self.preview())
        self.assertEqual(len(self.requests), 3)
        preview = self.preview()
        self.current['evidence_sha256'] = 'b' * 64
        with self.assertRaises(StaleOutcome):
            self.submit(preview)
        self.assertEqual(len(self.requests), 3)

    def test_timeout_keeps_local_review_and_never_retries(self):
        self.delay = 1.5
        result = self.submit(self.preview())
        self.assertIn('超时', result['notice'])
        self.assertEqual(len(self.requests), 1)
        self.assertIn('我方负', replay_ai.ai_panel(self.current, 'demo'))

    def test_browser_offers_explicit_confirmation_without_key_entry(self):
        html = replay_ai.ai_panel(self.current, 'test-nonce')
        for label in ['确认发送', '脱敏预览', '依据', '可能的改进', '无法判断', 'nonce="test-nonce"']:
            self.assertIn(label, html)
        self.assertNotIn('type="password"', html)
        self.assertNotIn('temporary-token', html)

class Settings(unittest.TestCase):
    def test_native_settings_can_be_cleared_without_copying_key_back(self):
        try:
            import tkinter as tk
        except ImportError:
            if sys.platform == 'win32':
                raise
            self.skipTest('Tk not installed')
        from tkinter import ttk
        from wangchuan_collector.replay_gui import ReplayPanel
        try:
            root = tk.Tk()
        except tk.TclError:
            if sys.platform == 'win32':
                raise
            self.skipTest('A native Tk display is required')
        self.addCleanup(root.destroy)
        self.addCleanup(replay_ai.configure_model, '', '', '')
        panel = ReplayPanel(root, None, None, None, None)
        panel.ai_button.invoke()
        window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        fields = [w for w in window.winfo_children() if isinstance(w, ttk.Entry)]
        self.assertTrue(fields[2].cget('show'))
        for entry, value in zip(fields, ['http://127.0.0.1:9999', 'fake', 'temp-token']):
            entry.insert(0, value)
        next(w for w in window.winfo_children() if isinstance(w, ttk.Button) and w.cget('text') == '本次启用').invoke()
        self.assertTrue(replay_ai.ai_request(action(sheet()), sheet)['ready'])
        panel.ai_button.invoke()
        window = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        self.assertNotIn('temp-token', [w.get() for w in window.winfo_children() if isinstance(w, ttk.Entry)])
        next(w for w in window.winfo_children() if isinstance(w, ttk.Button) and w.cget('text') == '清除设置').invoke()
        self.assertFalse(replay_ai.ai_request(action(sheet()), sheet)['ready'])

if __name__ == '__main__':
    unittest.main()
