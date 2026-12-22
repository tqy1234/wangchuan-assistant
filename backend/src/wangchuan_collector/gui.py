"""Tk controller. Device/file/network/DB work runs off-thread; view owns layout."""
from __future__ import annotations

import os
import hashlib
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog

from .bp_clips_gui import ClipPanel
from .bp_manifest import MAX_MANIFEST, parse_manifest, redirected
from .gui_layout import CollectorView
from .role_gui import RolePanel, claim_record
from .pages import LABELS, PageProblem
from .transport import HttpTransport


def open_folder(path: Path):
    if os.name == 'nt':
        os.startfile(str(path))
    elif sys.platform == 'darwin':
        subprocess.run(['open', str(path)], check=True)
    else:
        subprocess.run(['xdg-open', str(path)], check=True)


def run_gui(store, adb, recorder, sync, config, *, replay=None, replay_server=None, keyframes=False,
            research=None):
    if keyframes:
        store.select_local_trial()
    root = tk.Tk()
    view = CollectorView(root, keyframes=keyframes, replay_enabled=bool(replay),
                         data_directory=store.directory, config=config, release_enabled=store.release_acked(),
                         research_enabled=research is not None)
    if keyframes:
        view.show('capture')
    messages, closing, jobs = queue.Queue(), threading.Event(), {}
    devices, export_sessions = [], []
    pages = list(LABELS)
    last_template = None
    monitor_thread = None

    def job(key, work):
        if closing.is_set() or key in jobs:
            return
        if key == 'export-report' and replay_panel:
            replay_panel.set_exporting(True)
        def run():
            try:
                work()
            except Exception:
                messages.put(('notice', '操作未完成，请检查设备、地址或目标文件权限；已有数据保留。'))
            finally:
                messages.put(('done', key))
        thread = threading.Thread(target=run, name=f'collector-{key}', daemon=True)
        jobs[key] = thread
        thread.start()

    def discover():
        def work():
            result = adb.discover()
            messages.put(('devices', [d for d in result['devices'] if d['state'] == 'device'], result['message']))
        job('discover', work)

    def selected_device():
        index = view.device_box.current()
        return devices[index]['id'] if 0 <= index < len(devices) else None

    def start():
        if closing.is_set():
            return
        device = selected_device()
        if device:
            if recorder.active or not roles.confirm(view.device_box.get()) or closing.is_set():
                return
            roles.lock(True)
            recorder.start(device)
            view.notice.set('采集已请求。正常游玩即可；候选报告随关键帧逐步更新。')
        else:
            view.notice.set('请先发现并选择一台在线 MuMu。')

    def stop():
        recorder.stop()
        view.notice.set('已请求停止，正在保存末帧；停止完成前请保持程序打开。')

    def calibrate(read, message):
        page = pages[view.page_box.current()]
        def work():
            try:
                recorder.pages.calibrate(read(), page)
            except PageProblem as exc:
                messages.put(('notice', f'页面模板未保存：{exc}'))
            else:
                messages.put(('notice', f'{LABELS[page]}模板已保存。{message}'))
        job('calibrate', work)

    def calibrate_screen():
        device = selected_device()
        if not device:
            view.notice.set('先到“采集”发现并选择设备，再让游戏停留在要校准的页面。')
            return
        # MuMuAdb serializes screenshots with its own lock, as in the previous GUI.
        calibrate(lambda: adb.screenshot(device), '确认画面类型正确后，可回到采集页继续。')

    def calibrate_file():
        source = filedialog.askopenfilename(parent=root, title='选择对应页面的 PNG',
            initialdir=str(store.directory / 'images'), filetypes=[('PNG 截图', '*.png')])
        if source:
            def read():
                with Path(source).open('rb') as stream:
                    return stream.read(20 * 1024 * 1024 + 1)
            calibrate(read, '若选错了页面，请清除校准后重新选择。')

    def clear_template():
        page = pages[view.page_box.current()]
        def work():
            recorder.pages.clear(page)
            messages.put(('notice', f'{LABELS[page]}本机校准已清除；有内置参考则恢复，否则保持未启用。'))
        job('calibrate', work)

    def start_sync():
        if sync.thread is None:
            sync.start()
        else:
            sync.wake.set()

    def pair():
        address, code = view.server.get().strip(), view.code.get().strip()
        view.code.set('')
        if not address or not code:
            view.notice.set('请填写 Mac 接收地址与配对码。本地采集不需要配对。')
            return
        def work():
            transport = HttpTransport(address)
            token = transport.pair(code, store.collector_id)
            store.save_config(transport.server, token)
            sync.configure(HttpTransport(transport.server, token))
            start_sync()
            messages.put(('paired',))
            messages.put(('notice', '配对成功，后台回传已开启。本地报告仍保留在本机。'))
        job('pair', work)

    def retention():
        if 'retention' in jobs:
            view.release.set(not view.release.get())
            return
        enabled = view.release.get()
        def work():
            try:
                store.set_release_acked(enabled)
            except Exception:
                messages.put(('release-failed', not enabled))
            else:
                messages.put(('notice', '旧策略保留设置已保存；报告引用的图片仍受保护。'))
        job('retention', work)

    def claim_capture():
        index = view.session_box.current()
        if not recorder.active and 0 <= index < len(export_sessions):
            session = export_sessions[index]
            claim_record(view, store, session, '采集会话', roles.label(session.get('role_id')))

    def export_capture():
        index = view.session_box.current()
        if not 0 <= index < len(export_sessions):
            view.notice.set('先停止采集，再选择一个已停止或中断的会话。')
            return
        session = export_sessions[index]
        if session['released']:
            view.notice.set('旧会话部分截图已清理，不能完整导出采集包；请核对 Mac 上的原图。')
            return
        destination = filedialog.asksaveasfilename(parent=root, title='导出供 Mac 导入的采集包',
            defaultextension='.zip', initialfile=f"wangchuan-capture-{session['id']}.zip", filetypes=[('ZIP 采集包', '*.zip')])
        if destination:
            def work():
                if Path(destination).resolve().is_relative_to(store.directory.resolve()):
                    messages.put(('notice', '采集包请保存到桌面或其他位置，不能放在程序数据目录内。'))
                    return
                store.export(session['id'], Path(destination))
                messages.put(('notice', '采集包已导出。可在 Mac“Windows 接入”校验并导入；不会自动确认完整对局。'))
            job('export-capture', work)

    def show_weekly():
        from wangchuan_research.weekly_gui import open_weekly
        open_weekly(root, store, workspace=research)

    def show_practice():
        from wangchuan_research.six_practice_gui import open_practice
        role = store.current_role()
        pool = trial.practice_pool() if role and trial else ()
        open_practice(root, role_id=role['role_id'] if role else '', pool=pool)

    if research is not None:
        view.buttons['six-practice'].configure(command=show_practice)

    callbacks = {'weekly': show_weekly, 'capture-weekly': show_weekly,
                 'discover': discover, 'start': start, 'stop': stop, 'stop-top': stop,
                 'calibrate-screen': calibrate_screen, 'calibrate-file': calibrate_file,
                 'clear-template': clear_template, 'pair': pair, 'capture-export': export_capture,
                 'retry-sync': start_sync, 'capture-claim': claim_capture,
                 'open-data': lambda: job('open-data', lambda: open_folder(store.directory))}
    for key, callback in callbacks.items():
        view.buttons[key].configure(command=callback)
    if not keyframes:
        view.retention_box.configure(command=retention)

    if hasattr(research, 'attach_collector'):
        research.attach_collector(store)

    def claim_changed(session_id):
        if trial and trial.pending_clip and trial.pending_clip['session_id'] == session_id:
            trial.invalidate()
            trial.pending_clip = None
            trial.clip_status.set('片段归属已变化，请重新选择片段。')
        if research is not None:
            research.refresh_bp_claim(session_id)

    def send_clip_to_analysis(session):
        if research is None:
            messages.put(('notice', '分析工作台未启用，请在 Mac 端导入后再分析。'))
            return
        try:
            manifest = recorder.clips.directory / session['session_id'] / 'manifest.json'
            if redirected(manifest) or redirected(manifest.parent) or manifest.stat().st_size > MAX_MANIFEST:
                raise ValueError('片段清单路径或大小无效')
            raw = manifest.read_bytes()
            data = parse_manifest(raw, session['session_id'])
            if (data['collector_id'] != store.collector_id or data['expected_frames'] != session['frames']
                    or (data.get('role_id') and data['role_id'] != session.get('role_id'))):
                raise ValueError('片段归属或帧数有变')
            digest = hashlib.sha256(raw).hexdigest()
            entry = research.register_bp_clip(
                session['session_id'], frame_count=session['frames'],
                manifest_sha256=digest, collector_id=store.collector_id,
                role_id=session.get('role_id'), frames=data['frames'])
        except (OSError, ValueError, RuntimeError):
            messages.put(('notice', '片段未登记到分析工作台，原始采集数据已保留。'))
            return
        view.show('coach')
        if trial is not None:
            trial.open_clip(entry)
        messages.put(('notice', f"BP 片段已进入分析待办，当前状态为 {entry['status']}。请先审核版本和字段。"))

    clips = (ClipPanel(view, recorder, job, messages, store=store,
                       on_analysis=send_clip_to_analysis, on_claim=claim_changed)
             if hasattr(recorder, 'clips') else None)
    def role_changed():
        if trial:
            trial.switch_role(store.current_role(), collector_id=store.collector_id)
        if clips:
            clips.role_changed()

    roles = RolePanel(view, store, recorder, role_changed)
    replay_panel = None
    if replay:
        from .replay_gui import ReplayPanel
        replay_panel = ReplayPanel(view.replay_host, replay, replay_server, job, messages,
                                   on_selection=view.report_export_hint.set,
                                   on_available=lambda enabled: view.buttons['report-export'].configure(
                                       state='normal' if enabled else 'disabled'))
        view.buttons['report-export'].configure(command=replay_panel.export)

    research_panel = None
    trial = None

    def monitor():
        budget = recorder.policy.budget_bytes
        next_scan = 0
        warned = None
        while not closing.is_set():
            try:
                sessions = store.sessions()
                with store.lock:
                    warning = store.image_bytes * 5 >= budget * 4
                messages.put(('status', store.pending_count(), sessions))
                if time.monotonic() >= next_scan or warning != warned:
                    usage = store.storage_usage(budget)
                    messages.put(('storage', usage, budget))
                    warned = usage['warning']
                    next_scan = time.monotonic() + 10
                if replay:
                    owners = {s['id']: s.get('role_id') for s in sessions}
                    summaries = [{'role_id': owners.get(r['session_id']),
                                  'session_id': r['session_id'], 'started_at': r['started_at'],
                                  'matches': len(r['records']), 'revision': r['revision'],
                                  'state': r['session_state']} for r in replay.replay.list_reports()]
                    messages.put(('replay-status', summaries, replay.last_error))
            except Exception:
                messages.put(('notice', '读取本地状态失败，请保留数据目录。'))
            closing.wait(1)

    def close():
        if not closing.is_set():
            closing.set()
            roles.lock(True)
            recorder.stop()
            sync.stop()
            if clips:
                clips.close()
            view.status_short.set('正在安全退出')
            view.notice.set('等待末帧、传输及导出完成，随后关闭程序。')
            for button in view.buttons.values():
                button.configure(state='disabled')
            for widget in (view.device_box, view.session_box, view.page_box, view.server_entry, view.code_entry):
                widget.configure(state='disabled')
            if replay_panel:
                replay_panel.disable()
            if trial:
                trial.close()
            if research_panel:
                research_panel.disable()
            if not keyframes:
                view.retention_box.configure(state='disabled')

    root.protocol('WM_DELETE_WINDOW', close)
    paired = bool(config)
    last_active = False

    def poll():
        nonlocal devices, export_sessions, paired, last_active, last_template
        while True:
            try:
                event = messages.get_nowait()
            except queue.Empty:
                break
            kind = event[0]
            if kind == 'done':
                jobs.pop(event[1], None)
                if event[1] == 'export-report' and replay_panel:
                    replay_panel.set_exporting(False)
            elif kind == 'notice':
                view.notice.set(event[1])
            elif kind == 'paired':
                paired = True
            elif kind == 'release-failed':
                view.release.set(event[1])
                view.notice.set('清理设置未保存，已恢复原值。')
            elif kind == 'devices':
                prior = selected_device()
                devices = event[1]
                view.device_box['values'] = [d['label'] for d in devices]
                if devices:
                    view.device_box.current(next((i for i, d in enumerate(devices) if d['id'] == prior), 0))
                else:
                    view.device_box.set('未发现在线 MuMu')
                if devices:
                    view.notice.set(event[2])
                else:
                    example = '也可先看离线示例。' if research is not None else '可先查看本地复盘。'
                    view.notice.set(f'{event[2]} 启动 MuMu 并开启 ADB 后点「重新发现」。{example}')
                view.buttons['discover'].configure(text='重新发现')
            elif kind == 'replay-status' and replay_panel:
                replay_panel.update([dict(row, owner=roles.label(row['role_id'])) for row in event[1]], event[2])
            elif kind == 'storage':
                view.show_storage(*event[1:])
            elif kind == 'status':
                pending, all_sessions = event[1:]
                if keyframes and sync.thread is None:
                    view.sync_status.set('局域网回传已关闭。本机试用内容不会回传。' +
                                         ('点击「恢复回传」使用已有配对。' if paired else ''))
                    view.buttons['retry-sync'].configure(text='恢复回传', state='normal' if paired else 'disabled')
                else:
                    view.buttons['retry-sync'].configure(text='重试同步', state='normal')
                    view.sync_status.set(f"待传截图 {pending} 张 · {sync.last_error or sync.last_success or '等待回传'}" if paired
                                     else f'局域网未配对：{pending} 张普通采集截图待传。BP 云同步单独设置。')
                sessions = [s for s in all_sessions if s['state'] in ('stopped', 'interrupted')]
                if sessions != export_sessions:
                    index = view.session_box.current()
                    selected = export_sessions[index]['id'] if 0 <= index < len(export_sessions) else None
                    export_sessions = sessions
                    view.session_box['values'] = [f"{roles.label(s.get('role_id'))} · {s['started_at'][:19]} · {s['frames']} 帧 · "
                        f"{'中断' if s['state'] == 'interrupted' else '已停止'} · {s['id'][:8]}"
                        f"{'（部分已清理）' if s['released'] else ''}" for s in sessions]
                    if sessions:
                        view.session_box.current(next((i for i, s in enumerate(sessions) if s['id'] == selected), 0))
                    else:
                        view.session_box.set('')
                current = next((s for s in all_sessions if s['id'] == recorder.session_id), None)
                view.capture_summary.set(f"当前会话 {current['id'][:8]}　已保存 {current['frames']} 张正式截图" if current
                                         else f'本地已有 {len(all_sessions)} 个采集会话。开始后会逐步生成候选报告。')
        active = recorder.active
        if last_active and not active and replay:
            replay.request()
        last_active = active
        view.capture_status.set(recorder.status)
        if not closing.is_set():
            roles.lock(active)
            index = view.session_box.current()
            selected = export_sessions[index] if 0 <= index < len(export_sessions) else None
            undo = selected and selected.get('role_claimed')
            mutable = selected and not active and (undo or not selected.get('role_id'))
            view.buttons['capture-claim'].configure(text='撤回认领' if undo else '认领旧局',
                                                    state='normal' if mutable else 'disabled')
            if clips:
                clips.update(jobs)
            view.status_short.set('采集任务运行中' if active else '已就绪' if devices else
                                  '可离线复盘' if view.current == 'coach' else '等待设备')
            view.buttons['start'].configure(state='disabled' if active or not devices else 'normal')
            view.buttons['stop'].configure(state='normal' if active else 'disabled')
            view.buttons['stop-top'].configure(state='normal' if active else 'disabled')
            view.buttons['discover'].configure(state='disabled' if active or 'discover' in jobs else 'normal')
            view.device_box.configure(state='disabled' if active else 'readonly')
            for key in ('calibrate-screen', 'calibrate-file', 'clear-template'):
                view.buttons[key].configure(state='disabled' if 'calibrate' in jobs else 'normal')
            local = bool((store.current_role() or {}).get('local_trial'))
            view.buttons['pair'].configure(state='disabled' if local or 'pair' in jobs else 'normal')
            if local:
                view.buttons['retry-sync'].configure(state='disabled')
            if not keyframes:
                view.retention_box.configure(state='disabled' if 'retention' in jobs else 'normal')
        ready, active_templates = recorder.pages.ready(), recorder.pages.active()
        template = (frozenset(ready), frozenset(active_templates), recorder.pages.message)
        if template != last_template:
            last_template = template
            view.template_status.set(recorder.pages.message or '\n'.join(
                f"{label}：{'本机已校准' if key in ready else '内置16:9参考' if key in active_templates else '未启用，请校准'}"
                for key, label in LABELS.items()))
        if closing.is_set() and not recorder.active and not jobs and replay:
            replay.stop()
        if closing.is_set() and not recorder.active and not jobs and not monitor_thread.is_alive() and (
                sync.thread is None or not sync.thread.is_alive()) and (
                clips is None or clips.cloud is None or not clips.cloud.is_alive()) and (
                replay is None or replay.thread is None or not replay.thread.is_alive()):
            root.destroy()
            return
        root.after(150, poll)

    try:
        if research is not None:
            from wangchuan_research.gui import ResearchPanel
            research_panel = ResearchPanel(root, view.research_host, view.feedback_host, research,
                                           job, view.notice.set)
            if getattr(research, 'directory', None) is not None:
                from wangchuan_research.trial_gui import TrialPanel
                trial = TrialPanel(view.pages['coach'].body, research, job, view.show, recorder=recorder)
                if role := store.current_role():
                    trial.switch_role(role, collector_id=store.collector_id)
                view.coach_visibility = trial.set_visible
                trial.set_visible(view.current == 'coach')
        monitor_thread = threading.Thread(target=monitor, name='collector-status', daemon=True)
        monitor_thread.start()
        if keyframes:
            discover()
        else:
            sync.start()
        if replay:
            replay.start()
        root.after(100, poll)
        root.mainloop()
    finally:
        recorder.stop()
        sync.stop()
        closing.set()
        if clips and clips.cloud:
            clips.cloud.stop()
            clips.cloud.join()
        for thread in (recorder.thread, sync.thread, monitor_thread, *jobs.values()):
            if thread and thread.is_alive():
                thread.join()
        if replay:
            replay.stop()
            if replay.thread:
                replay.thread.join()
