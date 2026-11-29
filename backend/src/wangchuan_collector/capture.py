"""Read-only sampling with Pillow MAE, local page hints and explicit retention limits."""
from __future__ import annotations

import json
import shutil
import threading
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageStat
from wangchuan.capture_adb import AdbProblem

from .pages import Pages
from .store import utc_now

# One best original per run of these pages, kept in the store's provisional slot until
# the page ends. BP and result pages join once they have validated local templates.
KEY_PAGES = ("versus",)


@dataclass(frozen=True)
class Policy:
    observe_seconds: float = 2
    key_observe_seconds: float = 1
    changed_seconds: float = 6
    fallback_seconds: float = 30
    battle_seconds: float = 60
    duration_seconds: float = 4 * 60 * 60
    budget_bytes: int = 4 * 1024**3
    timeline_bytes: int = 512 * 1024**2
    mae_threshold: float = 6


class LimitReached(Exception):
    pass


class Timeline:
    """Best-effort 320x180 JPEG trail of every observation. Local diagnostics only: it is
    never queued, uploaded or exported, and it must never stop a capture."""
    def __init__(self, directory: Path, budget: int):
        self.directory, self.budget = Path(directory), budget
        self.enabled = budget > 0
        self.bytes = 0
        if self.enabled and self.directory.exists():
            self.bytes = sum(p.stat().st_size for p in self.directory.rglob("*") if p.is_file())

    def record(self, session_id: str, image: Image.Image, entry: dict):
        if not self.enabled:
            return
        try:
            small = image.copy()
            small.thumbnail((320, 180))
            output = BytesIO()
            small.save(output, "JPEG", quality=75)
            line = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
            size = output.tell() + len(line)
            folder = self.directory / session_id
            folder.mkdir(parents=True, exist_ok=True)
            if self.bytes + size > self.budget:
                # Oldest other sessions make room; the running session is never trimmed.
                for old in sorted((p for p in self.directory.iterdir() if p.is_dir() and p != folder),
                                  key=lambda p: p.stat().st_mtime):
                    self.bytes -= sum(p.stat().st_size for p in old.rglob("*") if p.is_file())
                    shutil.rmtree(old)
                    if self.bytes + size <= self.budget:
                        break
                else:
                    self.enabled = False
                    return
            (folder / f"{entry['elapsed_ms']:09d}.jpg").write_bytes(output.getvalue())
            with (folder / "index.jsonl").open("ab") as stream:
                stream.write(line)
            self.bytes += size
        except OSError:
            self.enabled = False


