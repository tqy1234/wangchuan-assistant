"""Read-only sampling with Pillow MAE and explicit retention limits."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageChops, ImageStat
from wangchuan.capture_adb import AdbProblem

from .store import utc_now


@dataclass(frozen=True)
class Policy:
    observe_seconds: float = 2
    changed_seconds: float = 6
    fallback_seconds: float = 30
    duration_seconds: float = 4 * 60 * 60
    budget_bytes: int = 4 * 1024**3
    mae_threshold: float = 6


class LimitReached(Exception):
    pass


class Recorder:
    def __init__(self, store, adb, *, policy: Policy | None = None, clock=time.monotonic, now=utc_now):
        self.store, self.adb = store, adb
        self.policy = policy or Policy()
        self.clock, self.now = clock, now
        self.stop_event = threading.Event()
        self.thread = None
        self.status = "未开始采集"
        self.session_id = None
        self.last_small = None
        self.last_saved_ms = 0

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

    def observe(self, raw: bytes, elapsed_ms: int, captured_at: str) -> bool:
        """Save original PNG bytes; compare against last saved observation."""
        if elapsed_ms >= self.policy.duration_seconds * 1000:
            raise LimitReached("达到 4 小时会话时长上限，已停止")
        with Image.open(BytesIO(raw)) as image:
            if image.format != "PNG" or image.width * image.height > 40_000_000:
                raise ValueError("无效截图")
            small = image.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
        elapsed = elapsed_ms - self.last_saved_ms
        changed = (self.last_small is not None and
                   ImageStat.Stat(ImageChops.difference(small, self.last_small)).mean[0] >= self.policy.mae_threshold)
        wanted = (self.last_small is None or elapsed >= self.policy.fallback_seconds * 1000
                  or (elapsed >= self.policy.changed_seconds * 1000 and changed))
        if self.store.image_bytes + len(raw) > self.policy.budget_bytes:
            raise LimitReached("达到本地 PNG 容量上限（默认 4 GiB），已停止；请先导出或同步并自行归档")
        if not wanted:
            return False
        self.store.save_frame(self.session_id, raw, captured_at, elapsed_ms)
        self.last_small, self.last_saved_ms = small, elapsed_ms
        return True

    def run(self, device_id: str):
        self.last_small, self.last_saved_ms = None, 0
        self.session_id = None
        interrupted = False
        try:
            self.session_id = self.store.start_session(self.now())
            started = self.clock()
            self.status = "正在采集；上限：4 小时 / 本地 PNG 总量 4 GiB"
            rediscover = False
            while not self.stop_event.is_set():
                observation_started = self.clock()
                if observation_started - started >= self.policy.duration_seconds:
                    raise LimitReached("达到 4 小时会话时长上限，已停止")
                if self.store.image_bytes >= self.policy.budget_bytes:
                    raise LimitReached("达到本地 PNG 容量上限，已停止")
                try:
                    if rediscover:
                        self.adb.discover()
                    raw = self.adb.screenshot(device_id)
                    captured_at = self.now()
                    elapsed_ms = max(0, int((self.clock() - started) * 1000))
                    self.observe(raw, elapsed_ms, captured_at)
                    rediscover = False
                    self.status = "正在采集；上限：4 小时 / 本地 PNG 总量 4 GiB"
                except AdbProblem:
                    self.status = "截图暂时失败；正在重试本机 MuMu，已有截图保留"
                    rediscover = True
                self.stop_event.wait(max(0, self.policy.observe_seconds - (self.clock() - observation_started)))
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
