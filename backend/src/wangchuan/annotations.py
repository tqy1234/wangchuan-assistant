from __future__ import annotations

import hashlib
import json

from PIL import Image
from pydantic import ValidationError
from sqlalchemy import func, select

from .annotation_models import Annotation, AnnotationSlot
from .annotation_types import ReviewedAnnotation, WorkflowProblem
from .config import Settings
from .database import Database
from .imports import StagedImage
from .models import Character, Evidence
from .workflow_files import checked_path, immutable_file, retain_evidence, save_crop


def annotation_summary(session, annotation: Annotation, duplicate: bool = False) -> dict:
    slots = session.scalars(select(AnnotationSlot).where(AnnotationSlot.annotation_id == annotation.id)).all()
    known = [slot for slot in slots if slot.character_id is not None]
    return {"id": annotation.id, "case_id": annotation.case_id, "source_filename": annotation.source_filename,
            "status": annotation.status, "label_count": len(slots), "known_count": len(known),
            "unique_character_count": len({s.character_id for s in known}), "template_count": len(known),
            "production_templates_enabled": sum(bool(s.template_enabled) for s in slots),
            "revision": annotation.revision, "created_at": annotation.created_at, "duplicate": duplicate,
            "evidence_id": annotation.evidence_id}


def import_annotation(db: Database, settings: Settings, raw: bytes, image: StagedImage) -> dict:
    if len(raw) > 4 * 1024 * 1024:
        raise WorkflowProblem("标注文件不可超过 4 MiB", 413)
    try:
        document = json.loads(raw)
        labels = ReviewedAnnotation.model_validate(document)
    except (ValidationError, ValueError, TypeError) as exc:
        detail = str(exc).splitlines()[0]
        raise WorkflowProblem("已核对标注格式或状态不正确：" + detail) from exc
    source = labels.source
    if (image.sha256, image.width, image.height, image.byte_size) != (source.sha256, source.width, source.height, source.byte_size):
        raise WorkflowProblem("上传原图的哈希、尺寸或大小与标注来源不一致")
    with Image.open(image.path) as opened:
        if opened.getexif().get(274, 1) != 1:
            raise WorkflowProblem("原图含旋转方向，请先导出正常方向图片再标注")
    digest = hashlib.sha256(raw).hexdigest()
    with db.write() as session:
        for slot in labels.slots:
            if slot.character_id is not None:
                character = session.get(Character, str(slot.character_id))
                if character is None or character.name != slot.character_name:
                    raise WorkflowProblem(f"{slot.slot_id} 名士 ID 与目录姓名不一致")
        existing = session.scalar(select(Annotation).where(Annotation.file_sha256 == digest))
        if existing:
            return annotation_summary(session, existing, True)
        evidence = retain_evidence(session, settings, image)
        path, _ = immutable_file(settings, "annotations", raw, ".json")
        revision = (session.scalar(select(func.max(Annotation.revision)).where(Annotation.evidence_id == evidence.id)) or 0) + 1
        annotation = Annotation(case_id=labels.case_id, file_sha256=digest, relative_path=path,
                                evidence_id=evidence.id, revision=revision,
                                raw_json=raw.decode("utf-8-sig"), status=labels.annotation_status,
                                source_filename=image.filename)
        session.add(annotation)
        session.flush()
        with Image.open(image.path) as opened:
            for slot in labels.slots:
                crop = save_crop(settings, opened, slot.bbox_px)
                session.add(AnnotationSlot(annotation_id=annotation.id, slot_id=slot.slot_id,
                    screen_side=slot.screen_side, slot_index=slot.slot_index, side=slot.side,
                    pick_index=slot.pick_index, bbox_json=json.dumps(slot.bbox_px),
                    character_id=str(slot.character_id) if slot.character_id else None,
                    geometry_confirmed=True, annotation_status=slot.annotation_status,
                    skin=slot.skin, note=slot.note, crop_relative_path=crop["relative_path"],
                    crop_sha256=crop["sha256"], crop_width=crop["width"], crop_height=crop["height"],
                    template_enabled=False))
        session.flush()
        result = annotation_summary(session, annotation)
    return result


def annotation_detail(session, annotation_id: str) -> dict:
    annotation = session.get(Annotation, annotation_id)
    if annotation is None:
        raise WorkflowProblem("标注记录不存在", 404)
    result = annotation_summary(session, annotation)
    evidence = session.get(Evidence, annotation.evidence_id)
    result["source"] = {"width": evidence.width, "height": evidence.height, "sha256": evidence.sha256,
                        "image_url": f"/api/evidence/{evidence.id}/image"}
    result["layout"] = json.loads(annotation.raw_json)["layout"]
    slots = session.scalars(select(AnnotationSlot).where(AnnotationSlot.annotation_id == annotation_id)
                           .order_by(AnnotationSlot.screen_side, AnnotationSlot.slot_index)).all()
    result["slots"] = []
    for slot in slots:
        character = session.get(Character, slot.character_id) if slot.character_id else None
        result["slots"].append({"slot_id": slot.slot_id, "screen_side": slot.screen_side,
            "slot_index": slot.slot_index, "side": slot.side, "pick_index": slot.pick_index,
            "bbox_px": json.loads(slot.bbox_json), "character_id": slot.character_id,
            "character_name": character.name if character else None, "skin": slot.skin, "note": slot.note,
            "annotation_status": slot.annotation_status,
            "crop_url": f"/api/annotations/{annotation_id}/slots/{slot.slot_id}/crop",
            "template_enabled": slot.template_enabled})
    result["original_annotation"] = json.loads(annotation.raw_json)
    return result
