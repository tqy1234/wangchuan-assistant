from __future__ import annotations

import argparse
import json
from pathlib import Path

from wangchuan.capture_adb import MuMuAdb

from .capture import Recorder
from .store import Store, default_data_dir, instance_lock
from .transport import HttpTransport, SyncWorker


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="忘川 Windows MuMu 独立采集器")
    parser.add_argument("--data-dir", type=Path, default=None, help="独立队列和截图目录")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--gui", action="store_true", help="Tkinter 界面（默认）")
    modes.add_argument("--discover", action="store_true", help="仅发现本机 MuMu")
    modes.add_argument("--sync-once", action="store_true", help="使用已配对配置同步本地队列，失败留待重试")
    modes.add_argument("--export", nargs=2, metavar=("SESSIONID", "OUTPUT"), help="导出已停止或中断会话")
    args = parser.parse_args(argv)
    store = None
    try:
        adb = MuMuAdb()
        if args.discover:
            result = adb.discover()
            print(json.dumps(result, ensure_ascii=False))
            return 0 if any(d["state"] == "device" for d in result["devices"]) else 1
        directory = (args.data_dir or default_data_dir()).expanduser().resolve()
        with instance_lock(directory):
            store = Store(directory)
            try:
                store.recover()
                if args.export:
                    session_id, output = args.export
                    session = next((s for s in store.sessions() if s["id"] == session_id), None)
                    store.export(session_id, Path(output))
                    print("离线 ZIP 已导出；此会话为中断素材，结束时间为最后已保存观察。"
                          if session and session["state"] == "interrupted" else "离线 ZIP 已导出。")
                    return 0
                config = store.config()
                transport = HttpTransport(config["server"], config["token"]) if config else None
                sync = SyncWorker(store, transport)
                if args.sync_once:
                    ok = sync.once(max_requests=store.pending_count() + len(store.sessions()) + 1)
                    print(f"待传截图：{store.pending_count()}；{sync.last_error or '本次同步完成'}")
                    return 0 if ok else 1
                from .gui import run_gui
                run_gui(store, adb, Recorder(store, adb), sync, config)
                return 0
            finally:
                store.close()
    except KeyboardInterrupt:
        print("操作已停止；未确认的数据保留。")
        return 130
    except Exception:
        # Never interpolate arbitrary exceptions: they can carry URLs or secrets.
        print("采集器操作失败：请检查数据目录、实例占用、会话 ID 或界面运行环境；已有数据保留。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
