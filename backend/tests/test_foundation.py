import json
import sqlite3

from fastapi.testclient import TestClient

from wangchuan.app import create_app


def test_writes_require_session_and_allowed_origin(client, headers):
    assert client.post("/api/catalog/import-default").status_code == 403
    denied = dict(headers, Origin="https://example.test")
    assert client.post("/api/catalog/import-default", headers=denied).status_code == 403
    assert client.get("/api/health", headers={"Host": "example.test"}).status_code == 400


def test_catalog_import_is_idempotent_and_conflicts_roll_back(client, headers, settings):
    first = client.post("/api/catalog/import-default", headers=headers)
    assert first.status_code == 200
    assert first.json()["created"] == 2
    first_id = client.get("/api/characters", params={"q": "样本甲"}).json()["items"][0]["id"]
    again = client.post("/api/catalog/import-default", headers=headers).json()
    assert again["created"] == 0 and again["existing"] == 2
    bundle = json.loads(settings.catalog_bundle.read_text(encoding="utf-8"))
    bundle["source"]["sha256"] = "b" * 64
    bundle["items"].insert(0, {"source_id": "3", "name": "应回滚样本"})
    settings.catalog_bundle.write_text(json.dumps(bundle), encoding="utf-8")
    assert client.post("/api/catalog/import-default", headers=headers).status_code == 422
    assert client.get("/api/characters").json()["total"] == 2
    assert client.get("/api/characters", params={"q": "样本甲"}).json()["items"][0]["id"] == first_id


def test_duplicate_images_share_evidence_but_keep_batch_links(client, headers, png):
    result = client.post("/api/imports", headers=headers, data={"source_kind": "phone"}, files=[
        ("files", ("a.png", png, "image/png")), ("files", ("b.png", png, "image/png")),
    ])
    assert result.status_code == 201, result.text
    batch = result.json()
    assert batch["status"] == "needs_review"
    assert [item["duplicate"] for item in batch["items"]] == [False, True]
    assert len({item["image_url"] for item in batch["items"]}) == 1
    image = client.get(batch["items"][0]["image_url"])
    assert image.status_code == 200 and image.content == png
    assert image.headers["content-type"] == "image/png"
    second = client.post("/api/imports", headers=headers, files={"files": ("c.png", png, "image/png")})
    assert second.status_code == 201
    assert second.json()["items"][0]["duplicate"] is True
    counts = client.get("/api/health").json()["counts"]
    assert counts["evidence"] == 1 and counts["imports"] == 2


def test_bad_image_rejects_entire_batch_and_cleans_staging(client, headers, png, settings):
    result = client.post("/api/imports", headers=headers, files=[
        ("files", ("valid.png", png, "image/png")),
        ("files", ("broken.png", b"not an image", "image/png")),
    ])
    assert result.status_code == 422
    counts = client.get("/api/health").json()["counts"]
    assert counts["evidence"] == counts["imports"] == 0
    assert list((settings.data_dir / "staging").iterdir()) == []


def test_missing_evidence_file_is_reported(client, headers, png, settings):
    batch = client.post("/api/imports", headers=headers, files={"files": ("a.png", png, "image/png")}).json()
    for path in (settings.data_dir / "evidence").rglob("*.png"):
        path.unlink()
    response = client.get(batch["items"][0]["image_url"])
    assert response.status_code == 409
    assert "缺失" in response.json()["detail"]


def test_request_size_limit_is_checked_before_import(client, headers):
    response = client.post("/api/imports", headers={**headers, "Content-Length": str(101 * 1024 * 1024)},
                           content=b"too large")
    assert response.status_code == 413


def test_migration_and_images_survive_service_restart(settings, png):
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as first:
        token = first.get("/api/session").json()["token"]
        batch = first.post("/api/imports", headers={"X-Session-Token": token},
                           files={"files": ("persist.png", png, "image/png")}).json()
    with sqlite3.connect(settings.database_path) as database:
        assert database.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0005"
        assert database.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as second:
        assert second.get(f"/api/imports/{batch['id']}").json()["items"][0]["sha256"] == batch["items"][0]["sha256"]
        assert second.get(batch["items"][0]["image_url"]).content == png
        assert second.post("/api/catalog/import-default", headers={"X-Session-Token": token}).status_code == 403
