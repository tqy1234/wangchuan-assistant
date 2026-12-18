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
