"""Durable local queue and secret-free, streaming offline exports."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import zipfile
import ctypes
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4


_IDENTITY_NAME_LIMIT = 64


def _identity_name(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}格式无效")
    value = value.strip()
    if not value or len(value) > _IDENTITY_NAME_LIMIT:
        raise ValueError(f"{label}长度无效")
    if any(ord(char) < 32 or ord(char) == 127 or char in '/\\' for char in value):
        raise ValueError(f"{label}不能包含路径或控制字符")
    return value

from platformdirs import user_data_path


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_data_dir() -> Path:
    return user_data_path("WangchuanCollector", appauthor=False)


def default_workbench_dir() -> Path:
    # Older collector executables do not understand report-media retention pins.
    return user_data_path("WangchuanWorkbench", appauthor=False)


def atomic_write(path: Path, data: bytes) -> None:
    """Flush file contents before publishing the new name, on the same volume."""
    descriptor, name = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def instance_lock(directory: Path):
    """One process owns this queue, including recovery and CLI sync/export."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "collector.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            try:
                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write(b"0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError("此数据目录已有采集器运行") from None
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("此数据目录已有采集器运行") from None
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _windows_blob(data: bytes):
    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return DataBlob(len(data), buffer), DataBlob


def _windows_protect(data: bytes) -> bytes:
    if not data:
        raise ValueError("身份配置不能为空")
    blob, DataBlob = _windows_blob(data)
    output = DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not crypt32.CryptProtectData(ctypes.byref(blob), None, None, None, None, 0, ctypes.byref(output)):
        raise OSError(ctypes.get_last_error(), "Windows 身份配置保护失败")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(output.pbData)


def _windows_unprotect(data: bytes) -> bytes:
    if not data:
        raise ValueError("身份配置不能为空")
    blob, DataBlob = _windows_blob(data)
    output = DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not crypt32.CryptUnprotectData(ctypes.byref(blob), None, None, None, None, 0, ctypes.byref(output)):
        raise OSError(ctypes.get_last_error(), "Windows 身份配置解密失败")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(output.pbData)


class Store:
    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "images").mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self._selected_role = None
        self._active_clips = set()
        self.exporting: list[str] = []  # Sessions whose ZIP export is reading images outside the lock.
        self.db = sqlite3.connect(self.directory / "queue.sqlite3", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS identity (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS game_roles (
                role_id TEXT PRIMARY KEY, name TEXT NOT NULL, server TEXT NOT NULL,
                cloud_enabled INTEGER NOT NULL, last_confirmed_at TEXT);
            CREATE TABLE IF NOT EXISTS role_claims (
                revision INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
                role_id TEXT REFERENCES game_roles(role_id), changed_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS role_claim_history ON role_claims(session_id,revision);
            CREATE TABLE IF NOT EXISTS bp_snapshots (
                session_id TEXT PRIMARY KEY, role_id TEXT REFERENCES game_roles(role_id), cloud_target TEXT);
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
                state TEXT NOT NULL, finish_acked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS frames (
                frame_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                sequence INTEGER NOT NULL, captured_at TEXT NOT NULL,
                elapsed_ms INTEGER NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
                acked INTEGER NOT NULL DEFAULT 0, UNIQUE(session_id, sequence));
            CREATE TABLE IF NOT EXISTS held (
                session_id TEXT PRIMARY KEY REFERENCES sessions(id), frame_id TEXT NOT NULL,
                captured_at TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, path TEXT NOT NULL,
                sha256 TEXT NOT NULL, page_hint TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS replay_retention (
                session_id TEXT PRIMARY KEY REFERENCES sessions(id));
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(frames)")}
        with self.db:
            if "role_id" not in {r[1] for r in self.db.execute("PRAGMA table_info(sessions)")}:
                self.db.execute("ALTER TABLE sessions ADD COLUMN role_id TEXT REFERENCES game_roles(role_id)")
            # Queues created before page hints and acknowledged-image release keep working.
            if "page_hint" not in columns:
                self.db.execute("ALTER TABLE frames ADD COLUMN page_hint TEXT NOT NULL DEFAULT 'unknown'")
            if "released" not in columns:
                self.db.execute("ALTER TABLE frames ADD COLUMN released INTEGER NOT NULL DEFAULT 0")
            if not self.db.execute("SELECT id FROM identity").fetchone():
                self.db.execute("INSERT INTO identity VALUES (?)", (str(uuid4()),))
        self.db.execute("""CREATE TEMP VIEW sync_sessions AS
            SELECT rowid AS queue_order, * FROM sessions s WHERE NOT EXISTS
                (SELECT 1 FROM settings WHERE key='trial_role' AND value=s.role_id)""")
        self.collector_id = self.db.execute("SELECT id FROM identity").fetchone()[0]
        # Include published PNGs and unfinished writes left by a process crash.
        self.image_bytes = sum(p.stat().st_size for p in (self.directory / "images").rglob("*") if p.is_file())

    def close(self):
        with self.lock:
            self.db.close()

    def storage_usage(self, budget: int) -> dict:
        """Approximate local breakdown. Only the recorder's PNG counter controls quota."""
        with self.lock:
            images = self.image_bytes
            frames = dict(self.db.execute("""SELECT f.path,
                CASE WHEN s.id IS NULL THEN 'local' WHEN f.acked THEN 'retained' ELSE 'pending' END
                FROM frames f LEFT JOIN sync_sessions s ON s.id=f.session_id WHERE f.released=0"""))
        usage = dict(total=0, local=0, free=None, images=images, warning=images * 5 >= budget * 4, pending=0, retained=0,
                     previews=0, database=0, exports=0, diagnostics=0, incomplete=False)

        def unreadable(_error):
            usage['incomplete'] = True

        try:
            usage['free'] = shutil.disk_usage(self.directory).free
        except OSError as error:
            unreadable(error)

        # File scans must not hold the queue lock or follow links to external archives.
        for folder, dirs, files in os.walk(self.directory, onerror=unreadable):
            base = Path(folder)
            dirs[:] = [d for d in dirs if not (base / d).is_symlink()
                       and not getattr(os.path, 'isjunction', lambda _: False)(base / d)]
            for name in files:
                path = base / name
                rel = path.relative_to(self.directory)
                try:
                    if path.is_symlink():
                        continue
                    size = path.stat().st_size
                except OSError as error:
                    unreadable(error)
                    continue
                usage['total'] += size
                if rel.parts[0] == 'images':
                    category = frames.get(rel.as_posix())
                    if category is None:
                        continue
                elif rel.parts[:2] == ('reports', 'previews'):
                    category = 'previews'
                elif rel.parts[0] in ('timeline', 'keyframe-timeline'):
                    category = 'diagnostics'
                elif name.lower().endswith(('.sqlite3', '.sqlite3-wal', '.sqlite3-shm', '.sqlite3-journal')):
                    category = 'database'
                elif name.lower().endswith('.zip'):
                    category = 'exports'
                else:
                    continue
                usage[category] += size
        usage['staged'] = max(0, images - usage['retained'] - usage['pending'] - usage['local'])
        return usage

    def config(self) -> dict:
        with self.lock:
            path = self.directory / "config.json"
            return json.loads(path.read_text("utf-8")) if path.exists() else {}

    def _identity_path(self) -> Path:
        return self.directory / ("identity.dpapi" if os.name == "nt" else "identity.json")

    @staticmethod
    def _protect_identity(data: bytes) -> bytes:
        if os.name != "nt":
            return data
        return _windows_protect(data)

    @staticmethod
    def _unprotect_identity(data: bytes) -> bytes:
        if os.name != "nt":
            return data
        return _windows_unprotect(data)

    def _decode_identity(self, path: Path, *, protected: bool) -> dict:
        try:
            raw = path.read_bytes()
            if protected:
                raw = self._unprotect_identity(raw)
            value = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, TypeError, UnicodeError):
            raise RuntimeError("本地身份配置损坏，请保留数据目录") from None
        if (not isinstance(value, dict) or value.get("collector_id") != self.collector_id
                or value.get("device_id") != self.collector_id
                or value.get("registered") is not True):
            raise RuntimeError("本地身份配置与采集器不一致")
        return value

    def identity(self) -> dict:
        """Return the non-secret local user/device profile, if registered."""
        with self.lock:
            protected = self._identity_path()
            legacy = self.directory / "identity.json"
            if protected.exists():
                return self._decode_identity(protected, protected=os.name == "nt")
            if os.name == "nt" and legacy.exists():
                # Read an old pre-DPAPI file once, then publish the protected copy.
                value = self._decode_identity(legacy, protected=False)
                self._write_identity(value)
                try:
                    legacy.unlink()
                except OSError:
                    pass
                return value
            return {"registered": False, "collector_id": self.collector_id,
                    "device_id": self.collector_id}

    def _write_identity(self, value: dict) -> None:
        path = self._identity_path()
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
        atomic_write(path, self._protect_identity(raw))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def register_identity(self, display_name: str, device_name: str) -> dict:
        """Persist a stable user/device identity without accepting credentials."""
        display_name = _identity_name(display_name, "显示名")
        device_name = _identity_name(device_name, "设备名")
        with self.lock:
            path = self._identity_path()
            legacy = self.directory / "identity.json"
            if path.exists() or (os.name == "nt" and legacy.exists()):
                current = self.identity()
                if (current.get("display_name"), current.get("device_name")) != (display_name, device_name):
                    raise RuntimeError("设备已登记，不能重复更改身份")
                return current
            value = {
                "schema_version": 2,
                "registered": True,
                "user_id": str(uuid4()),
                "collector_id": self.collector_id,
                "device_id": self.collector_id,
                "display_name": display_name,
                "device_name": device_name,
                "registered_at": utc_now(),
            }
            self._write_identity(value)
            return value

    _roles_query = """SELECT *, EXISTS(
        SELECT 1 FROM settings WHERE key='trial_role' AND value=game_roles.role_id
        ) AS local_trial FROM game_roles"""

    def _role(self, role_id):
        row = self.db.execute(self._roles_query + " WHERE role_id=?", (role_id,)).fetchone()
        if not row:
            raise ValueError("未找到游戏角色")
        return dict(row) | {"cloud_enabled": bool(row["cloud_enabled"])}

    def list_roles(self) -> list[dict]:
        with self.lock:
            return [dict(row) | {"cloud_enabled": bool(row["cloud_enabled"])}
                    for row in self.db.execute(self._roles_query + " ORDER BY rowid")]

    def _check_role_switch(self):
        if self._active_clips or self.db.execute("SELECT 1 FROM sessions WHERE state='recording'").fetchone():
            raise RuntimeError("采集中不能切换角色，请先停止采集")

    def register_role(self, name, server="", *, cloud_enabled=False) -> dict:
        name = _identity_name(name, "游戏昵称")
        server = "" if isinstance(server, str) and not server.strip() else _identity_name(server, "区服")
        if type(cloud_enabled) is not bool:
            raise ValueError("云同步开关无效")
        with self.lock, self.db:
            self._check_role_switch()
            role_id = str(uuid4())
            self.db.execute("INSERT INTO game_roles VALUES (?,?,?,?,NULL)", (role_id, name, server, cloud_enabled))
            return self._role(role_id)

    def select_local_trial(self) -> dict:
        """Keep the offline owner separate even if a registered role has the same nickname."""
        with self.lock, self.db:
            self._check_role_switch()
            row = self.db.execute("SELECT value FROM settings WHERE key='trial_role'").fetchone()
            if row:
                role_id = row[0]
            else:
                role_id = str(uuid4())
                self.db.execute("INSERT INTO game_roles VALUES (?, '本机试用', '', 0, NULL)", (role_id,))
                self.db.execute("INSERT INTO settings VALUES ('trial_role',?)", (role_id,))
            role = self._role(role_id)
            self._selected_role = role_id
            return role

    def select_role(self, role_id) -> dict:
        with self.lock:
            self._check_role_switch()
            if self._role(role_id)["local_trial"]:
                return self.select_local_trial()
            with self.db:
                self.db.execute("UPDATE game_roles SET last_confirmed_at=? WHERE role_id=?", (utc_now(), role_id))
                self.db.execute("INSERT OR REPLACE INTO settings VALUES ('last_role',?)", (role_id,))
            self._selected_role = role_id
            return self._role(role_id)

    def current_role(self) -> dict | None:
        with self.lock:
            return self._role(self._selected_role) if self._selected_role else None

    def last_role(self) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key='last_role'").fetchone()
            return self._role(row[0]) if row else None

    def _capture_role(self):
        if not self._selected_role and self.db.execute("SELECT 1 FROM game_roles LIMIT 1").fetchone():
            raise RuntimeError("请先选择当前游戏角色")
        return self._selected_role

    def begin_clip(self, session_id):
        with self.lock:
            role_id = self._capture_role()
            with self.db:
                target = None
                if role_id and self._role(role_id)["cloud_enabled"] and self.cloud_sync_enabled():
                    from .bp_cloud import verified_target
                    target = verified_target(self.cloud_sync_state())
                self.db.execute("INSERT INTO bp_snapshots VALUES (?,?,?)", (session_id, role_id, target))
            self._active_clips.add(session_id)

    def clip_role(self, session_id):
        with self.lock:
            row = self.db.execute("SELECT role_id FROM bp_snapshots WHERE session_id=?", (session_id,)).fetchone()
            return row[0] if row else None

    def end_clip(self, session_id):
        with self.lock:
            self._active_clips.discard(session_id)

    def claim_records(self, session_ids, role_id):
        """Append local corrections without modifying a captured identity or published bundle."""
        from .bp_manifest import MAX_MANIFEST, parse_manifest, redirected

        if isinstance(session_ids, str):
            session_ids = [session_ids]
        with self.lock, self.db:
            self._check_role_switch()
            if role_id is not None:
                self._role(role_id)
            for sid in dict.fromkeys(session_ids):
                if not isinstance(sid, str) or str(UUID(sid)) != sid:
                    raise ValueError("记录标识无效")
                row = self.db.execute("SELECT role_id FROM sessions WHERE id=?", (sid,)).fetchone()
                if row:
                    original = row[0]
                else:
                    root = self.directory / "bp-clips"
                    path = root / sid / "manifest.json"
                    if (any(redirected(p) for p in (root, path.parent, path))
                            or not path.is_file() or path.stat().st_size > MAX_MANIFEST):
                        raise ValueError("找不到已结束的本机片段")
                    manifest = parse_manifest(path.read_bytes(), sid)
                    if manifest["collector_id"] != self.collector_id:
                        raise ValueError("片段来源设备不符")
                    original = manifest.get("role_id") or self.clip_role(sid)
                if original:
                    raise ValueError("采集时已有角色，不能重新认领")
                self.db.execute("INSERT INTO role_claims(session_id,role_id,changed_at) VALUES (?,?,?)",
                                (sid, role_id, utc_now()))

    def latest_claim(self, session_id):
        with self.lock:
            row = self.db.execute("""SELECT revision,role_id FROM role_claims
                WHERE session_id=? ORDER BY revision DESC LIMIT 1""", (session_id,)).fetchone()
            return dict(row) if row else None

    def with_claims(self, records):
        with self.lock:
            claims = {r[0]: r[1] for r in self.db.execute("""SELECT session_id, role_id FROM role_claims
                      WHERE revision IN (SELECT MAX(revision) FROM role_claims GROUP BY session_id)""")}
            result = []
            for record in records:
                claim = claims.get(record.get("session_id", record.get("id"))) if not record["role_id"] else None
                result.append(dict(record, role_id=record["role_id"] or claim, role_claimed=bool(claim)))
            return result

    def set_role_cloud(self, role_id, enabled):
        if type(enabled) is not bool:
            raise ValueError("云同步开关无效")
        with self.lock, self.db:
            if self._role(role_id)["local_trial"] and enabled:
                raise ValueError("本机试用不能开启云同步")
            self.db.execute("UPDATE game_roles SET cloud_enabled=? WHERE role_id=?", (enabled, role_id))

    def clip_upload_allowed(self, session_id, role_id, fingerprint):
        with self.lock:
            state = self.cloud_sync_state()
            if not state["enabled"] or state["paused"] or state["credential_fingerprint"] != fingerprint:
                return False
            if not role_id:
                return not self.list_roles() and self.clip_role(session_id) is None
            return bool(self.db.execute("""SELECT 1 FROM bp_snapshots b JOIN game_roles g USING(role_id)
                WHERE b.session_id=? AND b.role_id=? AND b.cloud_target=? AND g.cloud_enabled=1""",
                (session_id, role_id, fingerprint)).fetchone())

    def cloud_sync_state(self) -> dict:
        with self.lock:
            rows = {row["key"]: row["value"] for row in
                    self.db.execute("SELECT key,value FROM settings WHERE key LIKE 'cloud_%'")}
        return {
            "enabled": rows.get("cloud_enabled") == "1",
            "paused": rows.get("cloud_paused") == "1",
            "region": rows.get("cloud_region", ""),
            "bucket": rows.get("cloud_bucket", ""),
            "credential_fingerprint": rows.get("cloud_credential_fingerprint", ""),
        }

    def cloud_sync_enabled(self) -> bool:
        state = self.cloud_sync_state()
        roles = self.list_roles()
        return state["enabled"] and not state["paused"] and (not roles or any(r["cloud_enabled"] for r in roles))

    def set_cloud_sync(self, enabled: bool, *, paused: bool = False, region: str = "",
                       bucket: str = "", credential_fingerprint: str = ""):
        """Persist consent and safe COS metadata. Secrets never enter this table."""
        if not isinstance(enabled, bool) or not isinstance(paused, bool):
            raise ValueError("云同步开关无效")
        for value in (region, bucket, credential_fingerprint):
            if not isinstance(value, str) or any(ord(char) < 32 for char in value) or len(value) > 256:
                raise ValueError("云同步配置无效")
        with self.lock, self.db:
            old = self.cloud_sync_state()
            if old["credential_fingerprint"] and (
                    old["region"], old["bucket"], old["credential_fingerprint"]) != (
                    region, bucket, credential_fingerprint):
                self.db.execute("UPDATE game_roles SET cloud_enabled=0")
            values = {
                "cloud_enabled": "1" if enabled else "0",
                "cloud_paused": "1" if paused else "0",
                "cloud_region": region,
                "cloud_bucket": bucket,
                "cloud_credential_fingerprint": credential_fingerprint,
            }
            for key, value in values.items():
                self.db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))

    def set_cloud_paused(self, paused: bool):
        state = self.cloud_sync_state()
        self.set_cloud_sync(state["enabled"], paused=paused, region=state["region"],
                            bucket=state["bucket"], credential_fingerprint=state["credential_fingerprint"])

    def save_config(self, server: str, token: str):
        with self.lock:
            atomic_write(self.directory / "config.json", json.dumps({
                "server": server, "token": token,
            }).encode("utf-8"))

    def release_acked(self) -> bool:
        """Whether a full budget may free local PNGs the receiver confirmed. On unless switched off."""
        with self.lock:
            row = self.db.execute("SELECT value FROM settings WHERE key='release_acked'").fetchone()
            return row is None or row["value"] == "1"

    def set_release_acked(self, enabled: bool):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('release_acked',?)", ("1" if enabled else "0",))

    def recover(self):
        """Call only after acquiring instance_lock; never manufacture completion."""
        with self.lock:
            # A provisional key frame left by a crash is real evidence: queue it first.
            for row in self.db.execute("SELECT session_id FROM held").fetchall():
                self._promote(row["session_id"])
            # Reconcile confirmed frames with the disk. Unconfirmed frames are never touched:
            # a missing one stays pending and is not reported as released.
            for row in self.db.execute("SELECT frame_id,path,released FROM frames WHERE acked=1").fetchall():
                present = (self.directory / row["path"]).exists()
                if row["released"] and present:
                    self._remove_image(row["path"])  # Finish a release cut short after its intent.
                elif not row["released"] and not present:
                    with self.db:  # Gone locally, held by the receiver: say so before any export.
                        self.db.execute("UPDATE frames SET released=1 WHERE frame_id=?", (row["frame_id"],))
            with self.db:
                self.db.execute("""UPDATE sessions SET state='interrupted', ended_at=COALESCE(
                    (SELECT MAX(captured_at) FROM frames WHERE session_id=sessions.id), started_at)
                    WHERE state='recording'""")

    def start_session(self, started_at: str) -> str:
        session_id = str(uuid4())
        with self.lock, self.db:
            if self.db.execute("SELECT 1 FROM sessions WHERE state='recording'").fetchone():
                raise RuntimeError("已有采集会话")
            self.db.execute("INSERT INTO sessions(id,started_at,state,role_id) VALUES (?,?,'recording',?)",
                            (session_id, started_at, self._capture_role()))
        return session_id

    def end_session(self, session_id: str, ended_at: str, *, interrupted=False):
        with self.lock:
            self._promote(session_id)
            with self.db:
                session = self.db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
                last = self.db.execute("SELECT MAX(captured_at) FROM frames WHERE session_id=?",
                                       (session_id,)).fetchone()[0]
                end = (last or session["started_at"]) if interrupted else max(
                    ended_at, last or session["started_at"], session["started_at"])
                self.db.execute("UPDATE sessions SET ended_at=?,state=? WHERE id=? AND state='recording'",
                                (end, "interrupted" if interrupted else "stopped", session_id))

    def _recording(self, session_id: str):
        session = self.db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if session is None or session["state"] != "recording":
            raise RuntimeError("会话已停止")

    def _write_image(self, session_id: str, raw: bytes) -> tuple[str, str]:
        frame_id = str(uuid4())
        relative = Path("images") / session_id / f"{frame_id}.png"
        path = self.directory / relative
        path.parent.mkdir(exist_ok=True)
        atomic_write(path, raw)
        self.image_bytes += len(raw)
        return frame_id, relative.as_posix()

    def _remove_image(self, relative: str) -> bool:
        path = self.directory / relative
        try:
            size = path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            return True
        except OSError:
            return False  # For example open in a Windows export; it stays counted.
        self.image_bytes -= size
        return True

    def _publish(self, session_id, frame_id, captured_at, elapsed_ms, relative, digest, page_hint) -> dict:
        """Assign the next upload sequence. Caller holds the lock; the PNG is already durable."""
        started_at = self.db.execute("SELECT started_at FROM sessions WHERE id=?", (session_id,)).fetchone()[0]
        previous = self.db.execute("SELECT * FROM frames WHERE session_id=? ORDER BY sequence DESC LIMIT 1",
                                   (session_id,)).fetchone()
        sequence = previous["sequence"] + 1 if previous else 1
        captured_at = max(captured_at, previous["captured_at"] if previous else started_at)
        elapsed_ms = max(elapsed_ms, previous["elapsed_ms"] if previous else 0)
        self.db.execute("""INSERT INTO frames(frame_id,session_id,sequence,captured_at,
            elapsed_ms,path,sha256,page_hint) VALUES (?,?,?,?,?,?,?,?)""",
            (frame_id, session_id, sequence, captured_at, elapsed_ms, relative, digest, page_hint))
        return self._metadata(self.db.execute("SELECT f.*,s.started_at,s.role_id FROM frames f JOIN sessions s "
                                             "ON s.id=f.session_id WHERE frame_id=?", (frame_id,)).fetchone())

    def _promote(self, session_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM held WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            return None
        with self.db:
            metadata = self._publish(session_id, row["frame_id"], row["captured_at"], row["elapsed_ms"],
                                     row["path"], row["sha256"], row["page_hint"])
            self.db.execute("DELETE FROM held WHERE session_id=?", (session_id,))
        return metadata

    def save_frame(self, session_id: str, raw: bytes, captured_at: str, elapsed_ms: int,
                   page_hint: str = "unknown") -> dict:
        digest = hashlib.sha256(raw).hexdigest()
        with self.lock:
            self._recording(session_id)
            self._promote(session_id)  # A provisional frame is older; keep source order.
            frame_id, relative = self._write_image(session_id, raw)
            with self.db:
                return self._publish(session_id, frame_id, captured_at, elapsed_ms, relative, digest, page_hint)

    def hold_frame(self, session_id: str, raw: bytes, captured_at: str, elapsed_ms: int, page_hint: str):
        """Keep one provisional key frame per session: durable on disk, not yet queued or
        sequenced. A better candidate replaces it; promote_held or ending the session queues it."""
        digest = hashlib.sha256(raw).hexdigest()
        with self.lock:
            self._recording(session_id)
            old = self.db.execute("SELECT path FROM held WHERE session_id=?", (session_id,)).fetchone()
            frame_id, relative = self._write_image(session_id, raw)
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO held VALUES (?,?,?,?,?,?,?)",
                                (session_id, frame_id, captured_at, elapsed_ms, relative, digest, page_hint))
            if old:
                self._remove_image(old["path"])

    def promote_held(self, session_id: str) -> dict | None:
        with self.lock:
            return self._promote(session_id)

    def drop_held(self, session_id: str) -> bool:
        """Discard a provisional frame (such as a mid-battle skill cutscene once battle resumes)."""
        with self.lock:
            row = self.db.execute("SELECT path FROM held WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                return False
            with self.db:
                self.db.execute("DELETE FROM held WHERE session_id=?", (session_id,))
            self._remove_image(row["path"])
            return True

    def reclaim(self, needed: int) -> int:
        """Free local PNGs the receiver durably acknowledged, oldest first. Never unconfirmed
        ones, and never a session whose ZIP export is still reading its images."""
        freed = 0
        with self.lock:
            # Serialize the persisted policy check with intent + unlink. A completed disable
            # must prevent any later reclaim, including a caller that already read True.
            if not self.release_acked():
                return 0
            rows = self.db.execute("SELECT f.frame_id,f.session_id,f.path FROM frames f JOIN sessions s "
                                   "ON s.id=f.session_id WHERE f.acked=1 AND f.released=0 "
                                   "ORDER BY s.rowid,f.sequence").fetchall()
            for row in rows:
                if freed >= needed:
                    break
                if row["session_id"] in self.exporting or self.db.execute(
                        "SELECT 1 FROM replay_retention WHERE session_id=?", (row["session_id"],)).fetchone():
                    continue
                # Commit the intent first: after an abrupt exit recover() finishes the removal,
                # so a frame is never left looking exportable without its file.
                with self.db:
                    self.db.execute("UPDATE frames SET released=1 WHERE frame_id=?", (row["frame_id"],))
                before = self.image_bytes
                if self._remove_image(row["path"]):
                    freed += before - self.image_bytes
                else:
                    with self.db:
                        self.db.execute("UPDATE frames SET released=0 WHERE frame_id=?", (row["frame_id"],))
        return freed

    def replay_snapshots(self) -> list[tuple[dict, list[dict]]]:
        """Pin local report sources before returning a consistent queue snapshot.

        Existing released images stay released; no claims that they can be restored.
        Pins survive restarts and are distinct from temporary ZIP export protection.
        """
        with self.lock, self.db:
            sessions = self.with_claims([dict(r) for r in self.db.execute("SELECT * FROM sessions ORDER BY rowid")])
            result = []
            for session in sessions:
                self.db.execute("INSERT OR IGNORE INTO replay_retention VALUES (?)", (session['id'],))
                rows = self.db.execute("SELECT * FROM frames WHERE session_id=? ORDER BY sequence",
                                       (session['id'],)).fetchall()
                snapshot = {k: session[k] for k in ('id', 'started_at', 'ended_at', 'state', 'role_id', 'role_claimed')}
                snapshot['collector_id'] = self.collector_id
                result.append((snapshot,
                    [{k: row[k] for k in ('frame_id', 'session_id', 'sequence', 'captured_at',
                     'elapsed_ms', 'path', 'sha256', 'page_hint', 'released')} for row in rows]))
            return result

    def replay_preserved(self) -> bool:
        with self.lock:
            return self.db.execute('SELECT 1 FROM replay_retention LIMIT 1').fetchone() is not None

    def _metadata(self, row) -> dict:
        return {"kind": "wangchuan-capture-frame", "schema_version": 1,
                "collector_id": self.collector_id, "session_id": row["session_id"],
                **({"role_id": row["role_id"]} if row["role_id"] else {}),
                "frame_id": row["frame_id"], "sequence": row["sequence"],
                "session_started_at": row["started_at"], "captured_at": row["captured_at"],
                "elapsed_ms": row["elapsed_ms"], "image_sha256": row["sha256"], "page_hint": row["page_hint"]}

    def pending_frame(self):
        with self.lock:
            row = self.db.execute("SELECT f.*,s.started_at,s.role_id FROM frames f JOIN sync_sessions s "
                                  "ON s.id=f.session_id WHERE acked=0 ORDER BY s.queue_order,f.sequence LIMIT 1").fetchone()
            return (self._metadata(row), self.directory / row["path"]) if row else None

    def ack_frame(self, metadata: dict, ack: dict):
        if (not isinstance(ack, dict) or ack.get("stored") is not True
                or ack.get("role_id") != metadata.get("role_id")
                or ack.get("frame_id") != metadata["frame_id"]
                or ack.get("image_sha256") != metadata["image_sha256"]):
            raise ValueError("接收端帧确认不匹配")
        with self.lock, self.db:
            self.db.execute("UPDATE frames SET acked=1 WHERE frame_id=? AND sha256=?",
                            (metadata["frame_id"], metadata["image_sha256"]))

    def pending_finish(self):
        with self.lock:
            row = self.db.execute("""SELECT s.*, (SELECT COUNT(*) FROM frames WHERE session_id=s.id) AS n
                FROM sync_sessions s WHERE state='stopped' AND finish_acked=0 AND NOT EXISTS
                (SELECT 1 FROM frames WHERE session_id=s.id AND acked=0) ORDER BY s.queue_order LIMIT 1""").fetchone()
            return {"collector_id": self.collector_id, "session_id": row["id"],
                    **({"role_id": row["role_id"]} if row["role_id"] else {}),
                    "expected_frames": row["n"], "ended_at": row["ended_at"]} if row else None

    def ack_finish(self, request: dict, ack: dict):
        if (not isinstance(ack, dict) or ack.get("stored") is not True
                or ack.get("role_id") != request.get("role_id")
                or ack.get("session_id") != request["session_id"]):
            raise ValueError("接收端会话确认不匹配")
        with self.lock, self.db:
            self.db.execute("UPDATE sessions SET finish_acked=1 WHERE id=? AND state='stopped'",
                            (request["session_id"],))

    def pending_count(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM frames f JOIN sync_sessions s "
                                   "ON s.id=f.session_id WHERE acked=0").fetchone()[0]

    def sessions(self) -> list[dict]:
        with self.lock:
            return self.with_claims([dict(row) for row in self.db.execute("SELECT s.*, (SELECT COUNT(*) FROM frames "
                    "WHERE session_id=s.id) AS frames, (SELECT COUNT(*) FROM frames WHERE session_id=s.id "
                    "AND released=1) AS released FROM sessions s ORDER BY s.rowid DESC")])

    def export(self, session_id: str, output: Path):
        output = Path(output).resolve()
        if output == self.directory or self.directory in output.parents:
            raise ValueError("请将 ZIP 导出到采集器数据目录之外")
        with self.lock:
            session = self.db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
            if not session or session["state"] not in ("stopped", "interrupted"):
                raise ValueError("只能导出已停止或中断的会话")
            rows = self.db.execute("SELECT f.*,s.started_at,s.role_id FROM frames f JOIN sessions s ON s.id=f.session_id "
                                   "WHERE session_id=? ORDER BY sequence", (session_id,)).fetchall()
            if any(row["released"] for row in rows):
                raise ValueError("部分截图已由 Mac 确认并清理，本机无法再导出完整离线包")
            manifest = {"kind": "wangchuan-capture-bundle", "schema_version": 1,
                        "collector_id": self.collector_id, "session_id": session_id,
                        **({"role_id": session["role_id"]} if session["role_id"] else {}),
                        "session_started_at": session["started_at"], "session_ended_at": session["ended_at"],
                        "frames": [self._metadata(row) for row in rows], "expected_frames": len(rows)}
            # The PNGs are read after the lock is released, so capture is never blocked by a
            # large ZIP; until then reclaim() must leave this session's images alone.
            self.exporting.append(session_id)
        name = None
        try:
            descriptor, name = tempfile.mkstemp(prefix=".export-", suffix=".zip", dir=output.parent)
            os.close(descriptor)
            with zipfile.ZipFile(name, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
                seen = set()
                for row in rows:
                    if row["sha256"] not in seen:
                        archive.write(self.directory / row["path"], f"images/{row['sha256']}.png")
                        seen.add(row["sha256"])
            os.replace(name, output)
        finally:
            try:
                if name:
                    Path(name).unlink(missing_ok=True)
            finally:
                # A filesystem error cleaning a failed ZIP must not keep this session pinned.
                with self.lock:
                    self.exporting.remove(session_id)
