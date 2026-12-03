"""Locally calibrated and built-in 16:9 page hints for sampling. Pillow only; never confirms a page."""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from threading import RLock

from PIL import Image, ImageFilter, ImageStat

from . import anchors
from .anchors_builtin import BUILTIN_ANCHORS
from .defaults import ASPECT_16_9, BUILTIN_16_9
from .store import atomic_write

VERSION = "collector_pages_v1"
# Fixed HUD strips only: battle/versus match the Mac hints; lobby/friends cover the hall
# bottom/top-right bar and the left friend drawer without touching nickname or chat areas.
REGIONS = {
    "bp": ((0, 0, 1, .12), (0, .9, 1, 1), (.46, .18, .54, .8)),
    "battle": ((0, 0, .22, .15), (.78, 0, 1, .15), (0, .88, 1, 1)),
    "versus": ((0, 0, 1, .13), (.44, .25, .56, .8), (0, .91, 1, 1)),
    "lobby": ((.79, 0, .99, .08), (.50, .91, .99, .99)),
    "friends": ((0, 0, .095, .99), (.11, 0, .48, .08), (.11, .89, .48, .99)),
    # Calibration-only hints: no built-in result/history template is assumed valid.
    "result": ((.25, .05, .75, .24), (.15, .83, .85, .98)),
    "history": ((.02, .02, .45, .15), (.02, .2, .15, .85)),
}
LABELS = {"bp": "BP页", "battle": "战斗页", "versus": "对决页", "lobby": "大厅页", "friends": "好友页",
          "result": "结算页", "history": "历史页"}
# The friend drawer opens over the lobby hall, so both belong to the same idle family and
# must not disqualify each other on margin when both HUD strips are visible at once.
FAMILIES = {"bp": "bp", "battle": "battle", "versus": "versus", "lobby": "idle", "friends": "idle",
            "result": "result", "history": "history"}


class PageProblem(ValueError):
    """Safe to display: fixed wording only."""


def decode(raw: bytes) -> Image.Image:
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.format != "PNG" or image.width * image.height > 40_000_000:
                raise ValueError
            return image.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PageProblem("无效截图") from None


def features(image: Image.Image, page: str) -> list[int]:
    result = []
    for x1, y1, x2, y2 in REGIONS[page]:
        crop = image.crop((round(x1 * image.width), round(y1 * image.height),
                           round(x2 * image.width), round(y2 * image.height)))
        small = crop.resize((20, 10), Image.Resampling.BILINEAR)
        result.extend(small.tobytes())
        result.extend(small.convert("L").filter(ImageFilter.FIND_EDGES).tobytes())
    return result


def _score(left, right) -> float:
    distance = sum(abs(a - b) for a, b in zip(left, right)) / (255 * len(left))
    return max(0., 1. - 1.8 * distance)


