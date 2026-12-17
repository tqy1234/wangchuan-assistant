"""Local manual BP follow-up, independent of the active advice display."""
from datetime import datetime
from queue import Empty, Queue
import tkinter as tk
from tkinter import ttk

from .episodes import EpisodeLog, now


def _combo(parent, values, width):
    box = ttk.Combobox(parent, values=values, state='readonly', width=width)
    box.pack(side='left', padx=(0, 5))
    if values:
        box.current(0)
    return box


def _describe(row):
    names = '、'.join(c['name'] for c in row['candidates'])
    summary = names or ('未推荐' if row['model_used'] else '仅列合法选项')
    lines = ['历史展示 · ' + summary + '（手工假设，收益未测）']
    for event in row['events']:
        parts = []
        if 'choice' in event:
            parts.append('实际选了' + event['choice'])
        if 'adopted' in event:
            parts.append('已采纳' if event['adopted'] else '未采纳')
        if 'result' in event:
            parts.append('赛果' + ('胜' if event['result'] == 'win' else '负'))
        parts.extend(event[k] for k in ('reason', 'evaluation') if k in event)
        lines.append(' · '.join(parts))
    return '\n'.join(lines)


class EpisodePanel:
    def __init__(self, parent, workspace, job):
        self.log = EpisodeLog(workspace)
        self.job, self.queue = job, Queue()
        self.serial = 0
        self.frame = ttk.LabelFrame(parent, text='试用记录 · 选中同一名士不代表采纳', padding=6)
        self.frame.pack(fill='x', pady=6)
        top, fields, notes = [ttk.Frame(self.frame) for _ in range(3)]
        for line in (top, fields, notes):
            line.pack(fill='x', pady=2)
        self.scope = _combo(top, ('演示（仅本次）', '个人记录'), 13)
        self.scope.bind('<<ComboboxSelected>>', self.invalidate)
        self.history = ttk.Button(top, text='回看最近 30 次', command=self._load)
        self.history.pack(side='left', padx=4)
        self.selector = _combo(top, (), 29)
        self.selector.bind('<<ComboboxSelected>>', self._select)
        ttk.Label(fields, text='实际选择 ').pack(side='left')
        self.choice = _combo(fields, (), 11)
        self.adoption = _combo(fields, ('采纳未填', '明确采纳', '未采纳'), 10)
        self.outcome = _combo(fields, ('赛果未填', '胜', '负'), 9)
        self.save = ttk.Button(fields, text='追加记录', command=self._save)
        self.save.pack(side='left')
        ttk.Label(notes, text='原因或评价（选填）').pack(side='left')
        self.note = ttk.Entry(notes, width=25)
        self.note.pack(side='left', fill='x', expand=True)
        self.status = tk.StringVar(parent)
        ttk.Label(self.frame, textvariable=self.status, wraplength=480).pack(anchor='w')
        self.invalidate()
        self.timer = self.frame.after(60, self._poll)

    def invalidate(self, *_):
        self.serial += 1
        self.rows = []
        self.selector.configure(values=())
        self.selector.set('')
        self._select()
        self.status.set('展示后可记录实际选择，也可回看历史补填赛果。')

    def _select(self, *_):
        index = self.selector.current()
        row = self.rows[index] if index >= 0 else None
        self.choice.configure(values=[''] + (row['legal'] if row else []))
        self.choice.set('')
        self.adoption.current(0)
        self.outcome.current(0)
        self.note.delete(0, 'end')
        self.save.configure(state='normal' if row else 'disabled')
        if row:
            self.status.set(_describe(row))

    def show(self, preview, result):
        stamp = now()
        self.scope.current(0 if preview['demo'] else 1)
        self._load(lambda: self.log.record_display(preview, result, displayed_at=stamp))

    def _save(self):
        key = self.rows[self.selector.current()]['episode_id']
        data = dict(choice=self.choice.get() or None, adopted=(None, True, False)[self.adoption.current()],
                    result=(None, 'win', 'loss')[self.outcome.current()])
        data['reason' if data['adopted'] is not None else 'evaluation'] = self.note.get()
        if data['adopted'] and data['choice'] not in [
                c['name'] for c in self.rows[self.selector.current()]['candidates']]:
            self.status.set('明确采纳时，请选择当时推荐的名士。')
            return
        if not any(v is not None and v != '' for v in data.values()) or len(self.note.get()) > 500:
            self.status.set('请填写反馈，原因或评价限 500 字。')
            return

        def append():
            self.log.append(key, **data)
            return key
        self._load(append)

    def _load(self, action=None):
        self.invalidate()
        ticket, demo = self.serial, self.scope.current() == 0
        self.status.set('正在读取试用记录…')

        def work():
            try:
                key = action() if action else None
                self.queue.put((ticket, key, self.log.recent(demo=demo)))
            except Exception:
                self.queue.put((ticket, None, None))

        self.job(f'bp-episode-{ticket}', work)

    def _poll(self):
        while True:
            try:
                ticket, key, rows = self.queue.get_nowait()
            except Empty:
                break
            if ticket != self.serial:
                continue
            if not rows:
                self.status.set('暂无展示记录。' if rows == [] else '操作未完成，请回看记录核对。')
                continue
            self.rows = rows
            labels = []
            for row in rows:
                stamp = datetime.fromisoformat(row['displayed_at']).astimezone()
                labels.append(f"{stamp:%m-%d %H:%M:%S} · {row['battle_version_id']} · {row['episode_id'][-5:]}")
            self.selector.configure(values=labels)
            self.selector.current(next((i for i, row in enumerate(rows) if row['episode_id'] == key), 0))
            self._select()
        self.timer = self.frame.after(60, self._poll)

    def close(self):
        self.frame.after_cancel(self.timer)
        self.log.close()
