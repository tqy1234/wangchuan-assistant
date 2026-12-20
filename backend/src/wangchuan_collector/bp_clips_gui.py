"""Continuous BP recording controls for the collector workbench."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


class ClipPanel:
    def __init__(self, view, recorder, job, messages, *, on_analysis=None):
        self.view, self.recorder = view, recorder
        self.clips = recorder.clips
        self.job, self.messages = job, messages
        self.on_analysis = on_analysis or (lambda session: None)
        card = view.section(view.clip_host, '连续 BP · 本地录制')
        view.note(card, '先开始采集，进入选人页再录制。将保存模拟器整屏原图，可能包含聊天和玩家信息。进入对决时请手动结束 BP。')
        row = ttk.Frame(card, style='Paper.TFrame')
        row.pack(fill='x', pady=(0, 10))
        self.start = view.button(row, 'clip-start', '开始录制 BP', primary=True)
        self.stop = view.button(row, 'clip-stop', '结束 BP')
        self.top = ttk.Button(view.capture_mode.master, style='Primary.TButton')
        view.buttons['clip-stop-top'] = self.top
        self.start.configure(command=lambda: self.control(recorder.start_clip))
        for button in (self.stop, self.top):
            button.configure(command=lambda: self.control(recorder.stop_clip))
        view.button(row, 'clip-history', '历史与同步').configure(command=self.show_history)
        self.progress = tk.StringVar()
        view.note(card, variable=self.progress)
        history = view.section(view.clip_transfer_host, '连续 BP · 历史片段')
        view.note(history, '结束录制后可单独导出整屏截图和时间记录。在 Mac「Windows 接入」导入采集包。')
        self.sessions = []
        self.session_box = ttk.Combobox(history, state='readonly', width=42)
        self.session_box.pack(fill='x', pady=(0, 12))
        actions = ttk.Frame(history, style='Paper.TFrame')
        actions.pack(fill='x')
        self.export_button = view.button(actions, 'clip-export', '导出 BP 采集包', primary=True)
        self.export_button.configure(command=self.export)
        self.analysis_button = view.button(actions, 'clip-analysis', '送往分析工作台')
        self.analysis_button.configure(command=self.open_analysis)
        self.cloud = None
        self.enabled = False
        self.closed = False
        self.cloud_status = tk.StringVar(value='云同步未开启。可离线录制和导出。')
        self.toggle = view.button(actions, 'clip-cloud', '开启 BP 云同步')
        self.toggle.configure(command=self.toggle_cloud)
        self.retry = view.button(actions, 'clip-retry', '重试同步')
        self.retry.configure(command=self.retry_cloud, state='disabled')
        view.note(history, variable=self.cloud_status)
        view.note(history, '开启后将自动上传本机 BP 目录中全部已结束的片段，含历史和今后录制的整屏原图。与局域网配对独立，退出后需重新开启。')
        self.update({})

    def toggle_cloud(self):
        if self.enabled:
            self.cloud.stop()
            self.toggle.configure(text='开启 BP 云同步')
            self.cloud_status.set('已请求停止同步，保留本地片段。')
            self.retry.configure(state='disabled')
            self.enabled = False
            return
        confirmed = messagebox.askyesno(
            '开启 BP 云同步？',
            '将自动上传本机 BP 目录中全部已结束的片段，包括历史和今后录制的整屏截图及时间记录。'
            '截图可能含聊天和玩家信息。目标是环境变量配置的上海 COS 私有桶，可能产生费用。'
            '\n\n停止同步不会删除本地片段或已上传的内容。是否开启？',
            parent=self.view.root, default=messagebox.NO)
        if not confirmed or self.closed:
            return
        try:
            if self.cloud is None:
                from .bp_cloud import CloudSync
                self.cloud = CloudSync(self.clips.directory, collector_id=self.clips.collector_id)
            self.cloud.start()
        except (ImportError, ValueError, OSError, RuntimeError):
            self.cloud_status.set('未能开启 BP 云同步，请检查 COS 配置。仍可离线录制和导出。')
            return
        self.enabled = True
        self.toggle.configure(text='停止 BP 云同步')
        self.retry.configure(state='normal')

    def retry_cloud(self):
        if self.enabled:
            self.cloud.stop()
            self.cloud.start()

    def close(self):
        self.closed = True
        self.session_box.configure(state='disabled')
        self.toggle.configure(state='disabled')
        self.retry.configure(state='disabled')
        if self.cloud:
            self.cloud.stop()

    def show_history(self):
        self.view.show('transfer')
        self.view.pages['transfer'].canvas.yview_moveto(0)
        self.session_box.focus_set()

    def update_history(self, jobs):
        sessions = self.clips.sessions()
        if sessions != self.sessions:
            index = self.session_box.current()
            selected = self.sessions[index]['session_id'] if index >= 0 else None
            self.sessions = sessions
            self.session_box['values'] = [
                f"{s['started_at'][:19]} · {s['frames']} 帧 · {s['session_id'][:8]}" for s in sessions]
            if sessions:
                self.session_box.current(next((i for i, s in enumerate(sessions)
                                               if s['session_id'] == selected), 0))
            else:
                self.session_box.set('')
        enabled = sessions and 'clip-export' not in jobs
        self.export_button.configure(state='normal' if enabled else 'disabled')
        self.analysis_button.configure(state='normal' if enabled else 'disabled')

    def open_analysis(self):
        index = self.session_box.current()
        if index < 0 or index >= len(self.sessions):
            return
        self.on_analysis(self.sessions[index].copy())

    def export(self):
        index = self.session_box.current()
        if index < 0:
            return
        session_id = self.sessions[index]['session_id']
        destination = filedialog.asksaveasfilename(
            parent=self.view.root, title='导出 BP 采集包', defaultextension='.zip',
            initialfile=f'wangchuan-bp-{session_id}.zip', filetypes=[('BP 采集包', '*.zip')])
        if not destination:
            return

        def save():
            if Path(destination).resolve().is_relative_to(self.clips.directory.parent.resolve()):
                self.messages.put(('notice', '请将 BP 采集包保存到采集数据目录之外。'))
                return
            self.clips.export(session_id, Path(destination))
            self.messages.put(('notice', 'BP 采集包已导出。分享前请确认整屏截图中的个人信息。'))

        self.export_button.configure(state='disabled')
        self.job('clip-export', save)

    def control(self, operation):
        for button in (self.start, self.stop, self.top):
            button.configure(state='disabled')
        def run():
            try:
                operation()
            except RuntimeError as error:
                self.messages.put(('notice', str(error)))

        self.job('clip-control', run)

    def update(self, jobs):
        if self.enabled:
            self.cloud_status.set(self.cloud.status())
        self.update_history(jobs)
        status = self.clips.status()
        active = status['active']
        busy = 'clip-control' in jobs
        enabled = self.recorder.active and not active and not busy
        self.start.configure(state='normal' if enabled else 'disabled')
        for button in (self.stop, self.top):
            button.configure(state='normal' if active and not busy else 'disabled')
        if active:
            self.top.configure(text=f"结束 BP · {status['frames']} 帧")
            self.view.capture_mode.pack_forget()
            self.top.pack(side='right')
        else:
            self.top.pack_forget()
            self.view.capture_mode.pack(side='right')
        state = '录制中' if active else '已结束' if status['frames'] else '尚未录制'
        budget = self.recorder.policy.clip_budget_bytes
        text = (f"{state} · {status['frames']} 帧 · {status['bytes'] / 1024**2:.1f} MiB"
                f" · 间隔超过 600 ms 共 {status['gaps']} 次"
                f"\nBP 独立空间已用 {self.clips.used_bytes / 1024**3:.2f} / {budget / 1024**3:g} GiB，到限停止录制。")
        if status['gaps']:
            text += ' 采样偏慢，可能漏掉选人变化。'
        if status['error']:
            text += '\n' + status['error']
        self.progress.set(text)
