"""Manual continuous captures kept outside the ordinary keyframe ACK queue."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from uuid import UUID, uuid4
import zipfile

from wangchuan.capture_adb import MAX_PNG_BYTES

from .bp_manifest import MAX_FRAMES, MAX_MANIFEST, parse_manifest, redirected, validate_manifest
from .store import atomic_write


class BPClips:
    def __init__(self, store, clock, now, budget):
        self.store = store
        self.directory = store.directory / "bp-clips"
        self.collector_id = store.collector_id
        self.clock, self.now = clock, now
        self._lock = threading.RLock()
        self.session_id = None
        self._history = []
        self._status = dict(active=False, frames=0, gaps=0, bytes=0, error="")

        self.budget = budget
        self.used_bytes = 0
        try:
            self._recover()
        except OSError:
            self._status["error"] = "无法读取 BP 目录，请检查磁盘权限"

    def _read_manifest(self, folder):
        path = folder / "manifest.json"
        if redirected(path) or path.stat().st_size > MAX_MANIFEST:
            raise ValueError("BP 清单无效")
        data = parse_manifest(path.read_bytes(), folder.name)
        if data["collector_id"] != self.collector_id:
            raise ValueError("BP 片段信息不一致")
        return data

    def _recover(self):
        if redirected(self.directory):
            raise OSError("BP 目录不能使用链接")
        if not self.directory.is_dir():
            return
        for folder in self.directory.iterdir():
            if not re.fullmatch(r"[0-9a-f-]{36}", folder.name) or redirected(folder) or not folder.is_dir():
                continue
            try:
                if str(UUID(folder.name)) != folder.name:
                    continue
                if redirected(folder / "images"):
                    raise ValueError
                self.used_bytes += sum(p.stat().st_size for p in (folder / "images").glob("*.png")
                                       if not redirected(p))
                manifest = folder / "manifest.json"
                journal = folder / "frames.jsonl"
                if manifest.is_file():
                    self._remember(self._read_manifest(folder))
                elif journal.is_file():
                    if redirected(journal) or journal.stat().st_size > MAX_MANIFEST:
                        raise ValueError
                    frames = []
                    with journal.open("rb") as stream:
                        for line in stream:
                            if not line.endswith(b"\n"):  # Incomplete tail after sudden process death.
                                break
                            frame = json.loads(line)
                            if (len(frames) >= MAX_FRAMES or frame["session_id"] != folder.name or frame["collector_id"] != self.collector_id
                                    or frame["sequence"] != len(frames) + 1
                                    or not re.fullmatch("[0-9a-f]{64}", frame["image_sha256"])
                                    or not (folder / "images" / (frame["image_sha256"] + ".png")).is_file()):
                                raise ValueError
                            frames.append(frame)
                    if frames:
                        self._seal(folder, frames, frames[-1]["captured_at"], recovered=True)
            except (KeyError, ValueError, TypeError, OSError, AttributeError, OverflowError, RecursionError):
                self._status["error"] = "部分 BP 片段恢复失败，原始文件已保留"
        self._history.sort(key=lambda row: row["started_at"], reverse=True)

    def _remember(self, data):
        self._history.insert(0, dict(session_id=data["session_id"], started_at=data["session_started_at"],
                                     frames=data["expected_frames"], role_id=data.get("role_id")))

    def _seal(self, folder, frames, ended_at, *, recovered=False):
        if redirected(self.directory) or redirected(folder):
            raise OSError("BP 片段路径无效")
        manifest = dict(kind="wangchuan-capture-bundle", schema_version=1,
                        collector_id=self.collector_id, session_id=folder.name,
                        session_started_at=frames[0]["session_started_at"], session_ended_at=ended_at,
                        expected_frames=len(frames), frames=frames)
        role_id = self.store.clip_role(folder.name)
        if role_id:
            manifest["role_id"] = role_id
        if recovered:
            validate_manifest(manifest, folder.name)
        atomic_write(folder / "manifest.json", json.dumps(manifest).encode())
        self._remember(manifest)
        (folder / "frames.jsonl").unlink(missing_ok=True)

    def status(self):
        return self._status.copy()

    def sessions(self):
        return self.store.with_claims(self._history)

    def start(self):
        with self._lock:
            if self.session_id:
                return self.session_id
            if redirected(self.directory):
                raise RuntimeError("BP 目录不能使用链接")
            if self.used_bytes >= self.budget:
                raise RuntimeError("BP 录制容量已满，请备份并移出旧片段后重启")
            sid = str(uuid4())
            self._folder = self.directory / sid
            (self._folder / "images").mkdir(parents=True)
            self._started = self.clock()
            self._start_time = self.now()
            self._frames = []
            self._status = dict(active=True, frames=0, gaps=0, bytes=0, error="")
            self.store.begin_clip(sid)
            self.session_id = sid
            return sid

    def append(self, sid, raw, captured_at, captured):
        with self._lock:
            # Stop/start may have run while ADB was still taking this screenshot.
            if not sid or self.session_id != sid:
                return
            try:
                self._write_frame(sid, raw, captured_at, captured)
            except OSError:
                self.stop("BP 写入失败，已停止本段录制，请检查磁盘空间")

    def _write_frame(self, sid, raw, captured_at, captured):
        if (redirected(self.directory) or redirected(self._folder) or redirected(self._folder / "images")
                or redirected(self._folder / "frames.jsonl")):
            raise OSError("BP 片段路径无效")
        elapsed = max(0, round((captured - self._started) * 1000))
        digest = hashlib.sha256(raw).hexdigest()
        image = self._folder / "images" / f"{digest}.png"
        added = 0
        if not image.exists():
            if self.used_bytes + len(raw) > self.budget:
                self.stop("BP 录制容量已满，请备份并移出旧片段后重启")
                return
            atomic_write(image, raw)
            self.used_bytes += len(raw)
            added = len(raw)
        frame = dict(kind="wangchuan-capture-frame", schema_version=1,
                     collector_id=self.collector_id, session_id=sid,
                     session_started_at=self._start_time, frame_id=str(uuid4()),
                     sequence=len(self._frames) + 1, page_hint="bp", image_sha256=digest,
                     elapsed_ms=elapsed, captured_at=captured_at)
        with (self._folder / "frames.jsonl").open("ab") as stream:
            stream.write(json.dumps(frame).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        gap = bool(self._frames) and elapsed - self._frames[-1]["elapsed_ms"] > 600
        self._frames.append(frame)
        self._status = dict(active=True, frames=len(self._frames), gaps=self._status["gaps"] + gap,
                            bytes=self._status["bytes"] + added, error="")

        if len(self._frames) >= MAX_FRAMES:
            self.stop("达到每段 20000 帧上限，已结束本段录制")

    def stop(self, error=""):
        with self._lock:
            sid = self.session_id
            if not sid:
                return
            self.session_id = None
            try:
                if self._frames:
                    self._seal(self._folder, self._frames, self.now())
            except OSError:
                error = "BP 片段保存失败，请检查磁盘空间后重启恢复"
            finally:
                self.store.end_clip(sid)
            self._status = dict(self._status, active=False, error=error)
            self._frames = []

    def export(self, session_id, output):
        output = Path(output).resolve()
        if output == self.directory.parent or self.directory.parent in output.parents:
            raise ValueError("请将 ZIP 导出到采集器数据目录之外")
        if str(UUID(session_id)) != session_id or not any(s["session_id"] == session_id for s in self._history):
            raise ValueError("只能导出已结束的录制")
        folder = self.directory / session_id
        if redirected(self.directory) or redirected(folder) or redirected(folder / "images"):
            raise ValueError("BP 片段路径无效")
        data = self._read_manifest(folder)
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            with zipfile.ZipFile(temporary, "w") as archive:
                archive.writestr("manifest.json", json.dumps(data).encode())
                seen = set()
                for frame in data["frames"]:
                    digest = frame["image_sha256"]
                    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                        raise ValueError("BP 图片摘要格式无效")
                    if digest in seen:
                        continue
                    seen.add(digest)
                    name = f"images/{digest}.png"
                    image = folder / name
                    if redirected(image) or image.stat().st_size > MAX_PNG_BYTES:
                        raise ValueError("BP 图片无效")
                    raw = image.read_bytes()
                    if hashlib.sha256(raw).hexdigest() != digest:
                        raise ValueError("BP 图片校验失败")
                    archive.writestr(name, raw)
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
