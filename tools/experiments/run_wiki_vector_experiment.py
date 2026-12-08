"""Wiki-only vector experiment. Ground truth is read only after predictions are frozen."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import hashlib
import json
import os
try:
    import resource
except ImportError:
    resource = None
import time


from PIL import Image
import cv2
from wangchuan.bp_frame_layout import completed_bp_boxes, LAYOUT_VERSION
from wangchuan.local_paths import default_data_dir
from wangchuan.wiki_vector_index import build_index, load_index, IndexIncomplete, CONFIG
from wangchuan.wiki_vector_match import WikiMatcher, MATCH_CONFIG


def evaluate(result: dict, truth_path: Path) -> dict:
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    if truth["source"]["sha256"] != result["image"]["sha256"]:
        raise ValueError("评估标注与预测图片不一致")
    labels = {slot["slot_id"]: slot for slot in truth["slots"] if slot["annotation_status"] == "confirmed"}
    top1 = top3 = global_top1 = global_top3 = supported = supported_correct = 0
    for slot in result["slots"]:
        label = labels.get(slot["slot_id"])
        if label is None:
            continue
        expected = label["character_id"]
        local_ids = [c["character_id"] for c in slot["candidates"]]
        global_ids = [c["character_id"] for c in slot["global_candidates"]]
        slot["evaluation_only"] = {"expected_character_id": expected, "expected_character_name": label["character_name"],
                                   "top1_correct": bool(local_ids and local_ids[0] == expected), "top3_correct": expected in local_ids}
        top1 += bool(local_ids and local_ids[0] == expected)
        top3 += expected in local_ids
        global_top1 += bool(global_ids and global_ids[0] == expected)
        global_top3 += expected in global_ids
        if slot["decision"] == "geometry_supported_candidate":
            supported += 1
            supported_correct += bool(local_ids and local_ids[0] == expected)
    return {"labeled_slots": len(labels), "unique_labeled_characters": len({s['character_id'] for s in labels.values()}),
            "source_images": 1, "sift_top1_correct": int(top1), "sift_top3_correct": int(top3),
            "global_top1_correct": int(global_top1), "global_top3_correct": int(global_top3),
            "geometry_supported_slots": supported, "geometry_supported_correct": int(supported_correct),
            "ground_truth_used_for_reference": False, "generalization_established": False,
            "note": "单张图的小样可行性实验；阈值未校准，不能代表全名士或其他页面准确率"}


def run_image(matcher: WikiMatcher, image_path: Path) -> dict:
    raw = image_path.read_bytes()
    with Image.open(image_path) as opened:
        image = opened.convert("RGB")
    result = {"image": {"filename": image_path.name, "sha256": hashlib.sha256(raw).hexdigest(),
                        "width": image.width, "height": image.height},
              "layout_version": LAYOUT_VERSION, "slots": [], "labels_used_for_matching": False}
    for slot in completed_bp_boxes(image.width, image.height):
        start = time.perf_counter()
        prediction = matcher.match(image.crop(tuple(slot["bbox_px"])))
        result["slots"].append({**slot, **prediction, "elapsed_seconds": round(time.perf_counter()-start, 6)})
        print(f"候选计算 {image_path.name} {slot['slot_id']}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description="只用百科图库构建向量参考并匹配BP完成页")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--image", type=Path, action="append", default=[])
    parser.add_argument("--ground-truth", type=Path, action="append", default=[])
    parser.add_argument("--build-index-only", action="store_true")
    parser.add_argument("--profile", choices=["standard", "compact"], default="standard", help="局部向量规模：标准1200点，紧凑400点")
    parser.add_argument("--new-assets-limit", type=int)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    CONFIG.update({"features": 400, "max_edge": 1000} if args.profile == "compact" else {"features": 1200, "max_edge": 1400})
    start = time.perf_counter()
    try:
        metadata = build_index(args.data_dir.resolve(), args.new_assets_limit)
    except IndexIncomplete as exc:
        print(str(exc));return 2
    if args.build_index_only:
        print(f"索引完成：{len(metadata['assets'])}图／{metadata['character_count']}名士，{metadata['descriptor_count']}个128维局部向量")
        return 0
    if not args.image:
        parser.error("请指定 --image，或使用 --build-index-only")
    output = args.output_dir or args.data_dir / "wiki-vector-reports"
    output.mkdir(parents=True, exist_ok=True)
    matcher = WikiMatcher(load_index(args.data_dir, metadata))
    predictions = [run_image(matcher, path.resolve()) for path in args.image]
    frozen = {"profile": args.profile, "feature_config": dict(CONFIG),
              "reference": {key: metadata[key] for key in ('index_id','version','character_count','descriptor_count','cache_bytes')},
              "reference_assets": len(metadata['assets']), "reference_is_wiki_only": True,
              "matching_config": MATCH_CONFIG, "predictions": predictions}
    raw_path = output / "predictions.before-evaluation.json"
    raw_path.write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    frozen_sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    evaluations = []
    # The matching loop has finished and its label-free output has been written before any truth is read.
    for truth_path in args.ground_truth:
        header = json.loads(truth_path.read_text(encoding="utf-8"))
        result = next((p for p in predictions if p['image']['sha256'] == header['source']['sha256']), None)
        if result is None:
            raise ValueError("找不到与评估标注对应的已冻结预测")
        evaluations.append(evaluate(result, truth_path))
    report = {**frozen, "evaluation": evaluations, "frozen_predictions_sha256": frozen_sha,
              "elapsed_seconds_total": round(time.perf_counter()-start, 3),
              "peak_memory_bytes": (int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024)) if resource else None),
              "python": sys.version.split()[0], "opencv": cv2.__version__}
    (output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({"evaluation": evaluations, "reference_assets":len(metadata['assets']),
                      "cache_bytes":metadata['cache_bytes'],"elapsed_seconds_total":report['elapsed_seconds_total']},ensure_ascii=False,indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
