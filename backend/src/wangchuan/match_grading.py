"""Read-only capture evidence plans and optional offline character proposals."""
from __future__ import annotations

from contextlib import closing
import hashlib
import itertools
import json
import math
from pathlib import Path
import sqlite3
import struct

VERSION = "match_grading_v1"
VERSUS_LAYOUT = "versus_full_16x9_v1"


def versus_boxes(width: int, height: int) -> list[dict]:
    if width < 600 or height < 300 or abs((width / height) / (16 / 9) - 1) > .03:
        raise ValueError("完整对决卡位只支持已校准的 16:9 原图")
    locations = [(30, 358), (193, 232), (356, 138), (520, 85), (688, 50),
                 (763, 640), (929, 606), (1096, 544), (1260, 449), (1426, 320)]
    return [{"bbox_px": [round((left + 35) * width / 1600), round((top + 15) * height / 900),
                         round((left + 135) * width / 1600), round((top + 170) * height / 900)]}
            for left, top in locations]


def fingerprint(value) -> str:
    def canonical(item):
        if isinstance(item, bool):
            return ["bool", item]
        if isinstance(item, (int, float)):
            if not math.isfinite(item) or abs(item) > 2**53 - 1:
                raise ValueError("指纹不接受非有限数值")
            return ["number", struct.pack("!d", float(item)).hex()]
        if isinstance(item, (list, tuple)):
            return ["array", [canonical(member) for member in item]]
        if isinstance(item, dict):
            return ["object", [[key, canonical(item[key])] for key in sorted(item)]]
        return ["null"] if item is None else ["string", item]
    return hashlib.sha256(json.dumps(canonical(value), sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def source_path(directory: Path, relative: str) -> Path:
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError("证据路径越出数据目录")
    return path


def read_session(directory: Path, session_id: str) -> tuple[list[dict], list[dict]]:
    database = (directory / "assistant.db").resolve()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        frames = [json.loads(row[0]) for row in connection.execute(
            "SELECT data_json FROM capture_frames WHERE session_id=? ORDER BY position", (session_id,))]
        catalog = [{"id": identifier, "name": name} for identifier, name in connection.execute(
            "SELECT id,name FROM characters ORDER BY name")]
    if not frames:
        raise ValueError("未找到会话帧")
    return frames, catalog


def select_lineup(members: list[dict], selected: dict) -> tuple[int | None, dict]:
    """Use page hints only for selection; they do not establish a full lineup."""
    requested = selected.get("lineup_sequence")
    versus = selected.get("versus_sequence")
    sequences = {frame["sequence"] for frame in members}
    if requested is not None and (type(requested) is not int or requested not in sequences):
        raise ValueError("主图不属于本局来源区间")
    if versus is not None and (type(versus) is not int or versus not in sequences):
        raise ValueError("对决主图不属于本局来源区间")
    if requested is not None and versus is not None and requested >= versus:
        raise ValueError("BP 主图必须在对决之前")
    candidates = [frame for frame in members
                  if (versus is None or frame["sequence"] < versus)
                  and (frame.get("page_type") if frame.get("page_type") not in (None, "unknown")
                       else frame.get("page_hint")) in ("bp", "bp_complete")]
    sequence = max((frame["sequence"] for frame in candidates), default=requested)
    return sequence, {"rule": "last_bp_before_versus_v1", "sequence": sequence,
                      "requested_sequence": requested, "bp_candidate_count": len(candidates),
                      "basis": "page_hint" if candidates else "manual_proposal",
                      "completion": "unknown"}


def evidence_plan(directory: Path, selection: dict) -> dict:
    if not selection.get("matches") or type(selection.get("history_row_max", 7)) is not int or not 1 <= selection.get("history_row_max", 7) <= 20:
        raise ValueError("分局提案或战绩行数无效")
    frames, catalog = read_session(directory, selection["session_id"])
    by_sequence = {frame["sequence"]: frame for frame in frames}
    sources, matches, occupied = {}, [], set()
    for position, selected in enumerate(selection["matches"], 1):
        first, last = selected["first_sequence"], selected["last_sequence"]
        if not (type(first) is int and type(last) is int and first <= last):
            raise ValueError("分局序号区间无效")
        members = [frame for frame in frames if first <= frame["sequence"] <= last]
        if not members or occupied.intersection(frame["id"] for frame in members):
            raise ValueError("分局区间为空或存在重叠")
        occupied.update(frame["id"] for frame in members)
        lineup_sequence, lineup_selection = select_lineup(members, selected)
        slots = []
        for role in ("lineup", "versus", "battle", "result"):
            sequence = lineup_sequence if role == "lineup" else selected.get(role + "_sequence")
            if sequence is None and role == "result":
                sequence = selection.get("history_sequence")
            if sequence is None:
                continue
            if type(sequence) is not int:
                raise ValueError("截图来源序号无效")
            frame = by_sequence.get(sequence)
            is_history = role == "result" and selected.get("result_sequence") is None
            if frame is None or (not is_history and not first <= sequence <= last):
                raise ValueError("主图不属于本局来源区间")
            expected = selection.get("source_frames", {}).get(str(sequence))
            if expected != {"frame_id": frame["id"], "sha256": frame["sha256"]}:
                raise ValueError("选帧提案缺少来源指纹或与数据库不符")
            path = source_path(directory, frame["relative_path"])
            if hashlib.sha256(path.read_bytes()).hexdigest() != frame["sha256"]:
                raise ValueError("原图哈希与来源记录不符")
            source = {key: frame[key] for key in ("id", "sequence", "sha256", "relative_path", "captured_at",
                                                  "elapsed_ms", "width", "height")}
            source["image_id"] = frame["id"]
            sources[frame["id"]] = source
            if not any(slot["frame_id"] == frame["id"] for slot in slots):
                slots.append({"role": "history" if is_history else role, "frame_id": frame["id"],
                              "sequence": sequence, "association_confirmed": False})
        if len(slots) > 4:
            raise ValueError("每局最多四张主图")
        matches.append({"id": f"match-{position}", "position": position,
                        "partition": "calibration" if position <= 5 else "held_out",
                        "first_sequence": first, "last_sequence": last,
                        "lineup_selection": lineup_selection,
                        "group_confirmation": "unreviewed", "evidence": slots,
                        "observed_span_seconds": round((members[-1]["elapsed_ms"] - members[0]["elapsed_ms"]) / 1000, 3),
                        "frames_observed_in_saved_input": len(members),
                        "missing": ["group_confirmation", "our_side", "result", "human_names"],
                        "direct_result_available": any(slot["role"] == "result" for slot in slots)})
    if len(occupied) != len(frames):
        raise ValueError("选帧提案未覆盖会话的全部已保存帧")
    return {"version": VERSION, "session_id": selection["session_id"], "selection_source": selection["source"],
            "history_row_max": selection.get("history_row_max", 7),
            "catalog": catalog, "matches": matches, "sources": list(sources.values()),
            "source_frame_count": len(frames), "same_session": True}


def joint_candidates(items: list[dict]) -> dict[str, str | None]:
    choices = []
    for item in items:
        supported = [candidate for candidate in item["candidates"] if candidate.get("geometry_supported")]
        choices.append(supported + [None])
    best, best_score = None, -1.
    for assignment in itertools.product(*choices):
        identities = [candidate["character_id"] for candidate in assignment if candidate]
        if len(set(identities)) != len(identities):
            continue
        value = sum(max(0., candidate["geometry_score"]) for candidate in assignment if candidate)
        if value > best_score:
            best, best_score = assignment, value
    return {item["item_id"]: candidate["character_id"] if candidate else None
            for item, candidate in zip(items, best or [None] * len(items))}
