from __future__ import annotations

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class CollectorDevice(Base):
    __tablename__ = 'collector_devices'
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[str] = mapped_column(String(40))
    revoked_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class CollectorPairing(Base):
    __tablename__ = 'collector_pairings'
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[str] = mapped_column(String(40))


class CollectorSession(Base):
    __tablename__ = 'collector_sessions'
    __table_args__ = (UniqueConstraint('collector_id', 'remote_session_id'),)
    id: Mapped[str] = mapped_column(ForeignKey('capture_sessions.id'), primary_key=True)
    # Offline bundles need no paired device or device secret.
    collector_id: Mapped[str] = mapped_column(String(36))
    remote_session_id: Mapped[str] = mapped_column(String(36))
    expected_frames: Mapped[int | None] = mapped_column(Integer, nullable=True)
    finish_ended_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class CollectorFrame(Base):
    __tablename__ = 'collector_frames'
    __table_args__ = (UniqueConstraint('session_id', 'remote_frame_id'),
                      UniqueConstraint('session_id', 'sequence'), CheckConstraint('sequence >= 1'))
    id: Mapped[str] = mapped_column(ForeignKey('capture_frames.id'), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey('collector_sessions.id'))
    remote_frame_id: Mapped[str] = mapped_column(String(36))
    sequence: Mapped[int] = mapped_column(Integer)
    metadata_json: Mapped[str] = mapped_column(Text)
