"""Locally calibrated page hints for sampling. Pillow only; never confirms a page."""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from threading import RLock

from PIL import Image, ImageFilter, ImageStat

from .store import atomic_write

VERSION = "collector_pages_v1"
# Same relative regions and features as the Mac page hints. Templates stay on this
# machine: they depend on the emulator resolution, and BP/result still lack stable regions.
REGIONS = {
    "battle": ((0, 0, .22, .15), (.78, 0, 1, .15), (0, .88, 1, 1)),
    "versus": ((0, 0, 1, .13), (.44, .25, .56, .8), (0, .91, 1, 1)),
}
LABELS = {"battle": "战斗页", "versus": "对决页"}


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


class Pages:
    def __init__(self, directory: Path):
        self.path = Path(directory) / "page-profiles.json"
        self.lock = RLock()
        self.profiles: list[dict] = []
        self.message = ""
        if self.path.exists():
            try:
                if self.path.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError
                value = json.loads(self.path.read_text("utf-8"))
                if value["version"] != VERSION or not isinstance(value["profiles"], list) or len(value["profiles"]) > 8:
                    raise ValueError
                for item in value["profiles"]:
                    values = item["features"]
                    if (item["page_type"] not in REGIONS or not .4 < item["aspect"] < 5
                            or len(values) != len(REGIONS[item["page_type"]]) * 800
                            or not all(type(v) is int and 0 <= v <= 255 for v in values)):
                        raise ValueError
                self.profiles = value["profiles"]
            except (OSError, ValueError, KeyError, TypeError):
                self.message = "页面模板文件无效，已停用页面提示；截图仍按变化帧保存，请重新校准。"

    def ready(self) -> set[str]:
        with self.lock:
            return {profile["page_type"] for profile in self.profiles}

    def _save(self, profiles: list[dict]):
        atomic_write(self.path, json.dumps({"version": VERSION, "profiles": profiles},
                                           separators=(",", ":")).encode("utf-8"))
        self.profiles, self.message = profiles, ""

    def calibrate(self, raw: bytes, page: str):
        if page not in REGIONS:
            raise PageProblem("页面类型无效")
        image = decode(raw)
        if ImageStat.Stat(image.convert("L").resize((64, 36))).stddev[0] < 8:
            raise PageProblem("画面纹理太少，请在页面稳定显示后重新校准")
        profile = {"page_type": page, "aspect": image.width / image.height, "features": features(image, page)}
        with self.lock:
            # Keep two examples per page; a wrong template is removed with clear().
            same = [p for p in self.profiles if p["page_type"] == page and p["features"] != profile["features"]]
            self._save([p for p in self.profiles if p["page_type"] != page] + same[-1:] + [profile])

    def clear(self, page: str):
        with self.lock:
            self._save([p for p in self.profiles if p["page_type"] != page])

    def classify(self, image: Image.Image) -> tuple[str, float]:
        """Conservative: an unsure page is 'unknown' and keeps the ordinary sampling policy."""
        with self.lock:
            profiles = list(self.profiles)
        scores: dict[str, float] = {}
        cache = {}
        for profile in profiles:
            if abs((image.width / image.height) / profile["aspect"] - 1) > .08:
                continue
            page = profile["page_type"]
            if page not in cache:
                cache[page] = features(image, page)
            distance = sum(abs(a - b) for a, b in zip(cache[page], profile["features"])) / (255 * len(cache[page]))
            scores[page] = max(max(0., 1. - 1.8 * distance), scores.get(page, 0.))
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        if not ranked:
            return "unknown", 0.
        page, score = ranked[0]
        margin = score - (ranked[1][1] if len(ranked) > 1 else 0.)
        return (page if score >= .88 and margin >= .035 else "unknown"), round(score, 5)
