from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from wangchuan.capture_adb import MuMuAdb

from .capture import Recorder
from .keyframes import KeyframeRecorder
from .local_replay import LocalReplay
from .pages import LABELS, PageProblem, Pages
from .replay_server import ReplayServer
from .replay_store import ReplayStore
from .store import Store, default_data_dir, default_workbench_dir, instance_lock
from .transport import HttpTransport, SyncWorker, TransferError


def _console(text):
    """Keep diagnostics usable with English Windows pipes or a windowed EXE."""
    if sys.stdout is None:
        return
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode('ascii', errors='backslashreplace').decode('ascii'))


def _smoke_clips() -> int:
    """Exercise the frozen recorder, exporter and publisher entirely offline."""
    from hashlib import sha256
    from io import BytesIO
    from tempfile import TemporaryDirectory
    from zipfile import ZipFile

    from PIL import Image
    from .bp_clips_gui import ClipPanel
    from .bp_cloud import CloudSync, upload_once

    if not callable(ClipPanel) or not callable(CloudSync):
        return 1
    image = BytesIO()
    Image.new("RGB", (720, 405), "blue").save(image, "PNG")
    png = image.getvalue()
    name = f"images/{sha256(png).hexdigest()}.png"

    class Device:
        samples = 0

        def screenshot(self, device):
            self.samples += 1
            if self.samples == 1:
                recorder.start_clip()
            elif self.samples == 4:
                recorder.stop_clip()
                recorder.stop()
            return png

    class OfflineBucket:
        region, bucket = "ap-shanghai", "offline"

        def put_if_absent(self, key, data):
            published.append((key, data))

    with TemporaryDirectory(prefix="bp-clips-") as tmp:
        store = Store(Path(tmp) / "workbench")
        try:
            recorder = KeyframeRecorder(store, Device())
            recorder.start("synthetic")
            recorder.thread.join(10)
            if recorder.active:
                recorder.stop()
                recorder.thread.join(2)
                return 1
            session, = recorder.clips.sessions()
            sid = session["session_id"]
            output = Path(tmp) / "clip.zip"
            recorder.clips.export(sid, output)
            with ZipFile(output) as archive:
                manifest = archive.read("manifest.json")
                frames = json.loads(manifest)["frames"]
                if ([frame["sequence"] for frame in frames] != [1, 2]
                        or len(archive.namelist()) != 2 or archive.read(name) != png):
                    return 1
            published = []
            upload_once(recorder.clips.directory, OfflineBucket(), collector_id=store.collector_id)
            key = f"bp-sync/v1/manifests/{store.collector_id}/{sid}.json"
            return 0 if published == [("bp-sync/v1/" + name, png), (key, manifest)] else 1
        finally:
            store.close()


def _smoke_standalone() -> int:
    """Check the frozen trial, report and downloads with synthetic local data only."""
    from contextlib import closing
    from io import BytesIO
    from tempfile import TemporaryDirectory
    from urllib.parse import urlencode
    from urllib.request import ProxyHandler, Request, build_opener
    from uuid import uuid4
    from zipfile import ZipFile

    from PIL import Image

    with TemporaryDirectory(prefix="standalone-") as tmp:
        directory = Path(tmp) / "本机试用"
        database = directory / "replay.sqlite3"
        with closing(Store(directory)) as store, closing(ReplayStore(database)) as repo:
            role = store.select_local_trial()
            session = store.start_session("2026-12-01T00:00:00Z")
            for i, page in enumerate(("bp", "versus", "battle", "bp", "battle"), 1):
                image = BytesIO()
                Image.new("RGB", (720, 405), (0, i * 40, 0)).save(image, "PNG")
                store.save_frame(session, image.getvalue(), f"2026-12-01T00:00:0{i}Z", i * 1000, page)
            store.end_session(session, "2026-12-01T00:00:06Z")
            if store.pending_count() or store.sessions()[0]["role_id"] != role["role_id"]:
                return 1
            replay = LocalReplay(store, repo, directory)
            replay.rebuild()
            report = replay.report(session)
            first, last = report["records"]
            saved, changed = replay.set_outcome(dict(
                session_id=session, record_key=first["record_key"], source_fingerprint=first["source_fingerprint"],
                report_revision=report["revision"], report_sha256=report["content_sha256"],
                record_revision=first["revision"], record_sha256=first["content_sha256"],
                outcome="win", action_id=uuid4().hex))
            if not changed:
                return 1

        with closing(Store(directory)) as store, closing(ReplayStore(database)) as repo:
            store.recover()
            if store.select_local_trial()["role_id"] != role["role_id"] or store.pending_count():
                return 1
            replay = LocalReplay(store, repo, directory)
            replay.rebuild()
            server = ReplayServer(replay, directory)
            client = build_opener(ProxyHandler({}))
            try:
                def read(route):
                    with client.open(Request(server.url(route)), timeout=5) as response:
                        return response.read()

                if json.loads(read("api/match"))["record_key"] != last["record_key"]:
                    return 1
                query = "?" + urlencode(dict(session=session, record_key=first["record_key"],
                                             revision=saved["records"][0]["revision"],
                                             report_revision=saved["revision"]))
                page = read(query).decode()
                result = "胜（人工补录）"
                if any(label not in page for label in (result, "导出 Excel", "AI 辅助分析", "本局事实")):
                    return 1
                with ZipFile(BytesIO(read("export.xlsx" + query))) as book:
                    if (result not in book.read("xl/worksheets/sheet1.xml").decode()
                            or "最终阵容" not in book.read("xl/worksheets/sheet2.xml").decode()):
                        return 1
                records = json.loads(read("records.json" + query))
                if records != saved or records["records"][0]["result"]["value"] != "win":
                    return 1
                with ZipFile(replay.export(session, Path(tmp) / "本地复盘.zip")) as bundle:
                    html = bundle.read("report.html").decode()
                    if (result not in html or "<script" in html
                            or json.loads(bundle.read("report.json")) != records):
                        return 1
                return 0
            finally:
                server.stop()


