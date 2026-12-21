"""Native BP trial. Worker results may only update the preview that requested them."""
from __future__ import annotations

import json
import re
from time import monotonic
from queue import Empty, Queue
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from .coach import Coach, CoachError
from .versions_gui import VersionPanel
from .episodes_gui import EpisodePanel


def _row(parent):
    frame = ttk.Frame(parent, style='Paper.TFrame')
    frame.pack(fill='x', pady=3)
    return frame


def _label(parent, text):
    ttk.Label(parent, text=text, style='Paper.TLabel').pack(side='left', padx=(0, 6))


def _select(parent, variable, values, width=6):
    box = ttk.Combobox(parent, textvariable=variable, values=values, width=width, state='readonly')
    box.pack(side='left', padx=(0, 8))
    return box


def _text(parent, height):
    area = ScrolledText(parent, height=height, width=30, wrap='char', relief='flat', padx=10, pady=8,
                        foreground='#18273f', background='#f4f7fc', font='TkTextFont',
                        state='disabled', exportselection=False, spacing3=4)
    area.pack(fill='both', expand=True)
    return area


def _put(area, value):
    area.configure(state='normal')
    area.delete('1.0', 'end')
    area.insert('1.0', value)
    area.yview_moveto(0)
    area.configure(state='disabled')


