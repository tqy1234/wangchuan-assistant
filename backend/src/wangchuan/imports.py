from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select

from .config import MAX_FILE_BYTES, MAX_FILES, MAX_IMAGE_PIXELS, Settings
from .database import Database
from .models import Evidence, ImportBatch, ImportItem

FORMATS = {"PNG": ("png", "image/png"), "JPEG": ("jpg", "image/jpeg"), "WEBP": ("webp", "image/webp")}


class ImportProblem(ValueError):
    def __init__(self, detail: str, status: int = 422):
        super().__init__(detail)
        self.status = status


@dataclass
class StagedImage:
    path: Path
    filename: str
    sha256: str
    width: int
    height: int
    byte_size: int
    extension: str
    media_type: str


def stage_images(files: list[UploadFile], settings: Settings) -> list[StagedImage]:
    if not 1 <= len(files) <= MAX_FILES:
        raise ImportProblem(f"每批请选择 1—{MAX_FILES} 张图片")
    staged: list[StagedImage] = []
    temporary_paths: list[Path] = []
    try:
        for upload in files:
            filename = (upload.filename or "image").replace("\\", "/").split("/")[-1][:255]
            digest = hashlib.sha256()
            size = 0
            with tempfile.NamedTemporaryFile(dir=settings.data_dir / "staging", delete=False) as out:
                path = Path(out.name)
                temporary_paths.append(path)
                while chunk := upload.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise ImportProblem(f"{filename} 超过单张 20 MiB 限制", 413)
                    digest.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            try:
                with Image.open(path) as image:
                    width, height = image.size
                    format_name = image.format
                    if format_name not in FORMATS or getattr(image, "is_animated", False):
                        raise ImportProblem(f"{filename} 需要是静态 PNG、JPEG 或 WebP 图片")
                    if width * height > MAX_IMAGE_PIXELS:
                        raise ImportProblem(f"{filename} 超过 4000 万像素限制", 413)
                    image.verify()
                with Image.open(path) as decoded:
                    decoded.load()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                raise ImportProblem(f"{filename} 不是可完整解码的图片") from exc
            extension, media_type = FORMATS[format_name]
            staged.append(StagedImage(path, filename, digest.hexdigest(), width, height, size, extension, media_type))
        return staged
    except Exception:
        for path in temporary_paths:
            path.unlink(missing_ok=True)
        raise
    finally:
        for upload in files:
            upload.file.close()


def batch_response(batch: ImportBatch) -> dict:
    return {
        "id": batch.id, "source_kind": batch.source_kind,
        "status": batch.status, "created_at": batch.created_at,
        "items": [{
            "id": item.id, "filename": item.filename,
            "sha256": item.evidence.sha256, "width": item.evidence.width,
            "height": item.evidence.height, "byte_size": item.evidence.byte_size,
            "media_type": item.evidence.media_type,
            "image_url": f"/api/evidence/{item.evidence_id}/image",
            "duplicate": item.duplicate, "review_status": "needs_review",
        } for item in batch.items],
    }


def persist_batch(db: Database, settings: Settings, source_kind: str, images: list[StagedImage]) -> dict:
    try:
        with db.write() as session:
            batch = ImportBatch(source_kind=source_kind)
            session.add(batch)
            session.flush()
            for position, image in enumerate(images):
                evidence = session.scalar(select(Evidence).where(Evidence.sha256 == image.sha256))
                duplicate = evidence is not None
                if evidence is None:
                    relative = Path("evidence") / image.sha256[:2] / f"{image.sha256}.{image.extension}"
                    destination = settings.data_dir / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if destination.exists():
                        if hashlib.sha256(destination.read_bytes()).hexdigest() != image.sha256:
                            raise ImportProblem("证据文件校验失败，请保留文件并检查数据目录", 409)
                    else:
                        image.path.replace(destination)
                    evidence = Evidence(
                        sha256=image.sha256, relative_path=relative.as_posix(),
                        width=image.width, height=image.height, byte_size=image.byte_size,
                        media_type=image.media_type,
                    )
                    session.add(evidence)
                    session.flush()
                else:
                    destination = (settings.data_dir / evidence.relative_path).resolve()
                    if not destination.is_relative_to(settings.data_dir.resolve()):
                        raise ImportProblem("证据路径异常，未继续导入", 409)
                    if not destination.exists():
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        image.path.replace(destination)
                    elif hashlib.sha256(destination.read_bytes()).hexdigest() != image.sha256:
                        raise ImportProblem("已保存的原图校验失败，未覆盖旧文件", 409)
                session.add(ImportItem(
                    batch_id=batch.id, evidence_id=evidence.id, filename=image.filename,
                    position=position, duplicate=duplicate,
                ))
            session.flush()
            session.expire(batch, ["items"])
            result = batch_response(batch)
        return result
    finally:
        for image in images:
            image.path.unlink(missing_ok=True)
