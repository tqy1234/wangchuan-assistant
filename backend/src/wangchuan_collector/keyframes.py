"""Workbench keyframe retention; the legacy Recorder remains available via --legacy.

Page scores select candidates, not readable/verified records. Segments are page
runs, never matches. BP ROI changes are bounded evidence candidates, not locks.
"""
from __future__ import annotations

from PIL import Image, ImageChops, ImageStat

from .capture import LimitReached, Recorder, Timeline

FORMAL_PAGES = frozenset({"bp", "versus", "battle", "result", "history"})
DIAGNOSTIC_BYTES = 64 * 1024**2
DIAGNOSTIC_INTERVAL_MS = 30_000
BP_INTERVAL_MS = 10_000
BP_MAX_CANDIDATES = 6
# Small portrait-panel regions, deliberately excluding the central animation.
# These are change probes only; neither the regions nor their changes prove a pick.
BP_REGIONS = ((.03, .22, .18, .42), (.03, .55, .18, .75),
              (.82, .22, .97, .42), (.82, .55, .97, .75))


def _bp_signatures(image):
    return [image.crop((round(x1 * image.width), round(y1 * image.height),
                        round(x2 * image.width), round(y2 * image.height)))
            .convert("L").resize((16, 12), Image.Resampling.BILINEAR)
            for x1, y1, x2, y2 in BP_REGIONS]


class KeyframeRecorder(Recorder):
    """Workbench default; shares the legacy lifecycle and durable Store API."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A separate diagnostic pool cannot inherit the ordinary 512 MiB trail.
        self.timeline = Timeline(self.store.directory / "keyframe-timeline",
                                 min(DIAGNOSTIC_BYTES, max(0, self.policy.timeline_bytes)))

    def _reset(self):
        super()._reset()
        self.segment = None
        self.segment_misses = 0
        self.battle_hits = 0
        self.battle_saved = False
        self.bp_baseline = None
        self.bp_pending = set()
        self.bp_candidates = 0
        self.bp_last_candidate_ms = 0
        self.last_diagnostic_ms = None

    def _room(self, size: int):
        # Account for the temporary overlap during atomic held replacement, too.
        # Never consult release_acked or call reclaim, even when that setting is on.
        if self.store.image_bytes + size > self.policy.budget_bytes:
            raise LimitReached("关键帧模式达到本地 PNG 容量上限，已停止；全部本地截图保留（含已 ACK 图片）")

    def _begin_segment(self, page, elapsed_ms):
        self.segment = page
        self.segment_misses = 0
        self.battle_hits = 0
        self.battle_saved = False
        self.bp_active = page == "bp"
        self.bp_baseline = None
        self.bp_pending = set()
        self.bp_candidates = 0
        self.bp_last_candidate_ms = elapsed_ms

    def _bp_changed(self, rgb, elapsed_ms):
        current = _bp_signatures(rgb)
        if self.bp_baseline is None:
            self.bp_baseline = current
            return False
        changed = {index for index, (before, after) in enumerate(zip(self.bp_baseline, current))
                   if ImageStat.Stat(ImageChops.difference(before, after)).mean[0]
                   >= max(12., self.policy.mae_threshold)}
        # Reject broad flashes/particles. Require a local change on consecutive
        # observations; spacing and a hard cap still apply to persistent animation.
        local = changed if 0 < len(changed) <= 2 else set()
        wanted = (bool(local & self.bp_pending)
                  and elapsed_ms - self.bp_last_candidate_ms >= BP_INTERVAL_MS
                  and self.bp_candidates < BP_MAX_CANDIDATES)
        self.bp_pending = local
        if wanted:
            self.bp_baseline = current
            self.bp_pending = set()
            self.bp_last_candidate_ms = elapsed_ms
            self.bp_candidates += 1
        return wanted

    def _observe_image(self, raw, rgb, elapsed_ms, captured_at):
        page, score, anchor_scores = self.pages.classify_details(rgb)
        self.last_page = page
        saved = False
        action = "diagnostic_only"
        # A brief unknown transition need not split a segment. Battle confirmation
        # and BP change persistence still require consecutive recognised samples.
        if page == "unknown" and self.segment is not None:
            self.segment_misses += 1
            self.battle_hits = 0
            self.bp_pending = set()
            if self.segment_misses >= max(2, self.policy.battle_exit_misses):
                saved = self.held is not None
                self._promote_held()
                self._begin_segment(None, elapsed_ms)
        elif page != self.segment:
            saved = self.held is not None
            self._promote_held()
            self._begin_segment(page if page in FORMAL_PAGES else None, elapsed_ms)
        else:
            self.segment_misses = 0

        if page in FORMAL_PAGES:
            small = rgb.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
            action = "skipped"
            if page == "bp":
                candidate = self._bp_changed(rgb, elapsed_ms)
                self._room(len(raw))
                self.store.hold_frame(self.session_id, raw, captured_at, elapsed_ms, page)
                self.held = ("bp_tail", small, elapsed_ms, score)
                action = "held_latest_bp"
                if candidate:
                    self._promote_held()
                    saved, action = True, "bp_change_candidate_not_lock"
            elif page in {"versus", "result", "history"}:
                if self.held is None or score > self.held[3]:
                    self._room(len(raw))
                    self.store.hold_frame(self.session_id, raw, captured_at, elapsed_ms, page)
                    self.held = ("key", small, elapsed_ms, score)
                    action = "held_best_score_readability_unverified"
            elif page == "battle":
                self.battle_hits += 1
                if self.battle_hits >= 2 and not self.battle_saved:
                    self._room(len(raw))
                    self.store.save_frame(self.session_id, raw, captured_at, elapsed_ms, page)
                    self.last_small, self.last_saved_ms = small, elapsed_ms
                    self.battle_saved = True
                    saved, action = True, "battle_first_confirmed"

        if (self.last_diagnostic_ms is None
                or elapsed_ms - self.last_diagnostic_ms >= DIAGNOSTIC_INTERVAL_MS):
            self.timeline.record(self.session_id, rgb, {
                "elapsed_ms": elapsed_ms, "captured_at": captured_at, "page": page,
                "score": score, "anchor_scores": anchor_scores, "action": action,
                "bp_change_candidates": self.bp_candidates,
                "bp_process_complete": False, "readability_verified": False})
            self.last_diagnostic_ms = elapsed_ms
        return saved

    def _running(self):
        ready = self.pages.ready()
        missing = "、".join(sorted(FORMAL_PAGES - ready)) or "无"
        with self.store.lock:
            count = self.store.db.execute("SELECT COUNT(*) FROM frames WHERE session_id=?",
                                          (self.session_id,)).fetchone()[0]
        return (f"正在采集关键帧；正式帧 {count}，暂存 {int(self.held is not None)}；"
                "关键帧数量不代表 BP 过程完整，ROI 变化仅为候选、不是锁定确认；"
                "最高页面分候选未验证可读性；切回对决页不判定新局；"
                f"未本机校准：{missing}（result/history 无内置模板，使用 Pages.calibrate）；"
                "未识别／大厅／好友仅降频低清诊断，最多 64 MiB；"
                "容量满即停止，不回收 ACK 图片")
