"""Offline templates for the 16:9 JinGe pick screen. Never persist full frames."""
from __future__ import annotations

import io
import json
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

# Coordinates in the 1280x720 game client, from the divider outwards.
_BANS = ((225, 37, 253, 65), (1029, 37, 1057, 65))
_CLOCK = (627, 33, 653, 54)
_CONFIRM = (1156, 599, 1230, 660)
_SIZE = {"card": (16, 32), "ban": (18, 18), "clock": (26, 21),
         "confirm": (24, 16), "marker": (12, 24), "empty": (10, 20)}


def _crop(image, box):
    return image.crop(tuple(round(n * scale) for n, scale in
                            zip(box, (image.width / 1280, image.height / 720) * 2))).convert("RGB")


def _patch(image, kind, box):
    patch = _crop(image, box).resize(_SIZE[kind], Image.Resampling.BILINEAR)
    if kind == "clock":
        # White UI digits over a translucent background. Suppress the backdrop.
        patch = patch.convert("L").point(lambda v: min(255, max(0, (v - 165) * 3)))
        if not 16 * 255 < sum(patch.tobytes()) < 180 * 255:
            raise ValueError("未发现清晰的白色倒计时数字")
    return patch


def _slot(image, side, index, kind="card"):
    x = 497 - 124.25 * index if side == "our" else 658 + 124.5 * index
    return _patch(image, kind, (x + 17, 115, x + 106, 407))


def _layout(image):
    if image.width < 960 or abs(image.width / image.height - 16 / 9) > .01:
        raise ValueError("需要完整的 16:9 游戏客户区，至少 960×540")
    # All five presets can be visible. Only a contiguous bright run followed by
    # dimmed plates is usable. Its outermost member is still provisional.
    hand = 0
    for index in range(5):
        x = 497 - 124.25 * index
        plate = _crop(image, (x + 30, 451, x + 77, 471))
        level = ImageStat.Stat(plate.convert("L")).mean[0]
        if level >= 178 and index == hand:
            hand += 1
        elif not 65 <= level <= 107:
            raise ValueError("手次不明或画面正在切换")
    action = _patch(image, "confirm", _CONFIRM)
    r, g, b = ImageStat.Stat(action).mean
    if not hand or r < 176 or r - g < 35 or g - b < 35:
        raise ValueError("我方未在选人或已锁定")
    marker = _slot(image, "opponent", hand - 1, "marker")
    if not 12 < ImageStat.Stat(marker.convert("L")).mean[0] < 68:
        raise ValueError("对方当前槽未见选人剪影")
    return hand, action


def _load(path):
    profile = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(profile, dict) or type(profile.get("version")) is not int
            or profile["version"] != 1 or profile.get("left_applies_to") not in ("our", "opponent")
            or not isinstance(profile.get("samples"), dict)):
        raise ValueError("校准版本或禁用范围不明")
    allowed = {"clock": {str(i) for i in range(1, 11)}, "confirm": {"our"},
               "marker": {"hidden"}, "empty": {"empty"}}
    for kind, (width, height) in _SIZE.items():
        samples = profile["samples"].get(kind)
        if not isinstance(samples, list):
            raise ValueError("校准样本缺失")
        for sample in samples:
            if not isinstance(sample, list) or len(sample) != 2:
                raise ValueError("校准样本损坏")
            label, data = sample
            length = width * height * (2 if kind == "clock" else 6)
            if (not isinstance(label, str) or not label.strip()
                    or (kind in allowed and label not in allowed[kind])
                    or not isinstance(data, str) or len(data) != length
                    or len(bytes.fromhex(data)) * 2 != length):
                raise ValueError("校准标注或图像数据损坏")
    return profile


def calibrate(profile_path, image, *, remaining, our, opponent, left_ban, right_ban,
              left_applies_to):
    """Learn a player-labelled active frame. Ordered picks exclude this hand."""
    path = Path(profile_path)
    hand, action = _layout(image)
    if not (type(remaining) is int and 1 <= remaining <= 10 and
            len(our) == len(opponent) == hand - 1 and left_applies_to in ("our", "opponent")):
        raise ValueError("请核对倒计时、双方已锁定人数和禁用范围")
    profile = _load(path) if path.exists() else dict(
        version=1, left_applies_to=left_applies_to, samples={k: [] for k in _SIZE})
    if profile["left_applies_to"] != left_applies_to:
        raise ValueError("与原校准的禁用范围冲突")

    def add(kind, label, patch):
        if not isinstance(label, str) or not label.strip():
            raise ValueError("缺少已锁定名士或禁用标注")
        sample = [label.strip(), patch.tobytes().hex()]
        if sample not in profile["samples"][kind]:
            profile["samples"][kind].append(sample)

    add("confirm", "our", action)
    add("clock", str(remaining), _patch(image, "clock", _CLOCK))
    for box, name in zip(_BANS, (left_ban, right_ban)):
        add("ban", name, _patch(image, "ban", box))
    for side, labels in (("our", our), ("opponent", opponent)):
        for i, label in enumerate(labels):
            add("card", label, _slot(image, side, i))
    add("marker", "hidden", _slot(image, "opponent", hand - 1, "marker"))
    for i in range(hand, 5):
        add("empty", "empty", _slot(image, "opponent", i, "empty"))
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def _distance(a, b):
    diff = ImageChops.difference(a, b)
    if a.mode == "L":
        # Normalize by the glyph's ink, not by its mostly empty bounding box.
        return sum(diff.tobytes()) / max(1, sum(ImageChops.lighter(a, b).tobytes()))
    return sum(ImageStat.Stat(diff).mean) / 3


