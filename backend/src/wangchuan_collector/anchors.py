"""Small fixed-UI signatures and normalized correlation, using Pillow only."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image

ANCHORS_VERSION = "anchor_ncc_v1"
ASPECT = 16 / 9
MARGIN = .15


@dataclass(frozen=True)
class Anchor:
    box: tuple[float, float, float, float]
    size: tuple[int, int]
    threshold: float


ANCHORS = {
    "bp": Anchor((0, .660, .359, .722), (64, 8), .80),
    "versus": Anchor((.457, .389, .547, .618), (28, 41), .80),
    "battle": Anchor((.801, 0, 1, .076), (63, 13), .50),
}


def signature(image: Image.Image, anchor: Anchor) -> tuple[int, ...]:
    box = tuple(round(value * (image.width if index % 2 == 0 else image.height))
                for index, value in enumerate(anchor.box))
    with image.crop(box) as crop:
        with crop.convert("L") as gray:
            with gray.resize(anchor.size, Image.Resampling.BILINEAR) as small:
                values = list(small.tobytes())
    mean = sum(values) / len(values)
    deviation = math.sqrt(sum((value - mean) ** 2 for value in values) / len(values))
    if deviation < 2:
        return (0,) * len(values)
    return tuple(max(-127, min(127, round((value - mean) * 32 / deviation))) for value in values)


def ncc(left, right) -> float:
    if not left or len(left) != len(right):
        return 0.
    left_mean, right_mean = sum(left) / len(left), sum(right) / len(right)
    numerator = left_energy = right_energy = 0.
    for left_value, right_value in zip(left, right):
        left_delta, right_delta = left_value - left_mean, right_value - right_mean
        numerator += left_delta * right_delta
        left_energy += left_delta ** 2
        right_energy += right_delta ** 2
    denominator = math.sqrt(left_energy * right_energy)
    return max(-1., min(1., numerator / denominator)) if denominator else 0.


def score(image: Image.Image, references: list[dict]) -> dict[str, float]:
    if abs((image.width / image.height) / ASPECT - 1) > .08:
        return {}
    cache, scores = {}, {}
    for reference in references:
        page = reference["page_type"]
        if page not in cache:
            cache[page] = signature(image, ANCHORS[page])
        value = ncc(cache[page], reference["signature"])
        scores[page] = max(value, scores.get(page, -1.))
    return scores


def classify(scores: dict[str, float]) -> tuple[str, float]:
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    if not ranked:
        return "unknown", 0.
    page, value = ranked[0]
    rival = ranked[1][1] if len(ranked) > 1 else 0.
    accepted = value >= ANCHORS[page].threshold and value - rival >= MARGIN
    return (page if accepted else "unknown"), round(value, 5)
