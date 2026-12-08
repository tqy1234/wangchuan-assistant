"""Build local match-level grading using frozen wiki-only candidates; no database writes."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import hashlib
from datetime import datetime, timezone
import io
import json
import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

from PIL import Image
from wangchuan.bp_frame_layout import completed_bp_boxes
from wangchuan.match_grading import VERSUS_LAYOUT, evidence_plan, fingerprint, joint_candidates, source_path, versus_boxes
from wangchuan_collector.store import atomic_write


def write_json(path: Path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode())


def predict(directory: Path, plan: dict, index_path: Path) -> dict:
    import cv2
    import numpy as np
    from wangchuan.wiki_vector_index import load_index, read_wiki_assets
    from wangchuan.wiki_vector_match import MATCH_CONFIG, WikiMatcher

    metadata = json.loads(index_path.read_text("utf-8"))
    verified, _ = read_wiki_assets(directory)
    if {(asset["asset_id"], asset["sha256"], asset["character_id"]) for asset in verified} != {
            (asset["asset_id"], asset["sha256"], asset["character_id"]) for asset in metadata["assets"]}:
        raise ValueError("百科索引与当前参考身份清单不符")
    matcher = WikiMatcher(load_index(directory, metadata))
    cv2.setNumThreads(1)
    config = {"matching": MATCH_CONFIG, "index_id": metadata["index_id"],
              "opencv": cv2.__version__, "numpy": np.__version__, "layout": VERSUS_LAYOUT}
    batch_id = fingerprint({"plan": plan, "config": config})[:20]
    folder = directory / "match-grading" / batch_id
    folder.mkdir(parents=True, exist_ok=True)
    frozen = folder / "predictions.json"
    if frozen.exists():
        packet = json.loads(frozen.read_text("utf-8"))
        payload = {key: value for key, value in packet.items() if key not in ("prediction_fingerprint", "generated_at")}
        if packet["prediction_fingerprint"] != fingerprint(payload):
            raise ValueError("已冻结的预测指纹不符，拒绝覆盖")
        return packet
    sources = {source["image_id"]: source for source in plan["sources"]}
    items = []
    for match in plan["matches"]:
        for slot in match["evidence"]:
            if slot["role"] not in ("lineup", "versus"):
                continue
            source = sources[slot["frame_id"]]
            page = "bp_complete" if slot["role"] == "lineup" else "versus"
            boxes = (completed_bp_boxes(source["width"], source["height"]) if page == "bp_complete" else
                     versus_boxes(source["width"], source["height"]))
            with Image.open(source_path(directory, source["relative_path"])) as image:
                for offset, box in enumerate(boxes):
                    item_id = f"{match['id']}:{page}:{offset}"
                    crop = image.crop(box["bbox_px"])
                    output = io.BytesIO()
                    crop.save(output, "PNG")
                    crop_name = fingerprint({"source": source["sha256"], "box": box["bbox_px"]}) + ".png"
                    (folder / "crops").mkdir(exist_ok=True)
                    atomic_write(folder / "crops" / crop_name, output.getvalue())
                    result = matcher.match(crop)
                    crop.close()
                    items.append({"item_id": item_id, "match_id": match["id"], "page_type": page,
                                  "image_id": source["image_id"], "source_sha256": source["sha256"],
                                  "bbox_px": box["bbox_px"], "crop_path": "crops/" + crop_name,
                                  "screen_side": "left" if offset < 5 else "right", "slot_index": offset % 5 + 1,
                                  "region_kind": "bp_art" if page == "bp_complete" else "versus_art",
                                  "cohort": match["partition"], **result})
            print(f"{match['position']}/{len(plan['matches'])}: {page} candidates frozen", file=sys.stderr, flush=True)
        for page in ("bp_complete", "versus"):
            for side in ("left", "right"):
                team = [item for item in items if item["match_id"] == match["id"] and item["page_type"] == page
                        and item["screen_side"] == side]
                joint = joint_candidates(team)
                for item in team:
                    item["joint_proposed_character_id"] = joint[item["item_id"]]
    packet = {"kind": "match-grading-predictions", "schema_version": 1, "batch_id": batch_id,
              **plan, "config": config, "items": items, "thresholds_calibrated": False,
              "reference_uses_game_labels": False, "automatic_confirmation": False}
    packet["prediction_fingerprint"] = fingerprint(packet)
    packet["generated_at"] = datetime.now(timezone.utc).isoformat()
    write_json(frozen, packet)
    return packet


def render(directory: Path, packet: dict) -> Path:
    folder = directory / "match-grading" / packet["batch_id"]
    media = folder / "media"
    media.mkdir(exist_ok=True)
    display = {}
    for source in packet["sources"]:
        path = source_path(directory, source["relative_path"])
        with Image.open(path) as image:
            image.thumbnail((1600, 900))
            output = io.BytesIO()
            image.convert("RGB").save(output, "JPEG", quality=90)
            name = source["sha256"] + ".jpg"
            atomic_write(media / name, output.getvalue())
        display[source["image_id"]] = {"preview": "media/" + name,
                                       "original": Path(os.path.relpath(path, folder)).as_posix()}
    references = {}
    for item in packet["items"]:
        for candidate in item["candidates"]:
            if candidate["asset_id"] in references:
                continue
            path = source_path(directory, candidate["relative_path"])
            if (not path.is_relative_to((directory / "assets/wiki").resolve())
                    or hashlib.sha256(path.read_bytes()).hexdigest() != candidate["sha256"]):
                raise ValueError("百科参考图越界或哈希不符")
            with Image.open(path) as image:
                image.thumbnail((220, 300))
                output = io.BytesIO()
                image.convert("RGBA").save(output, "PNG")
                name = "reference-" + candidate["sha256"] + ".png"
                atomic_write(media / name, output.getvalue())
            references[candidate["asset_id"]] = "media/" + name
    bundle = {"packet": packet, "display": display, "references": references}
    payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace("&", "\\u0026")
    page = (ROOT / "tools/review/match_grading_page.template.html").read_text("utf-8")
    replacements = {"__MATCH_DATA__": payload,
                    "__GRADING_CORE__": (ROOT / "tools/review/grading_state.js").read_text("utf-8"),
                    "__MATCH_CORE__": (ROOT / "tools/review/match_grading_state.js").read_text("utf-8"),
                    "__MATCH_UI__": (ROOT / "tools/review/match_grading_ui.js").read_text("utf-8")}
    for marker, value in replacements.items():
        if page.count(marker) != 1:
            raise ValueError("判卷模板占位符异常")
        page = page.replace(marker, value)
    output = folder / "index.html"
    atomic_write(output, page.encode())
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--index", type=Path)
    args = parser.parse_args()
    directory = args.data_dir.resolve()
    selection = json.loads(args.selection.read_text("utf-8"))
    plan = evidence_plan(directory, selection)
    index_path = args.index
    if index_path is None:
        report = json.loads((directory / "wiki-vector-report.json").read_text("utf-8"))
        index_path = source_path(directory, report["published_index"])
    packet = predict(directory, plan, index_path)
    output = render(directory, packet)
    print(json.dumps({"output": str(output), "batch_id": packet["batch_id"],
                      "matches": len(packet["matches"]), "items": len(packet["items"]),
                      "human_labels": 0, "name_accuracy": None}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