class Recorder:
    def __init__(self, store, adb, *, policy: Policy | None = None, clock=time.monotonic, now=utc_now,
                 pages: Pages | None = None):
        self.store, self.adb = store, adb
        self.policy = policy or Policy()
        self.clock, self.now = clock, now
        self.pages = pages or Pages(store.directory)
        self.timeline = Timeline(store.directory / "timeline", self.policy.timeline_bytes)
        self.stop_event = threading.Event()
        self.thread = None
        self.status = "未开始采集"
        self.session_id = None
        self._reset()

    def _reset(self):
        self.last_small = None
        self.last_saved_ms = 0
        self.held = None  # (64x36 signature, elapsed_ms, score) of the provisional key frame
        self.battle_hits = self.battle_misses = 0
        self.battle_marked = False

    @property
    def active(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, device_id: str):
        if self.active:
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.run, args=(device_id,), name="collector-capture", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _room(self, size: int):
        over = self.store.image_bytes + size - self.policy.budget_bytes
        if over <= 0:
            return
        if not self.store.release_acked():
            raise LimitReached("达到本地 PNG 容量上限（默认 4 GiB），已停止；自动清理已同步截图已关闭，"
                               "本机截图全部保留，可在界面重新开启")
        if self.store.reclaim(over) < over:
            raise LimitReached("达到本地 PNG 容量上限（默认 4 GiB），且没有可清理的已同步截图"
                               "（正在导出的会话不清理），已停止；请先同步或导出")

    def observe(self, raw: bytes, elapsed_ms: int, captured_at: str) -> bool:
        """Queue original PNG bytes when the policy wants them; True if this observation was queued."""
        if elapsed_ms >= self.policy.duration_seconds * 1000:
            raise LimitReached("达到 4 小时会话时长上限，已停止")
        with Image.open(BytesIO(raw)) as image:
            if image.format != "PNG" or image.width * image.height > 40_000_000:
                raise ValueError("无效截图")
            rgb = image.convert("RGB")
        small = rgb.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
        page, score = self.pages.classify(rgb)
        if page == "battle":
            self.battle_hits, self.battle_misses = self.battle_hits + 1, 0
        else:
            self.battle_misses += 1
            if self.battle_misses >= 2:
                self.battle_hits, self.battle_marked = 0, False
        action = "skipped"
        if page in KEY_PAGES:
            if self.held is None or score > self.held[2]:
                self._room(len(raw))
                self.store.hold_frame(self.session_id, raw, captured_at, elapsed_ms, page)
                self.held, action = (small, elapsed_ms, score), "held"
            mae = None
        else:
            if self.held:
                # The key page ended: its best frame gets the next sequence before anything later.
                self.store.promote_held(self.session_id)
                self.last_small, self.last_saved_ms, self.held = self.held[0], self.held[1], None
            elapsed = elapsed_ms - self.last_saved_ms
            mae = (None if self.last_small is None else
                   ImageStat.Stat(ImageChops.difference(small, self.last_small)).mean[0])
            if page == "battle" and self.battle_hits >= 2:
                # Only frames recognised as battle are thinned; an unsure frame keeps the ordinary policy.
                wanted = not self.battle_marked or elapsed >= self.policy.battle_seconds * 1000
            else:
                wanted = (mae is None or elapsed >= self.policy.fallback_seconds * 1000
                          or (elapsed >= self.policy.changed_seconds * 1000 and mae >= self.policy.mae_threshold))
            if wanted:
                self._room(len(raw))
                self.store.save_frame(self.session_id, raw, captured_at, elapsed_ms, page)
                self.last_small, self.last_saved_ms, action = small, elapsed_ms, "saved"
                self.battle_marked = self.battle_marked or page == "battle"
        self.timeline.record(self.session_id, rgb, {
            "elapsed_ms": elapsed_ms, "captured_at": captured_at, "page": page, "score": score,
            "mae": None if mae is None else round(mae, 2), "action": action})
        return action == "saved"

    def _running(self) -> str:
        ready = self.pages.ready()
        hint = ("战斗降频与对决页保留已启用" if {"battle", "versus"} <= ready
                else "页面模板未校准完整，未校准的页面按变化帧保存")
        return f"正在采集；{hint}；上限：4 小时 / 本地 PNG 总量 4 GiB"

    def run(self, device_id: str):
        self._reset()
        self.session_id = None
        interrupted = False
        try:
            self.session_id = self.store.start_session(self.now())
            started = self.clock()
            self.status = self._running()
            rediscover = False
            while not self.stop_event.is_set():
                observation_started = self.clock()
                if observation_started - started >= self.policy.duration_seconds:
                    raise LimitReached("达到 4 小时会话时长上限，已停止")
                try:
                    if rediscover:
                        self.adb.discover()
                    raw = self.adb.screenshot(device_id)
                    captured_at = self.now()
                    elapsed_ms = max(0, int((self.clock() - started) * 1000))
                    self.observe(raw, elapsed_ms, captured_at)
                    rediscover = False
                    self.status = self._running()
                except AdbProblem:
                    self.status = "截图暂时失败；正在重试本机 MuMu，已有截图保留"
                    rediscover = True
                # Watch a key page closely so its best frame and its end are not missed.
                interval = self.policy.key_observe_seconds if self.held else self.policy.observe_seconds
                self.stop_event.wait(max(0, interval - (self.clock() - observation_started)))
            self.status = "已明确停止采集；待传数据保留"
        except LimitReached as exc:
            self.status = str(exc)
        except Exception:
            interrupted = True
            self.status = "采集中断：本地截图或存储异常；已保存数据保留"
        finally:
            if self.session_id:
                try:
                    self.store.end_session(self.session_id, self.now(), interrupted=interrupted)
                except Exception:
                    self.status = "会话状态保存失败；下次启动将按中断恢复"
