"""Fixed completed-BP geometry; no character identities or per-image labels."""
from __future__ import annotations

import math

LAYOUT_VERSION = "five_pick_completed_16x9_v1"
CANONICAL_WIDTH = 2193
CANONICAL_HEIGHT = 1234


def completed_bp_boxes(width: int, height: int) -> list[dict]:
    if width < 600 or height < 300 or not math.isfinite(width / height):
        raise ValueError("请使用完整分辨率的 BP 完成页")
    if abs((width / height) / (CANONICAL_WIDTH / CANONICAL_HEIGHT) - 1) > 0.03:
        raise ValueError("此实验只支持已校准的16:9五选五BP完成布局")
    slots = []
    for side, start in (("left", 0), ("right", 0.5125)):
        for i in range(5):
            canonical = [round(CANONICAL_WIDTH * (start + i * 0.0975)) + 6,
                         round(CANONICAL_HEIGHT * 0.115),
                         round(CANONICAL_WIDTH * (start + (i + 1) * 0.0975)) - 6,
                         round(CANONICAL_HEIGHT * 0.58)]
            box = [round(canonical[0] * width / CANONICAL_WIDTH),
                   round(canonical[1] * height / CANONICAL_HEIGHT),
                   round(canonical[2] * width / CANONICAL_WIDTH),
                   round(canonical[3] * height / CANONICAL_HEIGHT)]
            if not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height):
                raise ValueError("布局裁剪框无效")
            slots.append({"slot_id": f"screen_{side}_{i + 1}", "screen_side": side,
                          "slot_index": i + 1, "bbox_px": box})
    return slots
