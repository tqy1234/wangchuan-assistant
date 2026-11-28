from __future__ import annotations

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, new_id, now


class CaptureSession(Base):
    __tablename__ = 'capture_sessions'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(30), default='running')
    device_id: Mapped[str] = mapped_column(String(100))
    started_at: Mapped[str] = mapped_column(String(40), default=now)
    ended_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    data_json: Mapped[str] = mapped_column(Text)


class CaptureGroup(Base):
    __tablename__ = 'capture_groups'
    __table_args__ = (UniqueConstraint('session_id', 'position'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey('capture_sessions.id'), index=True)
    position: Mapped[int] = mapped_column(Integer)
    data_json: Mapped[str] = mapped_column(Text)


class CaptureFrame(Base):
    __tablename__ = 'capture_frames'
    __table_args__ = (UniqueConstraint('session_id', 'position'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey('capture_sessions.id'), index=True)
    group_id: Mapped[str] = mapped_column(ForeignKey('capture_groups.id'), index=True)
    evidence_id: Mapped[str] = mapped_column(ForeignKey('evidence.id'), index=True)
    position: Mapped[int] = mapped_column(Integer)
    captured_at: Mapped[str] = mapped_column(String(40))
    data_json: Mapped[str] = mapped_column(Text)
