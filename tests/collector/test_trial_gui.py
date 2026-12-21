"""Native trial acceptance with synthetic data and a temporary workspace."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
import gc
import json
import os
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from wangchuan_collector.gui_layout import ScrollPage, setup_style
from wangchuan_research.trial_gui import TrialPanel
from wangchuan_research.workspace import ResearchWorkspace


class TrialTests(unittest.TestCase):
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
        self.threads, self.errors, self.pages = [], [], []
        self.root.report_callback_exception = lambda *args: self.errors.append(args[1])
        page = ScrollPage(self.root)
        page.pack(fill='both', expand=True)
        self.panel = TrialPanel(page.body, self.workspace, self.job, self.pages.append)
        self.wait(lambda: self.panel.preview)

    def job(self, key, work):
        thread = threading.Thread(target=work, name=key)
        self.threads.append(thread)
        thread.start()

    def wait(self, done):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if done():
                return
            time.sleep(.01)
        self.fail(self.panel.status.get())

    def tearDown(self):
        self.panel.close()
        for thread in self.threads:
            thread.join(3)
        self.workspace.close()
        self.root.destroy()
        self.tmp.cleanup()
        del self.panel
        gc.collect()
        self.assertFalse(self.errors)

    def test_switch_role_clears_prior_clip_manual_pool_and_preview(self):
        panel = self.panel
        panel.sandbox.set(False)
        panel.fields['pool'].set('李白')
        panel.open_clip({'session_id': 'old', 'frame_count': 2, 'role_id': 'old-role'})
        panel.history.set(True)
        panel.switch_role({'role_id': 'new-role', 'server': '新区'})
        self.assertIsNone(panel.pending_clip)
        self.assertFalse(panel.clip_status.get())
        self.assertFalse(panel.history.get())
        self.assertFalse(panel.fields['pool'].get())
        self.assertEqual(panel.server.get(), '新区')
        self.assertIsNone(panel.preview)
        self.assertTrue(panel.send.instate(['disabled']))
        self.assertEqual(panel.case.get(), '')

    def test_explicit_role_pool_save_restore_and_practice_across_devices(self):
        p = self.panel
        a, b = [dict(role_id=key, server='一区') for key in ('A', 'B')]
        p.sandbox.set(False)
        self.assertTrue(p.save_pool.instate(['disabled']))
        p.switch_role(a, collector_id='one')
        p.fields['pool'].set('李白，杜甫')
        p.save_pool.invoke()
        self.assertEqual(p.live.pool.get(), '李白、杜甫')
        p.fields['pool'].set('刘邦')
        self.assertEqual(p.practice_pool(), ['刘邦'])
        p.switch_role(b, collector_id='one')
        self.assertFalse(p.practice_pool())
        p.fields['pool'].set('苏轼')
        p.save_pool.invoke()
        p.switch_role(a, collector_id='two')
        self.assertFalse(p.practice_pool())
        p.switch_role(a, collector_id='one')
        self.assertEqual(p.practice_pool(), ['李白', '杜甫'])
        self.assertIn('覆盖', p.save_pool.cget('text'))
        p.fields['pool'].set('王昭君')
        p.save_pool.invoke()
        p.sandbox.set(True)
        self.assertTrue(p.save_pool.instate(['disabled']))
        p.save_pool.invoke()
        self.assertEqual(p.practice_pool(), ['王昭君'])
        p.switch_role(b, collector_id='one')
        self.assertEqual(p.practice_pool(), ['苏轼'])
        p.sandbox.set(False)
        self.assertEqual(p.fields['pool'].get(), '苏轼')
        self.assertTrue(p.scope.instate(['!disabled']))

    def test_pool_survives_restart_only_after_reselecting_role(self):
        role = dict(role_id='A', server='一区')
        self.panel.switch_role(role, collector_id='one')
        self.panel.sandbox.set(False)
        self.panel.fields['pool'].set('李白@乙、杜甫')
        self.panel.save_pool.invoke()
        self.panel.fields['pool'].set('杜甫、杜甫')
        self.panel.save_pool.invoke()
        self.panel.close()
        for thread in self.threads:
            thread.join(3)
        self.workspace.close()
        self.workspace = ResearchWorkspace(self.tmp.name)
        self.panel = TrialPanel(self.panel.parent, self.workspace, self.job, self.pages.append)
        self.panel.sandbox.set(False)
        self.assertFalse(self.panel.practice_pool())
        self.assertTrue(self.panel.save_pool.instate(['disabled']))
        self.panel.switch_role(role, collector_id='one')
        self.assertEqual(self.panel.practice_pool(), ['李白@乙', '杜甫'])
        self.assertIn('变体', self.panel.pool_note.get())

    def test_demo_is_local_and_revisions_require_a_new_preview(self):
        p = self.panel
        self.assertIn('虚构', p.summary.get('1.0', 'end'))
        self.assertIn('2 胜、1 负、1 未知', p.score.get())
        self.assertFalse(json.loads(p.payload.get('1.0', 'end'))['comparisons'])
        p.history.set(True)
        self.assertIsNone(p.preview)
        self.assertTrue(p.send.instate(['disabled']))
        p.refresh.invoke()
        self.wait(lambda: p.preview)
        self.assertEqual(len(json.loads(p.payload.get('1.0', 'end'))['comparisons']), 3)
        previous = p.preview['context_sha256']
        p.outcome.set('负')
        p.revise.invoke()
        self.wait(lambda: p.preview and p.preview['context_sha256'] != previous)
        self.assertIn('负', p.summary.get('1.0', 'end'))
        p.outcome.set('未知')
        p.refresh.invoke()
        self.wait(lambda: p.preview)
        self.assertIn('胜负', p.preview['context']['missing'])
        self.assertEqual(self.workspace.cases.list_cases(), [])


    def test_manual_draft_does_not_copy_demo_into_personal_mode(self):
        p = self.panel
        p.tabs.select(1)
        self.root.update()
        p.refresh.invoke()
        self.wait(lambda: p.preview)
        context = json.loads(p.payload.get('1.0', 'end'))
        self.assertEqual(context['legal'], ['勾践', '刘禹锡', '王羲之'])
        self.assertFalse(context['comparisons'])
        p.sandbox.set(False)
        self.assertFalse(p.fields['pool'].get())
        self.assertIsNone(p.preview)
        p.refresh.invoke()
        self.wait(lambda: p.preview)
        self.assertFalse(p.preview['ready'])
        self.assertTrue(p.send.instate(['disabled']))
        p.tabs.select(0)
        self.root.update()
        p.personal.invoke()
        self.wait(lambda: '没有' in p.status.get())
        p.edit.invoke()
        self.assertEqual(self.pages, ['knowledge'])


    def test_explicit_model_call_sends_preview_and_discards_the_one_time_key(self):
        calls = []
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                context = json.loads(body['messages'][1]['content'])
                calls.append(context)
                release.wait(3)
                answer = dict(context_sha256=context['context_sha256'], claims=[], candidates=[
                    dict(name='勾践', reason='属于可用池', risk='阵容未知', fact_ids=['F1'],
                         comparison_ids=[], conditions=['仅供示例'])])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({'choices': [{'message': {'content': json.dumps(answer)}}]}).encode())

        p = self.panel
        p.tabs.select(1)
        self.wait(lambda: p.preview and 'legal' in p.preview['context'])
        p.send.invoke()
        self.wait(lambda: '离线' in p.status.get())
        self.wait(lambda: '仅列合法选项' in p.episodes.status.get())
        with HTTPServer(('127.0.0.1', 0), Handler) as server:
            self.job('local-model', lambda: server.serve_forever(.01))
            try:
                p.endpoint.set(f'http://127.0.0.1:{server.server_port}/v1')
                p.model.set('test')
                p.key.set('test-ephemeral-secret')
                self.assertFalse(calls)
                expected = json.loads(p.payload.get('1.0', 'end'))
                p.send.invoke()
                self.assertFalse(p.key.get())
                self.wait(lambda: calls)
                p.refresh.invoke()
                self.wait(lambda: p.preview)
                self.assertTrue(p.send.instate(['disabled']))
                p.set_visible(False)
                release.set()
                self.wait(lambda: all(not t.is_alive() for t in self.threads if t.name.startswith('bp-trial')))
                self.assertIsNone(p.preview)
                self.assertEqual(len(p.episodes.log.recent(demo=True)), 1)
                p.set_visible(True)
                self.wait(lambda: p.preview and p.send.instate(['!disabled']))
                p.send.invoke()
                self.wait(lambda: '属于可用池' in p.output.get('1.0', 'end'))
                self.assertEqual(calls, [expected])
                self.assertIn('F1', p.output.get('1.0', 'end'))
                self.wait(lambda: '勾践' in p.episodes.status.get())
                self.assertEqual(len(p.episodes.selector['values']), 2)
                p.fields['pool'].set('王羲之')
                self.assertTrue(p.episodes.save.instate(['disabled']))
                self.assertFalse(p.output.get('1.0', 'end').strip())
                self.assertTrue(p.send.instate(['disabled']))
            finally:
                release.set()
                server.shutdown()


    def test_real_case_confirms_only_after_review_and_drops_demo_history(self):
        p = self.panel
        when = '2025-10-01T11:00:00+08:00'
        fields = dict(mode=dict(status='confirmed', value='target'))
        fields['lineup_left'] = dict(status='confirmed', value=[dict(name='李白', status='manual')])
        row = dict(batch_id='trial', match_id='one', revision=1, fields=fields, our_screen_side='left',
                   observed_interval=dict(first_captured_at=when, last_captured_at=when))
        self.workspace.cases.import_records(dict(kind='match-records', schema_version=1, batch_id='trial',
                                                 revision=1, records=[row]), 'a'*64)
        p.versions.book.confirm('国服', 'target', '2025-09-30T00:00:00+08:00', '虚构例')
        p.history.set(True)
        p.personal.invoke()
        self.wait(lambda: p.preview and not p.preview['demo'])
        self.assertFalse(p.preview['ready'])
        self.assertFalse(p.history.get())
        self.assertIn(when, p.interval.get())
        self.assertGreater(p.confirm.winfo_height(), 1)
        self.assertLessEqual(p.real.winfo_y() + p.real.winfo_reqheight(), p.review.winfo_height())
        p.confirm.invoke()
        self.wait(lambda: p.preview and p.preview['ready'])
        self.assertIn('已确认 1/5', p.summary.get('1.0', 'end'))
        self.assertFalse(p.preview['request']['include_history'])

    def test_unrelated_case_cannot_send_previously_bound_clip(self):
        p = self.panel
        when = '2025-10-01T11:00:00+08:00'
        def checked(value):
            return dict(status='confirmed', value=value)
        fields = dict(mode=checked('target'), result=checked('win'))
        for side, names in [('left', ['李白', '杜甫', '武则天', '勾践', '王昭君']),
                            ('right', ['苏轼', '李清照', '嬴政', '韩非', '项羽'])]:
            fields['lineup_' + side] = checked([dict(name=n, status='manual') for n in names])
            fields['pick_' + side] = checked([dict(name=n, pick_no=i, order_status='confirmed')
                                              for i, n in enumerate(names, 1)])
            fields['ban_' + side] = checked([])
        rows = [dict(batch_id='trial', match_id=key, revision=1, collector_id='d', role_id='r',
                     fields=fields, draft_mode='five_of_five', our_screen_side='left',
                     source_frames=[dict(sha256=key * 64)],
                     observed_interval=dict(first_captured_at=when, last_captured_at=when))
                for key in ('a', 'b')]
        self.workspace.cases.import_records(dict(kind='match-records', schema_version=1,
            batch_id='trial', revision=1, records=rows), 'a' * 64)
        p.versions.book.confirm('国服', 'target', '2025-09-30T00:00:00+08:00', '虚构例')
        p.switch_role(dict(role_id='r', server='国服'), collector_id='d')
        for case in self.workspace.role_cases():
            p.coach.confirm_case(case['case_id'], expected_revision=1)
        p.open_clip(self.workspace.register_bp_clip('clip', frame_count=1, collector_id='d',
                    role_id='r', frames=[dict(image_sha256='a' * 64)]))
        self.wait(lambda: p.cases and p.preview)
        for key in ('a', 'b'):
            p.case.current(next(i for i, c in enumerate(p.cases) if c['match_id'] == key))
            p.refresh.invoke()
            self.wait(lambda: p.preview)
            self.assertEqual(p.send.instate(['disabled']), key == 'b')

    def test_changed_version_invalidates_display_and_unused_key(self):
        p = self.panel
        p.tabs.select(1)
        self.wait(lambda: p.preview and 'legal' in p.preview['context'])
        p.send.invoke()
        self.wait(lambda: '离线' in p.status.get())
        p.key.set('unused-test-key')
        p.versions.effective.set('2025-09-30 00:00')
        p.versions.basis.set('虚构核实')
        p.versions.save()
        self.assertFalse(p.key.get())
        self.assertFalse(p.output.get('1.0', 'end').strip())
        self.assertTrue(p.send.instate(['disabled']))


if __name__ == '__main__':
    unittest.main()
