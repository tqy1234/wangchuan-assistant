"""Bootstrap the versioned schema without pip; preserve existing records."""
from __future__ import annotations

import sqlite3

from .catalog_schema import CATALOG_DDL
from .annotation_schema import ANNOTATION_DDL
from .capture_schema import CAPTURE_DDL
from .collector_schema import COLLECTOR_DDL

FOUNDATION_DDL = (
    """CREATE TABLE characters (id VARCHAR(36) NOT NULL PRIMARY KEY, name VARCHAR(80) NOT NULL,
        source_name VARCHAR(80) NOT NULL, source_id VARCHAR(80) NOT NULL, source_url TEXT NOT NULL,
        source_sha256 VARCHAR(64) NOT NULL, verification_status VARCHAR(40) NOT NULL,
        UNIQUE(source_name, source_id))""",
    "CREATE INDEX ix_characters_name ON characters(name)",
    """CREATE TABLE evidence (id VARCHAR(36) NOT NULL PRIMARY KEY, sha256 VARCHAR(64) NOT NULL,
        relative_path TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
        byte_size INTEGER NOT NULL, media_type VARCHAR(40) NOT NULL, created_at VARCHAR(40) NOT NULL,
        UNIQUE(sha256))""" ,
    """CREATE TABLE import_batches (id VARCHAR(36) NOT NULL PRIMARY KEY, source_kind VARCHAR(20) NOT NULL,
        status VARCHAR(30) NOT NULL, created_at VARCHAR(40) NOT NULL)""",
    """CREATE TABLE import_items (id VARCHAR(36) NOT NULL PRIMARY KEY,
        batch_id VARCHAR(36) NOT NULL REFERENCES import_batches(id),
        evidence_id VARCHAR(36) NOT NULL REFERENCES evidence(id), filename VARCHAR(255) NOT NULL,
        position INTEGER NOT NULL, duplicate BOOLEAN NOT NULL, UNIQUE(batch_id, position))""",
    "CREATE INDEX ix_import_items_batch_id ON import_items(batch_id)",
    "CREATE INDEX ix_import_items_evidence_id ON import_items(evidence_id)",
    """CREATE TABLE jobs (id VARCHAR(36) NOT NULL PRIMARY KEY,
        evidence_id VARCHAR(36) NOT NULL REFERENCES evidence(id), kind VARCHAR(40) NOT NULL,
        status VARCHAR(30) NOT NULL, idempotency_key VARCHAR(200) NOT NULL,
        input_version VARCHAR(80) NOT NULL, attempts INTEGER NOT NULL, error TEXT,
        created_at VARCHAR(40) NOT NULL, UNIQUE(idempotency_key))""" ,
)


def ensure_schema(connection: sqlite3.Connection) -> None:
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "alembic_version" not in tables and tables:
        raise ValueError("数据库已有未受迁移管理的表；未修改，请选择本项目数据库或新的数据目录")
    connection.execute("BEGIN IMMEDIATE")
    try:
        if "alembic_version" not in tables:
            for sql in FOUNDATION_DDL:
                connection.execute(sql)
            connection.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
            connection.execute("INSERT INTO alembic_version VALUES ('0001')")
        revisions = [row[0] for row in connection.execute("SELECT version_num FROM alembic_version")]
        if revisions == ["0001"]:
            for sql in CATALOG_DDL:
                connection.execute(sql)
            connection.execute("UPDATE alembic_version SET version_num='0002'")
            revisions = ["0002"]
        if revisions == ["0002"]:
            for sql in ANNOTATION_DDL:
                connection.execute(sql)
            connection.execute("UPDATE alembic_version SET version_num='0003'")
            revisions = ["0003"]
        if revisions == ["0003"]:
            for sql in CAPTURE_DDL:
                connection.execute(sql)
            connection.execute("UPDATE alembic_version SET version_num='0004'")
            revisions = ["0004"]
        if revisions == ["0004"]:
            for sql in COLLECTOR_DDL:
                connection.execute(sql)
            connection.execute("UPDATE alembic_version SET version_num='0005'")
        elif revisions != ["0005"]:
            raise ValueError("数据库版本不受本建库入口支持；未修改，请使用对应应用版本迁移")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
