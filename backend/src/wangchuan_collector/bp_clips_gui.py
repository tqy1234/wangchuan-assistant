"""Continuous BP recording controls for the collector workbench."""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .role_gui import claim_record, role_label


class ClipPanel:
    def __init__(self, view, recorder, job, messages, *, store=None, on_analysis=None, on_claim=None):
        self.view, self.recorder = view, recorder
        self.clips = recorder.clips
        self.job, self.messages = job, messages
        self.store = store
        self.on_claim = on_claim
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
        view.note(history, '请先选择对应角色再送往分析工作台。旧片段须先认领，原始截图和时间记录可单独导出。')
        self.sessions = []
        self.session_box = ttk.Combobox(history, state='readonly', width=42)
        self.session_box.pack(fill='x', pady=(0, 12))
        actions = ttk.Frame(history, style='Paper.TFrame')
        actions.pack(fill='x')
        self.export_button = view.button(actions, 'clip-export', '导出 BP 采集包', primary=True)
        self.export_button.configure(command=self.export)
        self.analysis_button = view.button(actions, 'clip-analysis', '送往分析工作台')
        self.analysis_button.configure(command=self.open_analysis)
        self.claim = view.button(actions, 'clip-claim', '认领旧局')
        self.claim.configure(command=self.claim_selected)
        self.register_button = view.button(actions, 'clip-register', '登记用户与设备')
        self.register_button.configure(command=self.register_identity)
        actions = ttk.Frame(history, style='Paper.TFrame')
        actions.pack(fill='x', pady=(10, 8))
        self.cloud = None
        self.role = None
        self.authorized = False
        self.enabled = False
        self.closed = False
        self.cloud_status = tk.StringVar(value='云同步未开启。可离线录制和导出。')
        self.toggle = view.button(actions, 'clip-cloud', '开启 BP 云同步')
        self.toggle.configure(command=self.toggle_cloud)
        self.retry = view.button(actions, 'clip-retry', '重试同步')
        self.retry.configure(command=self.retry_cloud, state='disabled')
        view.note(history, variable=self.cloud_status)
        view.note(history, '云同步仅发布已授权角色的连续 BP。清单发布后，请在 Mac 核对验收入库情况。旧局认领只改本地归属。')
        if store:
            self.role_changed()
        self.update({})

    def register_identity(self):
        if self.store is None:
            self.cloud_status.set('当前运行模式没有本地身份存储。')
            return
        identity = self.store.identity()
        if identity.get('registered'):
            self.cloud_status.set(f"已登记：{identity.get('display_name', '')} · {identity.get('device_name', '')}")
            return
        display = simpledialog.askstring('登记用户', '请输入显示名', parent=self.view.root)
        if display is None:
            return
        device = simpledialog.askstring('登记设备', '请输入设备名', parent=self.view.root)
        if device is None:
            return
        try:
            value = self.store.register_identity(display, device)
        except (ValueError, RuntimeError) as error:
            self.cloud_status.set(str(error))
            return
        self.cloud_status.set(f"已登记：{value['display_name']} · {value['device_name']}")
        if self.store.cloud_sync_enabled():
            self._start_cloud()

    def _new_cloud(self):
        from .bp_cloud import CloudSync
        kwargs = {'collector_id': self.clips.collector_id}
        if self.store is not None:
            kwargs['store'] = self.store
        return CloudSync(self.clips.directory, **kwargs)

    def _start_cloud(self):
        if self.cloud is None:
            self.cloud = self._new_cloud()
        self.cloud.start()
        self.enabled = True
        if self.store is None:
            self.toggle.configure(text='暂停 BP 云同步')
            self.retry.configure(state='normal')

    def _restore_cloud(self):
        if self.store is None:
            return
        try:
            if self.store.cloud_sync_enabled() and self.store.identity().get('registered'):
                self._start_cloud()
        except (RuntimeError, ValueError):
            self.cloud_status.set('本地身份配置损坏，请保留数据目录')

    def role_changed(self):
        self.labels = {r['role_id']: role_label(r) for r in self.store.list_roles()}
        self.role = self.store.current_role()
        local = bool(self.role and self.role.get('local_trial'))
        self.register_button.configure(state='disabled' if local else 'normal')
        self.authorized = bool(self.role and not local and self.role['cloud_enabled'] and
                               self.store.cloud_sync_enabled())
        if self.authorized and not self.enabled and not self.closed:
            self._restore_cloud()
        ready = self.authorized and self.enabled and self.cloud.credentials_match()
        self.toggle.configure(text='暂停本角色同步' if self.authorized else '开启本角色同步',
                              state='normal' if self.role and not local else 'disabled')
        self.retry.configure(state='normal' if ready else 'disabled')
        self.view.role_cloud.set('BP 云同步已授权' if ready else
                                 'BP 已授权，配置不匹配，请暂停后重新开启' if self.authorized else
                                 'BP 仅本机保存' if self.role else '')

    def toggle_cloud(self):
        if self.store and (not self.role or self.role.get('local_trial')):
            return
        if self.authorized or (self.store is None and self.enabled):
            if self.store:
                self.store.set_role_cloud(self.role['role_id'], False)
                self.role_changed()
                if self.store.cloud_sync_enabled():
                    return  # Other roles may still have work queued.
            if self.cloud:
                self.cloud.stop()
            self.enabled = False
            if self.store is None:
                self.toggle.configure(text='开启 BP 云同步')
                self.retry.configure(state='disabled')
            self.cloud_status.set('已请求停止同步，保留本地片段。')
            return
        scope = (f'角色：{role_label(self.role)}\n仅上传本角色授权后录制的连续 BP，并续传同一目标下的已授权片段。'
                 '不上传认领的旧局、其他采集截图或报告。\n' if self.store else
                 '上传本机全部已结束的连续 BP 片段。\n')
        confirmed = messagebox.askyesno(
            '开启 BP 云同步？', scope +
            '使用本机配置的上海 COS 私有桶和凭据，可能产生费用。整屏截图可能含聊天和姓名。'
            '更换桶或凭据后，其他角色须重新授权。\n\n选“否”仅保存在本机，之后可在“回传分析”开启。',
            parent=self.view.root, default=messagebox.NO)
        if not confirmed or self.closed:
            return
        try:
            if self.store:
                if not self.store.identity().get('registered'):
                    self.register_identity()
                    if not self.store.identity().get('registered'):
                        return
                if self.cloud is None:
                    self.cloud = self._new_cloud()
                self.cloud.enable()
            self._start_cloud()
            if self.store:
                self.role_changed()
                self.view.notice.set(f'{role_label(self.role)} 已授权连续 BP 云同步。')
        except (ImportError, ValueError, OSError, RuntimeError):
            message = '未能开启 BP 云同步，请检查 COS 配置。仍可离线录制和导出。'
            self.cloud_status.set(message)
            self.view.notice.set(message)

    def retry_cloud(self):
        if self.enabled and self.cloud:
            self.cloud.stop()
            join = getattr(self.cloud, 'join', None)
            if join:
                join(timeout=2)
            self.cloud.start()

    def close(self):
        self.closed = True
        self.session_box.configure(state='disabled')
        self.register_button.configure(state='disabled')
        self.claim.configure(state='disabled')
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
                f"{self.owner(s)} · {s['started_at'][:19]} · {s['frames']} 帧 · {s['session_id'][:8]}"
                for s in sessions]
            if sessions:
                self.session_box.current(next((i for i, s in enumerate(sessions)
                                               if s['session_id'] == selected), 0))
            else:
                self.session_box.set('')
        enabled = sessions and 'clip-export' not in jobs
        self.export_button.configure(state='normal' if enabled else 'disabled')
        index = self.session_box.current()
        selected = sessions[index] if 0 <= index < len(sessions) else None
        undo = selected and selected.get('role_claimed')
        mutable = selected and self.store and not self.recorder.active and (
            undo or (self.role and not selected.get('role_id')))
        self.claim.configure(text='撤回认领' if undo else '认领旧局',
                             state='normal' if mutable else 'disabled')
        self.analysis_button.configure(state='normal' if enabled and self.can_analyze(selected) else 'disabled')

    def owner(self, session):
        if not self.store:
            return '归属未知'
        label = self.labels.get(session.get('role_id'), '归属未知')
        return label + ('（认领）' if session.get('role_claimed') else '')

    def can_analyze(self, session):
        return session and (not self.store or (self.role and session.get('role_id') == self.role['role_id']))

    def claim_selected(self):
        index = self.session_box.current()
        if self.store and not self.recorder.active and 0 <= index < len(self.sessions):
            session = self.sessions[index]
            if claim_record(self.view, self.store, session, '连续 BP', self.owner(session)) and self.on_claim:
                self.on_claim(session['session_id'])
            self.update_history({})

    def open_analysis(self):
        index = self.session_box.current()
        if index < 0 or index >= len(self.sessions):
            return
        if self.can_analyze(self.sessions[index]):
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
        self.update_history(jobs)
        if self.store:
            status = self.cloud.status() if self.enabled else '后台同步未运行'
            scope = self.view.role_cloud.get() if self.role else '请在采集页选择角色'
            self.cloud_status.set(f'{scope} · 本机共保存 {len(self.sessions)} 段 · 全部授权角色：{status}')
        elif self.enabled:
            self.cloud_status.set(self.cloud.status())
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
