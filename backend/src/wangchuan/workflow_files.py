from __future__ import annotations

import hashlib
import io
import os
import tempfile
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from .annotation_types import WorkflowProblem
from .config import Settings
from .imports import StagedImage
from .models import Evidence


def checked_path(settings: Settings, relative: str, expected_sha256: str | None = None) -> Path:
    path = (settings.data_dir / relative).resolve()
    if not path.is_relative_to(settings.data_dir.resolve()) or not path.is_file():
        raise WorkflowProblem("证据或裁剪文件缺失，请检查数据目录", 409)
    if expected_sha256 and hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
        raise WorkflowProblem("裁剪文件哈希不一致，未使用已改变的素材", 409)
    return path


def immutable_file(settings: Settings, directory: str, raw: bytes, suffix: str) -> tuple[str, str]:
    digest = hashlib.sha256(raw).hexdigest()
    relative = Path(directory) / digest[:2] / (digest + suffix)
    destination = settings.data_dir / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise WorkflowProblem("已有不可变文件哈希异常，未覆盖原件", 409)
    else:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                temporary = Path(output.name)
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(destination)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
    return relative.as_posix(), digest


def retain_evidence(session, settings: Settings, image: StagedImage) -> Evidence:
    evidence = session.scalar(select(Evidence).where(Evidence.sha256 == image.sha256))
    relative, digest = immutable_file(settings, "evidence", image.path.read_bytes(), "." + image.extension)
    if digest != image.sha256:
        raise WorkflowProblem("原图在处理期间发生变化", 409)
    if evidence is None:
        evidence = Evidence(sha256=digest, relative_path=relative, width=image.width, height=image.height,
                            byte_size=image.byte_size, media_type=image.media_type)
        session.add(evidence)
        session.flush()
    elif (evidence.width, evidence.height, evidence.byte_size) != (image.width, image.height, image.byte_size):
        raise WorkflowProblem("原图元数据与已有记录不一致", 409)
    return evidence


def save_crop(settings: Settings, image: Image.Image, box: tuple | list) -> dict:
    crop = image.crop(tuple(box)).convert("RGB")
    output = io.BytesIO()
    crop.save(output, format="PNG")
    relative, digest = immutable_file(settings, "assets/bp-crops", output.getvalue(), ".png")
    return {"relative_path": relative, "sha256": digest, "width": crop.width, "height": crop.height}
