"""Collector-only persistence; raw images and browsing use the existing tables."""
COLLECTOR_DDL = (
    """CREATE TABLE collector_devices (
        id VARCHAR(36) NOT NULL PRIMARY KEY, name VARCHAR(100) NOT NULL,
        token_hash VARCHAR(64) NOT NULL, created_at VARCHAR(40) NOT NULL,
        revoked_at VARCHAR(40), UNIQUE(token_hash))""",
    """CREATE TABLE collector_pairings (
        code_hash VARCHAR(64) NOT NULL PRIMARY KEY, name VARCHAR(100) NOT NULL,
        expires_at VARCHAR(40) NOT NULL)""",
    """CREATE TABLE collector_sessions (
        id VARCHAR(36) NOT NULL PRIMARY KEY REFERENCES capture_sessions(id),
        collector_id VARCHAR(36) NOT NULL, remote_session_id VARCHAR(36) NOT NULL,
        expected_frames INTEGER, finish_ended_at VARCHAR(40),
        UNIQUE(collector_id, remote_session_id))""",
    """CREATE TABLE collector_frames (
        id VARCHAR(36) NOT NULL PRIMARY KEY REFERENCES capture_frames(id),
        session_id VARCHAR(36) NOT NULL REFERENCES collector_sessions(id),
        remote_frame_id VARCHAR(36) NOT NULL, sequence INTEGER NOT NULL CHECK(sequence >= 1),
        metadata_json TEXT NOT NULL,
        UNIQUE(session_id, remote_frame_id), UNIQUE(session_id, sequence))""",
)
COLLECTOR_TABLES = ('collector_frames', 'collector_sessions', 'collector_pairings', 'collector_devices')
