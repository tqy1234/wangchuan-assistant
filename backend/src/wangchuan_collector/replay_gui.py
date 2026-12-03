"""Tk report controls only. Database work and exports stay in worker jobs."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk
from pathlib import Path
from urllib.parse import quote
import webbrowser


class ReplayPanel:
    def __init__(self, parent, row, replay, server, job, messages):
        self.replay, self.server, self.job, self.messages = replay, server, job, messages
        self.sessions = []
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(2, 8))
        self.status = tk.StringVar(value="本地复盘：等待关键帧；身份、阵容和胜负尚未自动提取")
        ttk.Label(frame, textvariable=self.status, wraplength=680).pack(anchor="w")
        actions = ttk.Frame(frame)
        actions.pack(anchor="w", pady=(4, 0))
        self.box = ttk.Combobox(actions, state="readonly", width=25)
        self.box.pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="打开本地复盘", command=self.open).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="导出报告包", command=self.export).pack(side="left")

    def selected(self):
        index = self.box.current()
        return self.sessions[index]["session_id"] if 0 <= index < len(self.sessions) else None

    def update(self, summaries, error=""):
        selected = self.selected()
        self.sessions = summaries
        self.box["values"] = [f"{s['started_at'][:19]} · {s['matches']}候选局 · r{s['revision']}"
                              for s in summaries]
        if summaries:
            self.box.current(next((i for i, s in enumerate(summaries) if s["session_id"] == selected), 0))
            s = next(s for s in summaries if s["session_id"] == self.selected())
            self.status.set(f"本地复盘：{s['matches']}候选局 · r{s['revision']}；人物与胜负仍待识别/核对。{error}")
        elif error:
            self.status.set(error)

    def open(self):
        session = self.selected()
        path = "/?session=" + quote(session, safe="") if session else "/"
        webbrowser.open(self.server.url(path))

    def export(self):
        session = self.selected()
        if not session:
            self.messages.put(("notice", "尚无报告可导出，请先采集关键帧。"))
            return
        destination = filedialog.asksaveasfilename(title="导出本地复盘与分析证据包", defaultextension=".zip",
            initialfile=f"wangchuan-replay-{session[:8]}.zip", filetypes=[("ZIP 报告包", "*.zip")])
        if destination:
            def work():
                self.replay.rebuild()
                self.replay.export(session, Path(destination))
                self.messages.put(("notice", "报告包已导出：HTML/Markdown/JSON和来源图片；候选与未知状态均保留。"))
            self.job("export-report", work)
