import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from wangchuan.app import create_app
from wangchuan.config import Settings


@pytest.fixture
def settings(tmp_path):
    bundle = tmp_path / "catalog.json"
    bundle.write_text(json.dumps({
        "schema_version": 1,
        "source": {"name": "fixture", "url": "https://example.test/catalog", "sha256": "a" * 64,
                   "acquired_at": "2026-11-26"},
        "items": [{"source_id": "1", "name": "样本甲"}, {"source_id": "2", "name": "样本乙"}],
    }, ensure_ascii=False), encoding="utf-8")
    return Settings(data_dir=tmp_path / "data", catalog_bundle=bundle,
                    frontend_dist=tmp_path / "no-frontend")


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as test_client:
        yield test_client


@pytest.fixture
def headers(client):
    token = client.get("/api/session").json()["token"]
    return {"X-Session-Token": token, "Origin": "http://127.0.0.1:8765"}


@pytest.fixture
def png():
    buffer = BytesIO()
    Image.new("RGB", (18, 12), (20, 100, 70)).save(buffer, format="PNG")
    return buffer.getvalue()
