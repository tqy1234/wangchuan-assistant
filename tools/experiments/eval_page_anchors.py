"""Read-only, session-held-out page evaluation; optional replay writes only to a temp queue."""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import sqlite3
import statistics
import tempfile
import time


from PIL import Image
from wangchuan_collector.anchors import ANCHORS, ANCHORS_VERSION, classify, ncc, signature


def load_frames(directory: Path, labels: Path) -> list[dict]:
    annotated = {}
    for line in labels.read_text("utf-8").splitlines():
        item = json.loads(line)
        key = item["session_id"], item["sequence"]
        if key in annotated or item["label"] not in {*ANCHORS, "other"}:
            raise ValueError("重复或无效的页面标签")
        annotated[key] = item
    if not annotated:
        raise ValueError("标签文件为空")
    database = (directory / "assistant.db").resolve()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute("SELECT session_id,position,data_json FROM capture_frames "
                                  "ORDER BY session_id,position").fetchall()
    frames, found = [], set()
    sessions = {key[0] for key in annotated}
    for session_id, sequence, raw in rows:
        if session_id not in sessions:
            continue
        key = session_id, sequence
        if key not in annotated:
            raise ValueError("指定会话存在未标注帧，不能仅评估部分样本")
        label = annotated[key]
        frame = json.loads(raw)
        path = (directory / frame["relative_path"]).resolve()
        if not path.is_relative_to(directory.resolve()):
            raise ValueError("原图路径越出数据目录")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != frame["sha256"] or digest != label["image_sha256"]:
            raise ValueError("标注与原图哈希不一致")
        with Image.open(path) as image:
            image.load()
            started = time.perf_counter()
            signatures = {page: signature(image, anchor) for page, anchor in ANCHORS.items()}
            elapsed = (time.perf_counter() - started) * 1000
            aspect = image.width / image.height
        frames.append({**frame, **label, "path": path, "signatures": signatures,
                       "aspect": aspect, "signature_ms": elapsed})
        found.add(key)
    if found != set(annotated):
        raise ValueError("部分标签在数据库中找不到对应帧")
    return frames


def references_for(frames: list[dict]) -> list[dict]:
    references = []
    for page in ANCHORS:
        candidates = [frame for frame in frames if frame["label"] == page
                      and frame.get("subtype") != "no_hud_transition"
                      and abs(frame["aspect"] / (16 / 9) - 1) <= .08]
        if not candidates:
            raise ValueError(f"训练会话缺少 {page} 参考")
        best = max(candidates, key=lambda candidate: sum(
            ncc(candidate["signatures"][page], other["signatures"][page]) for other in candidates))
        references.append({"page_type": page, "signature": best["signatures"][page],
                           "source_session": best["session_id"], "source_sequence": best["sequence"]})
    return references


def frame_scores(frame: dict, references: list[dict]) -> dict[str, float]:
    if abs(frame["aspect"] / (16 / 9) - 1) > .08:
        return {}
    scores = {}
    for reference in references:
        page = reference["page_type"]
        value = ncc(frame["signatures"][page], reference["signature"])
        scores[page] = max(value, scores.get(page, -1.))
    return scores


def distribution(values: list[float]) -> dict:
    ordered = sorted(values)
    return ({"count": len(ordered), "min": round(ordered[0], 5),
             "p10": round(ordered[int((len(ordered) - 1) * .1)], 5),
             "median": round(statistics.median(ordered), 5), "max": round(ordered[-1], 5)}
            if ordered else {"count": 0})


def replay(frames: list[dict], references: list[dict] | None = None) -> dict:
    from wangchuan_collector.capture import Policy, Recorder
    from wangchuan_collector.pages import Pages
    from wangchuan_collector.store import Store

    class HeldOutPages(Pages):
        def _anchor_references(self):
            return references if references is not None else super()._anchor_references()

    with tempfile.TemporaryDirectory(prefix="page-replay-") as directory:
        store = Store(Path(directory))
        try:
            recorder = Recorder(store, None, pages=HeldOutPages(Path(directory)),
                                policy=Policy(timeline_bytes=0))
            recorder.session_id = session_id = store.start_session(frames[0]["captured_at"])
            predicted = []
            for frame in frames:
                raw = frame["path"].read_bytes()
                recorder.observe(raw, frame["elapsed_ms"], frame["captured_at"])
                predicted.append(recorder.last_page)
            store.end_session(session_id, frames[-1]["captured_at"])
            saved = store.db.execute("SELECT sha256,page_hint,elapsed_ms FROM frames ORDER BY sequence").fetchall()
            hashes = {row["sha256"] for row in saved}
            tails = [frame for index, frame in enumerate(frames) if frame["label"] == "bp"
                     and (index + 1 == len(frames) or frames[index + 1]["label"] != "bp")]
            return {"input_frames": len(frames), "saved_frames": len(saved),
                    "input_bytes": sum(frame["path"].stat().st_size for frame in frames),
                    "saved_bytes": store.image_bytes,
                    "bp_frames": sum(frame["label"] == "bp" for frame in frames),
                    "bp_saved": sum(frame["label"] == "bp" and frame["image_sha256"] in hashes for frame in frames),
                    "versus_saved": sum(frame["label"] == "versus" and frame["image_sha256"] in hashes for frame in frames),
                    "bp_tails_retained": all(frame["image_sha256"] in hashes for frame in tails),
                    "combined_confusion": dict(Counter(f"{frame['label']}->{page}"
                                                        for frame, page in zip(frames, predicted)))}
        finally:
            store.close()


