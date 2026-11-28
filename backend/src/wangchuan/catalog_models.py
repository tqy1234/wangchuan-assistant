from __future__ import annotations

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class CatalogSourceSnapshot(Base):
    __tablename__ = "catalog_sources"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    source_url: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    relative_path: Mapped[str] = mapped_column(Text)
    acquired_at: Mapped[str | None] = mapped_column(String(40))
    imported_at: Mapped[str] = mapped_column(String(40))


class CharacterSourceMapping(Base):
    __tablename__ = "character_source_mappings"
    __table_args__ = (UniqueConstraint("source_name", "source_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    source_name: Mapped[str] = mapped_column(String(80))
    source_id: Mapped[str] = mapped_column(String(80))


class CharacterDetail(Base):
    __tablename__ = "character_details"
    __table_args__ = (UniqueConstraint("character_id", "source_snapshot_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    source_snapshot_id: Mapped[str] = mapped_column(ForeignKey("catalog_sources.id"))
    rarity: Mapped[str | None] = mapped_column(String(40))
    role: Mapped[str | None] = mapped_column(String(80))
    dynasty: Mapped[str | None] = mapped_column(String(80))
    panel_json: Mapped[str] = mapped_column(Text)
    release_date: Mapped[str | None] = mapped_column(String(40))
    skill_updated_on: Mapped[str | None] = mapped_column(String(40))
    raw_json: Mapped[str] = mapped_column(Text)
    verification_status: Mapped[str] = mapped_column(String(40))


class CharacterSkill(Base):
    __tablename__ = "character_skills"
    __table_args__ = (UniqueConstraint("detail_id", "position"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    detail_id: Mapped[str] = mapped_column(ForeignKey("character_details.id"))
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str | None] = mapped_column(String(80))
    raw_json: Mapped[str] = mapped_column(Text)


class CatalogItem(Base):
    __tablename__ = "catalog_items"
    __table_args__ = (UniqueConstraint("kind", "source_id", "source_snapshot_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[str] = mapped_column(String(80))
    source_snapshot_id: Mapped[str] = mapped_column(ForeignKey("catalog_sources.id"))
    name: Mapped[str] = mapped_column(String(160))
    raw_json: Mapped[str] = mapped_column(Text)
    verification_status: Mapped[str] = mapped_column(String(40))


class VisualAsset(Base):
    __tablename__ = "visual_assets"
    __table_args__ = (UniqueConstraint("character_id", "source_url"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    character_id: Mapped[str] = mapped_column(ForeignKey("characters.id"), index=True)
    source_snapshot_id: Mapped[str] = mapped_column(ForeignKey("catalog_sources.id"))
    source_url: Mapped[str] = mapped_column(Text)
    asset_kind: Mapped[str] = mapped_column(String(40))
    skin_name: Mapped[str | None] = mapped_column(String(160))
    page_type: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(40))
    relative_path: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(String(64))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    byte_size: Mapped[int | None] = mapped_column(Integer)
    media_type: Mapped[str | None] = mapped_column(String(40))
    fetched_at: Mapped[str | None] = mapped_column(String(40))
    error: Mapped[str | None] = mapped_column(Text)
    verification_status: Mapped[str] = mapped_column(String(40))
