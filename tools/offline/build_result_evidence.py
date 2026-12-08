"""Offline result evidence for reviewed capture batches (spec 8.25, todo G26).

Subcommands:
  audit  Archive a review export read-only, verify its batch fingerprints
         against the current review page, and summarise per-match result
         provenance and the settlement frames available in each match range.
  scan   Detect settlement and history-list frames, parse history rows,
         read player names, and align history rows to assembled matches.
         Every output is a proposal; nothing is confirmed automatically.

All inputs and outputs are local runtime data. Nothing here writes the main
database, changes collector code, or deletes frames.
"""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import unicodedata
from collections import Counter
from datetime import datetime, timedelta


FINGERPRINT_KEYS = ("manifest_fingerprint", "assembly_fingerprint", "candidate_fingerprint", "record_fingerprint")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def archive_readonly(source: Path, out_dir: Path) -> Path:
    """Copy the export once; refuse to overwrite a different archived file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / source.name
    if target.exists():
        if sha256_file(target) != sha256_file(source):
            raise ValueError(f"archive already holds a different file: {target}")
        return target
    shutil.copyfile(source, target)
    os.chmod(target, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    return target


def _result_of(entry: dict) -> dict:
    record = entry.get("analysis_record") or {}
    result = record.get("result") or (entry.get("human_record") or {}).get("result") or {}
    return result if isinstance(result, dict) else {}


def audit_export(export: dict, review_html: str, source_sha256: str) -> dict:
    fingerprints = {key: export.get(key) for key in FINGERPRINT_KEYS}
    missing = [key for key, value in fingerprints.items() if not value or value not in review_html]
    if missing:
        raise ValueError(f"export fingerprints not bound to current review page: {missing}")

    labels: dict[tuple[str, int], dict] = {}
    for row in export.get("frame_reviews", []):
        labels[(row["session_id"], row["sequence"])] = row

    matches = []
    for entry in export.get("assembled_matches", []):
        proposal = entry.get("proposal") or {}
        session, first, last = proposal.get("session_id"), proposal.get("first_sequence"), proposal.get("last_sequence")
        result = _result_of(entry)
        settlement = []
        for (row_session, sequence), row in sorted(labels.items()):
            human = row.get("human") or {}
            if row_session == session and first <= sequence <= last and human.get("page_type") == "result":
                settlement.append({"sequence": sequence, "frame_id": row["frame_id"], "sha256": row["sha256"],
                                   "should_capture": human.get("should_capture"), "mlp_full": row.get("mlp_full")})
        value = result.get("value")
        matches.append({
            "match_id": entry["match_id"],
            "session_id": session,
            "first_sequence": first,
            "last_sequence": last,
            "result": {"value": value, "origin": result.get("origin") or entry.get("result_provenance"),
                       "source_bound": bool(result.get("source")), "note": result.get("note") or ""},
            "result_known": value in ("win", "loss"),
            "result_labelled_frames": settlement,
            "analysis_ready": bool(entry.get("analysis_ready")),
            "facts_complete": bool(entry.get("facts_complete")),
            "evidence_complete": bool(entry.get("evidence_complete")),
        })

    known = [m for m in matches if m["result_known"]]
    counts = Counter(m["result"]["value"] for m in known)
    return {
        "kind": "capture-review-result-audit",
        "revision": export.get("revision"),
        "batch_id": export.get("batch_id"),
        "source_sha256": source_sha256,
        "source_fingerprints": fingerprints,
        "matches_total": len(matches),
        "result_known": len(known),
        "result_wins": counts.get("win", 0),
        "result_losses": counts.get("loss", 0),
        "result_unknown": len(matches) - len(known),
        "result_source_bound": sum(m["result"]["source_bound"] for m in matches),
        "known_with_result_frames": sum(1 for m in known if m["result_labelled_frames"]),
        "unknown_with_result_frames": sum(1 for m in matches if not m["result_known"] and m["result_labelled_frames"]),
        "analysis_ready": sum(m["analysis_ready"] for m in matches),
        "facts_complete": sum(m["facts_complete"] for m in matches),
        "evidence_complete": sum(m["evidence_complete"] for m in matches),
        "matches": matches,
    }


def cmd_audit(args) -> dict:
    archived = archive_readonly(args.export, args.out_dir)
    source_sha = sha256_file(archived)
    summary = audit_export(load_json(archived), args.review_html.read_text(encoding="utf-8"), source_sha)
    if args.notes:
        summary["user_confirmed_notes"] = load_json(args.notes)
    (args.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


# --------------------------------------------------------------------------- scan
# Reference geometry is defined on a 2560x1440 canvas and scaled to the frame.
CANVAS = (2560, 1440)
ROI = {
    "settlement_corner": (0, 1300, 320, 1440),   # battle-detail / title buttons, bottom-left
    "banner": (880, 70, 1680, 250),               # win / loss title banner
    "history_header": (2390, 90, 2560, 900),      # vertical "history" title
    "header": (0, 0, 2560, 170),                  # player names on BP / versus / battle pages
    "versus_left_player": (840, 810, 1220, 960),  # two lines below the central avatar
    "versus_right_player": (1340, 810, 1730, 960),
    "history_list": (300, 160, 1900, 1100),       # history rows (OCR)
}
ANCHOR_THRESHOLD = {"settlement_corner": 0.6, "banner": 0.8, "history_header": 0.6}
TONE_RED, TONE_GREY = 0.25, 0.10
GLYPH_WIN, GLYPH_LOSS = 0.20, 0.10
RELATIVE_TIME = re.compile(r"(\d+)\s*(分钟|小+时|天)前")
UNIT_SECONDS = {"分钟": 60, "小时": 3600, "天": 86400}
TIME_TOLERANCE = timedelta(seconds=90)
AMBIGUITY_MARGIN = 0.5


def scaled(box, size):
    sx, sy = size[0] / CANVAS[0], size[1] / CANVAS[1]
    return tuple(int(round(v * (sx if i % 2 == 0 else sy))) for i, v in enumerate(box))


def anchor_feature(image, name):
    import numpy as np
    crop = image.crop(scaled(ROI[name], image.size)).convert("L")
    crop = crop.resize((max(1, crop.width // 8), max(1, crop.height // 8)))
    a = np.asarray(crop, dtype=np.float32)
    return np.hypot(np.diff(a, axis=1)[:-1, :], np.diff(a, axis=0)[:, :-1])


def ncc(a, b) -> float:
    import numpy as np
    if a.shape != b.shape:
        return 0.0
    a, b = a - a.mean(), b - b.mean()
    den = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / den) if den > 0 else 0.0


def side_redness(image) -> float:
    """Mean R-B of the left/right margins; settlement red (win) vs grey (loss)."""
    import numpy as np
    small = np.asarray(image.convert("RGB").resize((160, 90)), dtype=np.float32) / 255
    region = np.concatenate([small[20:70, 0:30].reshape(-1, 3), small[20:70, 130:160].reshape(-1, 3)])
    return float((region[:, 0] - region[:, 2]).mean())


def glyph_saturation(image, box) -> float:
    """Share of saturated pixels in the win/loss glyph: orange win is dense, grey loss is sparse."""
    import numpy as np
    g = np.asarray(image.crop(box).convert("RGB"), dtype=np.float32).reshape(-1, 3) / 255
    return float(((g.max(1) - g.min(1)) > 0.12).mean()) if len(g) else 0.0


def normalize_name(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"[\s、,，.。]", "", text)


def split_player(text: str) -> tuple[str, str | None]:
    """Split '名(服务器)' into name and server; tolerate OCR separators."""
    text = normalize_name(text)
    match = re.search(r"\(([^()]*)\)", text)
    server = match.group(1) if match else None
    name = re.sub(r"\([^()]*\)?", "", text).strip()
    return name, server


def run_ocr(ocr_bin: Path, image_path: Path, boxes: list[tuple[int, int, int, int]]) -> list[dict]:
    rects = [f"{x0},{y0},{x1 - x0},{y1 - y0}" for x0, y0, x1, y1 in boxes]
    out = subprocess.run([str(ocr_bin), str(image_path), *rects], capture_output=True, text=True, check=True).stdout
    results = []
    for line, (x0, y0, _, _) in zip(out.splitlines(), boxes):
        payload = json.loads(line)
        for entry in payload["lines"]:
            bx, by, bw, bh = entry["box"]
            entry["box"] = [bx + x0, by + y0, bw, bh]
        results.append(payload)
    return results


def relative_interval(text: str, captured_at: datetime):
    match = RELATIVE_TIME.search(text or "")
    if not match:
        return None
    unit = "小时" if match.group(2).startswith("小") else match.group(2)
    amount, seconds = int(match.group(1)), UNIT_SECONDS[unit]
    return {"text": match.group(0), "unit": unit, "amount": amount,
            "earliest": (captured_at - timedelta(seconds=(amount + 1) * seconds)).isoformat(),
            "latest": (captured_at - timedelta(seconds=amount * seconds)).isoformat()}


def parse_history_rows(image, ocr_lines: list[dict], matcher=None) -> list[dict]:
    """Rows are anchored on their relative-time label; partial rows are dropped."""
    sx, sy = image.size[0] / CANVAS[0], image.size[1] / CANVAS[1]
    rows = []
    for line in sorted(ocr_lines, key=lambda l: l["box"][1]):
        if not RELATIVE_TIME.search(line["text"]) or line["box"][0] > 600 * sx:
            continue
        yc = line["box"][1] / sy + 19
        if yc - 135 < 150 or yc + 20 > CANVAS[1]:
            continue
        glyph_box = scaled((330, yc - 135, 530, yc - 20), image.size)
        saturation = glyph_saturation(image, glyph_box)
        result = "win" if saturation >= GLYPH_WIN else "loss" if saturation <= GLYPH_LOSS else None
        texts = [l for l in ocr_lines if 600 * sx <= l["box"][0] <= 1250 * sx and
                 (yc - 145) * sy <= l["box"][1] <= (yc - 20) * sy]
        texts.sort(key=lambda l: l["box"][1])
        player = next((l for l in texts if "(" in normalize_name(l["text"])), texts[0] if texts else None)
        ladder = next((l for l in texts if l is not player and "(" not in normalize_name(l["text"])
                       and len(re.findall(r"[\u4e00-\u9fff]", l["text"])) >= 3), None)
        portraits = []
        for i in range(5):
            x = 1232 + i * 133
            box = scaled((x + 6, yc - 114, x + 114, yc - 24), image.size)
            entry = {"slot_index": i + 1, "bbox_px": list(box), "candidates": []}
            if matcher is not None:
                found = matcher.match(image.crop(box), candidate_count=3)
                entry["candidates"] = [{"character_id": c["character_id"], "name": c.get("character_name") or c.get("name"),
                                        "geometry_supported": c.get("geometry_supported", False)}
                                       for c in found["candidates"]]
                entry["decision"] = found["decision"]
            portraits.append(entry)
        name, server = split_player(player["text"]) if player else (None, None)
        rows.append({
            "time_text": line["text"], "time_box": line["box"],
            "bbox_px": list(scaled((300, yc - 150, 1900, yc + 20), image.size)),
            "result": result, "glyph_saturation": round(saturation, 4), "glyph_bbox_px": list(glyph_box),
            "opponent_name": name, "opponent_server": server,
            "opponent_text": player["text"] if player else None,
            "ladder_text": ladder["text"] if ladder else None,
            "portraits": portraits,
        })
    return rows


def header_players(ocr_lines: list[dict], size: tuple[int, int]) -> dict:
    """Player names from a battle/BP header's top line.

    Layout: left '(server) name', right 'name (server)'. OCR may drop a
    parenthesis or split server and name into separate lines, so each side is
    assembled from per-line pieces; without parentheses the outer piece is the
    server. The ladder tag (second line), the round counter and the large
    centre glyph are excluded by position and size.
    """
    sx, sy = size[0] / CANVAS[0], size[1] / CANVAS[1]
    sides = {"left": [], "right": []}
    for line in ocr_lines:
        x, y, w, h = line["box"]
        text = normalize_name(line["text"])
        if not text or y > 50 * sy or h > 70 * sy or x < 450 * sx or re.search(r"回合|\d+/\d+", text):
            continue
        sides["left" if x + w / 2 < size[0] / 2 else "right"].append((x, text, line))
    out = {}
    for side, parts in sides.items():
        names, servers = [], []
        for _, text, _line in sorted(parts, key=lambda p: p[0]):
            match = re.search(r"\(([^()]*)\)?$", text) or re.search(r"^\(?([^()]*)\)$", text)
            if match:
                servers.append(match.group(1))
                text = text[:match.start()]
            if text:
                names.append(text)
        if not servers and len(names) == 2:
            servers = [names.pop(0 if side == "left" else 1)]
        if names:
            out[side] = {"name": "".join(names), "server": servers[0] if servers else None,
                         "raw": "".join(t for _, t, _ in sorted(parts, key=lambda p: p[0])),
                         "ocr_lines": [line for _, _, line in parts]}
    return out


def versus_players(ocr_lines: list[dict], size: tuple[int, int]) -> dict:
    """Read the name and server on separate rows below each versus avatar.

    This layout has no parentheses. Do not send it through the header parser:
    adjacent card labels and the large central title are not player names.
    """
    sy = size[1] / CANVAS[1]
    out = {}
    for side in ("left", "right"):
        box = scaled(ROI[f"versus_{side}_player"], size)
        rows = {"name": [], "server": []}
        for line in ocr_lines:
            x, y, w, h = line["box"]
            cx, cy = x + w / 2, y + h / 2
            text = normalize_name(line["text"])
            if not text or text == "对决" or not (box[0] <= cx < box[2] and box[1] <= cy < box[3]):
                continue
            if cy < 875 * sy:
                rows["name"].append(line)
            elif cy >= 890 * sy:
                rows["server"].append(line)
        for lines in rows.values():
            lines.sort(key=lambda line: line["box"][0])
        if rows["name"]:
            lines = rows["name"] + rows["server"]
            out[side] = {"name": "".join(normalize_name(l["text"]) for l in rows["name"]),
                         "server": "".join(normalize_name(l["text"]) for l in rows["server"]) or None,
                         "raw": "\n".join(l["text"] for l in lines), "ocr_lines": lines}
    return out


def scan_match_players(info: dict, frames: list[dict], labels: dict, open_frame, ocr_bin: Path,
                       max_frames: int) -> dict:
    """Scan every supported page type even when another page already read a name."""
    observations = {"left": [], "right": []}
    for page in ("battle", "bp", "versus"):
        frames_in = sorted((f for f in frames if f["session_id"] == info["session_id"]
                            and info["first_sequence"] <= f["sequence"] <= info["last_sequence"]
                            and labels.get((f["session_id"], f["sequence"])) == page),
                           key=lambda f: f["sequence"])
        step = max(1, len(frames_in) // max(1, max_frames))
        for frame in frames_in[::step][:max_frames]:
            path, image = open_frame(frame)
            boxes = ([scaled(ROI[f"versus_{side}_player"], image.size) for side in observations]
                     if page == "versus" else [scaled(ROI["header"], image.size)])
            lines = [line for payload in run_ocr(ocr_bin, path, boxes) for line in payload["lines"]]
            values = versus_players(lines, image.size) if page == "versus" else header_players(lines, image.size)
            for side, value in values.items():
                if page == "bp" and side != info["our_side"]:
                    continue  # BP headers carry only our player name.
                selected = value["ocr_lines"]
                confidences = [l["confidence"] for l in selected if l.get("confidence") is not None]
                box = (scaled(ROI[f"versus_{side}_player"], image.size) if page == "versus" else
                       (min(l["box"][0] for l in selected), min(l["box"][1] for l in selected),
                        max(l["box"][0] + l["box"][2] for l in selected),
                        max(l["box"][1] + l["box"][3] for l in selected)))
                observations[side].append({
                    "name": value["name"], "server": value["server"],
                    "frame_id": frame["frame_id"], "sha256": frame["sha256"], "sequence": frame["sequence"],
                    "page_type": page, "bbox_px": list(box), "ocr_text": value["raw"],
                    "confidence": min(confidences) if confidences else None, "ocr_lines": selected})
    return {side: aggregate_player_candidates(values) for side, values in observations.items() if values}


def aggregate_player_candidates(observations: list[dict]) -> dict:
    """Count distinct frames, retaining every reading and its original evidence."""
    groups = {}
    for value in observations:
        groups.setdefault((value["name"], value["server"]), {})[value["frame_id"]] = value
    ranked = sorted(groups.items(), key=lambda item: (
        -len(item[1]), -bool(item[0][1]),
        -sum(s["page_type"] == "versus" for s in item[1].values()), item[0][0], item[0][1] or ""))

    def candidate(key, sources):
        values = list(sources.values())
        return {"name": key[0], "server": key[1], "votes": len(values),
                "page_type": values[0]["page_type"], "sources": values}

    winner = candidate(*ranked[0])
    winner["frames"] = len({s["frame_id"] for s in observations})
    winner["alternatives"] = [candidate(key, sources) for key, sources in ranked[1:]]
    return winner


def _load_matcher(data_dir: Path, index_path: Path | None):
    if not index_path:
        return None
    sys.path.insert(0, str(ROOT / "backend/src"))
    from wangchuan.wiki_vector_index import load_index
    from wangchuan.wiki_vector_match import WikiMatcher
    return WikiMatcher(load_index(data_dir, load_json(index_path)))


def align_rows(rows: list[dict], matches: list[dict]) -> list[tuple[int, int, dict]]:
    """Monotonic alignment: newest row first, latest match first; skips allowed on both sides."""
    def pair(row, match):
        detail = {"time": None, "lineup_top1": 0, "lineup_top3": 0, "name": None}
        interval = row.get("interval")
        end = match.get("ended_at")
        if interval and end:
            lo = datetime.fromisoformat(interval["earliest"]) - TIME_TOLERANCE
            hi = datetime.fromisoformat(interval["latest"]) + TIME_TOLERANCE
            detail["time"] = lo <= datetime.fromisoformat(end) <= hi
            detail["time_precise"] = interval["unit"] == "分钟"
        lineup = set(match.get("opponent_lineup") or [])
        for p in row["portraits"]:
            names = [c["name"] for c in p["candidates"]]
            detail["lineup_top1"] += bool(names[:1] and names[0] in lineup)
            detail["lineup_top3"] += bool(lineup.intersection(names))
        if row.get("opponent_name") and match.get("opponent_name"):
            detail["name"] = normalize_name(row["opponent_name"]) == normalize_name(match["opponent_name"])
        if detail["time"] is False:
            return None
        strong_lineup = detail["lineup_top3"] >= 3
        if detail.get("time_precise"):
            ok = detail["name"] is not False and (detail["name"] or strong_lineup)
        else:
            ok = bool(detail["name"]) and strong_lineup
        if not ok:
            return None
        score = 2.0 * bool(detail["name"]) + 0.5 * detail["lineup_top3"] + 0.5 * detail["lineup_top1"] + 1.0 * bool(detail["time"])
        return score, detail

    n, m = len(rows), len(matches)
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    move = [[None] * (m + 1) for _ in range(n + 1)]
    cache = {}
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            options = [(best[i + 1][j], ("skip_row",)), (best[i][j + 1], ("skip_match",))]
            scored = cache.setdefault((i, j), pair(rows[i], matches[j]))
            if scored:
                options.append((scored[0] + best[i + 1][j + 1], ("pair", scored[1], scored[0])))
            best[i][j], move[i][j] = max(options, key=lambda o: o[0])
    out, i, j = [], 0, 0
    while i < n and j < m:
        step = move[i][j]
        if step[0] == "pair":
            rivals = [cache.get((i, k)) or pair(rows[i], matches[k]) for k in range(m) if k != j]
            runner_up = max((r[0] for r in rivals if r), default=None)
            ambiguous = runner_up is not None and runner_up >= step[2] - AMBIGUITY_MARGIN
            out.append((i, j, {**step[1], "score": round(step[2], 3), "runner_up": runner_up,
                               "ambiguous": ambiguous}))
            i, j = i + 1, j + 1
        elif step[0] == "skip_row":
            i += 1
        else:
            j += 1
    return out


def cmd_scan(args) -> dict:
    from PIL import Image
    proposal_dir = args.proposal_dir.resolve()
    data_dir = proposal_dir.parent.parent
    manifest = load_json(proposal_dir / "manifest.json")
    export = load_json(args.export)
    if export.get("manifest_fingerprint") != manifest["fingerprint"]:
        raise ValueError("review export belongs to a different manifest")
    refs = load_json(args.references)
    frames = {f["sha256"]: f for f in manifest["frames"]}

    def open_frame(frame):
        path = (data_dir / frame["relative_path"]).resolve()
        if not path.is_relative_to(data_dir.resolve()) or sha256_file(path) != frame["sha256"]:
            raise ValueError(f"frame SHA256 mismatch: {frame['frame_id']}")
        image = Image.open(path)
        image.load()
        return path, image.convert("RGB")

    templates = {}
    for kind, roi in (("settlement_corner", "settlement_corner"), ("banner_win", "banner"),
                      ("banner_loss", "banner"), ("history_header", "history_header")):
        templates[kind] = []
        for sha in refs[kind]:
            if sha not in frames:
                raise ValueError(f"reference frame not in manifest: {kind} {sha[:12]}")
            templates[kind].append((sha, anchor_feature(open_frame(frames[sha])[1], roi)))

    def best(kind, feature, own_sha):
        usable = [(sha, t) for sha, t in templates[kind] if sha != own_sha]
        return (max(ncc(feature, t) for _, t in usable), False) if usable else (None, True)

    matcher = _load_matcher(data_dir, args.index)
    ocr_bin = args.ocr_bin
    labels = {(r["session_id"], r["sequence"]): (r.get("human") or {}).get("page_type") for r in export["frame_reviews"]}
    settlements, histories = [], []
    for frame in sorted(manifest["frames"], key=lambda f: (f["session_id"], f["sequence"])):
        path, image = open_frame(frame)
        corner, _ = best("settlement_corner", anchor_feature(image, "settlement_corner"), frame["sha256"])
        hist, _ = best("history_header", anchor_feature(image, "history_header"), frame["sha256"])
        base = {"frame_id": frame["frame_id"], "sha256": frame["sha256"], "session_id": frame["session_id"],
                "sequence": frame["sequence"], "captured_at": frame["captured_at"],
                "human_page_type": labels.get((frame["session_id"], frame["sequence"]))}
        if corner is not None and corner >= ANCHOR_THRESHOLD["settlement_corner"]:
            banner = anchor_feature(image, "banner")
            win, win_self = best("banner_win", banner, frame["sha256"])
            loss, loss_self = best("banner_loss", banner, frame["sha256"])
            redness = side_redness(image)
            if win is not None and win >= ANCHOR_THRESHOLD["banner"]:
                verdict, level = "win", "settlement_banner"
            elif loss is not None and loss >= ANCHOR_THRESHOLD["banner"]:
                verdict, level = "loss", "settlement_banner"
            elif loss_self and sha_in(refs["banner_loss"], frame["sha256"]):
                verdict, level = "loss", "settlement_banner_reference"
            elif win_self and sha_in(refs["banner_win"], frame["sha256"]):
                verdict, level = "win", "settlement_banner_reference"
            else:
                verdict = "win" if redness >= TONE_RED else "loss" if redness <= TONE_GREY else None
                level = "settlement_tone" if verdict else "settlement_unreadable"
            settlements.append({**base, "corner_score": round(corner, 4),
                                "banner_win": None if win is None else round(win, 4),
                                "banner_loss": None if loss is None else round(loss, 4),
                                "redness": round(redness, 4), "result": verdict, "level": level,
                                "bbox_px": list(scaled(ROI["banner"], image.size))})
        if hist is not None and hist >= ANCHOR_THRESHOLD["history_header"]:
            record = {**base, "header_score": round(hist, 4), "rows": [], "ocr": bool(ocr_bin)}
            if ocr_bin:
                lines = run_ocr(ocr_bin, path, [scaled(ROI["history_list"], image.size)])[0]["lines"]
                captured = datetime.fromisoformat(frame["captured_at"])
                for row in parse_history_rows(image, lines, matcher):
                    row["interval"] = relative_interval(row["time_text"], captured)
                    record["rows"].append(row)
            histories.append(record)

    # match context from the human review export
    order = {}
    structured = {m["match_id"]: m for m in export.get("structured_matches") or []}
    for entry in export["assembled_matches"]:
        proposal = entry["proposal"]
        human = entry.get("human_record") or {}
        analysis = entry.get("analysis_record") or {}
        our = analysis.get("our_screen_side") or (structured.get(entry["match_id"]) or {}).get("our_side")
        if our not in ("left", "right"):
            our = "left"  # Jinge BP layout rule: our team is on the left (layout_rule jinge-bp-left-v1)
        opp = "right" if our == "left" else "left"
        seq = {f["sequence"]: f for f in manifest["frames"] if f["session_id"] == proposal["session_id"]}
        result = (analysis.get("result") or human.get("result") or {})
        order[entry["match_id"]] = {
            "match_id": entry["match_id"], "session_id": proposal["session_id"],
            "first_sequence": proposal["first_sequence"], "last_sequence": proposal["last_sequence"],
            "started_at": seq[proposal["first_sequence"]]["captured_at"],
            "ended_at": seq[proposal["last_sequence"]]["captured_at"],
            "our_side": our,
            "opponent_lineup": [c.get("name") for c in human.get(f"lineup_{opp}") or [] if c.get("name")],
            "human_result": result.get("value") if isinstance(result, dict) else None,
        }

    # Player names from page-specific regions inside each match.
    players = {}
    if ocr_bin:
        for match_id, info in order.items():
            sides = scan_match_players(info, manifest["frames"], labels, open_frame, ocr_bin, args.header_frames)
            players[match_id] = sides
            opp = "right" if info["our_side"] == "left" else "left"
            info["opponent_name"] = sides.get(opp, {}).get("name")

    # settlement evidence per match
    proposals = {mid: {"match_id": mid, "human_result": info["human_result"], "evidence": []} for mid, info in order.items()}
    for item in settlements:
        for mid, info in order.items():
            if item["session_id"] == info["session_id"] and info["first_sequence"] <= item["sequence"] <= info["last_sequence"]:
                proposals[mid]["evidence"].append({"level": item["level"], "result": item["result"],
                                                   "frame_id": item["frame_id"], "sha256": item["sha256"],
                                                   "sequence": item["sequence"], "bbox_px": item["bbox_px"]})

    # history rows to matches; the list belongs to the role logged in during that session
    session_self = {}
    for mid, sides in players.items():
        own = sides.get(order[mid]["our_side"])
        if own:
            session_self.setdefault(order[mid]["session_id"], Counter())[normalize_name(own["name"])] += 1
    session_self = {k: v.most_common(1)[0][0] for k, v in session_self.items()}
    for mid, info in order.items():
        own = players.get(mid, {}).get(info["our_side"])
        info["our_name"] = normalize_name(own["name"]) if own else None
    uncaptured = []
    for snapshot in histories:
        if not snapshot["rows"]:
            continue
        captured = datetime.fromisoformat(snapshot["captured_at"])
        owner = session_self.get(snapshot["session_id"])
        snapshot["history_owner_name"] = owner
        candidates = sorted((m for m in order.values() if datetime.fromisoformat(m["ended_at"]) <= captured
                             and not (owner and m["our_name"] and m["our_name"] != owner)),
                            key=lambda m: m["ended_at"], reverse=True)
        pairs = align_rows(snapshot["rows"], candidates)
        paired_rows = set()
        for i, j, detail in pairs:
            row, match = snapshot["rows"][i], candidates[j]
            if detail["ambiguous"]:
                row["alignment_rejected"] = {**detail, "match_id": match["match_id"]}
                continue
            paired_rows.add(i)
            row["aligned_match_id"] = match["match_id"]
            row["alignment"] = detail
            proposals[match["match_id"]]["evidence"].append({
                "level": "history_row", "result": row["result"], "frame_id": snapshot["frame_id"],
                "sha256": snapshot["sha256"], "sequence": snapshot["sequence"], "row_index": i,
                "bbox_px": row["bbox_px"], "alignment": detail})
        for i, row in enumerate(snapshot["rows"]):
            if i in paired_rows:
                continue
            hint = None
            if row.get("interval"):
                lo = datetime.fromisoformat(row["interval"]["earliest"]) - TIME_TOLERANCE
                hi = datetime.fromisoformat(row["interval"]["latest"]) + TIME_TOLERANCE
                paired_matches = {snapshot["rows"][k].get("aligned_match_id") for k in paired_rows}
                inside = [m["match_id"] for m in order.values() if m["session_id"] == snapshot["session_id"]
                          and m["match_id"] not in paired_matches
                          and datetime.fromisoformat(m["started_at"]) <= hi and datetime.fromisoformat(m["ended_at"]) >= lo]
                if row["interval"]["unit"] == "分钟" and inside:
                    hint = {"kind": "possible_bp_forfeit_inside_match", "match_ids": inside}
            row["unmatched_hint"] = hint
            uncaptured.append((snapshot, i, row))

    groups = group_history_rows(histories)
    uncaptured_rows = []
    for group_id, members in groups.items():
        unmatched = [(snap, i, row) for snap, i, row in uncaptured if row["row_group_id"] == group_id]
        if len(unmatched) != len(members):
            continue  # the same game row is aligned in another snapshot
        snap, i, row = unmatched[0]
        uncaptured_rows.append({
            "kind": "uncaptured_match", "row_group_id": group_id, "result": row["result"],
            "opponent_name": row["opponent_name"], "opponent_server": row["opponent_server"],
            "opponent_portraits_top1": [p["candidates"][0]["name"] if p["candidates"] else None for p in row["portraits"]],
            "interval": row.get("interval"),
            "hint": next((r["unmatched_hint"] for _, _, r in unmatched if r.get("unmatched_hint")), None),
            "occurrences": [{"frame_id": s_["frame_id"], "sequence": s_["sequence"], "session_id": s_["session_id"],
                             "row_index": k, "bbox_px": r["bbox_px"]} for s_, k, r in unmatched]})

    # our side check: a name seen on our side elsewhere must not appear on the opponent side
    our_names = {normalize_name(players[mid][order[mid]["our_side"]]["name"])
                 for mid in players if order[mid]["our_side"] in players[mid]}
    layout_checks = []
    for mid, sides in players.items():
        opp = "right" if order[mid]["our_side"] == "left" else "left"
        if opp in sides and normalize_name(sides[opp]["name"]) in our_names:
            layout_checks.append({"match_id": mid, "kind": "our_name_on_opponent_side", "side": opp})

    for proposal in proposals.values():
        values = {e["result"] for e in proposal["evidence"] if e["result"]}
        human = proposal["human_result"] if proposal["human_result"] in ("win", "loss") else None
        proposal["evidence_results"] = sorted(values)
        proposal["status"] = ("no_evidence" if not values else "conflict" if len(values) > 1 or (human and human not in values)
                              else "agrees_with_human" if human else "proposal_for_unknown")
    report = {
        "kind": "capture-result-evidence", "schema_version": 1,
        "batch_id": export.get("batch_id"), "revision": export.get("revision"),
        "manifest_fingerprint": manifest["fingerprint"], "export_sha256": sha256_file(args.export),
        "references": refs, "thresholds": {"anchor": ANCHOR_THRESHOLD, "tone_red": TONE_RED, "tone_grey": TONE_GREY,
                                            "glyph_win": GLYPH_WIN, "glyph_loss": GLYPH_LOSS,
                                            "time_tolerance_s": TIME_TOLERANCE.seconds, "ambiguity_margin": AMBIGUITY_MARGIN},
        "automatic_confirmation": False,
        "settlements": settlements, "histories": histories, "players": players,
        "proposals": list(proposals.values()), "uncaptured_rows": uncaptured_rows,
        "layout_checks": layout_checks,
    }
    return report


def scan_inputs(args, manifest: dict) -> dict:
    inputs = {
        "manifest_fingerprint": manifest["fingerprint"],
        "export_sha256": sha256_file(args.export),
        "references_sha256": sha256_file(args.references),
        "code_sha256": sha256_file(Path(__file__)),
        "ocr_source_sha256": sha256_file(ROOT / "tools/offline/ocr_vision.swift"),
        "ocr_bin_sha256": sha256_file(args.ocr_bin) if args.ocr_bin else None,
        "index_sha256": sha256_file(args.index) if args.index else None,
        "header_frames": args.header_frames,
    }
    inputs["fingerprint"] = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    return inputs


def write_frozen(args, report: dict, inputs: dict) -> Path:
    """Write once into result-evidence/<fingerprint>/ with row and banner crops; never overwrite."""
    from PIL import Image
    out_dir = args.out_dir or args.proposal_dir / "result-evidence" / inputs["fingerprint"][:12]
    target = out_dir / "result-evidence.json"
    if target.exists():
        if load_json(target).get("inputs", {}).get("fingerprint") != inputs["fingerprint"]:
            raise FileExistsError(f"{out_dir} holds a different frozen result")
        return out_dir
    data_dir = args.proposal_dir.resolve().parent.parent
    paths = {f["sha256"]: data_dir / f["relative_path"] for f in load_json(args.proposal_dir / "manifest.json")["frames"]}
    crops = out_dir / "crops"
    crops.mkdir(parents=True, exist_ok=True)

    def crop(sha, box, name):
        with Image.open(paths[sha]) as image:
            image.crop(tuple(box)).save(crops / name)
        return f"crops/{name}"

    for item in report["settlements"]:
        item["crop"] = crop(item["sha256"], item["bbox_px"], f"{item['sha256'][:12]}-banner.png")
    for snapshot in report["histories"]:
        for i, row in enumerate(snapshot["rows"]):
            row["crop"] = crop(snapshot["sha256"], row["bbox_px"], f"{snapshot['sha256'][:12]}-row{i}.png")
    report["inputs"] = inputs
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)
    return out_dir


def group_history_rows(histories: list[dict]) -> dict:
    """Merge the same game row seen in several snapshots.

    Same normalised opponent name, server and result, at least three slots
    whose top-3 portrait candidates intersect, and relative-time intervals that overlap once widened by
    one display unit (the label advances while the list is open).
    """
    groups: dict[str, list] = {}
    for snapshot in histories:
        for i, row in enumerate(snapshot["rows"]):
            top3 = [{c["name"] for c in p["candidates"]} for p in row["portraits"]]
            for group_id, members in groups.items():
                other = members[0][2]
                other_top3 = [{c["name"] for c in p["candidates"]} for p in other["portraits"]]
                same = (normalize_name(row["opponent_name"] or "") == normalize_name(other["opponent_name"] or "")
                        and row["opponent_server"] == other["opponent_server"] and row["result"] == other["result"]
                        and sum(bool(a & b) for a, b in zip(top3, other_top3)) >= 3
                        and intervals_overlap(row.get("interval"), other.get("interval")))
                if same:
                    members.append((snapshot, i, row))
                    row["row_group_id"] = group_id
                    break
            else:
                group_id = f"row-{len(groups) + 1}"
                groups[group_id] = [(snapshot, i, row)]
                row["row_group_id"] = group_id
    return groups


def intervals_overlap(a, b) -> bool:
    if not a or not b:
        return a is b
    widen = timedelta(seconds=UNIT_SECONDS[a["unit"]] + UNIT_SECONDS[b["unit"]])
    return (datetime.fromisoformat(a["earliest"]) - widen <= datetime.fromisoformat(b["latest"])
            and datetime.fromisoformat(b["earliest"]) - widen <= datetime.fromisoformat(a["latest"]))


def sha_in(values, sha) -> bool:
    return sha in set(values)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("audit", help="archive an export and summarise result provenance")
    audit.add_argument("--export", type=Path, required=True)
    audit.add_argument("--review-html", type=Path, required=True)
    audit.add_argument("--out-dir", type=Path, required=True)
    audit.add_argument("--notes", type=Path, help="optional JSON list of user-confirmed observations")
    scan = sub.add_parser("scan", help="detect result evidence and align history rows")
    scan.add_argument("--proposal-dir", type=Path, required=True)
    scan.add_argument("--export", type=Path, required=True, help="review export providing human page labels and lineups")
    scan.add_argument("--references", type=Path, required=True, help="JSON of reference frame SHA256 per anchor kind")
    scan.add_argument("--out-dir", type=Path, help="default: <proposal-dir>/result-evidence/<fingerprint12>/")
    scan.add_argument("--index", type=Path, help="wiki SIFT index.json for history portraits")
    scan.add_argument("--ocr-bin", type=Path, help="compiled tools/offline/ocr_vision.swift helper")
    scan.add_argument("--header-frames", type=int, default=6)
    args = parser.parse_args()
    if args.command == "audit":
        summary = cmd_audit(args)
        print(json.dumps({k: v for k, v in summary.items() if k != "matches"}, ensure_ascii=False, indent=2))
    elif args.command == "scan":
        inputs = scan_inputs(args, load_json(args.proposal_dir / "manifest.json"))
        report = cmd_scan(args)
        print(f"frozen: {write_frozen(args, report, inputs)}")
        print(json.dumps({"settlements": len(report["settlements"]), "histories": len(report["histories"]),
                          "rows": sum(len(h["rows"]) for h in report["histories"]),
                          "status": Counter(p["status"] for p in report["proposals"]),
                          "uncaptured_rows": len(report["uncaptured_rows"])}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
