from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .database import Database
from .models import Character
from .catalog_models import CharacterSourceMapping

SOURCE_URL = "https://wcbk.top/api/jinge/wiki/public/mingshi-index.json"
SOURCE_SHA256 = "ef025a04c46387b0d0fd49bea1a30f610757eb4b969e51ad774c15f9e2258b5c"


class CatalogSource(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    url: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    acquired_at: str


class CatalogEntry(BaseModel):
    source_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=80)


class CatalogBundle(BaseModel):
    schema_version: int
    source: CatalogSource
    items: list[CatalogEntry] = Field(min_length=1, max_length=10000)


def prepare_bundle(source: Path, destination: Path) -> int:
    if source.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("来源索引超过允许大小")
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError("来源文件与已审计快照哈希不符，未生成种子包")
    rows = json.loads(raw)
    entries = [CatalogEntry(source_id=str(row["id"]), name=row["name"]) for row in rows]
    if len(entries) != 146 or len({e.source_id for e in entries}) != len(entries):
        raise ValueError("来源记录数量或 ID 唯一性与审计不符")
    bundle = CatalogBundle(schema_version=1, source=CatalogSource(
        name="wcbk.top", url=SOURCE_URL, sha256=SOURCE_SHA256, acquired_at="2026-11-26"
    ), items=entries)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
    temporary.replace(destination)
    return len(entries)


def import_bundle(db: Database, path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError("未准备名士来源种子包，请先运行启动脚本或 wangchuan seed")
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("名士来源种子包超过允许大小")
    bundle = CatalogBundle.model_validate_json(path.read_text(encoding="utf-8"))
    if bundle.schema_version != 1:
        raise ValueError("不支持的名士种子包格式版本")
    if len({e.source_id for e in bundle.items}) != len(bundle.items):
        raise ValueError("名士种子包包含重复来源 ID")
    created = existing = 0
    with db.write() as session:
        for entry in bundle.items:
            found = session.scalar(select(Character).where(
                Character.source_name == bundle.source.name,
                Character.source_id == entry.source_id,
            ))
            if found is not None:
                if found.source_sha256 != bundle.source.sha256:
                    raise ValueError("新旧来源快照冲突，需要另行核对，未覆盖原目录")
                existing += 1
                continue
            character_id = str(uuid5(NAMESPACE_URL, f"{bundle.source.url}#{entry.source_id}"))
            session.add(Character(
                id=character_id,
                name=entry.name, source_name=bundle.source.name,
                source_id=entry.source_id, source_url=bundle.source.url,
                source_sha256=bundle.source.sha256, verification_status="source_only",
            ))
            session.flush()
            session.add(CharacterSourceMapping(
                id=character_id, character_id=character_id,
                source_name=bundle.source.name, source_id=entry.source_id,
            ))
            created += 1
        session.flush()
        total = session.scalar(select(func.count()).select_from(Character))
    return {"created": created, "existing": existing, "total": total, "source": bundle.source.name}
