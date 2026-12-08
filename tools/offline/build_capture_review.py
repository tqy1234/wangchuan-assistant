"""Build a static, hash-bound review page for a capture proposal batch.

The page is deliberately independent from the runtime database. It reads the
frozen frame and match proposal files, renders images by relative URL, and
stores only human review state in a downloadable sidecar.
"""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import hashlib
import json

ASSETS = ROOT / "tools/review"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def safe_relative_url(page: Path, data_dir: Path, relative_path: str) -> str:
    source = (data_dir / relative_path).resolve()
    if not source.is_relative_to(data_dir.resolve()):
        raise ValueError(f"evidence path escapes data directory: {relative_path}")
    return Path(__import__("os").path.relpath(source, page.parent)).as_posix()


def bundle_result_evidence(path: Path, output: Path, manifest: dict, by_id: dict, match_ids: set,
                           match_ranges: dict | None = None) -> dict:
    """Verify a frozen result-evidence packet and keep only what the workbench shows.

    Evidence stays a proposal: the page lets a reviewer adopt it, nothing is confirmed here.
    """
    packet = load_json(path)
    inputs = packet.get("inputs") or {}
    if (packet.get("kind"), packet.get("schema_version")) != ("capture-result-evidence", 1):
        raise ValueError("not a result-evidence packet")
    if packet.get("manifest_fingerprint") != manifest["fingerprint"] or inputs.get("manifest_fingerprint") != manifest["fingerprint"]:
        raise ValueError("result evidence belongs to a different batch")
    if packet.get("automatic_confirmation") is not False or not inputs.get("fingerprint"):
        raise ValueError("result evidence must be an unconfirmed, fingerprinted proposal")
    root = path.parent.resolve()

    def frame_ref(entry):
        frame = by_id.get(entry["frame_id"])
        if not frame or frame["sha256"] != entry["sha256"]:
            raise ValueError(f"result evidence frame mismatch: {entry['frame_id']}")
        return frame

    def crop_url(relative):
        if not relative:
            return None
        crop = (root / relative).resolve()
        if not crop.is_relative_to(root) or not crop.is_file():
            raise ValueError(f"result evidence crop missing: {relative}")
        return Path(__import__("os").path.relpath(crop, output.resolve().parent)).as_posix()

    settlements = {}
    for s in packet["settlements"]:
        frame_ref(s)
        settlements[s["frame_id"]] = {"crop_url": crop_url(s.get("crop")), "redness": s.get("redness"),
                                      "banner_win": s.get("banner_win"), "banner_loss": s.get("banner_loss")}
    rows = {}
    for history in packet["histories"]:
        frame = frame_ref(history)
        for index, row in enumerate(history["rows"]):
            rows[(history["frame_id"], index)] = {
                "crop_url": crop_url(row.get("crop")), "time_text": row.get("time_text"),
                "opponent_name": row.get("opponent_name"), "opponent_server": row.get("opponent_server"),
                "glyph_saturation": row.get("glyph_saturation"), "row_group_id": row.get("row_group_id"),
                "session_id": frame["session_id"]}
    proposals = []
    for proposal in packet["proposals"]:
        if proposal["match_id"] not in match_ids:
            raise ValueError(f"result evidence names an unknown match: {proposal['match_id']}")
        evidence = []
        for entry in proposal["evidence"]:
            frame_ref(entry)
            detail = (rows.get((entry["frame_id"], entry.get("row_index"))) if entry["level"] == "history_row"
                      else settlements.get(entry["frame_id"]))
            if detail is None:
                raise ValueError(f"result evidence entry has no frozen detail: {entry['frame_id']}")
            evidence.append({**entry, **detail})
        proposals.append({"match_id": proposal["match_id"], "status": proposal["status"],
                          "human_result": proposal.get("human_result"), "evidence": evidence})
    uncaptured = []
    for row in packet["uncaptured_rows"]:
        occurrences = []
        for occ in row["occurrences"]:
            detail = rows.get((occ["frame_id"], occ["row_index"]))
            if detail is None:
                raise ValueError("uncaptured row occurrence has no frozen detail")
            occurrences.append({**occ, "sha256": by_id[occ["frame_id"]]["sha256"], "crop_url": detail["crop_url"]})
        hint = row.get("hint")
        if hint and not set(hint.get("match_ids", [])) <= match_ids:
            raise ValueError("uncaptured row hint names an unknown match")
        uncaptured.append({k: row.get(k) for k in ("row_group_id", "result", "opponent_name", "opponent_server",
                                                   "interval", "hint")} | {"occurrences": occurrences})
    players = {mid: sides for mid, sides in packet.get("players", {}).items() if mid in match_ids}
    if len(players) != len(packet.get("players", {})):
        raise ValueError("result evidence players name an unknown match")
    # Old packets have no per-frame player sources. New sources are bound to
    # the same immutable frames, and (when assembling a page) their own match.
    for mid, sides in players.items():
        if not set(sides) <= {"left", "right"}:
            raise ValueError("unknown player screen side")
        for candidate in sides.values():
            for variant in [candidate, *candidate.get("alternatives", [])]:
                for source in variant.get("sources", []):
                    frame = frame_ref(source)
                    box = source.get("bbox_px")
                    if (source.get("sequence") != frame.get("sequence")
                            or source.get("page_type") not in ("bp", "battle", "versus")
                            or not isinstance(box, list) or len(box) != 4
                            or not all(isinstance(v, int) and v >= 0 for v in box)
                            or box[0] >= box[2] or box[1] >= box[3]
                            or source.get("name") != variant.get("name")
                            or source.get("server") != variant.get("server")):
                        raise ValueError("invalid player candidate source")
                    if match_ranges is not None:
                        match = match_ranges[mid]
                        if (frame["session_id"] != match["session_id"]
                                or not match["first_sequence"] <= frame["sequence"] <= match["last_sequence"]):
                            raise ValueError("player candidate source is outside its match")
    return {"fingerprint": inputs["fingerprint"], "source_revision": packet.get("revision"),
            "thresholds": packet.get("thresholds"), "proposals": proposals, "uncaptured_rows": uncaptured,
            "players": players, "layout_checks": packet.get("layout_checks", []),
            "packet_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def build(proposal_dir: Path, output: Path, candidates: Path | None = None,
          initial_review: Path | None = None, records: Path | None = None,
          refresh_picks: bool = False, result_evidence: Path | None = None) -> dict:
    manifest = load_json(proposal_dir / "manifest.json")
    frames_path = proposal_dir / "assemblies"
    folders = sorted(path for path in frames_path.iterdir() if path.is_dir())
    if len(folders) != 1:
        raise ValueError("expected exactly one frozen assembly")
    assembly_dir = folders[0]
    frames = load_jsonl(assembly_dir / "frames.jsonl")
    matches = load_json(assembly_dir / "matches.json")
    if not frames or not matches.get("matches"):
        raise ValueError("proposal batch has no frames or candidate matches")
    data_dir = proposal_dir.parent.parent
    manifest_frames = {row["frame_id"]: row for row in manifest.get("frames", [])}
    if len(manifest_frames) != len(frames):
        raise ValueError("frozen manifest and assembly frame counts differ")
    for frame in frames:
        original = manifest_frames.get(frame["frame_id"])
        if not original or (frame["sha256"], frame["relative_path"], frame["session_id"], frame["sequence"]) != (
                original["sha256"], original["relative_path"], original["session_id"], original["sequence"]):
            raise ValueError(f"frame differs from frozen manifest: {frame['frame_id']}")
        source = (data_dir / frame["relative_path"]).resolve()
        if not source.is_relative_to(data_dir.resolve()):
            raise ValueError("evidence path escapes data directory")
        sha = hashlib.sha256()
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                sha.update(chunk)
        if sha.hexdigest() != frame["sha256"]:
            raise ValueError(f"evidence SHA256 mismatch: {frame['frame_id']}")
        frame["image_url"] = safe_relative_url(output, data_dir, frame["relative_path"])
    by_id = {frame["frame_id"]: frame for frame in frames}
    for match in matches["matches"]:
        for role, evidence in match.get("evidence", {}).items():
            if evidence["frame_id"] not in by_id:
                raise ValueError(f"match evidence not found: {evidence['frame_id']}")
            evidence["image_url"] = by_id[evidence["frame_id"]]["image_url"]
    bundle = {
        "batch": {
            "kind": "capture-review-batch",
            "schema_version": 1,
            "batch_id": proposal_dir.name,
            "manifest_fingerprint": manifest["fingerprint"],
            "assembly_fingerprint": matches["fingerprint"],
            "frame_count": len(frames),
            "match_count": len(matches["matches"]),
            "model_disabled_for_production": bool(manifest.get("disabled_for_production")),
            "config": manifest.get("config", {}),
        },
        "frames": frames,
        "matches": matches["matches"],
        "ungrouped_frame_ids": matches.get("ungrouped_frame_ids", []),
    }
    if candidates:
        from build_capture_candidates import verify_packet
        identity = load_json(candidates)
        verify_packet(identity, candidates.parent, data_dir)
        if (identity["inputs"]["manifest"], identity["inputs"]["assembly"]) != (
                manifest["fingerprint"], matches["fingerprint"]):
            raise ValueError("identity candidates belong to a different batch")
        index_files = [p for p in (data_dir / "features").glob("*/*/index.json")
                       if hashlib.sha256(p.read_bytes()).hexdigest() == identity["inputs"]["index_sha256"]]
        if not index_files:
            raise ValueError("candidate wiki index SHA256 mismatch or missing")
        metadata = load_json(index_files[0])
        bundle['character_dictionary'] = sorted(
            [dict(name=name, character_id=cid) for name,cid in
             {(a['character_name'],a['character_id']) for a in metadata['assets']}],
            key=lambda p:(p['name'],p['character_id']))
        for asset in metadata["assets"]:
            feature = (data_dir / asset["feature_path"]).resolve()
            if (not feature.is_relative_to((data_dir / "features").resolve()) or
                    hashlib.sha256(feature.read_bytes()).hexdigest() != asset["feature_sha256"]):
                raise ValueError("candidate wiki feature SHA256 mismatch")
        groups = {}
        for item in identity["items"]:
            frame = by_id.get(item["frame_id"])
            match = next((m for m in matches["matches"] if m["match_id"] == item["match_id"]), None)
            if (not frame or not match or item["source_sha256"] != frame["sha256"] or
                    match.get("evidence", {}).get(item["role"], {}).get("frame_id") != item["frame_id"]):
                raise ValueError("identity candidate source/role mismatch")
            key = (item["match_id"], item["role"])
            groups.setdefault(key, []).append((item["screen_side"], item["slot_index"]))
            if item.get("crop_path"):
                crop = (candidates.parent / item["crop_path"]).resolve()
                item["crop_url"] = Path(__import__("os").path.relpath(crop, output.parent)).as_posix()
            for candidate in item["candidates"]:
                candidate["reference_url"] = safe_relative_url(output, data_dir, candidate["relative_path"])
        expected = {(m["match_id"], role) for m in matches["matches"] for role in m.get("evidence", {})
                    if role in ("bp", "versus")}
        slots = {(side, i) for side in ("left", "right") for i in range(1, 6)}
        if set(groups) != expected or any(len(values) != 10 or set(values) != slots for values in groups.values()):
            raise ValueError("candidate pages must contain exactly ten distinct slots")
        bundle["identities"] = identity
        bundle["batch"]["candidate_fingerprint"] = identity["fingerprint"]
        bundle["batch"]["schema_version"] = 2
    bundle["batch"]["review_version"] = 2
    bundle["batch"]["review_rules"] = ["first-valid-battle-v1", "bp-adjustment-evidence-v1"]
    if records:
        from build_match_records import verify
        record_packet = load_json(records)
        verify(record_packet, records.parent, data_dir)
        if (record_packet["inputs"]["manifest"], record_packet["inputs"]["assembly"],
                record_packet["inputs"]["identities"]) != (manifest["fingerprint"], matches["fingerprint"],
                                                         bundle["batch"].get("candidate_fingerprint")):
            raise ValueError("assembled records belong to a different batch")
        if {r["match_id"] for r in record_packet["records"]} != {m["match_id"] for m in matches["matches"]}:
            raise ValueError("assembled records do not cover the candidate matches")
        for item in record_packet["items"]:
            f = by_id.get(item["frame_id"])
            if not f or f["sha256"] != item["source_sha256"]:
                raise ValueError("record item source mismatch")
            item["crop_url"] = Path(__import__("os").path.relpath(records.parent / item["crop_path"], output.parent)).as_posix()
            for c in item["candidates"]:
                c["reference_url"] = safe_relative_url(output, data_dir, c["relative_path"])
        bundle["match_records"] = record_packet
        bundle["batch"]["record_fingerprint"] = record_packet["fingerprint"]
        bundle["batch"]["review_version"] = 3
        bundle["batch"]["schema_version"] = 3
        bundle['batch']['record_review_version'] = 4
        bundle['batch']['layout_rule'] = dict(version='jinge-bp-left-v1', our_side='left', own_bp_pick_slots=[5,4,3,2,1])
        if refresh_picks:
            from build_match_records import build_pick_proposals
            pick_packet = build_pick_proposals(record_packet)
            pick_folder = proposal_dir / 'pick-proposals' / pick_packet['fingerprint'][:20]
            pick_folder.mkdir(parents=True, exist_ok=True)
            pick_file = pick_folder / 'picks.json'
            raw = json.dumps(pick_packet, ensure_ascii=False, indent=2)
            if pick_file.exists() and pick_file.read_text(encoding='utf-8') != raw:
                raise ValueError('frozen pick proposals differ')
            pick_file.write_text(raw, encoding='utf-8')
            bundle['pick_proposals'] = pick_packet
    if result_evidence:
        if not records:
            raise ValueError("result evidence needs assembled records")
        bundle["result_evidence"] = bundle_result_evidence(
            result_evidence, output, manifest, by_id, {m["match_id"] for m in matches["matches"]},
            {m["match_id"]: m for m in matches["matches"]})
        # Shown beside the storage key, never part of it: adopting evidence is a normal human save.
        bundle["batch"]["result_evidence_fingerprint"] = bundle["result_evidence"]["fingerprint"]
    if initial_review:
        initial = load_json(initial_review)
        if (initial.get("kind"), initial.get("batch_id"), initial.get("manifest_fingerprint"),
                initial.get("assembly_fingerprint")) != (
                "capture-review", proposal_dir.name, manifest["fingerprint"], matches["fingerprint"]):
            raise ValueError("initial human review belongs to a different batch")
        bundle["initial_review"] = initial
        bundle["batch"]["initial_review_sha256"] = hashlib.sha256(initial_review.read_bytes()).hexdigest()
    template = (ASSETS / 'capture_review.template.html').read_text(encoding="utf-8")
    script = (ASSETS / 'capture_review.js').read_text(encoding="utf-8")
    if records:
        extension = (ASSETS / 'capture_record_review.js').read_text(encoding="utf-8")
        extension += '\n' + (ASSETS / 'capture_record_review_v4.js').read_text(encoding='utf-8')
        extension += '\n' + (ASSETS / 'capture_result_evidence_v5.js').read_text(encoding='utf-8')
        script = script.replace("  init();\n})();", extension + "\n  init();\n})();")
        template = template.replace("采集证据判卷 v2", "对局记录审核").replace("候选对局与文本评分", "整局记录与评分")
    payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    if template.count("__CAPTURE_REVIEW_DATA__") != 1 or template.count("__CAPTURE_REVIEW_JS__") != 1:
        raise ValueError("review template placeholders are invalid")
    page = template.replace("__CAPTURE_REVIEW_DATA__", payload).replace("__CAPTURE_REVIEW_JS__", script)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page, encoding="utf-8")
    return {"output": str(output), "frames": len(frames), "matches": len(matches["matches"]),
            "manifest_fingerprint": manifest["fingerprint"], "assembly_fingerprint": matches["fingerprint"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proposal-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--candidates", type=Path)
    parser.add_argument("--initial-review", type=Path)
    parser.add_argument("--records", type=Path)
    parser.add_argument("--refresh-picks", action='store_true')
    parser.add_argument("--result-evidence", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.proposal_dir.resolve(), args.output.resolve(), args.candidates,
                           args.initial_review, args.records, args.refresh_picks,
                           args.result_evidence.resolve() if args.result_evidence else None),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
