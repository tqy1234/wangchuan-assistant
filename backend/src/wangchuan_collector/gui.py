"""Tk owns widgets only; ADB, HTTP, queue reads and ZIP work run off-thread."""
from __future__ import annotations

import queue
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from .transport import HttpTransport


def run_gui(store, adb, recorder, sync, config):
    root = tk.Tk()
    root.title("忘川 · MuMu 独立采集器")
    root.geometry("750x620")
    root.minsize(650, 580)
    root.option_add("*Font", "{Microsoft YaHei UI} 10")
    frame = ttk.Frame(root, padding=20)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(1, weight=1)
    messages = queue.Queue()
    closing = threading.Event()
    jobs = {}
    devices, export_sessions = [], []
    capture_status = tk.StringVar(value="未开始采集")
    sync_status = tk.StringVar(value="等待状态…")
    notice = tk.StringVar(value="启动 MuMu 后，先发现并选择设备。")
    server = tk.StringVar(value=config.get("server", "http://"))
    code = tk.StringVar()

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
        else:
            notice.set("请先发现并选择一台在线 MuMu。")

    start_button = ttk.Button(controls, text="开始采集", command=start)
    start_button.pack(side="left", padx=(0, 12))
    ttk.Button(controls, text="停止采集", command=recorder.stop).pack(side="left")
    ttk.Label(frame, textvariable=capture_status, wraplength=680).grid(
        row=3, column=0, columnspan=3, sticky="w", pady=(0, 8))
    ttk.Label(frame, text="每 2 秒观察 · 变化帧至少间隔 6 秒 · 静止画面每 30 秒保留\n"
                         "每次会话最多 4 小时；本地 PNG 总量上限 4 GiB。达到上限停止，不自动删除截图。",
              wraplength=680).grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 14))
    ttk.Separator(frame).grid(row=5, column=0, columnspan=3, sticky="ew", pady=8)
    ttk.Label(frame, text="Mac 接收地址").grid(row=6, column=0, sticky="w")
    ttk.Entry(frame, textvariable=server).grid(row=6, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=5)
    ttk.Label(frame, text="一次性配对码").grid(row=7, column=0, sticky="w")
    ttk.Entry(frame, textvariable=code, show="•").grid(row=7, column=1, sticky="ew", padx=10, pady=5)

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

    ttk.Button(frame, text="配对", command=pair).grid(row=7, column=2)
    ttk.Label(frame, text="仅使用你信任的局域网或私有组网地址。断网时继续采集，恢复连接后自动重试。",
              wraplength=680).grid(row=8, column=0, columnspan=3, sticky="w", pady=8)
    ttk.Label(frame, textvariable=sync_status, wraplength=680).grid(row=9, column=0, columnspan=3, sticky="w")
    ttk.Button(frame, text="立即重试同步", command=sync.wake.set).grid(row=10, column=0, columnspan=3, sticky="w", pady=8)
    ttk.Separator(frame).grid(row=11, column=0, columnspan=3, sticky="ew", pady=8)
    ttk.Label(frame, text="离线会话").grid(row=12, column=0, sticky="w")
    session_box = ttk.Combobox(frame, state="readonly")
    session_box.grid(row=12, column=1, sticky="ew", padx=10)

    def export():
        index = session_box.current()
        if not 0 <= index < len(export_sessions):
            notice.set("请先停止采集，再选择需要导出的会话。")
            return
        session = export_sessions[index]
        destination = filedialog.asksaveasfilename(parent=root, title="导出离线采集包", defaultextension=".zip",
                                                   initialfile=f"wangchuan-{session['id']}.zip",
                                                   filetypes=[("ZIP 离线包", "*.zip")])
        if destination:
            def work():
                store.export(session["id"], Path(destination))
                messages.put(("notice", "离线 ZIP 已导出。中断会话仍按中断素材处理，不能视为完整采集。"
                              if session["state"] == "interrupted" else "离线 ZIP 已导出。"))
            job("export", work)

    ttk.Button(frame, text="导出 ZIP", command=export).grid(row=12, column=2)
    ttk.Label(frame, text="“中断”表示未明确结束；导出结束时间采用最后已保存观察，不代表完整会话。",
              wraplength=680).grid(row=13, column=0, columnspan=3, sticky="w", pady=8)
    ttk.Label(frame, textvariable=notice, wraplength=680, foreground="#245979").grid(
        row=14, column=0, columnspan=3, sticky="w", pady=8)

    def monitor():
        while not closing.is_set():
            try:
                messages.put(("status", store.pending_count(), store.sessions()))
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
            for widget in (start_button, device_box, session_box):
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
                                              f"{s['started_at'][:19]} · {s['frames']} 帧 · {s['id']}" for s in sessions]
                    if sessions:
                        session_box.current(next((i for i, s in enumerate(sessions) if s["id"] == selected_id), 0))
        capture_status.set(recorder.status)
        start_button.configure(state="disabled" if recorder.active or closing.is_set() else "normal")
        if closing.is_set() and not recorder.active and not jobs and not monitor_thread.is_alive() and (
                sync.thread is None or not sync.thread.is_alive()):
            root.destroy()
            return
        root.after(150, poll)

    sync.start()
    root.after(100, poll)
    try:
        root.mainloop()
    finally:
        recorder.stop()
        sync.stop()
        closing.set()
        # Also protect against exceptional Tk shutdown: do not close SQLite under a worker.
        for thread in (recorder.thread, sync.thread, monitor_thread, *jobs.values()):
            if thread and thread.is_alive():
                thread.join()
