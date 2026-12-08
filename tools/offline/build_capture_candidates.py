"""Freeze local wiki-only identity proposals for capture review; never write human labels."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import hashlib
import io
import json
import os
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

from PIL import Image
from wangchuan.bp_frame_layout import completed_bp_boxes
from wangchuan.match_grading import joint_candidates, source_path, versus_boxes


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text("utf-8"))


def verify_packet(packet, folder, data_dir):
    payload = {k: v for k, v in packet.items() if k not in ("fingerprint", "elapsed_seconds")}
    if fingerprint(payload) != packet.get("fingerprint"):
        raise ValueError("candidate packet fingerprint mismatch")
    for source in packet["sources"]:
        if digest(source_path(data_dir, source["relative_path"])) != source["sha256"]:
            raise ValueError("candidate source SHA256 mismatch")
    for item in packet["items"]:
        if item.get("crop_path"):
            if digest(source_path(folder, item["crop_path"])) != item["crop_sha256"]:
                raise ValueError("candidate crop SHA256 mismatch")
        for candidate in item["candidates"]:
            reference = source_path(data_dir, candidate["relative_path"])
            if not reference.is_relative_to((data_dir / "assets/wiki").resolve()) or digest(reference) != candidate["sha256"]:
                raise ValueError("candidate reference SHA256 mismatch")


def build(proposal_dir: Path, index_path: Path, output_dir: Path | None = None):
    import cv2
    import numpy as np
    from wangchuan.wiki_vector_index import load_index, read_wiki_assets
    from wangchuan.wiki_vector_match import MATCH_CONFIG, WikiMatcher

    started = time.monotonic()
    data_dir = proposal_dir.parent.parent
    manifest = read(proposal_dir / "manifest.json")
    folders = sorted((proposal_dir / "assemblies").iterdir())
    folders = [f for f in folders if f.is_dir()]
    if len(folders) != 1:
        raise ValueError("expected exactly one frozen assembly")
    assembly = read(folders[0] / "matches.json")
    frames = {f["frame_id"]: f for f in manifest["frames"]}
    metadata = read(index_path)
    verified, _ = read_wiki_assets(data_dir)
    if {(a["asset_id"], a["sha256"], a["character_id"]) for a in verified} != {
            (a["asset_id"], a["sha256"], a["character_id"]) for a in metadata["assets"]}:
        raise ValueError("wiki index identity manifest mismatch")
    for a in metadata["assets"]:
        if digest(source_path(data_dir, a["feature_path"])) != a["feature_sha256"]:
            raise ValueError("wiki feature SHA256 mismatch")
    used = {e["frame_id"] for m in assembly["matches"] for role, e in m["evidence"].items()
            if role in ("bp", "versus")}
    sources = [frames[fid] for fid in sorted(used)]
    for f in sources:
        if digest(source_path(data_dir, f["relative_path"])) != f["sha256"]:
            raise ValueError("source SHA256 mismatch")
    inputs = dict(version="capture-identity-v2", manifest=manifest["fingerprint"],
                  assembly=assembly["fingerprint"], sources=sources, index_sha256=digest(index_path),
                  index_id=metadata["index_id"], matching=MATCH_CONFIG, top_k=5,
                  opencv=cv2.__version__, numpy=np.__version__,
                  code_sha256={name: digest(ROOT / name) for name in (
                      "tools/offline/build_capture_candidates.py", "backend/src/wangchuan/wiki_vector_match.py",
                      "backend/src/wangchuan/bp_frame_layout.py", "backend/src/wangchuan/match_grading.py")})
    folder = (output_dir or proposal_dir / "identity-candidates") / fingerprint(inputs)[:20]
    frozen = folder / "candidates.json"
    if frozen.exists():
        packet = read(frozen)
        if packet["inputs"] != inputs:
            raise ValueError("candidate cache inputs mismatch")
        verify_packet(packet, folder, data_dir)
        return frozen, packet
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "crops").mkdir(exist_ok=True)
    cv2.setNumThreads(1)
    matcher = WikiMatcher(load_index(data_dir, metadata))
    items = []
    for position, m in enumerate(assembly["matches"], 1):
        for role in ("bp", "versus"):
            e = m["evidence"].get(role)
            if not e:
                continue
            f = frames[e["frame_id"]]
            with Image.open(source_path(data_dir, f["relative_path"])) as image:
                try:
                    boxes = completed_bp_boxes(*image.size) if role == "bp" else versus_boxes(*image.size)
                    error = None
                except ValueError as exc:
                    boxes, error = [None] * 10, str(exc)
                team_items = []
                for offset, box in enumerate(boxes):
                    item = dict(item_id=f"{m['match_id']}:{role}:{offset}", match_id=m["match_id"],
                                role=role, frame_id=f["frame_id"], source_sha256=f["sha256"],
                                screen_side="left" if offset < 5 else "right", slot_index=offset % 5 + 1,
                                bbox_px=box["bbox_px"] if box else None, candidates=[],
                                automatic_confirmation=False, unavailable_reason=error)
                    if box:
                        with image.crop(box["bbox_px"]) as crop:
                            stream = io.BytesIO()
                            crop.save(stream, "PNG")
                            raw = stream.getvalue()
                            sha = hashlib.sha256(raw).hexdigest()
                            crop_path = "crops/" + sha + ".png"
                            (folder / crop_path).write_bytes(raw)
                            result = matcher.match(crop, candidate_count=5)
                        item.update(result, crop_path=crop_path, crop_sha256=sha)
                        if not item["candidates"]:
                            item["unavailable_reason"] = "no_usable_features"
                    team_items.append(item)
                for side in ("left", "right"):
                    team = [i for i in team_items if i["screen_side"] == side]
                    joint = joint_candidates(team)
                    for item in team:
                        item["joint_proposed_character_id"] = joint[item["item_id"]]
                items.extend(team_items)
            print(f"{position}/{len(assembly['matches'])} {m['match_id']} {role}: frozen {len(items)} crops", flush=True)
    packet = dict(kind="capture-identity-candidates", schema_version=2, inputs=inputs, sources=sources,
                  items=items, automatic_confirmation=False, thresholds_calibrated=False)
    packet["fingerprint"] = fingerprint(packet)
    packet["elapsed_seconds"] = round(time.monotonic() - started, 3)
    verify_packet(packet, folder, data_dir)
    temporary = frozen.with_suffix(".tmp")
    temporary.write_text(json.dumps(packet, ensure_ascii=False, indent=2), "utf-8")
    temporary.replace(frozen)
    return frozen, packet


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--proposal-dir", type=Path, required=True)
    p.add_argument("--index", type=Path, required=True)
    args = p.parse_args()
    frozen, packet = build(args.proposal_dir.resolve(), args.index.resolve())
    print(json.dumps(dict(output=str(frozen), items=len(packet["items"]),
                          fingerprint=packet["fingerprint"], elapsed_seconds=packet["elapsed_seconds"]), ensure_ascii=False))


if __name__ == "__main__":
    main()
