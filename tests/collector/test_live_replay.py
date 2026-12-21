"""Offline synthetic hands. Real recorder, PNG decoding, ranking and native Tk paint."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import gc
from io import BytesIO
import json
from math import ceil
from pathlib import Path
import sys
import tempfile
import threading
from time import monotonic, sleep
import tkinter as tk
import unittest

from PIL import ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_live_vision import frame
from wangchuan_collector.gui_layout import ScrollPage, setup_style
from wangchuan_collector.keyframes import KeyframeRecorder
from wangchuan_collector.live_vision import calibrate
from wangchuan_collector.store import Store
from wangchuan_research.coach import Coach
from wangchuan_research.trial_gui import TrialPanel
from wangchuan_research.versions import VersionBook
from wangchuan_research.workspace import ResearchWorkspace


class ReplayDevice:
    """Only the external device is replaced. Release a new game at the hand marker."""
    def __init__(self, image, missed):
        self.start = threading.Event()
        self.confirm = threading.Event()
        self.frames = 0
        self.first = self.encode(image)
        self.next = self.encode(frame('')) if missed else self.first

    @staticmethod
    def encode(image):
        data = BytesIO()
        image.save(data, 'PNG')
        return data.getvalue()

    def screenshot(self, device):
        self.start.wait(5)
        if not self.frames:
            self.next_frame_at = monotonic() + .2
        elif self.frames == 1:
            # A subscription wakeup can trigger two reads almost simultaneously.
            self.confirm.wait(5)
            sleep(max(0, self.next_frame_at - monotonic()))
        self.frames += 1
        return self.first if self.frames == 1 else self.next


def report(rows):
    def latency(key):
        values = sorted(r[key] for r in rows if key in r)
        if not values:
            return dict(n=0)
        return dict(n=len(values), p50=values[ceil(.50 * len(values)) - 1],
                    p95=values[ceil(.95 * len(values)) - 1])

    counts = Counter(r['result'] for r in rows)
    print('T2 synthetic offline', json.dumps(dict(
        platform=sys.platform, hands=len(rows), counts=counts, coverage=counts['ranked'] / len(rows),
        within_budget=sum(r.get('on_time', False) for r in rows if r['result'] == 'ranked'),
        terminal_ms=latency('terminal_ms'), recognized_ms=latency('recognized_ms'),
        local_ms=latency('local_ms'), first_paint_ms=latency('first_paint_ms'))), flush=True)


class LiveReplayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry('720x560')
        setup_style(root)
        self.errors = []
        root.report_callback_exception = lambda *args: self.errors.append(args[1])
        self.workspace = ResearchWorkspace(tmp.name)
        self.addCleanup(self.workspace.close)
        store = Store(Path(tmp.name) / 'collector')
        self.addCleanup(store.close)
        self.store = store
        image = frame('')
        draw = ImageDraw.Draw(image)
        draw.line((632, 35, 632, 51), fill='white', width=2)
        draw.rectangle((639, 35, 648, 51), outline='white', width=2)
        calibrate(self.workspace.directory / 'live-vision.json', image, remaining=10,
                  our=['李白'], opponent=['杜甫'], left_ban='刘邦', right_ban='刘禹锡',
                  left_applies_to='opponent')
        self.image = image

    def play_game(self, row):
        # Each fixture is hand 2 in a separate match. A panel restart in the
        # same match must retain the original deadline and reject duplicates.
        page = ScrollPage(self.root)
        page.pack(fill='both', expand=True)
        recorder = KeyframeRecorder(self.store, None)
        with ThreadPoolExecutor(max_workers=2) as jobs:
            trial = TrialPanel(page.body, self.workspace, lambda _, work: jobs.submit(work),
                               lambda _: None, recorder=recorder)
            try:
                trial.switch_role(dict(role_id='one', server='国服'), collector_id=self.store.collector_id)
                trial.tabs.select(3)
                trial.live.pool.set('李白、刘禹锡、刘邦')
                self.root.update()
                self.replay(row, trial, recorder)
            finally:
                trial.close()
                page.destroy()

    def replay(self, row, trial, recorder):
        panel = trial.live
        expected = row['expected']
        device = recorder.adb = ReplayDevice(self.image, expected == 'unrecognized')
        recorder.start('synthetic')
        try:
            panel.start.invoke()
            self.assertTrue(panel.start.instate(['disabled']), panel.status.get())
            start = monotonic()
            device.start.set()
            # A generous watchdog catches stalls. Report the tighter product budgets separately.
            while monotonic() - start < 5:
                self.root.update()
                if self.errors:
                    raise self.errors[0]
                if '等待下一帧' in panel.status.get():
                    device.confirm.set()
                if panel.headline.get() or '白色倒计时' in panel.status.get():
                    break
                sleep(.005)
            else:
                row.update(result='timeout', terminal_ms=round((monotonic() - start) * 1000, 1))
                self.fail(panel.status.get())

            elapsed = round((monotonic() - start) * 1000, 1)
            row.update(terminal_ms=elapsed, frames=device.frames)
            self.assertTrue(panel.title.winfo_viewable())
            self.assertTrue(device.confirm.is_set(), panel.status.get())
            self.assertGreaterEqual(device.frames, 2)
            if expected == 'unrecognized':
                self.assertIn('白色倒计时', panel.status.get())
                self.assertFalse(panel.headline.get() or panel.summary.get())
                self.assertTrue(panel.send.instate(['disabled']))
            else:
                record, = panel.engine.metrics()
                self.assertEqual(record['local'], expected, panel.summary.get())
                self.assertEqual(record['remote'], 'offline')
                self.assertIn('第 2 手', panel.mode.get())
                self.assertIn('我方已锁定 李白', panel.observation.get())
                self.assertIn('对方已锁定 杜甫', panel.observation.get())
                self.assertIn('我方禁选 刘禹锡', panel.observation.get())
                self.assertIn('对方禁选 刘邦', panel.observation.get())
                # Engine offsets start at the countdown estimate. Use only their difference
                # and anchor both stages to the external marker and visible Tk update.
                local = round(record['local_ms'] - record['recognized_ms'], 1)
                recognized = round(elapsed - local, 1)
                row.update(first_paint_ms=elapsed, recognized_ms=recognized, local_ms=local,
                           on_time=recognized <= 1000 and local <= 500 and elapsed <= 1500)
                if expected == 'ranked':
                    self.assertEqual(panel.headline.get(), '刘邦')
                    self.assertIn('1 胜', panel.summary.get())
                    self.assertNotIn('刘禹锡', panel.summary.get())
                    self.assertNotIn('李白', panel.summary.get())
                    trial.switch_role(dict(role_id='two', server='二区'), collector_id=self.store.collector_id)
                    self.assertFalse(panel.headline.get() or panel.summary.get() or panel.observation.get())
                    self.assertTrue(panel.send.instate(['disabled']))
                    self.assertFalse(panel.pool.get())
                else:
                    self.assertEqual(panel.headline.get(), '暂无排序')
                    self.assertIn('暂停比较' if expected == 'blocked' else '同版证据不足', panel.summary.get())
            row['result'] = expected
        finally:
            panel.stop()
            recorder.stop()
            device.start.set()
            device.confirm.set()
            recorder.thread.join(3)
            self.assertFalse(recorder.active)

    def add_win(self):
        def confirmed(value):
            return dict(status='confirmed', value=value)

        fields = dict(mode=confirmed('target'), result=confirmed('win'))
        for side, names in [('left', ['李白', '刘邦', '王昭君', '武则天', '勾践']),
                            ('right', ['杜甫', '苏轼', '嬴政', '韩非', '项羽'])]:
            fields['lineup_' + side] = confirmed([dict(name=n, status='manual') for n in names])
            fields['pick_' + side] = confirmed([dict(name=name, pick_no=i, order_status='confirmed')
                                                  for i, name in enumerate(names, 1)])
            fields['ban_' + side] = confirmed([])
        when = '2025-10-01T12:00:00+08:00'
        row = dict(batch_id='test', match_id='win', revision=1, fields=fields, our_screen_side='left',
                   collector_id=self.store.collector_id, role_id='one', draft_mode='five_of_five',
                   observed_interval=dict(first_captured_at=when, last_captured_at=when))
        self.workspace.cases.import_records(dict(kind='match-records', schema_version=1, batch_id='test',
                                                revision=1, records=[row]), 'a' * 64)
        case, = self.workspace.cases.list_cases()
        Coach(self.workspace).confirm_case(case['case_id'], expected_revision=1)

    def test_timed_replay(self):
        self.add_win()
        rows = []
        book = VersionBook(self.workspace.directory)
        for game, expected in enumerate(['blocked'] + ['ranked'] * 9 + ['unrecognized', 'unsupported'], 1):
            with self.subTest(game=game, expected=expected):
                if game == 2:
                    book.confirm('国服', 'target', '2025-09-30T00:00:00+08:00', '合成测试')
                if expected == 'unsupported':
                    book.confirm('国服', 'target', '2025-10-02T00:00:00+08:00', '旧胜局不再适用')
                row = dict(game=game, hand=2, expected=expected, result='failed')
                rows.append(row)
                try:
                    self.play_game(row)
                finally:
                    gc.collect()  # Dispose Tk references on the UI thread.
                    print('T2 hand', json.dumps(row), flush=True)
        report(rows)


if __name__ == '__main__':
    unittest.main()
