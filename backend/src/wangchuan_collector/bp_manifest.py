"""Local BP bundle safeguards shared by recording, export and sync."""
from datetime import datetime
import json
import re
import stat
from uuid import UUID

MAX_FRAMES = 20_000
MAX_MANIFEST = 16 * 1024**2
COMMON = {"kind", "schema_version", "session_id", "collector_id", "session_started_at"}
BUNDLE = COMMON | {"session_ended_at", "expected_frames", "frames"}
FRAME = COMMON | {"frame_id", "sequence", "captured_at", "elapsed_ms", "image_sha256", "page_hint"}


def redirected(path):
    """Reject links and Windows reparse points, including junctions, at this path only."""
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(entry.st_mode) or bool(
        getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or "T" not in value:
        raise ValueError("片段时间缺少时区")
    return dt


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("片段清单有重复字段")
    return result


def parse_manifest(raw, session):
    try:
        return validate_manifest(json.loads(raw, object_pairs_hook=_unique), session)
    except (TypeError, AttributeError, OverflowError, RecursionError):
        raise ValueError("BP 清单无效") from None


def validate_manifest(m, session):
    if (not isinstance(m, dict) or m.keys() not in (BUNDLE, BUNDLE | {"role_id"})
            or ("role_id" in m and (not _uuid(m["role_id"]) or UUID(m["role_id"]).version != 4))
            or m["kind"] != "wangchuan-capture-bundle"
            or type(m["schema_version"]) is not int or m["schema_version"] != 1
            or not _uuid(m["collector_id"]) or m["session_id"] != session or not _uuid(session)
            or not isinstance(m["frames"], list) or type(m["expected_frames"]) is not int
            or not 0 < len(m["frames"]) == m["expected_frames"] <= MAX_FRAMES):
        raise ValueError("BP 清单无效")
    start, end = _instant(m["session_started_at"]), _instant(m["session_ended_at"])
    seen = set()
    for index, frame in enumerate(m["frames"], 1):
        if (not isinstance(frame, dict) or frame.keys() != FRAME
                or frame["kind"] != "wangchuan-capture-frame" or frame["page_hint"] != "bp"
                or type(frame["schema_version"]) is not int or any(frame[k] != m[k] for k in COMMON - {"kind"})
                or not _uuid(frame["frame_id"]) or frame["frame_id"] in seen
                or type(frame["sequence"]) is not int or frame["sequence"] != index
                or type(frame["elapsed_ms"]) is not int or not 0 <= frame["elapsed_ms"] < 2**63
                or not re.fullmatch("[0-9a-f]{64}", frame["image_sha256"])
                or not start <= _instant(frame["captured_at"]) <= end):
            raise ValueError("BP 截图记录无效")
        seen.add(frame["frame_id"])
    return m
