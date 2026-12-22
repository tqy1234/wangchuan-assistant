"""Native Tk interaction regressions. Run with xvfb-run on headless Linux.

Fictional devices and temporary data only. Does not drive a game or send network data.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))

import io
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import tkinter as tk
from PIL import Image
from wangchuan_collector.gui_layout import CollectorView
from wangchuan_collector.replay_gui import ReplayPanel
from wangchuan_collector.store import Store
from wangchuan_collector.replay_store import ReplayStore
from wangchuan_collector.local_replay import LocalReplay
from wangchuan_collector.replay_server import ReplayServer
from wangchuan_collector import gui


class TkCase(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            if os.name == 'nt':
                raise
            self.skipTest(f'Native Tk display required: {error}; use xvfb-run')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)

    def tearDown(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def view(self, *, replay=True, keyframes=True):
        result = CollectorView(self.root, keyframes=keyframes, replay_enabled=replay,
                               data_directory=self.path, config={}, release_enabled=False)
        self.root.update()
        return result

    def test_navigation_and_small_window_scroll(self):
        view = self.view()
        for key, _ in view.NAV:
            view.nav[key].invoke()
            self.root.update()
            self.assertEqual(view.current, key)
            self.assertTrue(view.pages[key].winfo_ismapped())
        self.root.geometry('920x620')
        self.root.update()
        view.show('transfer')
        self.root.update()
        canvas = view.pages['transfer'].canvas
        before = canvas.yview()[0]
        canvas.event_generate('<MouseWheel>', delta=-120)
        self.root.update()
        self.assertGreater(canvas.yview()[0], before)
        view.buttons['choose-report'].invoke()
        self.assertEqual(view.current, 'replay')
        view.buttons['go-settings'].invoke()
        self.assertEqual(view.current, 'settings')

    def test_report_and_practice_entry_points_visible_without_scrolling(self):
        view = CollectorView(self.root, keyframes=True, replay_enabled=True, research_enabled=True,
                             data_directory=self.path, config={}, release_enabled=False)
        self.root.geometry('1120x668')
        for page, key in [('coach', 'six-practice'), ('replay', 'weekly'), ('capture', 'capture-weekly')]:
            view.show(page)
            self.root.update()
            button = view.buttons[key]
            self.assertTrue(button.winfo_viewable())
            self.assertLess(button.winfo_rooty() - view.pages[page].canvas.winfo_rooty(), 100)

    def test_legacy_or_no_report_states(self):
        view = self.view(keyframes=False, replay=False)
        self.assertTrue(hasattr(view, 'retention_box'))
        self.assertTrue(view.buttons['report-export'].instate(['disabled']))
        self.assertNotEqual(view.server.get(), 'http://')

    def test_report_selection_persists_and_export_captures_selection(self):
        view = self.view()
        exported = []
        fake = SimpleNamespace(export=lambda session, path: exported.append((session, path)))
        jobs = []
        panel = ReplayPanel(view.replay_host, fake, SimpleNamespace(url=lambda s: 'http://local.invalid'+s),
            lambda key, work: jobs.append((key, work)), queue.Queue(), on_selection=view.report_export_hint.set,
            on_available=lambda enabled: view.buttons['report-export'].configure(state='normal' if enabled else 'disabled'))
        rows = [{'session_id': 's1', 'started_at': '2026-12-07T10:00:00Z', 'matches': 2, 'revision': 1, 'state': 'recording'},
                {'session_id': 's2', 'started_at': '2026-12-06T10:00:00Z', 'matches': 1, 'revision': 2, 'state': 'stopped'}]
        panel.update(rows)
        panel.tree.selection_set('s2')
        self.root.update()
        panel.update([{**rows[0], 'revision': 3}, rows[1]])
        self.assertEqual(panel.selected(), 's2')
        self.assertIn('s2', view.report_export_hint.get())
        self.assertTrue(view.buttons['report-export'].instate(['!disabled']))
        with patch('wangchuan_collector.replay_gui.webbrowser.open') as browser:
            panel.open()
            self.assertIn('session=s2', browser.call_args.args[0])
        output = self.path / 'report.zip'
        with patch('wangchuan_collector.replay_gui.filedialog.asksaveasfilename', return_value=str(output)):
            panel.export()
        panel.tree.selection_set('s1')
        jobs[0][1]()
        self.assertEqual(exported, [('s2', output)])
        panel.update([])
        self.assertIsNone(panel.selected())
        self.assertTrue(view.buttons['report-export'].instate(['disabled']))
        panel.update(rows)
        panel.set_exporting(True)
        self.assertTrue(panel.open_button.instate(['!disabled']))
        self.assertTrue(panel.export_button.instate(['disabled']))
        self.assertTrue(view.buttons['report-export'].instate(['disabled']))
        with patch('wangchuan_collector.replay_gui.filedialog.asksaveasfilename', return_value='') as dialog:
            panel.export()
            dialog.assert_not_called()
        panel.set_exporting(False)
        self.assertTrue(panel.export_button.instate(['!disabled']))
        panel.disable()
        self.assertTrue(panel.export_button.instate(['disabled']))
        count = len(jobs)
        panel.export()
        self.assertEqual(len(jobs), count)

    def test_default_launcher_keeps_damaged_pairing_and_opens_offline(self):
        from wangchuan_collector.__main__ import main, MuMuAdb
        directory = self.path / '本机'
        directory.mkdir()
        config = directory / 'config.json'
        config.write_bytes(b'{"server":')
        self.root.after(500, lambda: self.root.tk.call(self.root.protocol('WM_DELETE_WINDOW')))
        with patch.object(gui.tk, 'Tk', return_value=self.root), \
             patch.object(MuMuAdb, 'discover', return_value=dict(devices=[], message='无设备')):
            self.assertEqual(main(['--data-dir', str(directory)]), 0)
        self.assertEqual(config.read_bytes(), b'{"server":')
        self.assertEqual(main(['--data-dir', str(directory), '--sync-once']), 1)

    def test_offline_start_then_discover_and_capture_without_registration(self):
        store = Store(self.path / '本机')
        self.addCleanup(store.close)
        discoveries = iter([[], [dict(id='demo', state='device', label='MuMu')]])
        adb = SimpleNamespace(discover=lambda: dict(devices=next(discoveries), message='设备检查'))
        from wangchuan_collector.transport import SyncWorker
        sync = SyncWorker(store)
        pages = SimpleNamespace(ready=set, active=set, message='')
        recorder = SimpleNamespace(active=False, session_id=None, status='', thread=None,
                                   stop=lambda: None, pages=pages, policy=SimpleNamespace(budget_bytes=1024))
        started = []
        recorder.start = started.append
        views = []
        def create(*args, **kwargs):
            views.append(CollectorView(*args, **kwargs))
            return views[-1]

        errors = []
        def close():
            self.root.tk.call(self.root.protocol('WM_DELETE_WINDOW'))

        def check():
            view = views[0]
            try:
                if not view.buttons['discover'].instate(['disabled']):
                    if 'ADB' not in view.notice.get() and not view.device_box.get() == 'MuMu':
                        raise AssertionError(view.notice.get())
                    if view.device_box.get() == 'MuMu':
                        self.assertIn('本机试用', view.role_box.get())
                        view.buttons['start'].invoke()
                        close()
                        return
                    view.buttons['discover'].invoke()
                self.root.after(120, check)
            except Exception as error:
                errors.append(error)
                close()

        self.root.after(300, check)
        self.root.after(5000, close)
        with patch.object(gui.tk, 'Tk', return_value=self.root), \
             patch.object(gui, 'CollectorView', side_effect=create), \
             patch('tkinter.messagebox.askyesno') as ask, patch.object(sync, 'start') as network:
            gui.run_gui(store, adb, recorder, sync, {}, keyframes=True)
        self.assertFalse(errors, errors)
        self.assertEqual(started, ['demo'])
        ask.assert_not_called()
        network.assert_not_called()

    def test_controller_calibration_pairing_two_exports_and_safe_close(self):
        store = Store(self.path / 'data')
        replay_store = ReplayStore(store.directory / 'replay.sqlite3')
        replay = LocalReplay(store, replay_store, store.directory)
        server = ReplayServer(replay, store.directory)
        output = io.BytesIO()
        Image.new('RGB', (256, 144), '#345678').save(output, 'PNG')
        raw = output.getvalue()
        main_thread = threading.get_ident()
        observed = {'views': {}, 'errors': [], 'workers': [], 'pair_codes': []}
        self.root.report_callback_exception = lambda *error: fail(error[1])

        class Pages:
            message = ''
            def ready(self): return {'result'}
            def active(self): return {'bp', 'versus', 'battle', 'result'}
            def calibrate(self, data, page):
                observed['calibration'] = (data, page)
                observed['calibration_count'] = observed.get('calibration_count', 0) + 1
                observed['workers'].append(threading.get_ident())
            def clear(self, page): observed['cleared'] = page
        class Adb:
            def discover(self):
                observed['workers'].append(threading.get_ident())
                return {'devices': [{'id': 'emulator-5554', 'state': 'device', 'label': 'MuMu demo'}], 'message': '发现模拟设备'}
            def screenshot(self, device):
                observed['workers'].append(threading.get_ident())
                return raw
        class Recorder:
            active = False
            thread = None
            session_id = None
            status = '未开始'
            pages = Pages()
            timeline = SimpleNamespace(bytes=0)
            policy = SimpleNamespace(budget_bytes=len(raw) * 5 // 4)
            def start(self, device):
                self.session_id = store.start_session('2026-12-07T10:00:00+00:00')
                store.save_frame(self.session_id, raw, '2026-12-07T10:00:01+00:00', 1000, 'bp')
                self.active = True
                self.status = '模拟采集中'
            def stop(self):
                if self.active:
                    self.active = False
                    store.end_session(self.session_id, '2026-12-07T10:00:02+00:00')
                    self.status = '模拟已停止'
        class Sync:
            thread = None
            last_error = ''
            last_success = ''
            wake = threading.Event()
            def start(self): pass
            def stop(self): pass
            def configure(self, transport): observed['configured'] = transport
        class Transport:
            def __init__(self, address, token=None): self.server = address
            def pair(self, code, collector_id):
                observed['workers'].append(threading.get_ident())
                observed['pair_codes'].append(code)
                return 'test-device-token'
        recorder = Recorder()
        original_export = store.export
        def checked_export(*args):
            try:
                return original_export(*args)
            except Exception as error:
                observed['errors'].append(error)
                raise
        store.export = checked_export
        report_zip, capture_zip = self.path / 'report.zip', self.path / 'capture.zip'
        def choose(**kwargs):
            self.assertEqual(threading.get_ident(), main_thread)
            return str(capture_zip if 'Mac' in kwargs['title'] else report_zip)
        def make_view(*args, **kwargs):
            view = CollectorView(*args, **kwargs)
            observed['views']['main'] = view
            return view
        def make_panel(*args, **kwargs):
            panel = ReplayPanel(*args, **kwargs)
            observed['views']['panel'] = panel
            return panel
        def close():
            command = self.root.protocol('WM_DELETE_WINDOW')
            if command: self.root.tk.call(command)
        def fail(error):
            observed['errors'].append(error)
            close()
        def wait(predicate, action):
            end = time.monotonic() + 8
            def check():
                try:
                    if predicate(): action()
                    elif time.monotonic() >= end: fail(AssertionError('Timed out waiting for GUI state: ' + action.__name__))
                    else: self.root.after(30, check)
                except Exception as error:
                    fail(error)
            self.root.after(30, check)
        def begin():
            view = observed['views']['main']
            view.buttons['discover'].invoke()
            wait(lambda: bool(view.device_box['values']), calibrate)
        def calibrate():
            view = observed['views']['main']
            view.nav['calibration'].invoke()
            view.buttons['calibrate-screen'].invoke()
            wait(lambda: 'calibration' in observed, pair)
        def pair():
            view = observed['views']['main']
            self.assertEqual(observed['calibration'], (raw, 'result'))
            self.assertIn('本机试用', view.role_box.get())
            self.assertTrue(view.buttons['pair'].instate(['disabled']))
            def enter_nickname():
                dialog = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
                dialog.name.insert(0, '山月')
                dialog.ok()
            self.root.after(80, enter_nickname)
            view.buttons['role-add'].invoke()
            wait(lambda: not view.buttons['pair'].instate(['disabled']), pair_registered)
        def pair_registered():
            view = observed['views']['main']
            view.server.set('http://192.168.1.2:8766')
            view.code.set('000042')
            view.buttons['pair'].invoke()
            self.assertEqual(view.code.get(), '')
            wait(lambda: 'configured' in observed, start)
        def start():
            view = observed['views']['main']
            view.nav['capture'].invoke()
            self.assertIn('山月', view.role_box.get())
            with patch('tkinter.messagebox.askyesno', side_effect=[False, True]) as confirm:
                view.buttons['start'].invoke()
                self.assertFalse(recorder.active)
                self.assertIn('山月', confirm.call_args.args[1])
                view.buttons['start'].invoke()
            self.assertTrue(view.role_box.instate(['disabled']))
            self.assertTrue(view.buttons['role-add'].instate(['disabled']))
            wait(lambda: recorder.active and view.buttons['start'].instate(['disabled'])
                 and view.space_warning.get(), report)
        def report():
            view = observed['views']['main']
            self.assertIn('80%', view.space_warning.get())
            for category in ('待传', '已回传保留', '预览', '数据库', '诊断', '导出', '不含目录外'):
                self.assertIn(category, view.space_status.get())
            self.assertTrue(view.device_box.instate(['disabled']))
            self.assertTrue(view.buttons['calibrate-screen'].instate(['!disabled']))
            view.buttons['calibrate-screen'].invoke()
            view.buttons['go-replay'].invoke()
            wait(lambda: bool(observed['views']['panel'].sessions), export_report)
        def export_report():
            view = observed['views']['main']
            view.nav['transfer'].invoke()
            self.assertTrue(view.buttons['report-export'].instate(['!disabled']))
            view.buttons['report-export'].invoke()
            wait(lambda: report_zip.exists(), stop)
        def stop():
            view = observed['views']['main']
            self.assertTrue(view.buttons['stop-top'].instate(['!disabled']))
            view.buttons['stop-top'].invoke()
            wait(lambda: bool(view.session_box['values']), export_capture)
        def export_capture():
            view = observed['views']['main']
            self.assertTrue(view.role_box.instate(['readonly']))
            self.assertIn('山月', view.session_box.get())
            view.buttons['capture-export'].invoke()
            wait(lambda: capture_zip.exists(), close)
        self.root.after(20, begin)
        self.root.after(18000, lambda: fail(AssertionError('GUI lifecycle watchdog')))
        try:
            with patch.object(gui.tk, 'Tk', return_value=self.root), \
                 patch.object(gui, 'CollectorView', side_effect=make_view), \
                 patch('wangchuan_collector.replay_gui.ReplayPanel', side_effect=make_panel), \
                 patch.object(gui, 'HttpTransport', Transport), \
                 patch('tkinter.filedialog.asksaveasfilename', side_effect=choose):
                gui.run_gui(store, Adb(), recorder, Sync(), {}, replay=replay, replay_server=server, keyframes=True)
            self.assertFalse(observed['errors'], observed['errors'])
            self.assertEqual(observed['pair_codes'], ['000042'])
            self.assertEqual(observed['calibration_count'], 2)
            self.assertTrue(observed['workers'])
            self.assertNotIn(main_thread, observed['workers'])
            self.assertFalse(replay.thread.is_alive())
            with zipfile.ZipFile(report_zip) as archive:
                self.assertIn('report.html', archive.namelist())
                self.assertIn('analysis-context.json', archive.namelist())
            with zipfile.ZipFile(capture_zip) as archive:
                self.assertIn('manifest.json', archive.namelist())
                self.assertNotIn('report.html', archive.namelist())
                self.assertNotIn('config.json', archive.namelist())
            self.assertEqual(replay.report(recorder.session_id)['session_state'], 'stopped')
        finally:
            replay.stop()
            if replay.thread: replay.thread.join()
            server.stop()
            replay_store.close()
            store.close()


if __name__ == '__main__':
    unittest.main()
