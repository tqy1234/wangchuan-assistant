"""Manual six-pick exercises, with no writes to the match or role stores."""
from __future__ import annotations

import re
import tkinter as tk
from time import monotonic
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from .six_practice import Event, PracticeHand, replay

MODES = {'未知': 'unknown', '五选五': 'five_of_five', '六选五': 'five_of_six'}
EXAMPLE = """0 F0 我 禁 无
0 F0 对 禁 无
1 F1 我 选 李白
1 F1 对 选 项羽
2 F2 我 选 杜甫
2 F2 对 选 苏轼
3 F3 我 选 武则天
3 F3 对 选 李清照
4 F4 我 选 王昭君
4 F4 对 选 嬴政
5 F5 我 选 勾践
5 F5 对 选 刘邦
6 F6 我 选 李世民
6 F6 对 选 韩非
7 F7 我 下 李白
8 F8 对 下 韩非
9 F9 我 终 杜甫 武则天 王昭君 勾践 李世民
9 F9 对 终 项羽 苏轼 李清照 嬴政 刘邦"""


def _names(text):
    return tuple(n for n in re.split(r'[、，,\s]+', text) if n)


def _events(text, at):
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            stamp, *rest = line.split(maxsplit=1)
            if stamp in ('?', '？') or int(stamp) > at:
                continue
            if int(stamp) < 0:
                raise ValueError
            frame, side, kind, names = rest[0].split(maxsplit=3)
            yield Event({'我': 'our', '对': 'opponent'}[side],
                        {'禁': 'ban', '选': 'pick', '下': 'drop', '终': 'final'}[kind],
                        () if kind == '禁' and names == '无' else _names(names),
                        int(stamp), '' if frame == '-' else frame)
        except (ValueError, IndexError, KeyError):
            raise ValueError(f'请核对第 {i} 行，格式如「1 F1 我 选 李白」') from None


def _summary(result):
    lines = ['仅练习假设，无同版已审样本，不估算胜率。']
    for side, label in [('our', '我方'), ('opponent', '对方')]:
        row = result[side]
        for key, title in [('picks', '已选'), ('ban', '受禁'), ('drop', '下阵'), ('final', '终局')]:
            names = row[key]
            value = '无' if key == 'ban' and names == [] else '、'.join(names or []) or '未知'
            lines.append(label + title + '　' + value)
    if result['options']:
        lines += ['', '可选第六位　' + '、'.join(result['options']), '按确认池顺序，排除我方已选和受禁者，最多三项。']
    elif result['lineups']:
        lines += ['', '六种下阵 · 按选人顺序，无强弱排名']
        lines += [f'下 {n} → {"、".join(team)}' for n, team in result['lineups'].items()]
    elif len(result['our']['picks']) == 5:
        lines.append('暂无第六选，请核对名士池、Ban 或回放时间。')
    if result['unverified']:
        lines.append('手填待核　' + '、'.join(result['unverified']))
    lines.append('练习记录完整' if result['complete'] else '待补　' + '、'.join(dict.fromkeys(result['gaps'])))
    return '\n'.join(lines)


