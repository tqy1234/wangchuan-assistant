import sqlite3

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import URL, create_engine

import wangchuan.catalog_models
from wangchuan.app import create_app
from wangchuan.models import Base
from wangchuan.offline_schema import ensure_schema


def test_standard_library_database_matches_application_metadata(tmp_path):
    path = tmp_path / "offline.db"
    with sqlite3.connect(path, isolation_level=None) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        ensure_schema(connection)
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            assert compare_metadata(context, Base.metadata) == []
    finally:
        engine.dispose()


def test_catalog_endpoints_report_absent_data_without_fabrication(client):
    response = client.get("/api/catalog/coverage")
    assert response.status_code == 200
    assert response.json()["assets_planned"] == 0
    assert response.json()["character_detail_snapshots"] == 0
    assert response.json()["bp_templates_enabled"] is False
    assert client.get("/api/characters/nonexistent").status_code == 404
