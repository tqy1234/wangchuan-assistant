"""Tk review surface. Network work never runs on the Tk thread."""
from datetime import datetime, timezone
import json
from queue import Queue, Empty
import re
from threading import Thread
import time
import tkinter as tk
from tkinter import ttk, scrolledtext
import webbrowser

from .cases import CaseStore
from .versions import VersionBook
from .versions_sources import CST, SOURCES


def _local(value):
    return datetime.fromisoformat(value).astimezone(CST).strftime("%Y-%m-%d %H:%M:%S") if value else "未知"


class VersionPanel:
    def __init__(self, parent, directory, on_change):
        self.book = VersionBook(directory)
        self.parent, self.on_change = parent, on_change
        self.queue = Queue()
        self.closed = self.busy = False
        self.next_check = self.failures = self.recheck = 0
        self.auto = tk.BooleanVar(parent)
        self.include = tk.BooleanVar(parent)
        self.status = tk.StringVar(parent)
        self.server = tk.StringVar(parent, "国服")
        self.mode = tk.StringVar(parent, "target")
        self.effective, self.basis, self.number, self.pool = [tk.StringVar(parent) for _ in range(4)]
        self.version_ids = [None]

        def row():
            frame = ttk.Frame(parent)
            frame.pack(fill="x", padx=6, pady=2)
            return frame

        def field(frame, label, variable, width):
            ttk.Label(frame, text=label).pack(side="left")
            ttk.Entry(frame, textvariable=variable, width=width).pack(side="left", padx=3)

        top = row()
        self.refresh_button = ttk.Button(top, text="刷新官方公告", command=self.refresh)
        self.refresh_button.pack(side="left")
        ttk.Checkbutton(top, text="自动检查（30 分钟，临近维护 5 分钟）", variable=self.auto,
                        command=self._toggle).pack(side="left")
        ttk.Checkbutton(top, text="显示外观福利", variable=self.include, command=self.render).pack(side="left")
        ttk.Label(row(), textvariable=self.status, wraplength=880).pack(anchor="w")
        sources = row()
        self.sources = ttk.Label(sources, justify="left")
        self.sources.pack(anchor="w")
        review = row()
        field(review, "区服", self.server, 9)
        field(review, "玩法", self.mode, 9)
        ttk.Button(review, text="查看时间线", command=self.render).pack(side="left")
        self.version = ttk.Combobox(review, state="readonly", width=34)
        self.version.pack(side="left", padx=4)
        self.version.bind("<<ComboboxSelected>>", self._load)
        ttk.Button(review, text="预览旧局归属", command=self.preview).pack(side="left")
        times = row()
        field(times, "实际生效（北京时间 YYYY-MM-DD HH:MM）", self.effective, 24)
        field(times, "官方版本号（可空）", self.number, 14)
        basis = row()
        field(basis, "游戏内实装核实依据（仅本地）", self.basis, 42)
        ttk.Button(basis, text="确认已实装并保存", command=self.save).pack(side="left")
        changes = row()
        ttk.Label(changes, text="已核实改动，每行一条\n可用于分析，请勿填隐私").pack(side="left")
        self.changes = tk.Text(changes, height=2, width=50, wrap="word")
        self.changes.pack(side="left", fill="x", expand=True)
        line = row()
        field(line, "常用池", self.pool, 16)
        ttk.Button(line, text="标记关联", command=self._show).pack(side="left")
        self.posts = ttk.Combobox(line, state="readonly", width=43)
        self.posts.pack(side="left", fill="x", expand=True)
        self.posts.bind("<<ComboboxSelected>>", self._show)
        ttk.Button(line, text="打开原文", command=self._open).pack(side="left")
        self.detail = scrolledtext.ScrolledText(parent, width=65, height=8, wrap="char")
        self.detail.pack(fill="both", expand=True, padx=6, pady=4)
        self.render()
        self.timer = parent.after(500, self._poll)

    def _toggle(self):
        if self.auto.get():
            self.refresh()

    def refresh(self):
        if self.busy or self.closed:
            return
        self.busy = True
        self.refresh_button.configure(state="disabled")
        self.status.set("正在检查网易忘川邸报和 TapTap 官方版块…")
        book, queue = self.book, self.queue

        def work():
            try:
                queue.put([book.sync_notices(source) for source in SOURCES])
            except Exception as exc:
                queue.put(type(exc).__name__)

        Thread(target=work, daemon=True).start()

    def _poll(self):
        if self.closed:
            return
        try:
            result = self.queue.get_nowait()
        except Empty:
            result = None
        if result is not None:
            self.busy = False
            self.refresh_button.configure(state="normal")
            self.render()
            self.on_change()
            bad = isinstance(result, str) or all(r["coverage"] == "incomplete" for r in result)
            self.failures = min(self.failures + 1, 4) if bad else 0
            if isinstance(result, str):
                self.status.set("公告检查失败 · " + result)
            soon = any(n["window"] and abs(datetime.fromisoformat(n["window"]).timestamp()
                                            - time.time()) <= 3600 for n in self.items)
            self.next_check = time.monotonic() + min(7200, (300 if soon else 1800) * 2**self.failures)
        if not self.busy and time.monotonic() >= self.recheck:
            self.recheck = time.monotonic() + 15
            self._current()
        if self.auto.get() and not self.busy and time.monotonic() >= self.next_check:
            self.refresh()
        self.timer = self.parent.after(500, self._poll)

    def _current(self):
        scope = self.server.get(), self.mode.get()
        now = datetime.now(timezone.utc).isoformat()
        current = self.book.resolve(*scope, now, now, current=True)
        if current["status"] == "verified":
            self.status.set(f"当前已核实 · {current['official_number'] or current['version_id'][:8]}"
                            f" · {_local(current['effective_at'])} 起生效")
        else:
            self.status.set("暂停当前推荐 · " + current["reason"])
        token = (current["status"], current["fingerprint"], current["reason"])
        changed = getattr(self, "_token", token) != token
        self._token = token
        if changed:
            self.on_change()

    def render(self):
        scope = self.server.get(), self.mode.get()
        if hasattr(self, "_token"):
            del self._token
        self._current()
        labels = {"fresh": "已检查", "incomplete": "覆盖缺失", "stale": "列表滞后"}
        checks = {r["source"]: r for r in self.book.checks()}
        lines = []
        for source, name in (("netease", "网易邸报"), ("taptap", "TapTap")):
            r = checks.get(source)
            lines.append(f"{name} · {labels[r['coverage']]} · 上次成功 {_local(r['last_success'])}"
                         f" · 最新发布 {_local(r['latest'])} {r['detail']}" if r else name + " · 尚未检查")
        self.sources.configure(text="\n".join(lines), wraplength=880)
        self.rows = self.book.timeline(*scope)[::-1]
        self.version_ids = [None] + [r["version_id"] for r in self.rows]
        self.version["values"] = ["新增版本 / 热修 / 回滚"] + [
            f"更正 {_local(r['effective_at'])} · {r['official_number'] or r['version_id'][:8]}" for r in self.rows]
        self.version.current(0)
        self.items = sorted([n for n in self.book.notices()
                             if self.include.get() or n["kind"] != "外观福利"],
                            key=lambda n: (n["published_at"] or "", n["seq"]), reverse=True)
        self.posts["values"] = [f"#{n['seq']} {n['kind']} · {n['title']}" for n in self.items]
        if self.items:
            self.posts.current(0)
        else:
            self.posts.set("")
        self._show()

    def _load(self, event=None):
        i = self.version.current()
        r = self.rows[i-1] if i > 0 else {}
        self.effective.set(_local(r["effective_at"]) if r else "")
        self.number.set(r.get("official_number", ""))
        self.basis.set(r.get("basis", ""))
        self.changes.delete("1.0", "end")
        self.changes.insert("end", "\n".join(json.loads(r.get("changes", "[]"))))

    def save(self):
        try:
            dt = datetime.fromisoformat(self.effective.get().strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=CST)
            self.book.confirm(self.server.get(), self.mode.get(), dt.isoformat(), self.basis.get(),
                              changes=[s.strip() for s in self.changes.get("1.0", "end").splitlines() if s.strip()],
                              version_id=self.version_ids[self.version.current()], official_number=self.number.get())
        except (ValueError, OverflowError) as exc:
            self.status.set("无法保存，请核实生效时间和依据 · " + str(exc))
            return
        self.render()
        self._load()
        self.on_change()

    def _write(self, text):
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", text)
        self.detail.configure(state="disabled")

    def _open(self):
        if self.posts.current() >= 0:
            webbrowser.open(self.items[self.posts.current()]["url"])

    def _show(self, event=None):
        if not self.items:
            self._write("可刷新官方公告，或依据游戏内正式公告核实实际生效时间。\n"
                        "前瞻和社区线索不能直接确认版本，战术假设不计入已核实改动。")
            return
        item = self.items[self.posts.current()]
        pool = re.split(r"[,，、\s]+", self.pool.get())
        lines = [f"{item['source']} · 发布 {_local(item['published_at'])} · 获取 {_local(item['fetched_at'])}",
                 f"可能变更窗口 {_local(item['window'])} · {item['url']}",
                 "原文摘录待核实，前瞻不代表实装。战术推断不进入已核实改动。"]
        for change in self.book.balance(item, pool):
            lines.append(f"{'★ 常用池 ' if change['in_pool'] else ''}第{change['paragraph']}段 · {change['status']}"
                         f" · {change['object']} · {change['old']} → {change['new']}\n{change['text']}")
        self._write("\n".join(lines) + "\n\n公告文字\n" + item["text"])

    def preview(self):
        with CaseStore(self.book.path.parent / "cases.sqlite3") as cases:
            rows = self.book.preview(cases, self.server.get(), self.mode.get())
        self._write("\n".join(f"{r['case_id']} · r{r['case_revision']} · {r['version_id'][:8] or r['reason']}"
                              for r in rows) or "暂无对局")

    def close(self):
        self.closed = True
        self.parent.after_cancel(self.timer)
