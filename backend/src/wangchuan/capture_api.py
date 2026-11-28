from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .capture import CaptureOptions


class StartCapture(CaptureOptions):
    device_id: str = Field(min_length=1, max_length=100)


class CalibratePage(BaseModel):
    model_config = ConfigDict(extra='forbid')
    device_id: str = Field(min_length=1, max_length=100)
    page_type: Literal['bp', 'versus', 'result', 'history', 'battle']


def create_capture_router(write_auth: list) -> APIRouter:
    router = APIRouter(prefix='/api/capture', tags=['capture'])

    @router.post('/discover', dependencies=write_auth)
    def discover(request: Request):
        return request.app.state.capture.discover()

    @router.post('/profiles', dependencies=write_auth)
    def calibrate(request: Request, body: CalibratePage):
        return request.app.state.capture.calibrate(body.device_id, body.page_type)

    @router.get('/sessions')
    def sessions(request: Request):
        return {'items': request.app.state.capture.list_sessions()}

    @router.post('/sessions', dependencies=write_auth, status_code=201)
    def start(request: Request, body: StartCapture):
        options = CaptureOptions.model_validate(body.model_dump(exclude={'device_id'}))
        return request.app.state.capture.start(body.device_id, options)

    @router.get('/sessions/{session_id}')
    def detail(request: Request, session_id: str):
        return request.app.state.capture.detail(session_id)

    @router.post('/sessions/{session_id}/stop', dependencies=write_auth)
    def stop(request: Request, session_id: str):
        return request.app.state.capture.stop(session_id)

    @router.get('/sessions/{session_id}/frames/{frame_id}/image')
    def image(request: Request, session_id: str, frame_id: str):
        return FileResponse(request.app.state.capture.image_path(session_id, frame_id), media_type='image/png')

    @router.get('/sessions/{session_id}/manifest')
    def manifest(request: Request, session_id: str):
        # Snapshot is assembled read-only from SQLite; durable folder exports are written on stop.
        value = request.app.state.capture.detail(session_id, all_frames=True)
        value.update(kind='mumu-capture-session', schema_version=1,
                     match_confirmation='unreviewed', path_base='data_dir', images_are_original=True)
        safe_id = value['session']['id']
        return JSONResponse(value, headers={'Content-Disposition': f'attachment; filename="capture-{safe_id}.json"'})

    return router