class TrialPanel:
    def __init__(self, parent, workspace, job, navigate, *, recorder=None, clock=monotonic):
        self.parent, self.workspace, self.job = parent, workspace, job
        self.coach = Coach(workspace)
        self.queue = Queue()
        self.serial = 0
        self.visible = True
        self.online_ticket = None
        self.closed = False
        self.preview = None
        self.pending_clip = None
        self.status = tk.StringVar(parent)
        self.clip_status = tk.StringVar(parent)
        self.history = tk.BooleanVar(parent)
        self.score = tk.StringVar(parent)
        self.outcome = tk.StringVar(parent, '胜')
        self.applied_outcome = '胜'
        self.tabs = ttk.Notebook(parent)
        self.tabs.pack(fill='x')
        self.review, self.draft, info = [ttk.Frame(self.tabs, padding=10, style='Paper.TFrame') for _ in range(3)]
        for page, title in zip((self.review, self.draft, info), ('同版本复盘', '手工 BP', '版本情报')):
            self.tabs.add(page, text=title)
            page.bind('<Configure>', self._resize)
        self.versions = VersionPanel(info, workspace.directory, self.invalidate)
        self.server = tk.StringVar(parent, '国服')
        self.mine = tk.BooleanVar(parent)
        self.sandbox = tk.BooleanVar(parent, True)
        self.cases = []
        self._review_inputs(navigate)
        self._draft_inputs()
        from .live_gui import LivePanel
        live = ttk.Frame(self.tabs, padding=10, style='Paper.TFrame')
        self.tabs.add(live, text='10 秒 BP')
        live.bind('<Configure>', self._resize)
        self.live = LivePanel(live, self.coach, job, self.draft_inputs, recorder, clock)
        self.tabs.bind('<<NotebookTabChanged>>', self._page)
        self.active = 0
        self.body = ttk.Frame(parent, style='Paper.TFrame', padding=(12, 8))
        self.body.pack(fill='x')
        row = _row(self.body)
        ttk.Checkbutton(row, text='发送时带上相似局（最多 3 局）', variable=self.history).pack(side='left')
        self.refresh = ttk.Button(row, text='更新预览', command=self._preview, style='Primary.TButton')
        self.refresh.pack(side='right')
        ttk.Label(self.body, textvariable=self.score, style='Section.TLabel',
                  foreground='#16717b', wraplength=500).pack(anchor='w', pady=5)
        self.details = ttk.Notebook(self.body)
        self.details.pack(fill='x')
        evidence, context = ttk.Frame(self.details), ttk.Frame(self.details)
        self.details.add(evidence, text='本地对照与依据')
        self.details.add(context, text='待发送 JSON')
        self.summary, self.payload = _text(evidence, 10), _text(context, 10)
        ttk.Label(self.body, textvariable=self.status, style='Note.TLabel',
                  wraplength=490).pack(anchor='w', pady=6)
        ttk.Label(self.body, textvariable=self.clip_status, style='Note.TLabel',
                  wraplength=490).pack(anchor='w', pady=2)
        self.endpoint, self.model, self.key = [tk.StringVar(parent) for _ in range(3)]
        _label(_row(self.body), '全部留空可离线查看。远程请用 HTTPS，本机可用 HTTP。')
        row = _row(self.body)
        _label(row, 'API 地址（含 /v1）')
        ttk.Entry(row, textvariable=self.endpoint, width=20).pack(side='left', fill='x', expand=True)
        row = _row(self.body)
        _label(row, '模型')
        ttk.Entry(row, textvariable=self.model, width=10).pack(side='left', fill='x', expand=True, padx=(0, 8))
        _label(row, '本次密钥')
        ttk.Entry(row, textvariable=self.key, show='•', width=10, exportselection=False).pack(
            side='left', fill='x', expand=True)
        self.send = ttk.Button(self.body, text='离线查看', state='disabled', command=self._run)
        self.send.pack(anchor='e', pady=5)
        for var in (self.endpoint, self.model, self.key):
            var.trace_add('write', self._action)
        self.output = _text(self.body, 5)
        self.episode_host = ttk.Frame(self.body, style='Paper.TFrame')
        self.episodes = EpisodePanel(self.episode_host, workspace, job)
        self.history.trace_add('write', self.invalidate)
        self.outcome.trace_add('write', self.invalidate)
        self.timer = parent.after(50, self._poll)
        self._preview()

    def switch_role(self, role, *, collector_id=None):
        """Invalidate pending jobs as well as already displayed private inputs."""
        self.invalidate()
        if hasattr(self.workspace, 'set_active_role'):
            self.workspace.set_active_role(role['role_id'], collector_id=collector_id)
        self.pending_clip = None
        self.clip_status.set('')
        self.cases = []
        self.case.configure(values=())
        self.case.set('')
        self.history.set(False)
        self.pool_key = ('role-pool:' + json.dumps([collector_id, role['role_id']])
                         if collector_id and role['role_id'] else None)
        self.saved_pool = self.workspace._setting(self.pool_key, []) if self.pool_key else []
        self.live.pool.set('、'.join(self.saved_pool))
        self.live.server.set(role['server'])
        self.server.set(role['server'])
        self.side.set('左侧')
        self.actor.set('我方')
        self.stage.set('选人')
        self._fill()
        self.status.set('已切换游戏角色，请重新核对区服、可用名士和当前局面。')

    def open_clip(self, entry):
        self.pending_clip = dict(entry)
        self.mine.set(True)
        self.clip_status.set(
            f"待分析片段 {entry.get('session_id', '')[:8]} · {entry.get('frame_count', 0)} 帧。请先选择并核对对应案例。")
        self._source()

    def _review_inputs(self, navigate):
        row = _row(self.review)
        for value, text in ((False, '虚构示例'), (True, '我的案例')):
            button = ttk.Radiobutton(row, text=text, variable=self.mine, value=value, command=self._source)
            button.pack(side='left', padx=5)
            if value:
                self.personal = button
        self.edit = ttk.Button(row, text='导入与审核', command=lambda: navigate('knowledge'))
        self.edit.pack(side='right')
        self.demo_row = _row(self.review)
        _label(self.demo_row, '本局结果')
        _select(self.demo_row, self.outcome, ('胜', '负', '未知'))
        self.revise = ttk.Button(self.demo_row, text='修订示例并重算', command=self._preview)
        self.revise.pack(side='left')
        self.real = ttk.Frame(self.review, style='Paper.TFrame')
        row = _row(self.real)
        _label(row, '区服')
        ttk.Entry(row, textvariable=self.server, width=8).pack(side='left')
        self.case = ttk.Combobox(row, state='readonly', width=15)
        self.case.pack(side='left', fill='x', expand=True, padx=6)
        self.case.bind('<<ComboboxSelected>>', lambda _: self._preview())
        ttk.Button(row, text='刷新列表', command=self._source).pack(side='left')
        self.interval = tk.StringVar(self.review)
        ttk.Label(self.real, textvariable=self.interval, style='Note.TLabel', wraplength=480).pack(anchor='w')
        self.confirm = ttk.Button(self.real, text='确认区服、局界与时间，按已审姓名匹配唯一名士 ID',
                                  state='disabled', command=self._confirm)
        self.confirm.pack(anchor='w', pady=3)

    def _draft_inputs(self):
        row = _row(self.draft)
        ttk.Checkbutton(row, text='虚构示例', variable=self.sandbox).pack(side='left')
        _label(row, '金戈 · 我方')
        self.side = tk.StringVar(row, '左侧')
        self.actor = tk.StringVar(row, '我方')
        self.stage = tk.StringVar(row, '选人')
        _select(row, self.side, ('左侧', '右侧'))
        _label(row, '行动方')
        _select(row, self.actor, ('我方', '对方'))
        _select(row, self.stage, ('选人', '禁用', '待核'))
        row = _row(self.draft)
        _label(row, '区服')
        self.scope = ttk.Entry(row, textvariable=self.server, width=8)
        self.scope.pack(side='left')
        _label(row, '  决策时间（空为当前，例 2026-12-08T11:00+08:00）')
        self.when = tk.StringVar(row)
        ttk.Entry(row, textvariable=self.when, width=10).pack(side='left', fill='x', expand=True)
        _label(_row(self.draft), '手工假设 · 仅填名士，以顿号分隔。预览前请核对行动方、阶段和可用池。')
        self.fields = {}
        for pair in ((('pool', '确认可用'), ('replies', '假设回应')),
                     (('our', '我方已选'), ('opponent', '对方已选')),
                     (('banned_our', '我方禁选'), ('banned_opponent', '对方禁选')),
                     (('unavailable', '不可用'), ('unknown', '可用待核'))):
            row = _row(self.draft)
            for key, label in pair:
                _label(row, label)
                var = self.fields[key] = tk.StringVar(row)
                ttk.Entry(row, textvariable=var, width=12).pack(side='left', fill='x', expand=True, padx=(0, 5))
        self.pool_key, self.saved_pool = None, []
        row = _row(self.draft)
        self.save_pool = ttk.Button(row, command=self._save_pool)
        self.save_pool.pack(side='left')
        self.pool_note = tk.StringVar(row)
        ttk.Label(row, textvariable=self.pool_note, style='Note.TLabel', wraplength=310).pack(side='left', padx=6)
        self._fill()
        for var in (*self.fields.values(), self.side, self.actor, self.stage, self.when, self.server):
            var.trace_add('write', self.invalidate)
        self.sandbox.trace_add('write', self._fill)

    def practice_pool(self):
        return list(self.saved_pool) if self.sandbox.get() else self.draft_inputs()['pool']

    def _save_pool(self):
        if self.sandbox.get() or not self.pool_key:
            return
        names = self.draft_inputs()['pool']
        if not names or len(names) > 250 or len(set(names)) != len(names):
            self.pool_note.set('请填写 1 至 250 个不重复的名士。')
            return
        from .coach import character_ids
        catalog = character_ids()
        if any(name.split('@')[0] not in catalog or name.endswith('@') or name.count('@') > 1
               or len(name) > 50 for name in names):
            self.pool_note.set('请核对名士全名，变体可写作「李白@乙」。')
            return
        self.workspace._set(self.pool_key, names)
        self.saved_pool = names
        self.live.pool.set('、'.join(names))
        self.save_pool.configure(text='覆盖本角色名士池')
        self._pool_hint()

    def _pool_hint(self):
        if self.sandbox.get():
            note = '虚构示例不保存。'
        elif not self.pool_key:
            note = '请先在采集页选择游戏角色。'
        elif any('@' in name for name in self.saved_pool):
            note = '已保存变体供演练。实战读屏仅支持目录全名，请另行核对。'
        elif self.saved_pool:
            note = f'本机已保存 {len(self.saved_pool)} 人，切换后恢复已保存的名单。'
        else:
            note = '仅保存「确认可用」，切换后恢复已保存的名单。'
        self.pool_note.set(note)

    def _fill(self, *_):
        values = dict(pool='勾践、刘禹锡、王羲之', replies='项羽、刘邦', our='李白、杜甫、王昭君、武则天',
                      opponent='苏轼、李清照、嬴政、韩非') if self.sandbox.get() else dict(pool='、'.join(self.saved_pool))
        for key, var in self.fields.items():
            var.set(values.get(key, ''))
        demo = self.sandbox.get()
        self.scope.configure(state='disabled' if demo else 'normal')
        self.save_pool.configure(text='覆盖本角色名士池' if self.saved_pool else '保存本角色名士池',
                                 state='disabled' if demo or not self.pool_key else 'normal')
        self._pool_hint()
        self.when.set('')
        self.history.set(False)

    def _page(self, _):
        index = self.tabs.index('current')
        if index == self.active:
            return
        self.active = index
        if index == 1:
            self.episode_host.pack(fill='x')
        else:
            self.episode_host.pack_forget()
        self.history.set(False)
        if index in (2, 3):
            self.body.pack_forget()
        else:
            self.body.pack(fill='x')
            self._preview()

    def _source(self):
        self.history.set(False)
        if self.mine.get():
            self.demo_row.pack_forget()
            self.real.pack(fill='x')
            self.case.set('')
            self.cases = []
            self._submit(getattr(self.workspace, 'role_cases', self.workspace.cases.list_cases), self._listed)
        else:
            self.real.pack_forget()
            self.demo_row.pack(fill='x', pady=3)
            self._preview()

    def _listed(self, rows):
        self.cases = rows
        self.case['values'] = [f"{n} · {r['match_id']} · r{r['revision']}" for n, r in enumerate(rows, 1)]
        if rows:
            self.case.current(0)
        self._preview()

    def _confirm(self):
        p = self.preview
        if not p or p['demo']:
            return
        self._preview(confirm_revision=p['context']['revision'])

    def _resize(self, event):
        if str(event.widget) == self.tabs.select():
            self.tabs.configure(height=event.widget.winfo_reqheight())

    def set_visible(self, visible):
        self.visible = visible
        if not visible:
            self.invalidate()
        elif self.active not in (2, 3):
            self._preview()

    def invalidate(self, *_):
        self.live.stop()
        self.serial += 1
        self.preview = None
        self.score.set('')
        self.interval.set('')
        self.confirm.configure(state='disabled')
        self.send.configure(state='disabled')
        self.episodes.invalidate()
        self.key.set('')
        for area in (self.summary, self.payload, self.output):
            _put(area, '')
        self.status.set('内容有变，请重新预览。')

    def _submit(self, task, display, *, online=False):
        self.serial += 1
        ticket, queue = self.serial, self.queue
        if online:
            self.online_ticket = ticket
        self.status.set('正在核对版本与依据…')
        self.send.configure(state='disabled')

        def work():
            try:
                queue.put((ticket, display, task(), ''))
            except CoachError as exc:
                queue.put((ticket, display, None, str(exc)))
            except Exception:
                queue.put((ticket, display, None, '操作未完成，请检查输入或刷新案例。未自动重试。'))

        self.job(f'bp-trial-{ticket}', work)

    def _poll(self):
        if self.closed:
            return
        while True:
            try:
                ticket, display, result, error = self.queue.get_nowait()
            except Empty:
                break
            if ticket == self.online_ticket:
                self.online_ticket = None
                if self.visible and self.preview and self.preview['ready']:
                    self.send.configure(state='normal')
            if ticket == self.serial and self.visible:
                if error:
                    self.invalidate()
                    self.status.set(error)
                else:
                    display(result)
        self.timer = self.parent.after(50, self._poll)

    def draft_inputs(self):
        values = {k: [v for v in re.split(r'[,，、\s]+', var.get()) if v] for k, var in self.fields.items()}
        return dict(**values, server=self.server.get().strip(), side='left' if self.side.get() == '左侧' else 'right',
                    actor='our' if self.actor.get() == '我方' else 'opponent',
                    stage='pick' if self.stage.get() == '选人' else 'unknown', demo=self.sandbox.get())

    def _preview(self, *, confirm_revision=None):
        self.invalidate()
        history = self.history.get()
        server = self.server.get().strip()
        coach = self.coach
        if self.active == 1:
            values = self.draft_inputs()
            values.update(as_of=self.when.get().strip() or None, include_history=history)
            self._submit(lambda: coach.draft(**values), self._show)
        elif not self.mine.get():
            outcome = self.outcome.get()
            if outcome != self.applied_outcome:
                coach.review_demo(result={'胜': 'win', '负': 'loss', '未知': 'unknown'}[outcome])
                self.applied_outcome = outcome
            self._submit(lambda: coach.preview('demo', include_history=history), self._show)
        elif self.case.current() < 0 or not self.cases:
            self.status.set('没有可用案例，请先导入与审核，再刷新列表。')
        else:
            cid = self.cases[self.case.current()]['case_id']
            store = self.workspace.cases

            def read():
                if confirm_revision is not None:
                    coach.confirm_case(cid, server=server, expected_revision=confirm_revision)
                p = coach.preview(cid, server=server, include_history=history)
                case = store.get(cid)
                if p['context']['revision'] != case['revision']:
                    raise CoachError('案例已变化，请刷新列表。')
                raw = case['raw_record']
                span = raw.get('observed_interval', {})
                side = {'left': '左', 'right': '右'}.get(raw.get('our_screen_side'), '待核')
                p['local_interval'] = (f"我方{side}侧 · r{case['revision']} · "
                                       f"{span.get('first_captured_at') or '待核'} 至 "
                                       f"{span.get('last_captured_at') or '待核'}")
                return p

            self._submit(read, self._show)

    def _show(self, preview):
        self.preview = preview
        if 'local_interval' in preview:
            self.interval.set(preview['local_interval'])
            self.confirm.configure(state='normal')
        near = preview['groups'].get('near') if self.active == 0 else None
        if near and sum(near.values()):
            self.score.set(f"双方各重合至少 4 人    {near['win']} 胜、{near['loss']} 负、{near['unknown']} 未知")
        else:
            self.score.set(preview['summary'].splitlines()[0])
        _put(self.summary, preview['summary'])
        _put(self.payload, json.dumps(preview['context'], ensure_ascii=False, indent=2))
        self.details.select(0)
        self.status.set('本地预览，尚未发送。' if preview['ready'] else '仅查看事实，请先补齐待核项。')
        if (self.active == 0 and self.mine.get() and self.pending_clip
                and not preview.get('demo') and self.cases and self.case.current() >= 0):
            case = self.cases[self.case.current()]
            try:
                bound = self.workspace.bind_bp_clip(
                    self.pending_clip['session_id'], case['case_id'], expected_revision=case['revision'],
                    include_history=bool(preview['request']['include_history']))
                if (bound['status'] != 'ready' or bound['case_id'] != preview['request']['case_id']
                        or bound['case_revision'] != preview['context']['revision']
                        or bound['context_sha256'] != preview['context_sha256']):
                    preview['ready'] = False
                self.clip_status.set(
                    '片段已绑定当前审核案例，可离线查看或发送模型。'
                    if preview['ready']
                    else '片段已登记，但还缺少版本或字段审核。')
            except (ValueError, KeyError):
                preview['ready'] = False
                self.clip_status.set('片段尚未绑定，请核对角色、来源、共同画面和审核状态。')
            if not preview['ready']:
                self.status.set('片段未通过核对，已禁止发送。')
                self.send.configure(state='disabled')
        if preview['ready'] and self.online_ticket is None:
            self.send.configure(state='normal')

    def _action(self, *_):
        online = any(v.get().strip() for v in (self.endpoint, self.model, self.key))
        self.send.configure(text='确认发送并分析' if online else '离线查看')

    def _run(self):
        preview, coach = self.preview, self.coach
        if not self.visible or self.online_ticket is not None or not preview or not preview['ready']:
            return
        endpoint, model, key = self.endpoint.get().strip(), self.model.get().strip(), self.key.get()
        self.key.set('')
        self.episodes.invalidate()
        _put(self.output, '')

        clip = self.pending_clip if self.active == 0 and self.mine.get() else None

        def run():
            if clip:
                result = self.workspace.analyze_bp_clip(
                    clip['session_id'], endpoint=endpoint, model=model, api_key=key, expected_preview=preview,
                    include_history=bool(preview['request']['include_history']))
                result.setdefault('cached', False)
            else:
                result = coach.run(preview, endpoint=endpoint, model=model, api_key=key)
                coach.revalidate(preview)
            return result

        self._submit(run, self._display, online=bool(endpoint or model or key))
        self.status.set('正在核对快照并分析…')

    def _display(self, result):
        preview = self.preview
        if not preview or preview['context_sha256'] != result['context_sha256']:
            self.invalidate()
            return
        if result['model_used']:
            self.status.set(('已读取缓存' if result['cached'] else '模型已返回') + ' · 点击依据编号查看本地记录。')
        else:
            self.status.set('离线 · 未发送数据，仅列本地事实和可用选项。')
        _put(self.output, result['summary'])
        self.send.configure(state='normal')
        for match in re.finditer(r'(?<![A-Za-z0-9])[FCK]\d+\b', result['summary']):
            ref = match.group()
            if not self.summary.search(ref + ' ', '1.0', 'end'):
                continue
            tag = 'ref-' + ref
            self.output.tag_add(tag, f'1.0+{match.start()}c', f'1.0+{match.end()}c')
            self.output.tag_configure(tag, underline=True, foreground='#344cb4')
            self.output.tag_bind(tag, '<Button-1>', lambda _, key=ref: self._evidence(key))
        if (preview['context']['purpose'] == 'bp_advice' and self.visible
                and self.active == 1 and self.output.winfo_viewable()):
            self.episodes.show(preview, result)

    def _evidence(self, key):
        self.details.select(0)
        start = self.summary.search(key + ' ', '1.0', 'end')
        if start:
            self.summary.tag_remove('sel', '1.0', 'end')
            self.summary.tag_add('sel', start, start + ' lineend')
            self.summary.yview(start)

    def close(self):
        if not self.closed:
            self.closed = True
            self.parent.after_cancel(self.timer)
            self.key.set('')
            self.live.close()
            self.episodes.close()
            self.versions.close()
