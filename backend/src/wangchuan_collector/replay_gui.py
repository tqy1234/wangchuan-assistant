"""Native report session list. DB/export work stays in controller worker jobs."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk
from pathlib import Path
from urllib.parse import quote
import webbrowser

from .replay_ai import configure_dialog


class ReplayPanel:
    def __init__(self, parent, replay, server, job, messages, *, on_selection=None, on_available=None):
        self.replay, self.server, self.job, self.messages = replay, server, job, messages
        self.sessions = []
        self.on_selection = on_selection or (lambda text: None)
        self.on_available = on_available or (lambda available: None)
        self.disabled = False
        self.exporting = False
        self.frame = ttk.Frame(parent, style='Paper.TFrame')
        self.frame.pack(fill='both', expand=True)
        self.status = tk.StringVar(value='尚无会话报告。开始采集后，候选报告会自动出现在这里。')
        ttk.Label(self.frame, textvariable=self.status, style='Note.TLabel', wraplength=600).pack(anchor='w', pady=(0, 12))
        grid = ttk.Frame(self.frame, style='Paper.TFrame')
        grid.pack(fill='both', expand=True)
        columns = ('owner', 'time', 'matches', 'state', 'revision')
        self.tree = ttk.Treeview(grid, columns=columns, show='headings', height=7, selectmode='browse')
        for key, title, width in [('owner', '游戏角色', 158), ('time', '采集开始', 170), ('matches', '候选局', 75),
                                  ('state', '会话状态', 85), ('revision', '报告修订', 85)]:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=70, anchor='w', stretch=key=='time')
        scrollbar = ttk.Scrollbar(grid, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')
        self.tree.bind('<<TreeviewSelect>>', self._selected)
        self.tree.bind('<Double-1>', lambda event: self.open())
        self.tree.bind('<Return>', lambda event: self.open())
        actions = ttk.Frame(self.frame, style='Paper.TFrame')
        actions.pack(fill='x', pady=(16, 12))
        self.open_button = ttk.Button(actions, text='打开所选报告', style='Primary.TButton', command=self.open)
        self.open_button.pack(side='left', padx=(0, 9))
        self.export_button = ttk.Button(actions, text='导出报告包', command=self.export)
        self.export_button.pack(side='left')
        self.records_button = ttk.Button(actions, text='导出记录 JSON（无图）', command=self.export_records)
        self.records_button.pack(side='left', padx=(9, 0))
        options = ttk.Frame(self.frame, style='Paper.TFrame')
        options.pack(fill='x')
        self.ai_button = ttk.Button(options, text='本次 AI 设置',
                                    command=lambda: configure_dialog(self.frame.winfo_toplevel()))
        self.ai_button.pack(side='left', padx=(0, 9))
        ttk.Label(options, text='在本机浏览器核对双方、禁选和胜负。AI 分析选用，需在报告内确认发送。'
                  '导出报告包可离线查看，导入 Mac 主库请到“回传分析”。',
                  style='Note.TLabel', wraplength=450).pack(side='left', fill='x', expand=True)
        self._selected()

    def selected(self):
        values = self.tree.selection()
        return values[0] if values and any(s['session_id'] == values[0] for s in self.sessions) else None

    def _selected(self, event=None):
        selected = self.selected()
        state = 'normal' if selected and not self.disabled else 'disabled'
        self.open_button.configure(state=state)
        self.records_button.configure(state=state)
        can_export = bool(selected) and not self.disabled and not self.exporting
        self.export_button.configure(state='normal' if can_export else 'disabled')
        self.on_available(can_export)
        s = next((s for s in self.sessions if s['session_id'] == selected), None)
        self.on_selection(f"已选择：{s.get('owner', '归属未知')} · {s['started_at'][:19]} · {s['matches']}候选局 · 会话 {selected[:8]}" if s
                          else '先到“本地复盘”选择一个会话。')

    def update(self, summaries, error=''):
        selected = self.selected()
        if self.sessions != summaries:
            self.sessions = summaries
            current = set(self.tree.get_children())
            incoming = {s['session_id'] for s in summaries}
            for removed in current - incoming:
                self.tree.delete(removed)
            for index, s in enumerate(summaries):
                state = {'recording': '采集中', 'stopped': '已停止', 'interrupted': '中断'}.get(s.get('state'), '待核对')
                values = (s.get('owner', '归属未知'), s['started_at'][:19].replace('T', ' '), s['matches'], state, f"r{s['revision']}")
                if s['session_id'] in current:
                    self.tree.item(s['session_id'], values=values)
                    self.tree.move(s['session_id'], '', index)
                else:
                    self.tree.insert('', index, iid=s['session_id'], values=values)
            if summaries:
                choice = selected if selected in incoming else summaries[0]['session_id']
                self.tree.selection_set(choice)
        self.status.set(error or (f'共 {len(summaries)} 个本地会话。选择一行即可复盘或导出。' if summaries else
                                 '尚无会话报告。开始采集后，候选报告会自动出现在这里。'))
        self._selected()

    def set_exporting(self, busy):
        self.exporting = busy
        self._selected()

    def disable(self):
        self.disabled = True
        self.ai_button.configure(state='disabled')
        self._selected()

    def open(self):
        session = self.selected()
        if self.disabled or not session:
            return
        webbrowser.open(self.server.url('/?session=' + quote(session, safe='')))

    def export_records(self):
        session = self.selected()
        if self.disabled or not session:
            return
        path = filedialog.asksaveasfilename(parent=self.frame.winfo_toplevel(),
            title='导出候选局与人工记录，不包含图片', defaultextension='.json',
            initialfile=f'wangchuan-records-{session[:8]}.json', filetypes=[('记录 JSON','*.json')])
        if path:
            def work():
                self.replay.export_records(session, Path(path))
                self.messages.put(('notice', '记录 JSON 已导出，可在“知识与分析”导入；没有复制图片。'))
            self.job('export-records', work)

    def export(self):
        session = self.selected()
        if self.disabled or self.exporting:
            return
        if not session:
            self.messages.put(('notice', '先到“本地复盘”选择一个会话，再导出报告包。'))
            return
        destination = filedialog.asksaveasfilename(parent=self.frame.winfo_toplevel(),
            title='导出供复盘和分析的报告包', defaultextension='.zip',
            initialfile=f'wangchuan-report-{session[:8]}.zip', filetypes=[('ZIP 报告包', '*.zip')])
        if destination:
            def work():
                self.replay.export(session, Path(destination))
                self.messages.put(('notice', '报告包已导出，可发回复盘/大模型分析；若要Mac入库，请另导出采集包。'))
            self.job('export-report', work)
