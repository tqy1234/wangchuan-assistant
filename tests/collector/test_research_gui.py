"""Native research interaction tests; fictional workspace, no external requests."""
from __future__ import annotations

from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from copy import deepcopy
import os
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import tkinter as tk

from wangchuan_collector.gui_layout import CollectorView
from wangchuan_collector import gui
from wangchuan_collector.__main__ import main
from wangchuan_collector.store import Store
from wangchuan_research.gui import ResearchPanel


class FakeWorkspace:
    def __init__(self, directory=None):
        self.directory = directory
        self.owner = threading.get_ident()
        self.calls = []
        self.closed = False
        self.analysis = None
        self.claims, self.cases, self.policies, self.feedback = [], [], [], []
        self.active = None

    def call(self, name, *args):
        assert threading.get_ident() != self.owner, f'{name} ran on Tk thread'
        assert not self.closed
        self.calls.append((name, args))

    def summary(self):
        self.call('summary')
        return deepcopy(dict(sources=[dict(id='source-1', name='演示来源', url='https://example.invalid/text', verified=True)],
            claims=self.claims, cases=self.cases, policies=self.policies, feedback=self.feedback,
            active=self.active, jobs=[dict(status='success', operation='demo')]))

    def import_text(self, source, title, url, text, published_at=None):
        self.call('import_text', source, title, url, text)
        self.claims = [dict(id='claim-1', text=text, summary=text, source_title=title,
                            source_url=url, status='pending', mode='target', game_version='unknown', conditions='', reviews=[])]
        return dict(status='success')

    def sync_source(self, source):
        self.call('sync_source', source)
        return dict(status='tool_unavailable')

    def review(self, claim, approve, reviewer, **options):
        self.call('review', claim, approve, reviewer, options)
        self.claims[0]['status'] = 'approved' if approve else 'rejected'
        self.analysis = None
        return dict(status='success')

    def import_cases(self, path):
        self.call('import_cases', path)
        self.cases = [dict(case_id='case-1', match_id='对局一', revision=1, missing=['result'])]
        return dict(total=1, created=1, updated=0, unchanged=0)

    def case_detail(self, case):
        self.call('case_detail', case)
        return deepcopy(dict(case=self.cases[0], report=dict(records=[dict(result='unknown', missing=['result'])],
            limitations=['no_media_check']), analysis=self.analysis))

    def analyze_case(self, case, **options):
        self.call('analyze_case', case, options)
        self.analysis = dict(claims=[dict(text='胜负仍未知，请补充结算证据。', record_key=case,
            evidence_frame_ids=['frame-demo'], knowledge_fact_ids=['claim-1'])])
        return deepcopy(self.analysis)

    def export_case(self, case, path):
        self.call('export_case', case, path)
        return dict(status='success')

    def add_feedback(self, case, rating, reason):
        self.call('add_feedback', case, rating, reason)
        self.feedback.append(dict(case_id=case, rating=rating, reason=reason))
        self.policies.append(dict(id='policy-1', text='先补核对项。', category='data_quality',
            status='proposed', hypothesis=True, evaluation=None))
        return dict(feedback_id='feedback-1', policy_id='policy-1')

    def evaluate(self, policy):
        self.call('evaluate', policy)
        self.policies[0].update(status='evaluated', evaluation=dict(policy_effect=dict(status='unmeasured'),
                                                               win_rate=dict(status='unmeasured')))
        return self.policies[0]['evaluation']

    def activate(self, policy, reviewer):
        self.call('activate', policy, reviewer)
        self.policies[0]['status'] = 'active'
        self.active = self.policies[0]
        return dict(status='active')

    def rollback(self, reviewer):
        self.call('rollback', reviewer)
        self.active = None
        self.policies[0]['status'] = 'rolled_back'
        return dict(status='rolled_back')

    def close(self):
        self.closed = True


class ResearchGuiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            if os.name == 'nt':
                raise
            self.skipTest(f'Use xvfb-run: {error}')
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.errors, self.threads, self.notices = [], [], []
        self.root.report_callback_exception = lambda *exc: self.errors.append(exc[1])

    def tearDown(self):
        import gc
        for thread in self.threads:
            thread.join(3)
        if hasattr(self, 'panel'):
            self.panel.disable()
        try:
            for callback in self.root.tk.splitlist(self.root.tk.call('after', 'info')):
                self.root.after_cancel(callback)
            self.root.destroy()
        except tk.TclError:
            pass
        for name in ('panel', 'view', 'workspace'):
            if hasattr(self, name):
                delattr(self, name)
        # Reclaim Tk cycles on their owner thread, before the next test starts workers.
        gc.collect()
        self.tmp.cleanup()

    def test_explicit_name_review_includes_unchanged_proposals(self):
        from wangchuan_research.field_review_gui import FieldReviewForm
        form = FieldReviewForm(self.root, tk.StringVar(self.root), *([lambda: None] * 4))
        form.load(dict(case=dict(case_id='c', revision=1, match_id='m', raw_record=dict(fields={
            'lineup_left': dict(status='confirmed', value=[dict(name='李白', status='proposed')])}))))
        form.result.set('win')
        self.assertEqual(form.values(), {'result': 'win'})
        form.names['left'][1].set('杜甫')
        with self.assertRaisesRegex(ValueError, '提案'):
            form.values()
        form.names['left'][1].set('')
        form.confirm_names.invoke()
        self.assertEqual(form.values()['lineup_left'], ['李白', None, None, None, None])
        self.assertNotIn('lineup_right', form.values())

    def make_panel(self, workspace=None):
        self.view = CollectorView(self.root, keyframes=True, replay_enabled=False, research_enabled=True,
            data_directory=self.path, config={}, release_enabled=False)
        self.workspace = workspace or FakeWorkspace()
        def job(key, work):
            thread = threading.Thread(target=work, name=key)
            self.threads.append(thread)
            thread.start()
        def notice(text):
            self.assertEqual(threading.get_ident(), self.workspace.owner)
            self.notices.append(text)
        self.panel = ResearchPanel(self.root, self.view.research_host, self.view.feedback_host,
                                   self.workspace, job, notice)
        original_render = self.panel.render
        def render(*args):
            self.assertEqual(threading.get_ident(), self.workspace.owner)
            return original_render(*args)
        self.panel.render = render
        self.wait()
        return self.panel

    def wait(self):
        deadline = time.monotonic() + 5
        while self.panel.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.root.update()
        self.assertFalse(self.panel.busy, self.notices)
        self.assertFalse(self.errors, self.errors)

    def click(self, key):
        self.panel.buttons[key].invoke()
        self.wait()

    def test_real_workspace_database_flow(self):
        import json
        from wangchuan_research.workspace import ResearchWorkspace
        workspace = ResearchWorkspace(self.path / 'research')
        workspace.owner = threading.get_ident()
        try:
            panel = self.make_panel(workspace)
            source = self.path / 'reviewed.json'
            source.write_text(json.dumps({'kind': 'match-records', 'schema_version': 1,
                'batch_id': 'demo', 'revision': 1, 'records': [{'batch_id': 'demo',
                'match_id': 'm1', 'revision': 1, 'fields': {}}]}), encoding='utf-8')
            with patch('wangchuan_research.gui.filedialog.askopenfilename', return_value=str(source)):
                self.click('import-cases')
            cid = workspace.cases.list_cases()[0]['case_id']
            panel.case_tree.selection_set(cid)
            self.root.update()
            self.wait()
            self.click('analyze')
            self.assertIn('离线事实检查', panel.analysis_text.get('1.0', 'end'))
            panel.reason.insert('1.0', '缺少来源证据')
            self.click('feedback')
            pid = workspace.feedback.policies()[0]['id']
            panel.policy_tree.selection_set(pid)
            self.root.update()
            self.click('evaluate')
            self.assertIsNone(workspace.feedback.active)
            self.click('activate')
            self.assertIsNone(workspace.case_detail(cid)['analysis'])
            self.click('rollback')
            self.assertIsNotNone(workspace.case_detail(cid)['analysis'])
            self.click('edit-fields')
            self.assertEqual(panel.notebook.select(),str(panel.field_tab))
            panel.field_form.side.set('left')
            panel.field_form.names['left'][0].set('测试名士')
            panel.field_form.buttons[-1].invoke()
            self.wait()
            detail = workspace.case_detail(cid)
            self.assertIsNone(detail['analysis'])
            self.assertEqual(detail['report']['records'][0]['lineup']['our'][0]['name'],'测试名士')
            self.assertIsNone(detail['case']['result'])
            self.assertFalse(self.errors)
        finally:
            self.panel.disable()
            for thread in self.threads:
                thread.join(3)
            workspace.close()

    def test_full_research_flow_and_selection_snapshot(self):
        panel = self.make_panel()
        self.assertEqual(len(CollectorView.NAV), 5)
        self.assertEqual(len(self.view.NAV), 8)
        self.assertEqual(self.view.current, 'coach')
        self.assertEqual(self.view.nav['coach'].cget('text'), 'BP 教练')
        visibility = []
        self.view.coach_visibility = visibility.append
        self.view.nav['knowledge'].invoke()
        self.view.nav['feedback'].invoke()
        self.view.nav['coach'].invoke()
        self.assertEqual(visibility, [False, True])
        self.root.geometry('920x620')
        self.root.update()
        for button in self.view.nav.values():
            self.assertTrue(button.winfo_ismapped())
            self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
        for page in ('knowledge', 'feedback'):
            self.view.nav[page].invoke()
            self.root.update()
            self.assertTrue(self.view.pages[page].winfo_ismapped())
        panel.source_text.insert('1.0', '演示观点，适用性待核对。')
        self.click('import-text')
        panel.claim_tree.selection_set('claim-1')
        self.root.update()
        self.click('approve')
        self.assertEqual(self.workspace.claims[0]['status'], 'approved')
        self.click('reject')
        self.assertEqual(self.workspace.claims[0]['status'], 'rejected')
        self.click('sync')
        self.assertIn('tool_unavailable', self.notices[-1])
        with patch('wangchuan_research.gui.filedialog.askopenfilename', return_value=str(self.path / 'reviewed.json')):
            self.click('import-cases')
        panel.case_tree.selection_set('case-1')
        self.root.update()
        self.wait()
        panel.endpoint.set('https://vision.invalid')
        panel.model.set('vision')
        panel.api_key.set('per-request-secret')
        panel.buttons['analyze'].invoke()
        self.assertEqual(panel.api_key.get(), '')
        self.wait()
        request = next(args for name, args in self.workspace.calls if name == 'analyze_case')
        self.assertEqual(request[1]['endpoint'], '')
        self.assertEqual(request[1]['api_key'], '')
        self.assertEqual(request[1]['model'], '')
        self.assertIn('未按对战版本隔离', panel.analysis_text.get('1.0', 'end'))
        self.assertIn('截图引用', panel.analysis_text.get('1.0', 'end'))
        self.assertIn('胜负仍未知', panel.analysis_text.get('1.0', 'end'))
        with patch('wangchuan_research.gui.filedialog.asksaveasfilename', return_value=str(self.path / 'case.zip')):
            self.click('export')
        panel.reason.insert('1.0', '还需要结算页。')
        self.click('feedback')
        self.assertIsNone(self.workspace.active)
        self.assertFalse(any(name == 'activate' for name, _ in self.workspace.calls))
        panel.policy_tree.selection_set('policy-1')
        self.root.update()
        self.click('evaluate')
        self.assertIsNone(self.workspace.active)
        self.assertIn('未测量', panel.policy_text.get('1.0', 'end'))
        self.click('activate')
        self.assertEqual(self.workspace.active['id'], 'policy-1')
        self.assertEqual(next(args for name, args in self.workspace.calls if name == 'activate'), ('policy-1', 'local-user'))
        self.click('rollback')
        self.assertIsNone(self.workspace.active)
        # Version invalidation uses only case_detail's current attachment.
        self.workspace.analysis = None
        self.click('refresh')
        self.assertIn('没有有效分析', panel.analysis_text.get('1.0', 'end'))
        self.assertTrue(panel.buttons['feedback'].instate(['disabled']))
        panel.disable()
        count = len(self.threads)
        panel.analyze()
        self.assertEqual(len(self.threads), count)
        self.assertTrue(all(b.instate(['disabled']) for b in panel.buttons.values()))

    def test_error_does_not_echo_provider_secret_and_panel_recovers(self):
        panel = self.make_panel()
        def fail():
            raise ValueError('Authorization: per-request-secret')
        panel.submit('分析案例', fail)
        self.wait()
        self.assertNotIn('per-request-secret', ''.join(self.notices) + panel.state.get())
        self.click('refresh')
        self.assertTrue(panel.buttons['refresh'].instate(['!disabled']))
        panel.disable()

    def test_controller_waits_for_research_before_return(self):
        store = Store(self.path / 'capture')
        workspace = FakeWorkspace()
        entered, released, finished = threading.Event(), threading.Event(), threading.Event()
        original_summary = workspace.summary
        def blocked_summary():
            entered.set()
            self.assertTrue(released.wait(3))
            result = original_summary()
            finished.set()
            return result
        workspace.summary = blocked_summary
        pages = SimpleNamespace(message='', ready=lambda: set(), active=lambda: set())
        recorder = SimpleNamespace(active=False, thread=None, session_id=None, status='就绪', pages=pages,
            timeline=SimpleNamespace(bytes=0), policy=SimpleNamespace(budget_bytes=1024**3), stop=lambda: None)
        sync = SimpleNamespace(thread=None, start=lambda: None, stop=lambda: None,
            last_error='', last_success='', wake=threading.Event())
        panels = []
        def make_panel(*args, **kwargs):
            panel = ResearchPanel(*args, **kwargs)
            panels.append(panel)
            return panel
        def close_when_running():
            if not entered.is_set():
                self.root.after(10, close_when_running)
                return
            self.root.tk.call(self.root.protocol('WM_DELETE_WINDOW'))
            self.assertTrue(panels[0].closed)
            self.assertFalse(finished.is_set())
            self.assertTrue(self.root.winfo_exists())
            released.set()
        self.root.after(30, close_when_running)
        self.root.after(6000, self.root.quit)
        try:
            with patch.object(gui.tk, 'Tk', return_value=self.root), \
                 patch('wangchuan_research.gui.ResearchPanel', side_effect=make_panel):
                gui.run_gui(store, SimpleNamespace(), recorder, sync, {}, keyframes=True, research=workspace)
            self.assertTrue(finished.is_set())
            self.assertFalse(self.errors, self.errors)
            workspace.close()
            self.assertTrue(workspace.closed)
        finally:
            released.set()
            store.close()


