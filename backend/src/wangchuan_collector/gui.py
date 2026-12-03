"""Tk owns widgets only; ADB, HTTP, queue reads and ZIP work run off-thread."""
from __future__ import annotations

import queue
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from .pages import LABELS, PageProblem
from .transport import HttpTransport


def run_gui(store, adb, recorder, sync, config, *, replay=None, replay_server=None, keyframes=False):
    root = tk.Tk()
    root.title("忘川 · MuMu 独立采集器" + ("（关键帧＋本地复盘）" if keyframes else ""))
    root.geometry("750x710" if not replay else "750x800")
    root.minsize(650, 680)
    root.option_add("*Font", "{Microsoft YaHei UI} 10")
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(1, weight=1)
    messages = queue.Queue()
    closing = threading.Event()
    jobs = {}
    devices, export_sessions = [], []
    pages = list(LABELS)
    capture_status = tk.StringVar(value="未开始采集")
    template_status = tk.StringVar()
    sync_status = tk.StringVar(value="等待状态…")
    notice = tk.StringVar(value="启动 MuMu 后，先发现并选择设备。")
    server = tk.StringVar(value=config.get("server", "http://"))
    code = tk.StringVar()
    release = tk.BooleanVar(value=store.release_acked())

    ttk.Label(frame, text="忘川 · 连续游戏采集", font=("Microsoft YaHei UI", 17, "bold")).grid(
        row=0, column=0, columnspan=3, sticky="w", pady=(0, 16))
    ttk.Label(frame, text="MuMu 设备").grid(row=1, column=0, sticky="w")
    device_box = ttk.Combobox(frame, state="readonly")
    device_box.grid(row=1, column=1, sticky="ew", padx=10)

    def job(key, work):
        if closing.is_set() or key in jobs:
            return
        def run():
            try:
                work()
            except Exception:
                messages.put(("notice", "操作失败，请检查地址、配对码、设备或目标文件权限；已有数据保留。"))
            finally:
                messages.put(("done", key))
        thread = threading.Thread(target=run, name=f"collector-{key}", daemon=True)
        jobs[key] = thread
        thread.start()

    def discover():
        def work():
            result = adb.discover()
            messages.put(("devices", [d for d in result["devices"] if d["state"] == "device"], result["message"]))
        job("discover", work)

    ttk.Button(frame, text="发现 MuMu", command=discover).grid(row=1, column=2)
    controls = ttk.Frame(frame)
    controls.grid(row=2, column=1, columnspan=2, sticky="w", padx=10, pady=12)

    def start():
        index = device_box.current()
        if 0 <= index < len(devices):
            recorder.start(devices[index]["id"])
            if replay:
                replay.start()
        else:
            notice.set("请先发现并选择一台在线 MuMu。")

    start_button = ttk.Button(controls, text="开始采集", command=start)
    start_button.pack(side="left", padx=(0, 12))
    ttk.Button(controls, text="停止采集", command=recorder.stop).pack(side="left")
    ttk.Label(frame, textvariable=capture_status, wraplength=680).grid(
        row=3, column=0, columnspan=3, sticky="w", pady=(0, 8))
    limits = ttk.Frame(frame)
    limits.grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 8))
    limit_text = ("关键帧模式：仅 BP／对决／战斗／结果／历史页保留正式 PNG，其余画面只留低清诊断（≤64 MiB）。\n"
                  "BP 保留末帧与有限变化候选（不是锁定确认）；每段对决／结果保留一张候选；战斗每段首张。\n"
                  "容量满即停止，不回收已同步截图；本地报告会固定引用的截图。"
                  if keyframes else
                  "每 2 秒观察 · 变化帧至少间隔 6 秒 · 静止画面每 30 秒保留 · 战斗／大厅／好友页约每分钟 1 张\n"
                  "每次会话最多 4 小时；本地 PNG 总量上限 4 GiB。未确认的截图任何情况下都不会删除。")
    ttk.Label(limits, text=limit_text, wraplength=680).pack(anchor="w")

    def retention():
        # One-row write on a click; done here so the box can never disagree with the store.
        try:
            store.set_release_acked(release.get())
        except Exception:
            release.set(not release.get())
            notice.set("清理设置未保存；请保留数据目录后重试。")
        else:
            notice.set("空间不足时将先清理 Mac 已确认的截图；清理过的会话不能再导出 ZIP。" if release.get()
                       else "已关闭自动清理：本机截图全部保留，空间达到上限时直接停止采集。")

    if not keyframes:
        ttk.Checkbutton(limits, variable=release, command=retention,
                        text="空间不足时自动清理 Mac 已确认的截图（清理过的会话不能再导出 ZIP；关闭则达到上限即停止）"
                        ).pack(anchor="w", pady=(4, 0))
    else:
        ttk.Label(limits, text="关键帧模式不提供自动清理：本地复盘引用的截图全部保留，直到手动归档。",
                  foreground="#986115").pack(anchor="w", pady=(4, 0))

    replay_panel = None
    if replay:
        from .replay_gui import ReplayPanel
        replay_panel = ReplayPanel(frame, 5, replay, replay_server, job, messages)
    templates = ttk.Frame(frame)
    templates.grid(row=6, column=0, columnspan=3, sticky="w")
    ttk.Label(templates, text="页面模板").pack(side="left")
    page_box = ttk.Combobox(templates, state="readonly", width=8, values=[LABELS[p] for p in pages])
    page_box.current(0)
    page_box.pack(side="left", padx=10)

    def calibrate(read, done):
        page = pages[page_box.current()]
        def work():
            try:
                recorder.pages.calibrate(read(), page)
            except PageProblem as exc:
                messages.put(("notice", f"页面模板未保存：{exc}"))
            else:
                messages.put(("notice", f"{LABELS[page]}模板已保存（每页保留最近两张）。{done}"))
        job("calibrate", work)

    def calibrate_screen():
        index = device_box.current()
        if not 0 <= index < len(devices):
            notice.set("请先发现并选择一台在线 MuMu。")
            return
        device = devices[index]["id"]
        calibrate(lambda: adb.screenshot(device), "请确认校准时模拟器正显示该页面，否则请清除后重做。")

    def calibrate_file():
        source = filedialog.askopenfilename(parent=root, title="选择一张该页面的本机截图",
                                            initialdir=str(store.directory / "images"),
                                            filetypes=[("PNG 截图", "*.png")])
        if source:
            def read():
                with Path(source).open("rb") as stream:
                    return stream.read(20 * 1024 * 1024 + 1)
            calibrate(read, "请确认所选截图是该页面，否则请清除后重做。")

    def clear_template():
        page = pages[page_box.current()]
        def work():
            recorder.pages.clear(page)
            messages.put(("notice", f"{LABELS[page]}本机校准已清除，已恢复内置 16:9 默认模板。"))
        job("calibrate", work)

    ttk.Button(templates, text="用当前画面校准", command=calibrate_screen).pack(side="left")
    ttk.Button(templates, text="用 PNG 文件校准…", command=calibrate_file).pack(side="left", padx=8)
    ttk.Button(templates, text="清除", command=clear_template).pack(side="left")
    ttk.Label(frame, textvariable=template_status, wraplength=680).grid(
        row=7, column=0, columnspan=3, sticky="w", pady=(6, 8))
    ttk.Separator(frame).grid(row=8, column=0, columnspan=3, sticky="ew", pady=8)
    ttk.Label(frame, text="Mac 接收地址").grid(row=9, column=0, sticky="w")
    ttk.Entry(frame, textvariable=server).grid(row=9, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=5)
    ttk.Label(frame, text="一次性配对码").grid(row=10, column=0, sticky="w")
    ttk.Entry(frame, textvariable=code, show="•").grid(row=10, column=1, sticky="ew", padx=10, pady=5)

    def pair():
        address, pairing_code = server.get(), code.get()
        code.set("")
        def work():
            transport = HttpTransport(address)
            token = transport.pair(pairing_code, store.collector_id)
            store.save_config(transport.server, token)
            sync.configure(HttpTransport(transport.server, token))
            messages.put(("notice", "配对成功，后台同步已开启。"))
        job("pair", work)

    ttk.Button(frame, text="配对", command=pair).grid(row=10, column=2)
    ttk.Label(frame, text="仅使用你信任的局域网或私有组网地址。断网时继续采集，恢复连接后自动重试。",
              wraplength=680).grid(row=11, column=0, columnspan=3, sticky="w", pady=8)
    ttk.Label(frame, textvariable=sync_status, wraplength=680).grid(row=12, column=0, columnspan=3, sticky="w")
    ttk.Button(frame, text="立即重试同步", command=sync.wake.set).grid(row=13, column=0, columnspan=3, sticky="w", pady=8)
    ttk.Separator(frame).grid(row=14, column=0, columnspan=3, sticky="ew", pady=8)
    ttk.Label(frame, text="离线会话").grid(row=15, column=0, sticky="w")
    session_box = ttk.Combobox(frame, state="readonly")
    session_box.grid(row=15, column=1, sticky="ew", padx=10)

    def export():
        index = session_box.current()
        if not 0 <= index < len(export_sessions):
            notice.set("请先停止采集，再选择需要导出的会话。")
            return
        session = export_sessions[index]
        if session["released"]:
            notice.set("此会话的部分截图已由 Mac 确认并在本机清理，无法再导出完整离线包；原图在 Mac。")
            return
        destination = filedialog.asksaveasfilename(parent=root, title="导出离线采集包", defaultextension=".zip",
                                                   initialfile=f"wangchuan-{session['id']}.zip",
                                                   filetypes=[("ZIP 离线包", "*.zip")])
        if destination:
            def work():
                store.export(session["id"], Path(destination))
                messages.put(("notice", "离线 ZIP 已导出。中断会话仍按中断素材处理，不能视为完整采集。"
                              if session["state"] == "interrupted" else "离线 ZIP 已导出。"))
            job("export", work)

    ttk.Button(frame, text="导出 ZIP", command=export).grid(row=15, column=2)
    ttk.Label(frame, text="“中断”表示未明确结束；导出结束时间采用最后已保存观察，不代表完整会话。",
              wraplength=680).grid(row=16, column=0, columnspan=3, sticky="w", pady=8)
    ttk.Label(frame, textvariable=notice, wraplength=680, foreground="#245979").grid(
        row=17, column=0, columnspan=3, sticky="w", pady=8)

    def monitor():
        while not closing.is_set():
            try:
                messages.put(("status", store.pending_count(), store.sessions()))
                if replay:
                    summaries = [{"session_id": r["session_id"], "started_at": r["started_at"],
                                  "matches": len(r["records"]), "revision": r["revision"]}
                                 for r in replay.replay.list_reports()]
                    messages.put(("replay-status", summaries, replay.last_error))
            except Exception:
                messages.put(("notice", "读取本地状态失败；请保留数据目录。"))
            closing.wait(1)

    monitor_thread = threading.Thread(target=monitor, name="collector-status", daemon=True)
    monitor_thread.start()

    def close():
        if not closing.is_set():
            closing.set()
            recorder.stop()
            sync.stop()
            notice.set("正在停止采集并保存状态，请稍候…")
            for widget in (start_button, device_box, session_box, page_box):
                widget.configure(state="disabled")

    root.protocol("WM_DELETE_WINDOW", close)

    def poll():
        nonlocal devices, export_sessions
        while True:
            try:
                message = messages.get_nowait()
            except queue.Empty:
                break
            if message[0] == "done":
                jobs.pop(message[1], None)
            elif message[0] == "notice":
                notice.set(message[1])
            elif message[0] == "replay-status" and replay_panel:
                replay_panel.update(message[1], message[2])
            elif message[0] == "devices":
                devices = message[1]
                device_box["values"] = [d["label"] for d in devices]
                if devices:
                    device_box.current(0)
                notice.set(message[2])
            elif message[0] == "status":
                sync_status.set(f"待传截图：{message[1]}　{sync.last_error or sync.last_success or '等待同步'}")
                sessions = [s for s in message[2] if s["state"] in ("stopped", "interrupted")]
                if sessions != export_sessions:
                    selected = session_box.current()
                    selected_id = export_sessions[selected]["id"] if 0 <= selected < len(export_sessions) else None
                    export_sessions = sessions
                    session_box["values"] = [f"{'中断' if s['state'] == 'interrupted' else '已停止'} · "
                                              f"{s['started_at'][:19]} · {s['frames']} 帧"
                                              f"{'（部分已清理）' if s['released'] else ''} · {s['id']}" for s in sessions]
                    if sessions:
                        session_box.current(next((i for i, s in enumerate(sessions) if s["id"] == selected_id), 0))
        capture_status.set(recorder.status)
        ready = recorder.pages.ready()
        active = recorder.pages.active()
        template_status.set(recorder.pages.message or "　".join(
            f"{LABELS[p]}：{'已校准' if p in ready else ('默认16:9' if p in active else '未启用')}" for p in pages)
            + "\n非 16:9 分辨率请在对应画面重新校准；战斗页在底部行动条可见、无技能特写时校准。"
              + ("关键帧模式诊断图降频保存，上限64 MiB；结算/历史需本机校准。" if keyframes else
                 "每次观察另存一张本机低清时间线图供核对。"))
        if closing.is_set() and not recorder.active and not jobs and replay:
            replay.stop()  # Capture has already promoted its final held frame.
        start_button.configure(state="disabled" if recorder.active or closing.is_set() else "normal")
        if closing.is_set() and not recorder.active and not jobs and not monitor_thread.is_alive() and (
                sync.thread is None or not sync.thread.is_alive()) and (
                replay is None or replay.thread is None or not replay.thread.is_alive()):
            root.destroy()
            return
        root.after(150, poll)

    sync.start()
    if replay:
        replay.start()
    root.after(100, poll)
    try:
        root.mainloop()
    finally:
        recorder.stop()
        sync.stop()
        closing.set()
        # Capture/export drain before the last report refresh and database shutdown.
        for thread in (recorder.thread, sync.thread, monitor_thread, *jobs.values()):
            if thread and thread.is_alive():
                thread.join()
        if replay:
            replay.stop()
            if replay.thread:
                replay.thread.join()
