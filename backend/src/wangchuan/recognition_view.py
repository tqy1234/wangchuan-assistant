from __future__ import annotations

import json
from sqlalchemy import select

from .annotation_models import RecognitionRun, RecognitionReview
from .annotation_types import WorkflowProblem
from .models import Character, Evidence


def run_detail(session, run_id: str) -> dict:
    run = session.get(RecognitionRun, run_id)
    if run is None:
        raise WorkflowProblem("识图实验不存在", 404)
    evidence = session.get(Evidence, run.evidence_id)
    result = json.loads(run.result_json) if run.result_json else {"slots": [], "warnings": []}
    result.update({"id": run.id, "reference_annotation_id": run.reference_annotation_id,
        "status": run.status, "revision": run.revision, "source_filename": run.source_filename,
        "created_at": run.created_at, "error": run.error,
        "evaluation_status": "unlabeled_holdout",
        "source": {"image_url": f"/api/evidence/{evidence.id}/image", "width": evidence.width,
                   "height": evidence.height, "sha256": evidence.sha256, "byte_size": evidence.byte_size},
        "my_screen_side": run.my_screen_side, "layout_confirmed": run.layout_confirmed})
    reviews = session.scalars(select(RecognitionReview).where(RecognitionReview.run_id == run_id)
                              .order_by(RecognitionReview.revision.desc())).all()
    latest = {}
    for review in reviews:
        if review.slot_id not in latest:
            latest[review.slot_id] = review
    for slot in result["slots"]:
        slot.pop("crop_relative_path", None)
        slot["crop_url"] = f"/api/recognition/runs/{run.id}/slots/{slot['slot_id']}/crop"
        slot["character_id"] = None
        slot["decision"] = "needs_review"
        slot["review"] = None
        review = latest.get(slot["slot_id"])
        if review:
            character = session.get(Character, review.character_id) if review.character_id else None
            slot["review"] = {"outcome": review.outcome, "character_id": review.character_id,
                "character_name": character.name if character else None, "note": review.note,
                "revision": review.revision, "bbox_reviewed": review.bbox_reviewed}
    result["reviewed_count"] = len(latest)
    result["evaluation_status"] = "human_reviewed_unscored" if len(latest) == 10 else "unlabeled_holdout"
    result["reference_source_count"] = 1
    result["corpus_size"] = result.get("corpus_size", 0)
    result["corpus_character_count"] = result.get("corpus_character_count", 0)
    if run.error:
        result["warnings"].append(run.error)
    return result


def export_run_annotation(session, run_id: str) -> dict:
    result = run_detail(session, run_id)
    if result["status"] != "succeeded" or len(result["slots"]) != 10 or result["reviewed_count"] != 10:
        raise WorkflowProblem("须先逐位复核全部十个槽位，才能导出已核对标注")
    slots = []
    known = 0
    for item in result["slots"]:
        review = item["review"]
        known += review["outcome"] == "confirmed"
        side = None if result["my_screen_side"] is None else ("me" if item["screen_side"] == result["my_screen_side"] else "opponent")
        slots.append({"slot_id": item["slot_id"], "screen_side": item["screen_side"],
            "slot_index": item["slot_index"], "side": side,
            "pick_index": 6 - item["slot_index"] if item["screen_side"] == "left" else item["slot_index"],
            "bbox_px": item["bbox_px"], "geometry_confirmed": review["bbox_reviewed"],
            "character_id": review["character_id"], "character_name": review["character_name"],
            "skin": None, "note": review["note"], "label_source": "manual_ui",
            "annotation_status": "confirmed" if review["outcome"] == "confirmed" else "confirmed_unknown",
            "template_enabled": False})
    return {"schema_version": 1, "case_id": "bp-review-" + result["source"]["sha256"][:16],
        "annotation_status": "human_labeled" if known == 10 else "reviewed_with_unknowns",
        "source": {"filename": result["source_filename"], **{key: result["source"][key] for key in ("width", "height", "sha256", "byte_size")},
                   "page_type": "bp_complete", "captured_at": None},
        "coordinate_system": {"origin": "top_left", "unit": "original_image_pixels", "bbox_format": "xyxy", "right_bottom_exclusive": True},
        "layout": {"type": "five_pick_completed", "confirmed_for_sample": True,
                   "my_screen_side": result["my_screen_side"], "order_source": "user_confirmed_layout"},
        "slots": slots, "bp_coverage": {"lineup": "complete" if known == 10 else "partial" if known else "unknown",
            "within_side_order": "complete" if known == 10 else "partial" if known else "unknown",
            "bans": "unknown", "global_steps": "unknown", "visibility_timeline": "unknown"},
        "history_completeness": "partial_bp", "review_run_id": run_id, "review_revision": result["revision"]}