def _smoke_bp() -> int:
    """Check the packaged offline path without opening the user's queue or starting ADB."""
    import tempfile
    import tkinter as tk
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep
    from .live_vision import LiveVision, open_calibration
    from wangchuan_research.coach import Coach, character_ids
    from wangchuan_research.trial_gui import TrialPanel
    from wangchuan_research.workspace import ResearchWorkspace

    with tempfile.TemporaryDirectory(prefix='bp-demo-') as tmp:
        workspace = ResearchWorkspace(Path(tmp))
        try:
            reader = LiveVision(workspace.directory / 'live-vision.json')
            if not callable(open_calibration) or reader.observe(b'', monotonic())['ready']:
                return 1
            if not character_ids().get('李白'):
                return 1
            coach = Coach(workspace)
            demo = coach.preview('demo', include_history=True)
            result = coach.run(demo)
            if not demo['comparisons'] or not result['summary'] or result['model_used']:
                return 1
            root = tk.Tk()
            failed = []
            root.report_callback_exception = lambda *_: failed.append(True)
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    panel = TrialPanel(root, workspace, lambda key, work: pool.submit(work), lambda page: None)
                    try:
                        def wait_for(predicate):
                            deadline = monotonic() + 15
                            while not failed and monotonic() < deadline:
                                root.update()
                                if predicate():
                                    return not failed
                                sleep(.02)
                            return False

                        if not wait_for(lambda: panel.preview and panel.preview['ready']
                                        and panel.preview['demo']):
                            return 1
                        live = panel.live
                        panel.tabs.select(live.page)
                        root.update()
                        if panel.tabs.tab('current', 'text') != '10 秒 BP':
                            return 1
                        started = monotonic()
                        live.simulate.invoke()
                        if not wait_for(lambda: live.title.winfo_viewable() and '虚构' in live.mode.get()
                                        and '刘禹锡' in live.headline.get() and '2 胜' in live.summary.get()
                                        and live.countdown.get() and '首屏' in live.diagnostics.get()
                                        and live.send.instate(['disabled'])):
                            return 1
                        cleared = wait_for(lambda: not live.headline.get() and not live.countdown.get()
                                           and '结束' in live.status.get())
                        return 0 if cleared and monotonic() - started >= 10 else 1
                    finally:
                        panel.close()
            finally:
                root.destroy()
        finally:
            workspace.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="忘川 Windows MuMu 独立采集器")
    parser.add_argument("--data-dir", type=Path, default=None, help="独立队列和截图目录")
    retention = parser.add_mutually_exclusive_group()
    retention.add_argument("--keyframes", action="store_true", help="显式选择新版默认：关键帧＋本地复盘")
    retention.add_argument("--legacy", action="store_true", help="使用旧变化帧策略（默认关闭本地复盘）")
    parser.add_argument("--replay", action="store_true", help="也在旧策略下启用本地复盘；新版默认启用")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--report", nargs=2, metavar=("SESSIONID", "OUTPUT"),
                       help="导出某会话的报告证据ZIP包（HTML/Markdown/JSON及图片）")
    modes.add_argument("--smoke-standalone", action="store_true", help="在临时目录验证本机试用、复盘与导出")
    modes.add_argument("--smoke-clips", action="store_true", help="用合成截图离线验证 BP 录制、导出和发布")
    modes.add_argument("--smoke-bp", action="store_true", help="在临时目录验证离线复盘和 10 秒 BP 演示")
    modes.add_argument("--gui", action="store_true", help="Tkinter 界面（默认）")
    modes.add_argument("--discover", action="store_true", help="仅发现本机 MuMu")
    modes.add_argument("--sync-once", action="store_true", help="使用已配对配置同步本地队列，失败留待重试")
    modes.add_argument("--export", nargs=2, metavar=("SESSIONID", "OUTPUT"), help="导出已停止或中断会话")
    modes.add_argument("--calibrate", nargs=2, metavar=("PAGE", "PNG"),
                       help="用本机截图校准 bp/battle/versus/result/history/lobby/friends 模板")
    args = parser.parse_args(argv)
    store = None
    replay_store = None
    replay_server = None
    research = None
    try:
        if args.smoke_standalone:
            return _smoke_standalone()
        if args.smoke_clips:
            return _smoke_clips()
        if args.smoke_bp:
            return _smoke_bp()
        adb = MuMuAdb()
        if args.discover:
            result = adb.discover()
            _console(json.dumps(result, ensure_ascii=False))
            return 0 if any(d["state"] == "device" for d in result["devices"]) else 1
        default_directory = default_data_dir() if args.legacy else default_workbench_dir()
        directory = (args.data_dir or default_directory).expanduser().resolve()
        with instance_lock(directory):
            store = Store(directory)
            try:
                store.recover()
                if args.report:
                    replay_store = ReplayStore(directory / "replay.sqlite3")
                    session_id, output = args.report
                    replay = LocalReplay(store, replay_store, directory)
                    replay.rebuild()
                    replay.export(session_id, Path(output))
                    _console("本地复盘报告已导出；分析接口上下文同时写入 JSON。")
                    return 0
                if args.export:
                    session_id, output = args.export
                    session = next((s for s in store.sessions() if s["id"] == session_id), None)
                    store.export(session_id, Path(output))
                    _console("离线 ZIP 已导出；此会话为中断素材，结束时间为最后已保存观察。"
                          if session and session["state"] == "interrupted" else "离线 ZIP 已导出。")
                    return 0
                if args.calibrate:
                    page, source = args.calibrate
                    with Path(source).open("rb") as stream:
                        raw = stream.read(20 * 1024 * 1024 + 1)
                    try:
                        Pages(directory).calibrate(raw, page)
                    except PageProblem as exc:
                        _console(f"页面模板未保存：{exc}")
                        return 1
                    _console(f"{LABELS[page]}模板已保存，下次采集起生效。")
                    return 0
                try:
                    config = store.config()
                    if config != {} and (not isinstance(config, dict) or not all(
                            isinstance(config.get(k), str) and config[k].strip() for k in ("server", "token"))):
                        raise ValueError("invalid pairing")
                    transport = HttpTransport(config["server"], config["token"]) if config else None
                except (OSError, ValueError, RecursionError, TransferError):
                    # Pairing is optional. Keep the original file available for recovery.
                    if args.sync_once:
                        _console("无法读取配对信息，请检查本机配置。")
                        return 1
                    config, transport = {}, None
                sync = SyncWorker(store, transport)
                if args.sync_once:
                    ok = sync.once(max_requests=store.pending_count() + len(store.sessions()) + 1)
                    _console(f"待传截图：{store.pending_count()}；{sync.last_error or '本次同步完成'}")
                    return 0 if ok else 1
                from .gui import run_gui
                keyframes = not args.legacy
                recorder = (KeyframeRecorder if keyframes else Recorder)(store, adb)
                replay = None
                if keyframes or args.replay:
                    replay_store = ReplayStore(directory / "replay.sqlite3")
                    replay = LocalReplay(store, replay_store, directory)
                    replay_server = ReplayServer(replay, directory)
                if keyframes:
                    from wangchuan_research.workspace import ResearchWorkspace
                    research = ResearchWorkspace(store.directory / 'research')
                run_gui(store, adb, recorder, sync, config, replay=replay, replay_server=replay_server,
                        keyframes=keyframes, research=research)
                return 0
            finally:
                # run_gui joins every outstanding job before returning, even on failure.
                if research is not None:
                    research.close()
                if replay_server:
                    replay_server.stop()
                if replay_store:
                    replay_store.close()
                store.close()
    except KeyboardInterrupt:
        _console("操作已停止；未确认的数据保留。")
        return 130
    except Exception:
        # Never interpolate arbitrary exceptions: they can carry URLs or secrets.
        _console("采集器操作失败：请检查数据目录、实例占用、会话 ID 或界面运行环境；已有数据保留。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
