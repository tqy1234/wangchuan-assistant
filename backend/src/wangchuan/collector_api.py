from __future__ import annotations

import json
import tempfile
from pathlib import Path

from fastapi import APIRouter, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from .annotation_types import WorkflowProblem
from .collector_protocol import (MAX_IMAGE_BYTES, MAX_METADATA_BYTES, MAX_UPLOAD_BYTES, PairRequest)


def _bearer(authorization):
    if not isinstance(authorization, str):
        raise WorkflowProblem('需要采集器 Bearer 凭据', 401)
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != 'bearer':
        raise WorkflowProblem('需要采集器 Bearer 凭据', 401)
    return parts[1]


class _BodyTooLarge(Exception):
    pass


class _ReceiverBoundary:
    """Bound multipart streaming before its spooled files can consume unbounded disk."""
    def __init__(self, app, receiver):
        self.app, self.receiver = app, receiver

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope['headers'])
        path = scope['path']
        limit = MAX_IMAGE_BYTES + 128 * 1024 if path == '/v1/frames' else MAX_METADATA_BYTES
        try:
            content_length = headers.get(b'content-length')
            if content_length is not None:
                try:
                    size = int(content_length)
                except ValueError:
                    raise WorkflowProblem('Content-Length 无效', 400)
                if size < 0:
                    raise WorkflowProblem('Content-Length 无效', 400)
                if size > limit:
                    raise WorkflowProblem('请求体过大', 413)
            if scope['method'] == 'POST' and path in ('/v1/frames', '/v1/sessions/finish'):
                token = _bearer(headers.get(b'authorization', b'').decode('latin-1'))
                await run_in_threadpool(self.receiver._authorize, token)
        except WorkflowProblem as exc:
            return await JSONResponse({'detail': str(exc)}, status_code=exc.status)(scope, receive, send)
        consumed, exceeded = 0, False

        async def bounded_receive():
            nonlocal consumed, exceeded
            message = await receive()
            if message['type'] == 'http.request':
                consumed += len(message.get('body', b''))
                if consumed > limit:
                    exceeded = True
                    raise _BodyTooLarge()
            return message

        async def bounded_send(message):
            if not exceeded:
                await send(message)

        try:
            await self.app(scope, bounded_receive, bounded_send)
        except _BodyTooLarge:
            pass
        if exceeded:
            await JSONResponse({'detail': '请求体过大'}, status_code=413)(scope, receive, send)


def create_receiver_app(receiver) -> FastAPI:
    app = FastAPI(title='Wangchuan collector receiver', docs_url=None, redoc_url=None, openapi_url=None)
    app.state.collector_receiver = receiver
    app.add_middleware(_ReceiverBoundary, receiver=receiver)

    @app.exception_handler(WorkflowProblem)
    async def problem(_request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=exc.status)

    @app.post('/v1/pair')
    def pair(request: Request, body: PairRequest):
        source = request.client.host if request.client else None
        return request.app.state.collector_receiver.pair(body.code, body.collector_id, body.name, source=source)

    @app.post('/v1/frames')
    def frame(request: Request, metadata: str = Form(...), image: UploadFile = File(...),
              authorization: str | None = Header(default=None)):
        try:
            if len(metadata.encode('utf-8')) > MAX_METADATA_BYTES:
                raise WorkflowProblem('metadata 过大', 413)
            try:
                value = json.loads(metadata)
            except (ValueError, RecursionError) as exc:
                raise WorkflowProblem('metadata 不是有效 JSON') from exc
            raw = image.file.read(MAX_IMAGE_BYTES + 1)
            return request.app.state.collector_receiver.receive(_bearer(authorization), value, raw)
        finally:
            image.file.close()

    @app.post('/v1/sessions/finish')
    def finish(request: Request, body: dict, authorization: str | None = Header(default=None)):
        return request.app.state.collector_receiver.finish(_bearer(authorization), body)

    return app


class PairingRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(default='采集器', min_length=1, max_length=100)


def create_collector_router(settings, write_auth) -> APIRouter:
    # Reads also carry local main-site authentication; never expose hashes or secrets.
    router = APIRouter(prefix='/api/collectors', tags=['collectors'], dependencies=write_auth)

    @router.get('/status')
    def status(request: Request):
        server = getattr(request.app.state, 'receiver_server', None)
        return server.status() if server else {'enabled': False, 'running': False, 'host': None, 'port': settings.receiver_port}

    @router.post('/pairings')
    def pairing(request: Request, body: PairingRequest | None = None):
        return request.app.state.collector_receiver.create_pairing(body.name if body else '采集器')

    @router.get('')
    def devices(request: Request):
        return {'items': request.app.state.collector_receiver.list_devices()}

    @router.post('/{collector_id}/revoke')
    def revoke(request: Request, collector_id: str):
        return request.app.state.collector_receiver.revoke(collector_id)

    @router.post('/import')
    def import_bundle(request: Request, file: UploadFile = File(...)):
        temporary = None
        try:
            receiver = request.app.state.collector_receiver
            directory = receiver.safe_directory('staging')
            total = 0
            with tempfile.NamedTemporaryFile(dir=directory, suffix='.zip', delete=False) as output:
                temporary = Path(output.name)
                while chunk := file.file.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise WorkflowProblem('离线包超过容量限制', 413)
                    output.write(chunk)
            return receiver.import_bundle(temporary)
        finally:
            file.file.close()
            if temporary:
                temporary.unlink(missing_ok=True)

    return router
