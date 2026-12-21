"""Opt-in synchronization of sealed BP clips. No network or credentials at import."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading

from .bp_manifest import MAX_MANIFEST, parse_manifest, redirected
from .bp_cos import CosObjects, PREFIX, MAX_IMAGE


def _read(path, limit):
    try:
        if redirected(path) or not path.is_file():
            raise ValueError("片段文件缺失或路径无效")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise ValueError("无法读取片段文件") from None
    if len(data) > limit:
        raise ValueError("片段文件过大")
    return data


def _fingerprint(remote):
    parts = [remote.bucket, remote.region, remote._id, remote._secret, remote._token]
    return "sha256:" + sha256(json.dumps(parts).encode()).hexdigest()


def _matches(state, remote):
    return (state["region"], state["bucket"], state["credential_fingerprint"]) == (
        remote.region, remote.bucket, _fingerprint(remote))


def verified_target(state):
    """Only a matching current process configuration can authorize a new clip."""
    try:
        if _matches(state, CosObjects.from_env()):
            return state["credential_fingerprint"]
    except (ValueError, AttributeError, OSError):
        pass
    return None


def upload_once(directory, objects, *, collector_id=None, store=None, cancelled=lambda: False):
    """Publish immutable manifests last. One durable receipt per verified object."""
    root = Path(directory)
    receipts = root / ".bp-sync.sqlite3"
    if redirected(root) or redirected(receipts):
        raise ValueError("同步目录不能使用链接")
    if not root.exists():
        return 0
    if store is not None:
        if not _matches(store.cloud_sync_state(), objects):
            raise ValueError("云凭据或目标已变化，请重新确认")
        if not store.identity().get("registered") or not store.cloud_sync_enabled():
            return 0
        collector_id = store.collector_id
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

        def publish(key, data, digest, allowed):
            if cancelled() or not allowed():
                raise InterruptedError
            objects.put_if_absent(key, data)
            db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, ?, ?)", (*target, key, digest))

        def upload_clip(folder):
            path = folder / "manifest.json"
            if not re.fullmatch(r"[0-9a-f-]{36}", folder.name):
                return 0
            if redirected(folder):
                raise ValueError("片段路径无效")
            if not path.is_file():
                return 0
            raw = _read(path, MAX_MANIFEST)
            manifest = parse_manifest(raw, folder.name)
            if collector_id is not None and manifest["collector_id"] != collector_id:
                return 0
            def allowed():
                role = manifest.get("role_id")
                if store is None:
                    return role is None
                return store.clip_upload_allowed(folder.name, role, _fingerprint(objects))

            if not allowed():
                return 0
            if redirected(folder / "images"):
                raise ValueError("片段路径无效")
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
                    publish(image_key, data, sha, allowed)
            publish(key, raw, digest, allowed)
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

    def __init__(self, directory, *, collector_id=None, store=None):
        self.store = store
        self.collector_id = collector_id
        if self.store is not None:
            self.collector_id = self.store.collector_id
        self.directory = Path(directory)
        self._lock = threading.Lock()
        self._thread = None
        self._event = threading.Event()
        self._event.set()
        self._status = "云同步未启用"

    def enable(self):
        """Validate current process credentials, then persist explicit consent."""
        if self.store is None:
            raise RuntimeError("缺少本地身份配置")
        profile = self.store.identity()
        if not profile.get("registered"):
            raise RuntimeError("请先完成用户与设备登记")
        remote = CosObjects.from_env()
        with self.store.lock:
            role = self.store.current_role()
            if self.store.list_roles() and not role:
                raise RuntimeError("请先选择当前游戏角色")
            self.store.set_cloud_sync(True, region=remote.region, bucket=remote.bucket,
                                      credential_fingerprint=_fingerprint(remote))
            if role:
                self.store.set_role_cloud(role["role_id"], True)
        return remote

    def credentials_match(self):
        return self.store is not None and bool(verified_target(self.store.cloud_sync_state()))

    def status(self):
        with self._lock:
            return self._status

    def start(self):
        previous = None
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and not self._event.is_set():
                return
            previous = self._thread if self._thread is not None and self._thread.is_alive() else None
        if previous is not None:
            previous.join(2)
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            event = threading.Event()
            self._event = event
            self._status = "正在检查云同步配置"
            self._thread = threading.Thread(target=self._run, args=(event,), name="bp-cloud", daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            self._event.set()
            self._status = "正在停止云同步" if self._thread else "云同步已停止"

    def is_alive(self):
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def join(self, timeout=None):
        with self._lock:
            thread = self._thread
        if thread:
            thread.join(timeout)

    def _report(self, event, status):
        with self._lock:
            if event is self._event and not event.is_set():
                self._status = status

    def _run(self, event):
        while True:
            if event.is_set():
                with self._lock:
                    if self._event is event:
                        self._thread = None
                        self._status = "云同步已停止"
                return
            if self.store is not None:
                try:
                    profile = self.store.identity()
                except RuntimeError:
                    self._report(event, "本地身份配置损坏，请保留数据目录")
                    event.wait(10)
                    continue
                if not profile.get("registered"):
                    self._report(event, "等待用户与设备登记")
                    event.wait(10)
                    continue
                if not self.store.cloud_sync_enabled():
                    self._report(event, "等待明确同意云同步")
                    event.wait(10)
                    continue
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
                    if self.store is not None:
                        if not self.credentials_match() or not _matches(self.store.cloud_sync_state(), remote):
                            self._report(event, "云凭据或目标已变化，请重新确认后再同步")
                            event.wait(10)
                            break
                        if not self.store.cloud_sync_enabled():
                            break
                    total += upload_once(self.directory, remote, collector_id=self.collector_id, store=self.store,
                                         cancelled=event.is_set)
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
