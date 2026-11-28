from __future__ import annotations

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, new_id, now


class Annotation(Base):
    __tablename__ = "annotations"
    __table_args__ = (UniqueConstraint("file_sha256"), UniqueConstraint("evidence_id", "revision"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    case_id: Mapped[str] = mapped_column(String(160))
    file_sha256: Mapped[str] = mapped_column(String(64))
    relative_path: Mapped[str] = mapped_column(Text)
    evidence_id: Mapped[str] = mapped_column(ForeignKey("evidence.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    raw_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(40))
    source_filename: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class AnnotationSlot(Base):
    __tablename__ = "annotation_slots"
    __table_args__ = (UniqueConstraint("annotation_id", "slot_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    annotation_id: Mapped[str] = mapped_column(ForeignKey("annotations.id"), index=True)
    slot_id: Mapped[str] = mapped_column(String(80))
    screen_side: Mapped[str] = mapped_column(String(10))
    slot_index: Mapped[int] = mapped_column(Integer)
    side: Mapped[str | None] = mapped_column(String(20))
    pick_index: Mapped[int | None] = mapped_column(Integer)
    bbox_json: Mapped[str] = mapped_column(Text)
    character_id: Mapped[str | None] = mapped_column(ForeignKey("characters.id"), index=True)
    geometry_confirmed: Mapped[bool]
    annotation_status: Mapped[str] = mapped_column(String(40))
    skin: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    crop_relative_path: Mapped[str] = mapped_column(Text)
    crop_sha256: Mapped[str] = mapped_column(String(64))
    crop_width: Mapped[int] = mapped_column(Integer)
    crop_height: Mapped[int] = mapped_column(Integer)
    template_enabled: Mapped[bool] = mapped_column(default=False)


class RecognitionRun(Base):
    __tablename__ = "recognition_runs"
    __table_args__ = (UniqueConstraint("input_key"), UniqueConstraint("job_id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    reference_annotation_id: Mapped[str] = mapped_column(ForeignKey("annotations.id"))
    evidence_id: Mapped[str] = mapped_column(ForeignKey("evidence.id"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"))
    input_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(30))
    revision: Mapped[int] = mapped_column(Integer, default=0)
    source_filename: Mapped[str] = mapped_column(String(255))
    my_screen_side: Mapped[str | None] = mapped_column(String(10))
    layout_confirmed: Mapped[bool]
    result_json: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    started_at: Mapped[str] = mapped_column(String(40), default=now)
    completed_at: Mapped[str | None] = mapped_column(String(40))


class RecognitionReview(Base):
    __tablename__ = "recognition_reviews"
    __table_args__ = (UniqueConstraint("run_id", "revision"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("recognition_runs.id"), index=True)
    slot_id: Mapped[str] = mapped_column(String(80))
    revision: Mapped[int] = mapped_column(Integer)
    character_id: Mapped[str | None] = mapped_column(ForeignKey("characters.id"))
    outcome: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)
    bbox_reviewed: Mapped[bool]
    created_at: Mapped[str] = mapped_column(String(40), default=now)
