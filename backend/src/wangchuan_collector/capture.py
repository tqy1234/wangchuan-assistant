"""Read-only sampling with Pillow MAE, local/built-in page hints and explicit retention limits."""
from __future__ import annotations

import json
from queue import Empty, Full, Queue
import shutil
import threading
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageStat
from wangchuan.capture_adb import AdbProblem

from .bp_clips import BPClips
from .pages import Pages
from .store import utc_now

# One best original per run of these pages, kept in the store's provisional slot until
# the page ends. BP and result pages join once they have validated local templates.
KEY_PAGES = ("versus",)
# Local idle hints ('lobby', 'friends') control sampling only; wire metadata stays v1-compatible.
WIRE_HINTS = frozenset({"unknown", "bp", "versus", "battle", "result", "history"})
THIN_FAMILIES = {"battle": "battle", "lobby": "idle", "friends": "idle"}


@dataclass(frozen=True)
class Policy:
    observe_seconds: float = 2
    key_observe_seconds: float = 1
    changed_seconds: float = 6
    fallback_seconds: float = 30
    battle_seconds: float = 60
    idle_seconds: float = 60
    battle_exit_misses: int = 3
    duration_seconds: float = 4 * 60 * 60
    budget_bytes: int = 4 * 1024**3
    timeline_bytes: int = 512 * 1024**2
    mae_threshold: float = 6
    clip_budget_bytes: int = 4 * 1024**3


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
        self.clips = BPClips(store, clock, now, self.policy.clip_budget_bytes)
        self._lifecycle = threading.Lock()
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread = None
        self._live = None
        self.status = "未开始采集"
        self.session_id = None
        self._reset()

    def subscribe_live(self):
        """A single in-memory consumer. Never block ADB on recognition or disk I/O."""
        self._live = Queue(maxsize=1)
        self.wake_event.set()
        return self._live

    def unsubscribe_live(self):
        self._live = None

    def _publish_live(self, raw, started):
        feed = self._live
        if feed is None:
            return
        try:
            feed.put_nowait((raw, started))
        except Full:
            try:
                feed.get_nowait()
            except Empty:  # The GUI consumed it concurrently. Only the recorder publishes.
                pass
            feed.put_nowait((raw, started))

    def _reset(self):
        self.last_small = None
        self.last_saved_ms = 0
        self.held = None  # (kind, 64x36 signature, elapsed_ms, score) where kind is 'key' or 'exit'
        self.thin_family = None
        self.thin_hits = self.thin_misses = 0
        self.thin_marked = False
        self.bp_active = False
        self.bp_misses = 0
        self.last_page = "unknown"

    def _promote_held(self):
        if self.held:
            self.store.promote_held(self.session_id)
            self.last_small, self.last_saved_ms, self.held = self.held[1], self.held[2], None

    @property
    def active(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, device_id: str):
        if self.active:
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self.run, args=(device_id,), name="collector-capture", daemon=True)
        self.thread.start()

    def start_clip(self):
        with self._lifecycle:
            if not self.active or self.stop_event.is_set():
                raise RuntimeError("请先启动采集")
            sid = self.clips.start()
            self.wake_event.set()
            return sid

    def stop_clip(self):
        self.clips.stop()

    def stop(self):
        # Called on the Tk thread. Capture owns the final flush, which can block on disk.
        self.stop_event.set()
        self.wake_event.set()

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
        try:
            return self._observe_image(raw, rgb, elapsed_ms, captured_at)
        finally:
            rgb.close()

    def _observe_image(self, raw: bytes, rgb: Image.Image, elapsed_ms: int, captured_at: str) -> bool:
        small = rgb.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
        page, score, anchor_scores = self.pages.classify_details(rgb)
        self.last_page = page
        wire_hint = page if page in WIRE_HINTS else "unknown"
        family = THIN_FAMILIES.get(page)
        if page == "bp":
            self.bp_active, self.bp_misses = True, 0
        elif self.bp_active:
            self.bp_misses = self.bp_misses + 1 if page == "unknown" else 2
            if self.bp_misses >= 2:
                if self.held and self.held[0] == "bp_tail":
                    self._promote_held()
                self.bp_active = False

        # Returning to battle proves a held unknown frame was a mid-battle cutscene or damage spike.
        if page == "battle" and self.held and self.held[0] == "exit":
            self.store.drop_held(self.session_id)
            self.held = None

        if family is not None:
            if self.thin_family == family:
                self.thin_hits, self.thin_misses = self.thin_hits + 1, 0
            else:
                if self.held and self.held[0] == "exit":
                    self._promote_held()
                self.thin_family, self.thin_hits, self.thin_misses, self.thin_marked = family, 1, 0, False
        elif page != "unknown":
            if self.held and self.held[0] == "exit":
                self._promote_held()
            self.thin_family, self.thin_hits, self.thin_misses, self.thin_marked = None, 0, 0, False
        elif self.thin_family is not None:
            self.thin_misses += 1
            limit = self.policy.battle_exit_misses if self.thin_family == "battle" else 2
            if self.thin_misses >= limit:
                if self.held and self.held[0] == "exit":
                    self._promote_held()
                self.thin_family, self.thin_hits, self.thin_misses, self.thin_marked = None, 0, 0, False

        action = "skipped"
        if page == "bp":
            if self.held and self.held[0] != "bp_tail":
                self._promote_held()
            elapsed = elapsed_ms - self.last_saved_ms
            mae = (None if self.last_small is None else
                   ImageStat.Stat(ImageChops.difference(small, self.last_small)).mean[0])
            wanted = (mae is None or elapsed >= self.policy.fallback_seconds * 1000
                      or (elapsed >= self.policy.changed_seconds * 1000 and mae >= self.policy.mae_threshold))
            self._room(len(raw))
            self.store.hold_frame(self.session_id, raw, captured_at, elapsed_ms, wire_hint)
            self.held, action = ("bp_tail", small, elapsed_ms, score), "held"
            if wanted:
                self._promote_held()
                action = "saved"
        elif page in KEY_PAGES:
            if self.held and self.held[0] != "key":
                self._promote_held()
            if self.held is None or score > self.held[3]:
                self._room(len(raw))
                self.store.hold_frame(self.session_id, raw, captured_at, elapsed_ms, wire_hint)
                self.held, action = ("key", small, elapsed_ms, score), "held"
            mae = None
        elif self.thin_family == "battle" and self.thin_marked and page == "unknown":
            # Hold the first post-battle candidate: dropped if battle resumes, promoted if battle ended.
            elapsed = elapsed_ms - self.last_saved_ms
            mae = ImageStat.Stat(ImageChops.difference(small, self.last_small)).mean[0]
            if self.held is None and (elapsed >= self.policy.fallback_seconds * 1000
                                      or (elapsed >= self.policy.changed_seconds * 1000
                                          and mae >= self.policy.mae_threshold)):
                self._room(len(raw))
                self.store.hold_frame(self.session_id, raw, captured_at, elapsed_ms, "unknown")
                self.held, action = ("exit", small, elapsed_ms, 0.), "held"
        else:
            if self.held and self.held[0] == "key":
                # The key page ended: its best frame gets the next sequence before anything later.
                self._promote_held()
            elapsed = elapsed_ms - self.last_saved_ms
            mae = (None if self.last_small is None else
                   ImageStat.Stat(ImageChops.difference(small, self.last_small)).mean[0])
            in_thin = self.thin_family is not None and page != "unknown" and (
                self.thin_hits >= 2 or self.thin_marked)
            if in_thin:
                span = self.policy.battle_seconds if self.thin_family == "battle" else self.policy.idle_seconds
                wanted = not self.thin_marked or elapsed >= span * 1000
            else:
                wanted = (mae is None or elapsed >= self.policy.fallback_seconds * 1000
                          or (elapsed >= self.policy.changed_seconds * 1000 and mae >= self.policy.mae_threshold))
            if wanted:
                if self.held and self.held[0] == "bp_tail":
                    self._promote_held()
                self._room(len(raw))
                self.store.save_frame(self.session_id, raw, captured_at, elapsed_ms, wire_hint)
                self.last_small, self.last_saved_ms, action = small, elapsed_ms, "saved"
                if self.thin_family is not None and page != "unknown":
                    self.thin_marked = True
        self.timeline.record(self.session_id, rgb, {
            "elapsed_ms": elapsed_ms, "captured_at": captured_at, "page": page, "score": score,
            "anchor_scores": anchor_scores,
            "mae": None if mae is None else round(mae, 2), "action": action})
        return action == "saved"

    def _running(self) -> str:
        active = self.pages.active()
        hint = ("战斗／大厅降频与对决页保留已启用" if {"battle", "versus", "lobby"} <= active
                else "部分页面模板未启用，未识别的页面按变化帧保存")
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
            next_sample = started
            self.wake_event.clear()
            while not self.stop_event.is_set():
                observation_started = self.clock()
                if observation_started - started >= self.policy.duration_seconds:
                    raise LimitReached("达到 4 小时会话时长上限，已停止")
                try:
                    if rediscover:
                        self.adb.discover()
                    clip_id = self.clips.session_id
                    raw = self.adb.screenshot(device_id)
                    self._publish_live(raw, observation_started)
                    if clip_id and not self.stop_event.is_set():
                        self.clips.append(clip_id, raw, self.now(), self.clock())
                    if observation_started >= next_sample or rediscover:
                        captured_at = self.now()
                        elapsed_ms = max(0, int((self.clock() - started) * 1000))
                        self.observe(raw, elapsed_ms, captured_at)
                        self.status = self._running()
                        next_sample = observation_started + self._interval()
                    rediscover = False
                except AdbProblem:
                    self._publish_live(None, observation_started)
                    self.status = "截图暂时失败；正在重试本机 MuMu，已有截图保留"
                    rediscover = True
                # Extra reads only go to the active feed and/or clip. Keep normal page classification and PNG cadence.
                wake = next_sample if not rediscover else observation_started + self._interval()
                if (self._live is not None or self.clips.session_id) and not rediscover:
                    wake = min(wake, observation_started + .2)
                self.wake_event.wait(max(0, wake - self.clock()))
                self.wake_event.clear()
            self.status = "已明确停止采集；待传数据保留"
        except LimitReached as exc:
            self.status = str(exc)
        except Exception:
            interrupted = True
            self.status = "采集中断：本地截图或存储异常；已保存数据保留"
        finally:
            self.stop()
            with self._lifecycle:
                self.stop_clip()
            self._publish_live(None, self.clock())
            if self.session_id:
                try:
                    self.store.end_session(self.session_id, self.now(), interrupted=interrupted)
                except Exception:
                    self.status = "会话状态保存失败；下次启动将按中断恢复"

    def _interval(self):
        if self.bp_active or (self.held and self.held[0] == "key"):
            return self.policy.key_observe_seconds
        return self.policy.observe_seconds
