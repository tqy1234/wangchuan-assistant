from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Security, UploadFile
from fastapi.security import APIKeyHeader
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .catalog import import_bundle
from .catalog_api import create_catalog_router
from .workflow_api import create_workflow_router
from .capture import CaptureService
from .capture_api import create_capture_router
from .collector_receive import CollectorReceiver
from .collector_api import create_collector_router
from .receiver_server import ReceiverServer
from .annotation_types import WorkflowProblem
from .config import MAX_REQUEST_BYTES, Settings
from .database import Database
from .imports import ImportProblem, batch_response, persist_batch, stage_images
from .models import Character, Evidence, ImportBatch


def create_app(settings: Settings | None = None, *, capture_adb=None, capture_background=True) -> FastAPI:
    settings = settings or Settings()
    token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.prepare_directories()
        database = Database(settings.database_path)
        capture = None
        receiver_server = None
        try:
            database.migrate()
            app.state.database = database
            capture = CaptureService(database, settings, capture_adb, background=capture_background)
            app.state.capture = capture
            receiver = CollectorReceiver(database, settings)
            receiver.profiles = capture.profiles
            app.state.collector_receiver = receiver
            app.state.receiver_server = None
            if settings.receiver_host:
                receiver_server = ReceiverServer(receiver, settings.receiver_host, settings.receiver_port)
                receiver_server.start()
                app.state.receiver_server = receiver_server
            yield
        finally:
            if receiver_server is not None:
                receiver_server.close()
            if capture is not None:
                capture.close()
            database.close()

    app = FastAPI(title="忘川 BP 助手本地服务", version=__version__, lifespan=lifespan)
    write_auth = [Security(APIKeyHeader(name="X-Session-Token", auto_error=False))]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(WorkflowProblem)
    async def workflow_error(_request: Request, exc: WorkflowProblem):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin not in settings.allowed_origins:
            return JSONResponse({"detail": "请求来源未获允许"}, status_code=403)
        if request.method in {"POST", "PATCH", "PUT", "DELETE"}:
            supplied = request.headers.get("x-session-token", "")
            if not secrets.compare_digest(supplied.encode("utf-8"), token.encode("ascii")):
                return JSONResponse({"detail": "本地会话已变化，请刷新页面后重试"}, status_code=403)
        if request.method == "POST" and request.url.path.rstrip("/") in {"/api/imports", "/api/annotations/import", "/api/recognition/runs"}:
            length = request.headers.get("content-length")
            if length is None:
                return JSONResponse({"detail": "图片上传需要 Content-Length"}, status_code=411)
            try:
                size = int(length)
            except ValueError:
                return JSONResponse({"detail": "上传长度无效"}, status_code=400)
            if size < 0 or size > MAX_REQUEST_BYTES:
                return JSONResponse({"detail": "整批上传不可超过 100 MiB"}, status_code=413)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/session")
    def session_info():
        return {"token": token}

    @app.get("/api/health")
    def health(request: Request):
        with request.app.state.database.read() as session:
            counts = {name: session.scalar(select(func.count()).select_from(model))
                      for name, model in (("characters", Character), ("evidence", Evidence), ("imports", ImportBatch))}
        return {"status": "ok", "version": __version__, "counts": counts, "capabilities": {
            "catalog": True, "image_import": True, "ocr": False, "mumu_capture": True,
            "capture_requires_local_adb": True, "automatic_match_confirmation": False,
            "collector_receive": True, "collector_bundle_import": True,
            "annotation_import": True, "bp_candidate_retrieval": True, "recognition_review": True,
        }}

    @app.get("/api/characters")
    def characters(request: Request, q: str = Query("", max_length=80), limit: int = Query(40, ge=1, le=200)):
        condition = Character.name.contains(q.strip(), autoescape=True)
        with request.app.state.database.read() as session:
            total = session.scalar(select(func.count()).select_from(Character).where(condition))
            rows = session.scalars(select(Character).where(condition).order_by(Character.name).limit(limit)).all()
            return {"items": [{"id": row.id, "name": row.name, "source_name": row.source_name,
                               "source_id": row.source_id, "verification_status": row.verification_status}
                              for row in rows], "total": total}

    @app.post("/api/catalog/import-default", dependencies=write_auth)
    def import_default(request: Request):
        try:
            return import_bundle(request.app.state.database, settings.catalog_bundle)
        except FileNotFoundError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, "来源种子包格式不正确或存在冲突，未覆盖目录") from exc

    @app.post("/api/imports", status_code=201, dependencies=write_auth)
    def create_import(request: Request, files: list[UploadFile] = File(...),
                      source_kind: Literal["manual", "phone", "mumu"] = Form("manual")):
        try:
            images = stage_images(files, settings)
            return persist_batch(request.app.state.database, settings, source_kind, images)
        except ImportProblem as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.get("/api/imports")
    def list_imports(request: Request, limit: int = Query(50, ge=1, le=200)):
        with request.app.state.database.read() as session:
            batches = session.scalars(select(ImportBatch).order_by(
                ImportBatch.created_at.desc(), ImportBatch.id.desc()
            ).limit(limit)).all()
            return {"items": [batch_response(batch) for batch in batches]}

    @app.get("/api/imports/{batch_id}")
    def get_import(batch_id: str, request: Request):
        with request.app.state.database.read() as session:
            batch = session.get(ImportBatch, batch_id)
            if batch is None:
                raise HTTPException(404, "导入批次不存在")
            return batch_response(batch)

    @app.get("/api/evidence/{evidence_id}/image")
    def get_image(evidence_id: str, request: Request):
        with request.app.state.database.read() as session:
            evidence = session.get(Evidence, evidence_id)
            if evidence is None:
                raise HTTPException(404, "原图记录不存在")
            path = (settings.data_dir / evidence.relative_path).resolve()
            if not path.is_relative_to(settings.data_dir.resolve()):
                raise HTTPException(409, "原图引用异常")
            if not path.is_file():
                raise HTTPException(409, "原图文件缺失，请检查数据目录或恢复备份")
            return FileResponse(path, media_type=evidence.media_type)

    app.include_router(create_catalog_router(settings.data_dir))
    app.include_router(create_workflow_router(settings, write_auth))
    app.include_router(create_capture_router(write_auth))
    app.include_router(create_collector_router(settings, write_auth))

    if settings.frontend_dist.is_dir():
        app.mount("/", StaticFiles(directory=settings.frontend_dist, html=True), name="frontend")
    else:
        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def frontend_not_built():
            return HTMLResponse(
                '<html lang="zh-CN"><meta charset="utf-8"><title>忘川 BP 助手</title>'
                '<h1>本地服务已启动</h1><p>网页尚未构建。请按项目 README 启动前端开发服务，'
                '或运行本机启动脚本完成构建。</p><p><a href="/docs">查看 API 文档</a></p></html>',
                status_code=503,
            )
    return app


app = create_app()
