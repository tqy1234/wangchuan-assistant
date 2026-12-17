"""Tk owns drawing and consent. Workers never touch widgets or wait on the recorder."""
from __future__ import annotations

from queue import Empty, Queue
import re
from functools import lru_cache
from math import isfinite
from threading import Lock
import json
import tkinter as tk
from tkinter import ttk
from uuid import uuid4

from .live import LiveEngine
from .trial_gui import _row, _label, _text, _put
from .coach import character_ids


class LivePanel:
    def __init__(self, page, coach, job, draft_inputs, recorder, clock):
        self.page, self.job, self.clock = page, job, clock
        self.coach = coach
        self.profile = coach.workspace.directory / 'live-vision.json'
        self.feed = self.engine = None
        self.busy = False
        self.next_check = 0.
        self.last_frame = None
        self.draft_inputs, self.recorder = draft_inputs, recorder
        self.events = Queue()
        self.replies = Queue()
        self.sent = self.can_explain = False
        self.observation = tk.StringVar(page)
        self.explanation = tk.StringVar(page)
        self.generation = 0
        # Stopping the panel cancels the engine, not the game's current hand.
        self.hand_lock = Lock()
        self.hands = {}
        self.simulation_end = self.simulation_sent_until = 0.
        self.pending = None
        self.token = self.overlay = None
        self.mode = tk.StringVar(page, '手工模拟 · 使用「手工 BP」当前输入')
        self.status = tk.StringVar(page, '默认离线。模拟只演示当前假设，不读取游戏。')
        self.headline, self.summary, self.diagnostics, self.countdown = [tk.StringVar(page) for _ in range(4)]
        self.pinned = tk.BooleanVar(page)
        row = _row(page)
        self.simulate = ttk.Button(row, text='模拟下一手', command=self._simulate, style='Primary.TButton')
        self.simulate.pack(side='left')
        self.start = ttk.Button(row, text='实战读屏', command=self._start)
        self.start.pack(side='left', padx=5)
        ttk.Button(row, text='停止', command=lambda: self.stop('已停止提示，采集不受影响。')).pack(side='left')
        self.pin = ttk.Checkbutton(row, text='置顶提示', variable=self.pinned, command=self._pin)
        self.pin.pack(side='right')
        self._card(page)
        row = _row(page)
        _label(row, '实战区服')
        self.server = tk.StringVar(page, '国服')
        ttk.Entry(row, textvariable=self.server, width=7).pack(side='left')
        _label(row, '  确认可用池')
        self.pool = tk.StringVar(page)
        ttk.Entry(row, textvariable=self.pool, width=12).pack(side='left', fill='x', expand=True)
        for var in (self.pool, self.server):
            var.trace_add('write', lambda *_: self.stop())
        row = _row(page)
        ttk.Button(row, text='本机校准', command=self._calibrate).pack(side='left')
        ttk.Label(row, style='Note.TLabel', wraplength=380,
                  text='先开始采集，再校准左侧我方，按顿号填写可用池。每局重新开启实战读屏，切页停止。').pack(side='left', padx=8)
        ttk.Separator(page).pack(fill='x', pady=6)
        row = _row(page)
        _label(row, '可选短解释 · 每手前 4 秒内一次')
        self.send = ttk.Button(row, text='确认发送本手', state='disabled', command=self._send)
        self.send.pack(side='right')
        self.endpoint, self.model, self.key = [tk.StringVar(page) for _ in range(3)]
        row = _row(page)
        _label(row, 'API 地址（含 /v1）')
        ttk.Entry(row, textvariable=self.endpoint, width=16).pack(side='left', fill='x', expand=True)
        row = _row(page)
        _label(row, '模型')
        ttk.Entry(row, textvariable=self.model, width=12).pack(side='left', fill='x', expand=True)
        _label(row, '  本次密钥')
        ttk.Entry(row, textvariable=self.key, width=12, show='•', exportselection=False).pack(
            side='left', fill='x', expand=True)
        _label(_row(page), '待发送 JSON · 首项、可见阵容和禁用。无截图、无历史，不自动发送。')
        self.payload = _text(page, 3)
        ttk.Label(page, textvariable=self.diagnostics, style='Note.TLabel', wraplength=500).pack(anchor='w')
        self.timer = page.after(35, self._poll)

    def _card(self, parent):
        row = _row(parent)
        ttk.Label(row, textvariable=self.mode, style='Section.TLabel').pack(side='left')
        ttk.Label(row, textvariable=self.countdown, style='Section.TLabel', foreground='#344cb4').pack(side='right')
        for var, style in ((self.headline, 'Brand.TLabel'), (self.observation, 'Note.TLabel'),
                           (self.summary, 'Paper.TLabel'), (self.explanation, 'Paper.TLabel'),
                           (self.status, 'Note.TLabel')):
            label = ttk.Label(parent, textvariable=var, style=style, wraplength=480, justify='left')
            label.pack(anchor='w', fill='x', pady=2)
            if var is self.headline and parent == self.page:
                self.title = label

    def _pin(self):
        if self.overlay:
            self.overlay.destroy()
            self.overlay = None
        if self.pinned.get():
            window = self.overlay = tk.Toplevel(self.page)
            window.title('金戈 · 只读提示')
            window.attributes('-topmost', True)
            window.protocol('WM_DELETE_WINDOW', self.pin.invoke)
            body = ttk.Frame(window, style='Paper.TFrame', padding=12)
            body.pack(fill='both', expand=True)
            self._card(body)

    def _calibrate(self):
        from wangchuan_collector.live_vision import open_calibration
        self.stop()
        open_calibration(self.page, self.profile)

    def _begin(self, mode):
        self.engine = LiveEngine(self.coach, clock=self.clock)
        self.mode.set(mode)
        self.simulate.state(['disabled'])
        self.start.state(['disabled'])
        self.diagnostics.set('')
        self.next_check = self.clock() + .3

    def _simulate(self):
        fields = self.draft_inputs()
        self._begin('虚构示例 · 手工模拟' if fields['demo'] else '个人输入 · 手工模拟')
        self.status.set('核对同版证据…')
        engine, start = self.engine, self.clock()
        if start >= self.simulation_end:
            self.simulation_end = start + 10
        budget = self.simulation_end - start

        def simulate():
            token = engine.observe('simulation', budget, fields, observed_at=start)
            return token, None, '请核对行动方及选人阶段。'

        self._work(simulate)

    def _start(self):
        server = self.server.get().strip()
        pool = self.pool.get().strip()
        if not server or not pool:
            self.status.set('请先填写实战区服及已确认的可用池。')
            return
        if not self.recorder or not self.recorder.active:
            self.status.set('请先在「采集」页选择设备并开始采集。')
            return
        names = re.split(r'[,，、\s]+', pool)
        if len(set(names)) != len(names):
            self.status.set('可用池须填写不重复、能唯一匹配目录的名士全名。')
            return
        profile = self.profile

        @lru_cache(maxsize=1)
        def load_reader():
            from wangchuan_collector.live_vision import LiveVision
            if not all(n in character_ids() for n in names):
                raise ValueError('可用池须填写能唯一匹配目录的名士全名。')
            return LiveVision(profile)

        self.reader = load_reader
        self._begin('实战读屏 · 我方左侧')
        self.scope = dict(server=server, pool=names, side='left', demo=False)
        self.feed = self.recorder.subscribe_live()
        self.status.set('等待采集画面。未识别时请补充本机校准。')

    def _read(self):
        if not self.recorder.active:
            self.stop('采集已停止')
            return
        if self.token and self.last_frame is not None and self.clock() - self.last_frame > 1:
            self._clear('画面超过 1 秒未更新，暂停提示。')
        if self.busy:
            return
        try:
            raw, captured = self.feed.get_nowait()
        except Empty:
            return
        if (raw is None or type(captured) not in (int, float) or not isfinite(captured)
                or not 0 <= self.clock() - captured <= 1):
            self._clear('画面中断或过旧，等待新的采集画面。')
            return
        self.last_frame = captured
        engine, scope, generation = self.engine, self.scope, self.generation
        load_reader, previous = self.reader, self.token

        def recognize():
            try:
                reader = load_reader()
            except ValueError as exc:
                return None, None, str(exc)
            obs = reader.observe(raw, captured)
            reason = obs['reason']
            if obs['hand'] and obs['remaining']:
                with self.hand_lock:
                    if generation != self.generation:
                        return None, None, ''
                    hand = obs['hand']
                    previous_run = self.hands.get(hand)
                    if not previous_run or captured >= previous_run[0]:
                        self.hands[hand] = (captured + obs['remaining'], generation)
                    elif previous_run[1] != generation:
                        return None, None, '本手已识别，避免重复计时或发送，请等下一手。'
            if not obs['ready'] or obs['actor'] != 'our' or not obs['hand'] or not obs['remaining']:
                engine.cancel(reason)
                return None, None, reason + ' · 未推荐。缺少模板时请补充本机校准。'
            if any(name not in character_ids() for k in ('our', 'opponent', 'ban_our', 'ban_opponent')
                   for name in obs[k]):
                engine.miss(str(obs['hand']), '名士身份待核')
                return None, None, '名士身份待核，请用目录全名重新校准。'
            fields = dict(**scope, actor='our', stage='pick', our=obs['our'], opponent=obs['opponent'],
                          banned_our=obs['ban_our'], banned_opponent=obs['ban_opponent'])
            token = engine.observe(str(obs['hand']), obs['safe_remaining'], fields, observed_at=captured)
            if token and token == previous and not engine.check(token):
                return None, None, '版本或依据变更'
            return token, obs, f"我方第 {obs['hand']} 手已结束或局面有变。"

        self._work(recognize)

    def _work(self, task, *, painting=False):
        generation, events = self.generation, self.events
        self.busy = True

        def work():
            try:
                result = task()
            except Exception:
                result = None, None, '无法核实本手，请检查输入和本机校准。'
            events.put((generation, painting, result))

        self.job('live-' + uuid4().hex, work)

    def _poll(self):
        while True:
            try:
                generation, painting, (token, data, message) = self.events.get_nowait()
            except Empty:
                break
            if generation != self.generation:
                continue
            self.busy = False
            if self.feed and (not self.recorder.active or self.last_frame is None
                              or self.clock() - self.last_frame > 1):
                self._clear('采集画面失效，暂停提示。')
            elif not token:
                self._clear(message)
            elif painting:
                # A newer frame takes priority. Revalidate after its recognition.
                if not self.feed or self.feed.empty():
                    self.pending = None
                    if token == self.token:
                        self._receive(token, data)
                    else:
                        self.token = token
                        self._draw(data)
            elif token != self.token:
                if self.token:
                    self._clear('已换手，核对本手依据。', cancel=False)
                self.pending = token, data
        if self.feed:
            self._read()
        self._verify_pending()
        if self.token:
            token, engine = self.token, self.engine
            tick = engine.tick(token)
            if not tick:
                self._clear('本手已结束或依据已变化', cancel=False)
            else:
                remaining, record = tick
                self.countdown.set(f"余 {remaining:.1f} 秒")
                self._report(remaining, record)
                if not self.busy and self.clock() >= self.next_check:
                    self.next_check = self.clock() + .3
                    self._work(lambda: (token if engine.check(token) else None, None, '依据变更或本手已结束'))
        self.timer = self.page.after(35, self._poll)

    def _report(self, remaining, record):
        entries = [('识别', 'recognized_ms'), ('首屏', 'local_ms'), ('响应', 'response_ms'),
                   ('核验', 'validated_ms'), ('解释上屏', 'explanation_ms')]
        self.diagnostics.set('　'.join(f'{name} {record[key]:.0f} ms' for name, key in entries
                                      if record[key] is not None))
        if remaining <= 6:
            if self.key.get():
                self.key.set('')
            if not self.explanation.get():
                self.status.set(record['reason'] or '短解释窗口已关闭，仅保留本地结果。')
        elif record['reason']:
            self.status.set(record['reason'])
        allowed = (self.can_explain and not self.sent and remaining > 6
                   and not (self.feed and (self.busy or not self.feed.empty()))
                   and self.endpoint.get().strip() and self.model.get().strip())
        self.send.state(['!disabled' if allowed else 'disabled'])

    def _send(self):
        token, engine = self.token, self.engine
        tick = engine.tick(token)
        if self.sent or not tick or tick[0] <= 6 or (self.feed and (self.busy or not self.feed.empty())):
            self.key.set('')
            self.send.state(['disabled'])
            return
        self.sent = True
        if not self.feed:
            self.simulation_sent_until = self.simulation_end
        self.send.state(['disabled'])
        endpoint, model, key = self.endpoint.get().strip(), self.model.get().strip(), self.key.get()
        self.key.set('')
        self.status.set('等待短解释 · 本地排序已固定。')
        replies = self.replies

        def request():
            if engine.explain(token, consent=True, endpoint=endpoint, model=model, api_key=key):
                replies.put(token)

        self.job('explain-' + token, request)

    def _verify_pending(self):
        if self.busy:
            return
        while True:
            try:
                reply = self.replies.get_nowait()
            except Empty:
                break
            if reply == self.token and not self.pending:
                self.pending = reply, None
        if not self.pending:
            return
        token, observation = self.pending
        engine = self.engine

        def verify():
            view = engine.view(token)
            if view and observation:
                view['observation'] = observation
            return token if view else None, view, '版本或依据已变化，本手暂停提示。'

        self._work(verify, painting=True)

    def _receive(self, token, view):
        tick = self.engine.tick(token)
        if not tick or tick[0] <= 6 or not view['explanation'] or not self.title.winfo_viewable():
            return
        self.explanation.set(view['explanation'])
        self.page.update_idletasks()
        if self.engine.displayed(token, explanation=True):
            self.status.set('短解释已核验 · 保留本地顺序。')
        else:
            self.explanation.set('')

    def _draw(self, view):
        if not self.engine.tick(self.token):
            self._clear('本手已结束')
            return
        if self.sent or self.can_explain:
            self.key.set('')
        self.sent = not self.feed and self.clock() < self.simulation_sent_until
        if self.feed:
            obs = view['observation']
            self.mode.set(f"实战读屏 · 我方左侧 · 第 {obs['hand']} 手")
            labels = (('our', '我方已锁定'), ('opponent', '对方已锁定'),
                      ('ban_our', '我方禁选'), ('ban_opponent', '对方禁选'))
            self.observation.set('　'.join(title + ' ' + ('、'.join(obs[key]) or '无')
                                          for key, title in labels))
        self.can_explain = bool(view['context'])
        self.explanation.set('')
        _put(self.payload, json.dumps(view['context'], ensure_ascii=False, indent=2) if self.can_explain else '')
        self.headline.set('　'.join(view['candidates']) or '暂无排序')
        self.summary.set(view['summary'])
        self.status.set('离线 · 仅供参考，由你操作。')
        self.page.update_idletasks()
        self.page.master.configure(height=self.page.winfo_reqheight())
        self.page.update_idletasks()
        if not self.title.winfo_viewable() or not self.engine.displayed(self.token):
            self._clear('本手已结束或提示不可见')

    def _clear(self, message, *, cancel=True):
        self.pending = None
        if cancel and self.engine:
            self.engine.cancel(message)
        if self.token or not self.feed:
            self.key.set('')
            _put(self.payload, '')
        self.sent = self.can_explain = False
        self.explanation.set('')
        self.token = None
        if self.feed:
            self.mode.set('实战读屏 · 我方左侧')
        for var in (self.headline, self.summary, self.countdown, self.observation):
            var.set('')
        if not self.feed:
            self.simulate.state(['!disabled'])
            self.start.state(['!disabled'])
        self.send.state(['disabled'])
        self.status.set(message)

    def stop(self, message=''):
        self.generation += 1
        self.busy = False
        if self.feed:
            self.recorder.unsubscribe_live()
            self.feed = self.last_frame = None
        self._clear(message or '默认离线。模拟沿用「手工 BP」的当前输入，按当前版本计算。')
        self.mode.set('金戈 · 等待开始')
        if not message and self.overlay:
            self.pin.invoke()

    def close(self):
        self.stop()
        self.page.after_cancel(self.timer)
