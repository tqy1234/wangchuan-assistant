"""Native weekly report viewer. Never uploads a report or screenshots."""
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from .weekly import SHANGHAI, export_report, scopes, summary


def open_weekly(parent, store=None, *, workspace=None):
    if workspace is None:
        messagebox.showinfo('自然周复盘', '请在本地研究工作台启用后打开周报。', parent=parent)
        return
    win = tk.Toplevel(parent)
    win.geometry('800x560')
    selected = (store.current_role() or {}).get('role_id') if store else workspace.active_role
    options = [(r['name'] + ' · ' + (r['server'] or '区服待核') + ' · ' + r['role_id'][:8],
                store.collector_id, r['role_id']) for r in store.list_roles()] if store else []
    seen = {(device, role) for _, device, role in options}
    for device, role in scopes(workspace):
        if (device, role) not in seen:
            label = f"设备 {(device or '?')[:8]} · 角色 {role[:8]}" if role else '未认领'
            options.append((label, device, role))
    bar = ttk.Frame(win, padding=10)
    bar.pack(fill='x')
    choice = ttk.Combobox(bar, state='readonly', width=30, values=[v[0] for v in options])
    selected_device = store.collector_id if store else workspace.active_collector
    choice.current(next((i for i, (_, device, role) in enumerate(options)
                         if role == selected and (not selected_device or device == selected_device)),
                        len(options) - 1))
    choice.pack(side='left')
    day = datetime.now(SHANGHAI).date()
    date_text = tk.StringVar(win, day.isoformat())
    report = None
    body = win.body = ScrolledText(win, wrap='word', padx=14, pady=14, spacing3=7)
    body.pack(fill='both', expand=True)
    footer = ttk.Frame(win, padding=10)
    footer.pack(fill='x')

    def refresh(shift=0):
        nonlocal report
        report = None
        label, device, role = options[choice.current()]
        win.title('自然周复盘 · ' + label)
        try:
            day = datetime.strptime(date_text.get(), '%Y-%m-%d').date() + timedelta(days=shift)
            report = workspace.weekly_report(day, role, store=store, collector_id=device)
            date_text.set(report['start'][:10])
            text = summary(report)
        except (ValueError, OSError, sqlite3.Error, OverflowError):
            text = '请检查日期格式 YYYY-MM-DD 及本地材料是否可读。'
        body.configure(state='normal')
        body.delete('1.0', 'end')
        body.insert('1.0', text)
        body.configure(state='disabled')
        save.configure(state='normal' if report else 'disabled')

    def export():
        if not report:
            return
        name = f"weekly-{report['start'][:10]}-{(report['role_id'] or 'unknown')[:8]}.json"
        path = filedialog.asksaveasfilename(parent=win, initialfile=name, defaultextension='.json',
                                            filetypes=[('本地复盘记录', '*.json')])
        if path:
            try:
                destination = Path(path).resolve()
                if destination.suffix.lower() != '.json' or any(destination.is_relative_to(p.resolve())
                        for p in ([workspace.directory] + ([store.directory] if store else []))):
                    raise ValueError
                export_report(report, destination)
            except (OSError, ValueError):
                messagebox.showerror('无法导出', '请选择数据目录之外的可写 JSON 文件。', parent=win)

    def check_role():
        if store and (store.current_role() or {}).get('role_id') != selected:
            win.destroy()
        else:
            win.after(500, check_role)

    choice.bind('<<ComboboxSelected>>', lambda _: refresh())
    ttk.Button(bar, text='上周', command=lambda: refresh(-7)).pack(side='left', padx=5)
    ttk.Entry(bar, textvariable=date_text, width=13).pack(side='left')
    ttk.Button(bar, text='下周', command=lambda: refresh(7)).pack(side='left', padx=5)
    ttk.Button(bar, text='刷新', command=refresh).pack(side='left')
    ttk.Label(footer, text='按北京时间周一归组。导出含本地证据索引，不含原图。').pack(side='left')
    save = ttk.Button(footer, text='导出本周 JSON', command=export)
    save.pack(side='right')
    refresh()
    check_role()
    return win
