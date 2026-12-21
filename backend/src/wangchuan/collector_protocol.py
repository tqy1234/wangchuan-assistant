"""Version 1 wire format, shared by live reception and offline bundles."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_METADATA_BYTES = 8192
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_FRAMES = 20_000
MAX_ZIP_ENTRIES = MAX_BUNDLE_FRAMES + 2
MAX_BUNDLE_BYTES = 8 * 1024 * 1024 * 1024
MAX_UPLOAD_BYTES = MAX_BUNDLE_BYTES + 32 * 1024 * 1024
Counter = Annotated[StrictInt, Field(ge=0, le=2**63 - 1)]


class ProtocolModel(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    @field_validator('collector_id', 'session_id', 'frame_id', mode='before', check_fields=False)
    @classmethod
    def uuid_string(cls, value):
        if not isinstance(value, str):
            raise ValueError('UUID must be a string')
        return str(UUID(value))

    @field_validator('schema_version', mode='before', check_fields=False)
    @classmethod
    def integer_version(cls, value):
        if type(value) is not int:
            raise ValueError('schema_version must be an integer')
        return value

    @field_validator('session_started_at', 'captured_at', 'ended_at', 'session_ended_at',
                     mode='before', check_fields=False)
    @classmethod
    def aware_iso(cls, value):
        if not isinstance(value, str) or 'T' not in value:
            raise ValueError('timestamp must be an aware ISO8601 string')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError('timezone required')
        try:
            return parsed.astimezone(timezone.utc).isoformat()
        except OverflowError as exc:
            raise ValueError('timestamp outside supported range') from exc


class PairRequest(ProtocolModel):
    code: str = Field(min_length=1, max_length=128)
    collector_id: str
    name: str = Field(min_length=1, max_length=100)

    @field_validator('name')
    @classmethod
    def nonempty_name(cls, value):
        if not value.strip():
            raise ValueError('name is empty')
        return value.strip()


class SessionProtocol(ProtocolModel):
    role_id: str | None = None

    @field_validator('role_id')
    @classmethod
    def opaque_role(cls, value):
        if value is None or str(UUID(value)) != value or UUID(value).version != 4:
            raise ValueError('role_id must be a random UUID')
        return value


class FrameMetadata(SessionProtocol):
    kind: Literal['wangchuan-capture-frame']
    schema_version: Literal[1]
    collector_id: str
    session_id: str
    frame_id: str
    sequence: Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]
    session_started_at: str
    captured_at: str
    elapsed_ms: Counter
    image_sha256: str = Field(pattern=r'^[a-fA-F0-9]{64}$')
    page_hint: Literal['unknown', 'bp', 'versus', 'battle', 'result', 'history']

    @field_validator('image_sha256')
    @classmethod
    def lower_hash(cls, value):
        return value.lower()

    @model_validator(mode='after')
    def chronological(self):
        if datetime.fromisoformat(self.captured_at) < datetime.fromisoformat(self.session_started_at):
            raise ValueError('capture precedes session start')
        return self


class FinishRequest(SessionProtocol):
    collector_id: str
    session_id: str
    expected_frames: Counter
    ended_at: str


class BundleManifest(SessionProtocol):
    kind: Literal['wangchuan-capture-bundle']
    schema_version: Literal[1]
    collector_id: str
    session_id: str
    session_started_at: str
    session_ended_at: str
    frames: list[FrameMetadata] = Field(max_length=MAX_BUNDLE_FRAMES)
    expected_frames: Annotated[StrictInt, Field(ge=0, le=MAX_BUNDLE_FRAMES)]

    @model_validator(mode='after')
    def coherent(self):
        if len(self.frames) != self.expected_frames:
            raise ValueError('frame count mismatch')
        if {f.sequence for f in self.frames} != set(range(1, self.expected_frames + 1)):
            raise ValueError('frame sequences must be 1..N')
        if len({f.frame_id for f in self.frames}) != len(self.frames):
            raise ValueError('duplicate frame id')
        if datetime.fromisoformat(self.session_ended_at) < datetime.fromisoformat(self.session_started_at):
            raise ValueError('end precedes start')
        for frame in self.frames:
            if (frame.collector_id != self.collector_id or frame.session_id != self.session_id
                    or (frame.role_id is not None and frame.role_id != self.role_id)
                    or frame.session_started_at != self.session_started_at
                    or datetime.fromisoformat(frame.captured_at) > datetime.fromisoformat(self.session_ended_at)):
                raise ValueError('frame does not belong to bundle session')
        return self
