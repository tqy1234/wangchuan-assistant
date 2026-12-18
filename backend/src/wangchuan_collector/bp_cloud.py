"""Opt-in synchronization of sealed BP clips. No network or credentials at import."""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
from uuid import UUID

from .bp_cos import CosObjects, PREFIX, MAX_IMAGE, MAX_MANIFEST


COMMON = {"kind", "schema_version", "session_id", "collector_id", "session_started_at"}
BUNDLE = COMMON | {"session_ended_at", "expected_frames", "frames"}
FRAME = COMMON | {"frame_id", "sequence", "captured_at", "elapsed_ms", "image_sha256", "page_hint"}


def _read(path, limit):
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("片段文件缺失或路径无效")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise ValueError("无法读取片段文件") from None
    if len(data) > limit:
        raise ValueError("片段文件过大")
    return data


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or "T" not in value:
        raise ValueError("片段时间缺少时区")
    return dt


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("片段清单有重复字段")
    return result


def _manifest(raw, session):
    m = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(m, dict) or m.keys() != BUNDLE or m["kind"] != "wangchuan-capture-bundle"
            or type(m["schema_version"]) is not int or m["schema_version"] != 1
            or not _uuid(m["collector_id"]) or m["session_id"] != session or not _uuid(session)
            or not isinstance(m["frames"], list) or type(m["expected_frames"]) is not int
            or not 0 < len(m["frames"]) == m["expected_frames"] <= 20_000):
        raise ValueError("BP 清单无效")
    start, end = _instant(m["session_started_at"]), _instant(m["session_ended_at"])
    seen = set()
    for index, frame in enumerate(m["frames"], 1):
        if (not isinstance(frame, dict) or frame.keys() != FRAME
                or frame["kind"] != "wangchuan-capture-frame" or frame["page_hint"] != "bp"
                or type(frame["schema_version"]) is not int or any(frame[k] != m[k] for k in COMMON - {"kind"})
                or not _uuid(frame["frame_id"]) or frame["frame_id"] in seen
                or type(frame["sequence"]) is not int or frame["sequence"] != index
                or type(frame["elapsed_ms"]) is not int or not 0 <= frame["elapsed_ms"] < 2**63
                or not re.fullmatch("[0-9a-f]{64}", frame["image_sha256"])
                or not start <= _instant(frame["captured_at"]) <= end):
            raise ValueError("BP 截图记录无效")
        seen.add(frame["frame_id"])
    return m


def upload_once(directory, objects, *, cancelled=lambda: False):
    """Publish immutable manifests last. One durable receipt per verified object."""
    root = Path(directory)
    receipts = root / ".bp-sync.sqlite3"
    if root.is_symlink() or receipts.is_symlink():
        raise ValueError("同步目录不能使用链接")
    if not root.exists():
        return 0
    target = (objects.region, objects.bucket)
    count = 0
    with closing(sqlite3.connect(receipts, isolation_level=None)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS receipts (
            region TEXT, bucket TEXT, key TEXT, sha TEXT,
            PRIMARY KEY(region, bucket, key))""")

        def confirmed(key, digest):
            row = db.execute("SELECT sha FROM receipts WHERE region=? AND bucket=? AND key=?",
                             (*target, key)).fetchone()
            if row and row[0] != digest:
                raise ValueError("已发布的对象内容有变，拒绝覆盖")
            return bool(row)

        def publish(key, data, digest):
            if cancelled():
                raise InterruptedError
            objects.put_if_absent(key, data)
            db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, ?, ?)", (*target, key, digest))

        def upload_clip(folder):
            path = folder / "manifest.json"
            if not path.is_file():
                return 0
            if (folder.resolve() != root.resolve() / folder.name
                    or (folder / "images").resolve() != root.resolve() / folder.name / "images"):
                raise ValueError("片段路径无效")
            raw = _read(path, MAX_MANIFEST)
            manifest = _manifest(raw, folder.name)
            key = f"{PREFIX}manifests/{manifest['collector_id']}/{folder.name}.json"
            digest = sha256(raw).hexdigest()
            if confirmed(key, digest):
                return 0
            for sha in dict.fromkeys(f["image_sha256"] for f in manifest["frames"]):
                if cancelled():
                    return 0
                image_key = f"{PREFIX}images/{sha}.png"
                data = _read(folder / "images" / (sha + ".png"), MAX_IMAGE)
                if sha256(data).hexdigest() != sha or not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("截图校验失败")
                if not confirmed(image_key, sha):
                    publish(image_key, data, sha)
            publish(key, raw, digest)
            return 1

        failed = 0
        for folder in root.iterdir():
            if cancelled():
                break
            try:
                count += upload_clip(folder)
            except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
                failed += 1
        if failed:
            raise ValueError(f"{failed} 段校验失败或存在对象冲突，已保留本地文件")
    return count


class CloudSync:
    """One worker at a time. Stop or restart at the next object boundary."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self._lock = threading.Lock()
        self._thread = None
        self._event = threading.Event()
        self._event.set()
        self._status = "云同步未启用"

    def status(self):
        with self._lock:
            return self._status

    def start(self):
        with self._lock:
            if not self._event.is_set():
                return
            self._event = threading.Event()
            self._status = "正在检查云同步配置"
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="bp-cloud", daemon=True)
                self._thread.start()

    def stop(self):
        with self._lock:
            self._event.set()
            self._status = "正在停止云同步" if self._thread else "云同步已停止"

    def join(self, timeout=None):
        with self._lock:
            thread = self._thread
        if thread:
            thread.join(timeout)

    def _report(self, event, status):
        with self._lock:
            if event is self._event and not event.is_set():
                self._status = status

    def _run(self):
        while True:
            with self._lock:
                event = self._event
                if event.is_set():
                    self._thread = None
                    self._status = "云同步已停止"
                    return
            try:
                remote = CosObjects.from_env()
            except ValueError:
                self._report(event, "请检查上海私有桶和 COS 环境凭据，配置后重试")
                event.wait()
                continue
            delay, total = 5, 0
            self._report(event, "正在同步已结束的 BP 片段")
            while not event.is_set():
                try:
                    total += upload_once(self.directory, remote, cancelled=event.is_set)
                except Exception as exc:
                    # Never send exception strings, HTTP headers or local paths to the GUI.
                    reason = ("片段或远端对象校验失败，请核对存储桶配置" if isinstance(exc, ValueError)
                              else "同步失败，请检查网络、权限与本地存储")
                    self._report(event, f"{reason}，{delay} 秒后重试")
                    event.wait(delay)
                    delay = min(delay * 2, 300)
                else:
                    delay = 5
                    self._report(event, f"云同步已启用，本次已发布 {total} 段，等待新片段")
                    event.wait(10)
