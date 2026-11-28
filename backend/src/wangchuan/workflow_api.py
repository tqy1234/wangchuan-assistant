from __future__ import annotations

import json
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select

from .annotation_models import Annotation, AnnotationSlot, RecognitionRun
from .annotation_types import WorkflowProblem
from .annotations import annotation_detail, annotation_summary, import_annotation
from .config import Settings
from .imports import ImportProblem, stage_images
from .recognition import start_recognition
from .recognition_reviews import ReviewSubmission, save_review
from .recognition_view import export_run_annotation, run_detail
from .workflow_files import checked_path


def staged_image(upload: UploadFile, settings: Settings):
    try:
        return stage_images([upload], settings)[0]
    except ImportProblem as exc:
        raise WorkflowProblem(str(exc), exc.status) from exc


def create_workflow_router(settings: Settings, write_auth: list) -> APIRouter:
    router = APIRouter()

    @router.post("/api/annotations/import", status_code=201, dependencies=write_auth)
    def upload_annotation(request: Request, annotation: UploadFile = File(...), image: UploadFile = File(...)):
        staged = None
        try:
            raw = annotation.file.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise WorkflowProblem("标注 JSON 不可超过 4 MiB", 413)
            staged = staged_image(image, settings)
            return import_annotation(request.app.state.database, settings, raw, staged)
        finally:
            annotation.file.close()
            image.file.close()
            if staged:
                staged.path.unlink(missing_ok=True)

    @router.get("/api/annotations")
    def list_annotations(request: Request):
        with request.app.state.database.read() as session:
            rows = session.scalars(select(Annotation).order_by(Annotation.created_at.desc(), Annotation.id.desc()).limit(100)).all()
            return {"items": [annotation_summary(session, row) for row in rows]}

    @router.get("/api/annotations/{annotation_id}")
    def get_annotation(annotation_id: str, request: Request):
        with request.app.state.database.read() as session:
            return annotation_detail(session, annotation_id)

    @router.get("/api/annotations/{annotation_id}/slots/{slot_id}/crop")
    def get_reference_crop(annotation_id: str, slot_id: str, request: Request):
        with request.app.state.database.read() as session:
            slot = session.scalar(select(AnnotationSlot).where(AnnotationSlot.annotation_id == annotation_id, AnnotationSlot.slot_id == slot_id))
            if slot is None:
                raise WorkflowProblem("标注槽位不存在", 404)
            return FileResponse(checked_path(settings, slot.crop_relative_path, slot.crop_sha256), media_type="image/png")

    @router.post("/api/recognition/runs", status_code=201, dependencies=write_auth)
    def create_run(request: Request, image: UploadFile = File(...), reference_annotation_id: str = Form(...),
                   layout_confirmed: bool = Form(False), my_screen_side: str = Form("")):
        staged = None
        try:
            staged = staged_image(image, settings)
            return start_recognition(request.app.state.database, settings, staged, reference_annotation_id,
                                     layout_confirmed, my_screen_side or None)
        finally:
            image.file.close()
            if staged:
                staged.path.unlink(missing_ok=True)

    @router.get("/api/recognition/runs")
    def list_runs(request: Request):
        with request.app.state.database.read() as session:
            rows = session.scalars(select(RecognitionRun).order_by(RecognitionRun.created_at.desc(), RecognitionRun.id.desc()).limit(50)).all()
            return {"items": [run_detail(session, row.id) for row in rows]}

    @router.get("/api/recognition/runs/{run_id}")
    def get_run(run_id: str, request: Request):
        with request.app.state.database.read() as session:
            return run_detail(session, run_id)

    @router.post("/api/recognition/runs/{run_id}/reviews", dependencies=write_auth)
    def review_run(run_id: str, submission: ReviewSubmission, request: Request):
        return save_review(request.app.state.database, run_id, submission)

    @router.get("/api/recognition/runs/{run_id}/annotation")
    def export_annotation(run_id: str, request: Request):
        with request.app.state.database.read() as session:
            return export_run_annotation(session, run_id)

    @router.get("/api/recognition/runs/{run_id}/slots/{slot_id}/crop")
    def get_target_crop(run_id: str, slot_id: str, request: Request):
        with request.app.state.database.read() as session:
            run = session.get(RecognitionRun, run_id)
            if run is None or not run.result_json:
                raise WorkflowProblem("候选裁剪尚未生成", 404)
            slot = next((row for row in json.loads(run.result_json)["slots"] if row["slot_id"] == slot_id), None)
            if slot is None:
                raise WorkflowProblem("槽位不存在", 404)
            return FileResponse(checked_path(settings, slot["crop_relative_path"], slot["crop_sha256"]), media_type="image/png")

    return router
