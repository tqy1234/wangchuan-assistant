"""Uncalibrated, CPU-only retrieval. Scores are correlations, never probabilities."""
from __future__ import annotations

import math
from PIL import Image, ImageFilter, ImageOps, ImageStat

VERSION = "pillow_ncc_v1"


def normalized(values) -> list[float] | None:
    values = list(values)
    mean = math.fsum(values) / len(values)
    centered = [value - mean for value in values]
    length = math.sqrt(math.fsum(value * value for value in centered))
    return [value / length for value in centered] if length > 1e-8 else None


def descriptor(image: Image.Image):
    gray = ImageOps.grayscale(image).resize((32, 64), Image.Resampling.LANCZOS)
    if ImageStat.Stat(gray).stddev[0] < 2:
        return None
    gray = ImageOps.autocontrast(gray)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    gray_values = gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata()
    edge_values = edges.get_flattened_data() if hasattr(edges, "get_flattened_data") else edges.getdata()
    return normalized(gray_values), normalized(edge_values)


def similarity(first, second) -> float:
    total = 0.0
    for weight, a, b in zip((0.7, 0.3), first, second):
        if a is not None and b is not None:
            total += weight * math.fsum(x * y for x, y in zip(a, b))
    return max(-1.0, min(1.0, total))


def rank_candidates(image: Image.Image, references: list[dict]) -> list[dict]:
    target = descriptor(image)
    if target is None:
        return []
    by_character = {}
    for reference in references:
        if reference["descriptor"] is None:
            continue
        score = similarity(target, reference["descriptor"])
        candidate = {key: reference[key] for key in ("character_id", "character_name", "reference_slot_id",
                                                     "reference_crop_url", "variant_note")}
        candidate["score"] = round(score, 6)
        previous = by_character.get(candidate["character_id"])
        if previous is None or score > previous["score"]:
            by_character[candidate["character_id"]] = candidate
    return sorted(by_character.values(), key=lambda row: (-row["score"], row["character_id"]))[:3]