class LiveVision:
    def __init__(self, profile_path):
        self.previous = None
        self.samples = None
        try:
            profile = _load(Path(profile_path))
            self.left_applies_to = profile["left_applies_to"]
            self.samples = {
                kind: [(label, Image.frombytes("L" if kind == "clock" else "RGB", size,
                                              bytes.fromhex(data)))
                       for label, data in profile["samples"][kind]]
                for kind, size in _SIZE.items()
            }
        except (OSError, ValueError, TypeError, KeyError):
            self.error = "请先校准金戈选人画面，当前校准缺失或损坏"

    def _match(self, kind, patch, description):
        distances = {}
        for label, reference in self.samples[kind]:
            distances[label] = min(_distance(patch, reference), distances.get(label, math.inf))
        best = sorted(distances.items(), key=lambda row: row[1])
        limit, margin = (.20, .12) if kind == "clock" else (13, 5)
        if not best or best[0][1] > limit or len(best) > 1 and best[1][1] - best[0][1] < margin:
            raise ValueError(description + "未识别或有冲突")
        return best[0][0]

    def _read(self, image):
        hand, action = _layout(image)
        self._match("confirm", action, "我方确认按钮")
        self._match("marker", _slot(image, "opponent", hand - 1, "marker"), "对方当前槽")
        for i in range(hand, 5):
            self._match("empty", _slot(image, "opponent", i, "empty"), "对方空槽")
        remaining = int(self._match("clock", _patch(image, "clock", _CLOCK), "倒计时"))
        left, right = [self._match("ban", _patch(image, "ban", box), "禁用") for box in _BANS]
        if self.left_applies_to == "opponent":
            left, right = right, left
        result = dict(hand=hand, actor="our", remaining=remaining, ban_our=[left], ban_opponent=[right])
        for side, title in (("our", "我方"), ("opponent", "对方")):
            result[side] = [self._match("card", _slot(image, side, i), f"{title}第{i+1}手")
                            for i in range(hand - 1)]
        return result

    def observe(self, image, captured_at):
        """Require consecutive observations, including after any unknown frame."""
        previous, self.previous = self.previous, None
        unknown = dict(ready=False, hand=None, remaining=None, actor="unknown",
                       our=[], opponent=[], ban_our=[], ban_opponent=[])
        if type(captured_at) not in (int, float) or not math.isfinite(captured_at):
            return dict(unknown, reason="采集时间无效")
        if self.samples is None:
            return dict(unknown, reason=self.error)
        try:
            if isinstance(image, bytes):
                with Image.open(io.BytesIO(image)) as decoded:
                    result = self._read(decoded)
            else:
                result = self._read(image)
        except ValueError as exc:
            return dict(unknown, reason=str(exc))
        except (OSError, TypeError, AttributeError, Image.DecompressionBombError):
            return dict(unknown, reason="无法读取游戏画面")
        key = tuple((k, str(v)) for k, v in result.items() if k != "remaining")
        # A displayed integer can be rounded up by almost a second. The
        # corroborating frame is not the start of a fresh countdown.
        end = captured_at + result["remaining"] - 1
        ready = False
        if previous and 0 < captured_at - previous[0] <= .6 and previous[1] == key and (
                previous[2] - result["remaining"] in (0, 1)):
            end = min(end, previous[3])
            ready = end > captured_at
        self.previous = captured_at, key, result["remaining"], end
        return dict(result, ready=ready, safe_remaining=max(0, end - captured_at),
                    reason="" if ready else "本手即将结束" if end <= captured_at else "等待下一帧确认")


def open_calibration(parent, profile_path, *, source=None):
    """Open the optional native screen. Headless readers need no Tk runtime."""
    from .live_vision_gui import Calibration
    return Calibration(parent, Path(profile_path), source)
