from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select

from .catalog_models import CatalogSourceSnapshot, CharacterDetail, VisualAsset
from .models import Character


def create_catalog_router(data_dir: Path) -> APIRouter:
    router = APIRouter()

    @router.get("/api/characters/{character_id}")
    def character_detail(character_id: str, request: Request):
        with request.app.state.database.read() as session:
            character = session.get(Character, character_id)
            if character is None:
                raise HTTPException(404, "名士不存在")
            details = session.scalars(select(CharacterDetail).where(
                CharacterDetail.character_id == character_id)).all()
            snapshots = []
            for detail in details:
                source = session.get(CatalogSourceSnapshot, detail.source_snapshot_id)
                snapshots.append({"id": detail.id, "verification_status": detail.verification_status,
                                  "source_url": source.source_url, "source_sha256": source.sha256,
                                  "source_acquired_at": source.acquired_at, "data": json.loads(detail.raw_json)})
            assets = session.scalars(select(VisualAsset).where(VisualAsset.character_id == character_id)
                                     .order_by(VisualAsset.asset_kind, VisualAsset.source_url)).all()
            return {"id": character.id, "name": character.name, "details": snapshots,
                    "assets": [{"id": asset.id, "kind": asset.asset_kind, "skin_name": asset.skin_name,
                                "source_url": asset.source_url, "status": asset.status,
                                "verification_status": asset.verification_status, "width": asset.width,
                                "height": asset.height, "sha256": asset.sha256,
                                "image_url": f"/api/catalog/assets/{asset.id}/image" if asset.status == "downloaded" else None,
                                "error": asset.error} for asset in assets]}

    @router.get("/api/catalog/coverage")
    def coverage(request: Request):
        with request.app.state.database.read() as session:
            source_count = len(session.scalars(select(CatalogSourceSnapshot.id)).all())
            detail_count = len(session.scalars(select(CharacterDetail.id)).all())
            assets = session.scalars(select(VisualAsset)).all()
            return {"source_snapshots": source_count, "character_detail_snapshots": detail_count,
                    "assets_planned": len(assets), "assets_downloaded": sum(a.status == "downloaded" for a in assets),
                    "assets_decoded": sum(a.status == "downloaded" and a.verification_status == "decoded" for a in assets),
                    "assets_failed": sum(a.status == "failed" for a in assets),
                    "mechanics_verification": "source_only", "bp_templates_enabled": False}

    @router.get("/api/catalog/assets/{asset_id}/image")
    def asset_image(asset_id: str, request: Request):
        with request.app.state.database.read() as session:
            asset = session.get(VisualAsset, asset_id)
            if asset is None:
                raise HTTPException(404, "素材不存在")
            if asset.status != "downloaded" or not asset.relative_path:
                raise HTTPException(409, "素材尚未下载完成")
            path = (data_dir / asset.relative_path).resolve()
            if not path.is_relative_to(data_dir.resolve()) or not path.is_file():
                raise HTTPException(409, "素材文件缺失或引用异常")
            return FileResponse(path, media_type=asset.media_type)

    return router
