"""Shared SQLite DDL for durable capture observations, not confirmed matches."""
CAPTURE_DDL = (
    """CREATE TABLE capture_sessions (
        id VARCHAR(36) NOT NULL PRIMARY KEY, status VARCHAR(30) NOT NULL,
        device_id VARCHAR(100) NOT NULL, started_at VARCHAR(40) NOT NULL,
        ended_at VARCHAR(40), data_json TEXT NOT NULL)""",
    """CREATE TABLE capture_groups (
        id VARCHAR(36) NOT NULL PRIMARY KEY,
        session_id VARCHAR(36) NOT NULL REFERENCES capture_sessions(id),
        position INTEGER NOT NULL, data_json TEXT NOT NULL,
        UNIQUE(session_id, position))""",
    "CREATE INDEX ix_capture_groups_session_id ON capture_groups(session_id)",
    """CREATE TABLE capture_frames (
        id VARCHAR(36) NOT NULL PRIMARY KEY,
        session_id VARCHAR(36) NOT NULL REFERENCES capture_sessions(id),
        group_id VARCHAR(36) NOT NULL REFERENCES capture_groups(id),
        evidence_id VARCHAR(36) NOT NULL REFERENCES evidence(id),
        position INTEGER NOT NULL, captured_at VARCHAR(40) NOT NULL,
        data_json TEXT NOT NULL, UNIQUE(session_id, position))""",
    "CREATE INDEX ix_capture_frames_session_id ON capture_frames(session_id)",
    "CREATE INDEX ix_capture_frames_group_id ON capture_frames(group_id)",
    "CREATE INDEX ix_capture_frames_evidence_id ON capture_frames(evidence_id)",
)
CAPTURE_TABLES = ('capture_frames', 'capture_groups', 'capture_sessions')
