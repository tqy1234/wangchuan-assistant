from __future__ import annotations

import json
from datetime import datetime, timezone

from PIL import Image
from sqlalchemy import select

from .annotation_models import Annotation, AnnotationSlot, RecognitionRun
from .annotation_types import WorkflowProblem
from .bp_matcher import VERSION, descriptor, rank_candidates
from .config import Settings
from .database import Database
from .imports import StagedImage
from .models import Character, Evidence, Job, now
from .recognition_view import run_detail
from .workflow_files import checked_path, retain_evidence, save_crop


def start_recognition(db: Database, settings: Settings, image: StagedImage, reference_id: str,
                      layout_confirmed: bool, my_side: str | None = None) -> dict:
    if not layout_confirmed:
        raise WorkflowProblem("请先确认目标是相同玩法的 BP 完成页，且槽位布局一致")
    if my_side not in (None, "left", "right"):
        raise WorkflowProblem("我方屏幕侧无效")
    with Image.open(image.path) as opened:
        if opened.getexif().get(274, 1) != 1:
            raise WorkflowProblem("图片包含旋转方向，请先导出正常方向原图")
    with db.read() as session:
        reference = session.get(Annotation, reference_id)
        if reference is None:
            raise WorkflowProblem("参考标注不存在", 404)
        source = session.get(Evidence, reference.evidence_id)
        if source.sha256 == image.sha256:
            raise WorkflowProblem("目标与参考是同一原图，不能作为新图实验", 409)
        if image.width < 600 or image.height < 300 or abs((image.width / image.height) / (source.width / source.height) - 1) > 0.03:
            raise WorkflowProblem("目标分辨率或宽高比不适用当前布局，请使用完整 BP 原图或重新校准")
        source_width, source_height = source.width, source.height
        slots = session.scalars(select(AnnotationSlot).where(AnnotationSlot.annotation_id == reference_id)
                                .order_by(AnnotationSlot.screen_side, AnnotationSlot.slot_index)).all()
        reference_slots = []
        for slot in slots:
            character = session.get(Character, slot.character_id) if slot.character_id else None
            reference_slots.append({"slot_id": slot.slot_id, "screen_side": slot.screen_side,
                "slot_index": slot.slot_index, "bbox_px": json.loads(slot.bbox_json),
                "crop_relative_path": slot.crop_relative_path, "crop_sha256": slot.crop_sha256,
                "character_id": slot.character_id, "character_name": character.name if character else None,
                "variant_note": slot.skin or slot.note})
        if not any(slot["character_id"] for slot in reference_slots):
            raise WorkflowProblem("参考标注没有已确认名士，无法建立候选参考")
    input_key = f"{image.sha256}:{reference_id}:{VERSION}:{my_side or 'unknown'}"
    with db.write() as session:
        existing = session.scalar(select(RecognitionRun).where(RecognitionRun.input_key == input_key))
        if existing and existing.status == "succeeded":
            return run_detail(session, existing.id)
        if existing and existing.status == "running":
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(existing.started_at)).total_seconds()
            if age < 120:
                raise WorkflowProblem("该实验正在处理；请稍后刷新。中断任务两分钟后可重试", 409)
        if existing:
            run = existing
            run.status, run.error, run.started_at = "running", None, now()
            job = session.get(Job, run.job_id)
            job.status, job.error = "running", None
            job.attempts += 1
        else:
            evidence = retain_evidence(session, settings, image)
            job = Job(evidence_id=evidence.id, kind="bp_candidate_retrieval", status="running",
                      idempotency_key=input_key, input_version=VERSION, attempts=1)
            session.add(job)
            session.flush()
            run = RecognitionRun(reference_annotation_id=reference_id, evidence_id=evidence.id,
                job_id=job.id, input_key=input_key, status="running", revision=0,
                source_filename=image.filename, my_screen_side=my_side, layout_confirmed=True)
            session.add(run)
            session.flush()
        run_id, job_id = run.id, job.id
    try:
        result = compute_candidates(settings, image, reference_id, reference_slots, source_width, source_height)
        with db.write() as session:
            run, job = session.get(RecognitionRun, run_id), session.get(Job, job_id)
            run.result_json, run.status, run.completed_at = json.dumps(result, ensure_ascii=False), "succeeded", now()
            job.status = "succeeded"
    except Exception as exc:
        with db.write() as session:
            run, job = session.get(RecognitionRun, run_id), session.get(Job, job_id)
            run.status, run.error, run.completed_at = "failed", str(exc)[:2000], now()
            job.status, job.error = "failed", str(exc)[:2000]
        if isinstance(exc, WorkflowProblem):
            raise
        raise WorkflowProblem("候选处理失败，已保留失败状态，请检查参考素材后重试", 500) from exc
    with db.read() as session:
        return run_detail(session, run_id)


def compute_candidates(settings: Settings, image: StagedImage, reference_id: str,
                       slots: list[dict], source_width: int, source_height: int) -> dict:
    references = []
    for slot in slots:
        if not slot["character_id"]:
            continue
        path = checked_path(settings, slot["crop_relative_path"], slot["crop_sha256"])
        with Image.open(path) as crop:
            references.append({"descriptor": descriptor(crop), "character_id": slot["character_id"],
                "character_name": slot["character_name"], "reference_slot_id": slot["slot_id"],
                "reference_crop_url": f"/api/annotations/{reference_id}/slots/{slot['slot_id']}/crop",
                "variant_note": slot["variant_note"]})
    if not any(reference["descriptor"] is not None for reference in references):
        raise WorkflowProblem("参考裁剪没有可用纹理，请核对标注框")
    results = []
    with Image.open(image.path) as target:
        for slot in slots:
            x0, y0, x1, y1 = slot["bbox_px"]
            box = [round(x0 * image.width / source_width), round(y0 * image.height / source_height),
                   round(x1 * image.width / source_width), round(y1 * image.height / source_height)]
            crop_info = save_crop(settings, target, box)
            candidates = rank_candidates(target.crop(tuple(box)), references)
            results.append({"slot_id": slot["slot_id"], "screen_side": slot["screen_side"],
                "slot_index": slot["slot_index"], "bbox_px": box, "crop_relative_path": crop_info["relative_path"],
                "crop_sha256": crop_info["sha256"], "character_id": None, "decision": "needs_review",
                "reason": "仅检索有限参考名士；分数未校准，须人工复核" if candidates else "裁剪缺少可用纹理，保留未知",
                "candidates": candidates,
                "similarity_margin": round(candidates[0]["score"] - candidates[1]["score"], 6) if len(candidates) > 1 else None})
    return {"matcher_version": VERSION, "reference_source_count": 1, "corpus_size": len(references),
            "corpus_character_count": len({row["character_id"] for row in references}),
            "scores_are_probabilities": False, "automatic_confirmation": False,
            "production_templates_enabled": False, "slots": results,
            "warnings": ["参考裁剪来自同一张已标注原图，不代表多场独立样本。",
                         "参考库仅含本批人工标注的名士与外观，未覆盖的名士仍可能返回相似候选。",
                         "尚无目标图独立标准标签，本轮不计算识别准确率。",
                         "页面与布局依赖人工确认，尚未接入自动页面分类或 OCR。"]}