def evaluate(frames: list[dict], *, run_replay: bool = False) -> dict:
    sessions = sorted({frame["session_id"] for frame in frames})
    if len(sessions) < 2:
        raise ValueError("按会话留一至少需要两个会话")
    confusion, positives, negatives, misses, folds = Counter(), {}, {}, [], []
    for session_id in sessions:
        training = [frame for frame in frames if frame["session_id"] != session_id]
        testing = [frame for frame in frames if frame["session_id"] == session_id]
        references = references_for(training)
        fold = {"session_id": session_id,
                "references": [{key: value for key, value in reference.items() if key != "signature"}
                               for reference in references]}
        for frame in testing:
            scores = frame_scores(frame, references)
            page, confidence = classify(scores)
            confusion[f"{frame['label']}->{page}"] += 1
            for kind in ANCHORS:
                target = positives if kind == frame["label"] else negatives
                target.setdefault(kind, []).append(scores.get(kind, 0.))
            if page != frame["label"] and not (frame["label"] == "other" and page == "unknown"):
                misses.append({"session_id": session_id, "sequence": frame["sequence"],
                               "label": frame["label"], "subtype": frame.get("subtype"),
                               "prediction": page, "score": confidence})
        if run_replay:
            fold["replay"] = replay(testing, references)
            fold["builtin_replay"] = replay(testing)
        folds.append(fold)
    hud_battle = [frame for frame in frames if frame["label"] == "battle"
                  and frame.get("subtype") != "no_hud_transition"]
    hud_misses = sum(item["label"] == "battle" and item["subtype"] != "no_hud_transition" for item in misses)
    return {"version": ANCHORS_VERSION, "frame_count": len(frames), "session_count": len(sessions),
            "label_counts": dict(Counter(frame["label"] for frame in frames)),
            "annotation_sources": dict(Counter(frame.get("annotation_source", "unspecified") for frame in frames)),
            "user_confirmed_labels": sum(frame.get("user_confirmed") is True for frame in frames),
            "thresholds": {page: anchor.threshold for page, anchor in ANCHORS.items()},
            "confusion": dict(confusion), "misses": misses,
            "hud_battle_recall": 1 - hud_misses / len(hud_battle) if hud_battle else None,
            "distributions": {page: {"target": distribution(positives[page]),
                                      "other": distribution(negatives[page])} for page in ANCHORS},
            "signature_ms": distribution([frame["signature_ms"] for frame in frames]), "folds": folds,
            "builtin_references": [{key: value for key, value in reference.items() if key != "signature"}
                                   for reference in references_for(frames)],
            "limitations": ["Assistant visual labels, not user-confirmed ground truth.",
                            "Thresholds and regions were explored on these sessions; held-out references are not an independent test set.",
                            "Already filtered PNGs; replay cannot prove coverage at 1-2 second observation cadence.",
                            "Same device and resolution; no associated PvP result samples."]}


def builtin_source(frames: list[dict]) -> str:
    lines = ['"""Quantized fixed-UI anchor references; no player names, chat, or full images."""',
             'from __future__ import annotations', '', 'BUILTIN_ANCHORS = (']
    for reference in references_for(frames):
        lines.append('    {"page_type": ' + repr(reference["page_type"]) + ', "signature": (')
        values = reference["signature"]
        for offset in range(0, len(values), 24):
            lines.append('        ' + ', '.join(str(value) for value in values[offset:offset + 24]) + ',')
        lines.append('    )},')
    lines.append(')')
    return '\n'.join(lines) + '\n'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--emit-builtins", action="store_true", help="print reference Python source instead of the report")
    args = parser.parse_args(argv)
    frames = load_frames(args.data_dir, args.labels)
    print(builtin_source(frames) if args.emit_builtins else
          json.dumps(evaluate(frames, run_replay=args.replay), ensure_ascii=False, indent=2), end="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