class Pages:
    def __init__(self, directory: Path, *, defaults: bool = True):
        self.path = Path(directory) / "page-profiles.json"
        self.lock = RLock()
        self.profiles: list[dict] = []
        self.anchor_profiles: list[dict] = []
        self.defaults = defaults
        self.broken = False
        self.message = ""
        if self.path.exists():
            try:
                if self.path.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError
                value = json.loads(self.path.read_text("utf-8"))
                if value["version"] != VERSION or not isinstance(value["profiles"], list) or len(value["profiles"]) > 2 * len(REGIONS):
                    raise ValueError
                for item in value["profiles"]:
                    values = item["features"]
                    if (item["page_type"] not in REGIONS or not .4 < item["aspect"] < 5
                            or len(values) != len(REGIONS[item["page_type"]]) * 800
                            or not all(type(v) is int and 0 <= v <= 255 for v in values)):
                        raise ValueError
                reference_values = value.get("anchors", [])
                if not isinstance(reference_values, list) or len(reference_values) > 6:
                    raise ValueError
                if reference_values and value.get("anchors_version") != anchors.ANCHORS_VERSION:
                    raise ValueError
                for reference in reference_values:
                    anchor = anchors.ANCHORS[reference["page_type"]]
                    signature = reference["signature"]
                    if (not isinstance(signature, list) or len(signature) != anchor.size[0] * anchor.size[1]
                            or not all(type(value) is int and -127 <= value <= 127 for value in signature)
                            or len(set(signature)) < 2):
                        raise ValueError
                self.profiles, self.anchor_profiles = value["profiles"], reference_values
            except (OSError, ValueError, KeyError, TypeError):
                self.broken = True
                self.message = "页面模板文件无效，已停用页面提示；截图仍按变化帧保存，请重新校准。"

    def ready(self) -> set[str]:
        """Pages explicitly calibrated on this machine."""
        with self.lock:
            return {profile["page_type"] for profile in self.profiles + self.anchor_profiles}

    def active(self) -> set[str]:
        with self.lock:
            if self.broken:
                return set()
            base = set(BUILTIN_16_9) | set(anchors.ANCHORS) if self.defaults else set()
            return base | self.ready()

    def _anchor_references(self) -> list[dict]:
        with self.lock:
            if self.broken:
                return []
            custom = list(self.anchor_profiles)
            calibrated = {profile["page_type"] for profile in custom}
            return custom + ([reference for reference in BUILTIN_ANCHORS
                              if reference["page_type"] not in calibrated] if self.defaults else [])

    def _effective(self) -> list[dict]:
        with self.lock:
            if self.broken:
                return []
            custom = list(self.profiles)
            calibrated = {profile["page_type"] for profile in custom}
            if not self.defaults:
                return custom
            fallbacks = [{"page_type": page, "aspect": ASPECT_16_9, "features": values}
                         for page, values in BUILTIN_16_9.items() if page not in calibrated]
            return custom + fallbacks

    def _save(self, profiles: list[dict], references: list[dict]):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path, json.dumps({"version": VERSION, "profiles": profiles,
                                           "anchors_version": anchors.ANCHORS_VERSION, "anchors": references},
                                           separators=(",", ":")).encode("utf-8"))
        self.profiles, self.anchor_profiles, self.broken, self.message = profiles, references, False, ""

    def calibrate(self, raw: bytes, page: str):
        if page not in REGIONS:
            raise PageProblem("页面类型无效")
        image = decode(raw)
        try:
            self._calibrate(image, page)
        finally:
            image.close()

    def _calibrate(self, image: Image.Image, page: str):
        if ImageStat.Stat(image.convert("L").resize((64, 36))).stddev[0] < 8:
            raise PageProblem("画面纹理太少，请在页面稳定显示后重新校准")
        aspect = image.width / image.height
        extracted = features(image, page)
        anchor_values = None
        if page in anchors.ANCHORS and abs(aspect / ASPECT_16_9 - 1) <= .08:
            anchor_values = anchors.signature(image, anchors.ANCHORS[page])
            if len(set(anchor_values)) < 2:
                raise PageProblem("锚点区域纹理太少，请在页面稳定显示后重新校准")
        elif page == "bp":
            raise PageProblem("BP 锚点仅支持 16:9 画面，请调整模拟器比例后重新校准")
        anchor_scores = anchors.score(image, self._anchor_references())
        rival = max((kind for kind in anchor_scores if FAMILIES[kind] != FAMILIES[page]),
                    key=anchor_scores.get, default=None)
        if (rival and anchor_scores[rival] >= anchors.ANCHORS[rival].threshold
                and anchor_scores[rival] > anchor_scores.get(page, 0.)):
            raise PageProblem(f"当前画面疑似{LABELS[rival]}，未保存为{LABELS[page]}模板；请切到{LABELS[page]}后再校准")
        # Guard against binding the wrong screen (for example calibrating 'battle' while still in the lobby).
        cache = {page: extracted}
        own_builtin = 0.
        if page in BUILTIN_16_9 and abs(aspect / ASPECT_16_9 - 1) <= .08:
            own_builtin = _score(extracted, BUILTIN_16_9[page])
        with self.lock:
            candidates = [p for p in self.profiles if FAMILIES[p["page_type"]] != FAMILIES[page]]
        if self.defaults:
            candidates.extend({"page_type": other, "aspect": ASPECT_16_9, "features": values}
                              for other, values in BUILTIN_16_9.items()
                              if FAMILIES[other] != FAMILIES[page])
        best_rival, rival_score = None, 0.
        for other in candidates:
            if abs(aspect / other["aspect"] - 1) > .08:
                continue
            kind = other["page_type"]
            if kind not in cache:
                cache[kind] = features(image, kind)
            sc = _score(cache[kind], other["features"])
            if sc > rival_score:
                best_rival, rival_score = kind, sc
        if best_rival and rival_score >= .88 and rival_score - own_builtin >= .08:
            raise PageProblem(f"当前画面疑似{LABELS[best_rival]}，未保存为{LABELS[page]}模板；请切到{LABELS[page]}后再校准")
        profile = {"page_type": page, "aspect": aspect, "features": extracted}
        with self.lock:
            # Keep two examples per page; a wrong template is removed with clear().
            same = [p for p in self.profiles if p["page_type"] == page and p["features"] != profile["features"]]
            references = [reference for reference in self.anchor_profiles if reference["page_type"] != page]
            if anchor_values is not None:
                previous = [reference for reference in self.anchor_profiles if reference["page_type"] == page
                            and list(reference["signature"]) != list(anchor_values)]
                references += previous[-1:] + [{"page_type": page, "signature": anchor_values}]
            self._save([p for p in self.profiles if p["page_type"] != page] + same[-1:] + [profile], references)

    def clear(self, page: str):
        with self.lock:
            self._save([p for p in self.profiles if p["page_type"] != page],
                       [reference for reference in self.anchor_profiles if reference["page_type"] != page])

    def classify(self, image: Image.Image) -> tuple[str, float]:
        """Conservative: an unsure page is 'unknown' and keeps the ordinary sampling policy."""
        page, confidence, _ = self.classify_details(image)
        return page, confidence

    def classify_details(self, image: Image.Image) -> tuple[str, float, dict[str, float]]:
        anchor_scores = anchors.score(image, self._anchor_references())
        page, confidence = anchors.classify(anchor_scores)
        rounded = {kind: round(value, 5) for kind, value in anchor_scores.items()}
        if page != "unknown":
            return page, confidence, rounded
        page, confidence = self._classify_legacy(image)
        return page, confidence, rounded

    def _classify_legacy(self, image: Image.Image) -> tuple[str, float]:
        profiles = self._effective()
        scores: dict[str, float] = {}
        cache = {}
        aspect = image.width / image.height
        for profile in profiles:
            if profile["page_type"] == "bp":
                continue
            if abs(aspect / profile["aspect"] - 1) > .08:
                continue
            page = profile["page_type"]
            if page not in cache:
                cache[page] = features(image, page)
            scores[page] = max(_score(cache[page], profile["features"]), scores.get(page, 0.))
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        if not ranked:
            return "unknown", 0.
        page, score = ranked[0]
        rival = next((other_score for other, other_score in ranked[1:]
                      if FAMILIES[other] != FAMILIES[page]), 0.)
        return (page if score >= .88 and score - rival >= .035 else "unknown"), round(score, 5)
