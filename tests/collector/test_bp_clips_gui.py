"""Exercise desktop BP actions with synthetic capture and no network."""
import os
from pathlib import Path
import queue
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend/src'))

from wangchuan_collector.gui_layout import CollectorView
from wangchuan_collector.bp_clips_gui import ClipPanel
from wangchuan_collector.role_gui import RolePanel
from wangchuan_collector.store import Store
from wangchuan_collector.bp_clips import BPClips


class ClipGuiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            if os.name == 'nt':
                raise
            self.skipTest(f'Native Tk display required: {error}')
        self.addCleanup(self.root.destroy)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.data = self.path / 'data'
        self.view = CollectorView(self.root, keyframes=True, replay_enabled=False,
                                  data_directory=self.data, config={}, release_enabled=False)
        self.root.geometry('920x620')
        self.buttons = self.view.buttons
        self.status = dict(active=False, frames=0, gaps=0, bytes=0, error='')
        self.history = []
        clips = SimpleNamespace(directory=self.data / 'bp-clips', collector_id='my-device', used_bytes=0,
                                status=lambda: self.status.copy(), sessions=lambda: self.history.copy())
        self.recorder = SimpleNamespace(active=False, clips=clips,
            policy=SimpleNamespace(clip_budget_bytes=4 * 1024**3),
            start_clip=lambda: self.status.update(active=True),
            stop_clip=lambda: self.status.update(active=False))
        self.jobs = {}
        self.events = queue.Queue()
        self.panel = ClipPanel(self.view, self.recorder, self.jobs.__setitem__, self.events)
        self.refresh()

    def refresh(self):
        self.panel.update(self.jobs)
        self.root.update()

    def test_capture_controls_fit_1366_by_768_with_taskbar_and_window_frame(self):
        self.root.geometry('1120x668')
        self.root.tk.call('tk', 'scaling', 96 / 72)
        self.refresh()
        canvas = self.view.pages['capture'].canvas
        for widget in [self.view.role_box, self.buttons['role-add'], self.buttons['start'],
                       self.buttons['clip-start'], self.buttons['clip-stop']]:
            self.assertTrue(widget.winfo_viewable())
            self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                 canvas.winfo_rooty() + canvas.winfo_height())
        self.buttons['clip-history'].invoke()
        self.refresh()
        for key in ('clip-cloud', 'clip-claim', 'clip-register', 'clip-analysis'):
            btn = self.buttons[key]
            self.assertTrue(btn.winfo_viewable())
            self.assertEqual(btn.winfo_width(), btn.winfo_reqwidth())

    def test_record_offline_and_finish_from_another_page(self):
        start = self.buttons['clip-start']
        self.assertTrue(start.instate(['disabled']))
        self.recorder.active = True
        self.refresh()
        self.assertTrue(start.winfo_viewable())
        self.assertLessEqual(start.winfo_rooty() + start.winfo_height(),
                             self.view.pages['capture'].canvas.winfo_rooty()
                             + self.view.pages['capture'].canvas.winfo_height())
        start.invoke()
        self.jobs.pop('clip-control')()
        self.status.update(frames=13, gaps=2, bytes=1024**2)
        self.refresh()
        self.assertIn('13 帧', self.panel.progress.get())
        self.assertIn('2 次', self.panel.progress.get())
        self.assertIn('600 ms', self.panel.progress.get())
        self.assertTrue(start.instate(['disabled']))
        self.view.nav['replay'].invoke()
        self.refresh()
        stop = self.buttons['clip-stop-top']
        self.assertTrue(stop.winfo_viewable())
        stop.invoke()
        self.jobs.pop('clip-control')()
        self.refresh()
        self.assertFalse(self.status['active'])
        self.assertTrue(self.recorder.active)
        self.assertFalse(stop.winfo_ismapped())

    def test_history_keeps_selection_and_exports_without_capture_or_pairing(self):
        self.buttons['clip-history'].invoke()
        self.assertEqual(self.view.current, 'transfer')
        export = self.buttons['clip-export']
        self.assertTrue(export.instate(['disabled']))
        self.history.extend(dict(session_id=key, started_at='2026-12-18T10:10:00Z', frames=4)
                            for key in ('second', 'first'))
        self.refresh()
        self.panel.session_box.current(1)
        self.history.insert(0, dict(session_id='third', started_at='2026-12-18T10:20:00Z', frames=9))
        self.refresh()
        self.assertIn('first', self.panel.session_box.get())
        exported = []
        self.recorder.clips.export = lambda sid, path: exported.append((sid, path))
        dest = self.path / 'manual.zip'
        with patch('tkinter.filedialog.asksaveasfilename', return_value=str(dest)):
            export.invoke()
        self.assertFalse(exported)
        self.jobs.pop('clip-export')()
        self.assertEqual(exported, [('first', dest)])

    def test_trial_to_previously_authorized_role_displays_consent_and_allows_pause(self):
        from wangchuan_collector.bp_cloud import CloudSync
        remote = SimpleNamespace(bucket='sample-12345', region='ap-shanghai', _id='example',
                                 _secret='fictional', _token='', put_if_absent=lambda *_: None)
        store = Store(self.data)
        self.addCleanup(store.close)
        store.register_identity('本机', '模拟设备')
        user = store.register_role('曾授权')
        with patch('wangchuan_collector.bp_cloud.CosObjects.from_env', return_value=remote), \
             patch('tkinter.messagebox.askyesno', return_value=False) as prompt:
            store.select_role(user['role_id'])
            CloudSync(self.data / 'bp-clips', store=store).enable()
            target = store.cloud_sync_state()['credential_fingerprint']
            trial = store.select_local_trial()
            panel = ClipPanel(self.view, self.recorder, self.jobs.__setitem__, self.events, store=store)
            self.addCleanup(panel.close)
            roles = RolePanel(self.view, store, self.recorder, panel.role_changed)
            self.assertIn('仅本机', self.view.role_cloud.get())
            self.assertTrue(panel.toggle.instate(['disabled']))
            roles.choose(user)
            store.begin_clip('before-pause')
            store.end_clip('before-pause')
            self.assertTrue(store.clip_upload_allowed('before-pause', user['role_id'], target))
            self.assertIn('已授权', self.view.role_cloud.get())
            self.assertIn('暂停', panel.toggle.cget('text'))
            self.assertTrue(panel.retry.instate(['!disabled']))
            panel.toggle.invoke()
            store.begin_clip('after-pause')
            store.end_clip('after-pause')
            self.assertFalse(store.clip_upload_allowed('after-pause', user['role_id'], target))
            roles.choose(trial)
            self.assertTrue(panel.toggle.instate(['disabled']))
            prompt.assert_not_called()
            panel.close()
            panel.cloud.join(timeout=3)

    def test_role_switch_restores_individual_consent_without_switching_identity(self):
        store = Store(self.data)
        self.addCleanup(store.close)
        identity = store.register_identity('测试用户', '虚构设备')
        a = store.register_role('小云', '东区')
        b = store.register_role('小云', '西区')
        panel = ClipPanel(self.view, self.recorder, self.jobs.__setitem__, self.events, store=store)
        self.addCleanup(panel.close)
        roles = RolePanel(self.view, store, self.recorder, panel.role_changed)

        def select(index):
            self.view.role_box.current(index)
            self.view.role_box.event_generate('<<ComboboxSelected>>')
            self.root.update()

        env = dict(COS_REGION='ap-shanghai', COS_BUCKET='example-12345', COS_SECRET_ID='test',
                   COS_SECRET_KEY='fictional', COS_SESSION_TOKEN='')
        with patch.dict(os.environ, env), \
             patch('tkinter.messagebox.askyesno', side_effect=[True, False, True]) as ask:
            self.assertTrue(panel.toggle.instate(['disabled']))
            select(0)
            panel.toggle.invoke()
            self.assertIn('东区', ask.call_args.args[1])
            self.assertTrue(store.current_role()['cloud_enabled'])
            select(1)
            self.assertIn('西区', self.view.role_status.get())
            self.assertIn('开启', panel.toggle.cget('text'))
            panel.toggle.invoke()
            self.assertFalse(store.current_role()['cloud_enabled'])
            panel.toggle.invoke()
            self.assertTrue(store.current_role()['cloud_enabled'])
            select(0)
            self.assertIn('暂停', panel.toggle.cget('text'))
            panel.toggle.invoke()
            self.assertFalse(store.current_role()['cloud_enabled'])
            self.assertTrue(store.cloud_sync_enabled())
            select(1)
            self.assertTrue(store.current_role()['cloud_enabled'])
            self.assertEqual(store.identity(), identity)
            self.assertEqual(ask.call_count, 3)
            self.assertEqual([a['role_id'], b['role_id']], [r['role_id'] for r in roles.roles])
            panel.close()
            panel.cloud.join(timeout=3)

    def test_old_clip_must_be_claimed_before_analysis_and_can_be_released(self):
        store = Store(self.data)
        self.addCleanup(store.close)
        now = '2026-12-21T04:00:00+00:00'
        clips = self.recorder.clips = BPClips(store, lambda: 0, lambda: now, 1024**2)
        sid = clips.start()
        clips.append(sid, b'\x89PNG\r\n\x1a\n', now, 0)
        clips.stop()
        role = store.register_role('小云', '北区')
        store.register_role('山月')
        store.select_role(role['role_id'])
        inbox = []
        panel = ClipPanel(self.view, self.recorder, self.jobs.__setitem__, self.events, store=store,
                          on_analysis=inbox.append)
        self.addCleanup(panel.close)
        RolePanel(self.view, store, self.recorder, panel.role_changed)
        self.assertIn('归属未知', panel.session_box.get())
        self.buttons['clip-analysis'].invoke()
        self.assertFalse(inbox)
        with patch('tkinter.messagebox.askyesno', side_effect=[False, True, True]) as ask:
            self.buttons['clip-claim'].invoke()
            self.assertIn('2026-12-21', ask.call_args.args[1])
            self.assertIn('北区', ask.call_args.args[1])
            self.assertFalse(clips.sessions()[0]['role_id'])
            self.buttons['clip-claim'].invoke()
            panel.update({})
            self.assertIn('小云', panel.session_box.get())
            self.buttons['clip-analysis'].invoke()
            self.assertEqual(inbox[0]['role_id'], role['role_id'])
            self.view.role_box.current(1)
            self.view.role_box.event_generate('<<ComboboxSelected>>')
            panel.update({})
            self.buttons['clip-analysis'].invoke()
            self.assertEqual(len(inbox), 1)
            self.assertIn('小云', panel.session_box.get())
            self.buttons['clip-claim'].invoke()
            panel.update({})
            self.assertIn('归属未知', panel.session_box.get())

    def test_first_nickname_offline_then_restart_requires_selection(self):
        store = Store(self.data)
        panel = ClipPanel(self.view, self.recorder, self.jobs.__setitem__, self.events, store=store)
        RolePanel(self.view, store, self.recorder, panel.role_changed)

        def enter():
            dialog = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
            dialog.name.insert(0, '新号')
            dialog.ok()

        try:
            self.root.after(80, enter)
            with patch('tkinter.messagebox.askyesno', return_value=False) as ask:
                self.buttons['role-add'].invoke()
                ask.assert_not_called()
            self.assertEqual(store.current_role()['name'], '新号')
            self.assertFalse(store.current_role()['cloud_enabled'])
            self.assertFalse(store.identity()['registered'])
            self.assertIn('仅本机', self.view.role_cloud.get())
        finally:
            panel.close()
            store.close()

        reopened = Store(self.data)
        self.addCleanup(reopened.close)
        restored = ClipPanel(self.view, self.recorder, self.jobs.__setitem__, self.events, store=reopened)
        self.addCleanup(restored.close)
        RolePanel(self.view, reopened, self.recorder, restored.role_changed)
        self.assertIn('新号', self.view.role_box.get())
        self.assertIn('未选择', self.view.role_status.get())
        self.assertEqual(self.view.role_box.current(), -1)
        self.assertIsNone(reopened.current_role())
        self.assertTrue(restored.toggle.instate(['disabled']))

    def test_cloud_requires_consent_and_stops_on_close(self):
        uploads = []
        running = []
        class Cloud:
            def __init__(self, directory, *, collector_id):
                self.directory = directory, collector_id

            def start(self):
                uploads.append(self.directory)
                running.append(True)

            def stop(self):
                running.clear()

            def status(self):
                return '模拟同步中' if running else '已暂停'

        with patch.dict(sys.modules, {'wangchuan_collector.bp_cloud': SimpleNamespace(CloudSync=Cloud)}), \
             patch('tkinter.messagebox.askyesno', side_effect=[False, True]) as confirm:
            enable = self.buttons['clip-cloud']
            enable.invoke()
            self.assertIn('整屏', confirm.call_args.args[1])
            self.assertIn('全部', confirm.call_args.args[1])
            self.assertFalse(uploads)
            enable.invoke()
            self.refresh()
            self.assertEqual(uploads, [(self.data / 'bp-clips', 'my-device')])
            self.assertIn('模拟同步中', self.panel.cloud_status.get())
            self.buttons['clip-retry'].invoke()
            self.assertEqual(len(uploads), 2)
            enable.invoke()
            self.assertFalse(running)
            confirm.side_effect = [True]
            enable.invoke()
            self.assertTrue(running)
            self.panel.close()
            self.assertFalse(running)
            self.assertTrue(enable.instate(['disabled']))

    def test_cloud_setup_failure_leaves_local_controls_usable_and_no_credentials_visible(self):
        def unavailable(directory, *, collector_id):
            raise ValueError('COS_SECRET_KEY=private-value')

        self.recorder.active = True
        errors = []
        self.root.report_callback_exception = lambda *args: errors.append(args[1])
        with patch.dict(sys.modules, {'wangchuan_collector.bp_cloud': SimpleNamespace(CloudSync=unavailable)}), \
             patch('tkinter.messagebox.askyesno', return_value=True):
            self.buttons['clip-cloud'].invoke()
            self.refresh()
        self.assertFalse(errors)
        self.assertIn('配置', self.panel.cloud_status.get())
        self.assertNotIn('private-value', self.panel.cloud_status.get())
        self.assertTrue(self.buttons['clip-start'].instate(['!disabled']))


if __name__ == '__main__':
    unittest.main()