def open_practice(parent, *, role_id='', pool=()):
    win = tk.Toplevel(parent)
    win.title('金戈 · 六选五演练')
    win.transient(parent.winfo_toplevel())
    win.grab_set()
    box = ttk.Frame(win, padding=12)
    box.pack(fill='both', expand=True)
    box.columnconfigure((0, 1), weight=1, uniform='panel')
    box.rowconfigure(4, weight=1)
    role = f'角色 …{role_id[-6:]}' if role_id else '未绑定角色'
    initial = pool if isinstance(pool, str) else '、'.join(pool)
    mode, evidence, roster, moment, status = [tk.StringVar(win, v) for v in ('未知', '', initial, '0', '')]
    top = ttk.Frame(box)
    top.grid(row=0, columnspan=2, sticky='ew')
    ttk.Label(top, text=role + ' · 仅本机练习，关闭即清空　').pack(side='left')
    ttk.Combobox(top, values=list(MODES), width=8, textvariable=mode, state='readonly').pack(side='left')
    ttk.Label(top, text='　规则证据或假设 ').pack(side='left')
    ttk.Entry(top, textvariable=evidence, width=23).pack(side='left', fill='x', expand=True)
    bar = ttk.Frame(box)
    bar.grid(row=1, columnspan=2, sticky='ew', pady=6)
    ttk.Label(bar, text='本次确认池（含已选） ').pack(side='left')
    ttk.Entry(bar, textvariable=roster).pack(side='left', fill='x', expand=True)
    ttk.Label(box, text='逐手格式　可见秒 帧号 我/对 禁/选/下/终 名士　·　禁指受禁方，确认无禁填「无」，未知整行留空。').grid(
        row=2, columnspan=2, sticky='w')
    ttk.Label(box, text='每次选一人，变体写 李白@乙，隐藏用 ? 代替秒，缺帧用 -。示例为虚构局，载入将替换本窗输入。').grid(
        row=3, columnspan=2, sticky='w', pady=(2, 8))
    log = ScrolledText(box, width=40, height=20, wrap='char', font='TkTextFont', undo=True)
    out = ScrolledText(box, width=44, height=20, wrap='char', font='TkTextFont', state='disabled')
    log.grid(row=4, column=0, sticky='nsew', padx=(0, 6))
    out.grid(row=4, column=1, sticky='nsew')
    controls = ttk.Frame(box)
    controls.grid(row=5, columnspan=2, sticky='ew', pady=(8, 0))
    hand = None

    def show(text):
        out.configure(state='normal')
        out.delete('1.0', 'end')
        out.insert('1.0', text)
        out.configure(state='disabled')

    def revoke(*_):
        if hand:
            hand.cancel()
        status.set('待回放')
        show('填写规则证据、名士池和逐手，或载入示例。\n选择回放秒数后点「回放本手」。')

    def edited(_):
        if log.edit_modified():
            log.edit_modified(False)
            revoke()

    def load(example):
        mode.set('六选五' if example else '未知')
        evidence.set('虚构练习，沿用历史规则' if example else '')
        roster.set('李白、杜甫、武则天、王昭君、勾践、李世民、谢安、白起' if example else initial)
        moment.set('5' if example else '0')
        log.delete('1.0', 'end')
        log.insert('1.0', EXAMPLE if example else '')
        log.edit_modified(False)

    def tick(current):
        state = current.view(monotonic())
        if not state:
            return
        if state['expired']:
            status.set('已超时 · 保留本地结果')
            return
        suffix = '仅保留本地结果' if state['local_only'] else '离线模拟'
        status.set(f"{state['remaining']:.1f} 秒 · {suffix}")
        win.after(100, tick, current)

    def run(step=0):
        nonlocal hand
        revoke()
        started = monotonic()
        try:
            if not moment.get().isdecimal():
                raise ValueError('请填写非负整数秒数')
            at = max(0, int(moment.get()) + step)
            moment.set(str(at))
            result = replay(_events(log.get('1.0', 'end'), at), at=at, mode=MODES[mode.get()],
                            evidence=evidence.get(), pool=_names(roster.get()))
        except ValueError as exc:
            show(str(exc))
            return
        hand = PracticeHand(result, started)
        show(_summary(result))
        tick(hand)

    for v in (mode, evidence, roster, moment):
        v.trace_add('write', revoke)
    log.bind('<<Modified>>', edited)
    ttk.Button(controls, text='载入示例', command=lambda: load(True)).pack(side='left')
    ttk.Button(controls, text='清空并恢复池', command=lambda: load(False)).pack(side='left')
    ttk.Label(controls, text='　回放至 ').pack(side='left')
    ttk.Entry(controls, textvariable=moment, width=5).pack(side='left')
    ttk.Label(controls, text=' 秒 ').pack(side='left')
    for label, step in [('上一秒', -1), ('回放本手', 0), ('下一秒', 1)]:
        ttk.Button(controls, text=label, command=lambda n=step: run(n)).pack(side='left')
    ttk.Label(controls, textvariable=status, width=22).pack(side='right')
    revoke()
    return win