class ResearchEntryTests(unittest.TestCase):
    def test_default_gui_constructs_and_closes_workspace_but_legacy_does_not(self):
        instances, calls = [], []
        def workspace(directory):
            instance = FakeWorkspace(directory)
            instances.append(instance)
            return instance
        def run_gui(*args, **kwargs):
            calls.append(kwargs)
            if kwargs['research'] is not None:
                self.assertFalse(kwargs['research'].closed)
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(sys.modules, {'wangchuan_research.workspace': SimpleNamespace(ResearchWorkspace=workspace)}), \
             patch('wangchuan_collector.gui.run_gui', side_effect=run_gui):
            path = Path(tmp)
            self.assertEqual(main(['--gui', '--data-dir', str(path / 'modern')]), 0)
            self.assertEqual(instances[0].directory, (path / 'modern/research').resolve())
            self.assertTrue(instances[0].closed)
            self.assertEqual(main(['--gui', '--legacy', '--data-dir', str(path / 'legacy')]), 0)
            self.assertEqual(len(instances), 1)
            self.assertIsNone(calls[-1]['research'])
            import io
            with io.BytesIO() as raw:
                with io.TextIOWrapper(raw, encoding='cp1252') as console, \
                     patch('sys.stdout', console), \
                     patch('wangchuan_collector.gui.run_gui', side_effect=RuntimeError('simulated')):
                    self.assertEqual(main(['--gui', '--data-dir', str(path / 'failure')]), 1)
                    console.flush()
                    self.assertTrue(raw.getvalue())
            self.assertTrue(instances[-1].closed)


if __name__ == '__main__':
    unittest.main()
