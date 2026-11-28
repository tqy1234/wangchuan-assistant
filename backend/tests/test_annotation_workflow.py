import copy
import hashlib
import json
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image, ImageDraw

from wangchuan.annotation_types import ReviewedAnnotation
from wangchuan.annotation_models import AnnotationSlot, RecognitionReview, RecognitionRun
from wangchuan.models import Character, Evidence, Job
from sqlalchemy import func, select


def png_bytes(image):
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@pytest.fixture
def labeled(client, headers):
    client.post("/api/catalog/import-default", headers=headers)
    characters = client.get("/api/characters").json()["items"]
    image = Image.new("RGB", (1000, 600), "#d2a650")
    draw = ImageDraw.Draw(image)
    for i in range(10):
        x = i * 100
        draw.rectangle((x + 10, 80, x + 85, 470), fill=(i * 21, 160 - i * 11, 60 + i * 15))
        draw.ellipse((x + 15, 100 + i * 5, x + 80, 190 + i * 5), fill="white")
        draw.line((x + 5, 450, x + 93, 210), fill="black", width=8)
    raw = png_bytes(image)
    slots = []
    for i in range(10):
        side, index = ("left", i + 1) if i < 5 else ("right", i - 4)
        character = characters[i % len(characters)]
        slots.append({"slot_id": f"screen_{side}_{index}", "screen_side": side, "slot_index": index,
            "side": "me" if side == "left" else "opponent", "pick_index": 6 - index if side == "left" else index,
            "bbox_px": [i * 100 + 3, 70, i * 100 + 97, 480], "geometry_confirmed": True,
            "character_id": character["id"], "character_name": character["name"], "skin": None,
            "annotation_status": "confirmed", "label_source": "manual_ui", "note": "照影" if i == 3 else None,
            "template_enabled": False})
    document = {"schema_version": 1, "case_id": "synthetic-case", "annotation_status": "human_labeled",
        "source": {"filename": "reference.png", "sha256": hashlib.sha256(raw).hexdigest(),
                   "width": 1000, "height": 600, "byte_size": len(raw), "page_type": "bp_complete"},
        "coordinate_system": {"origin": "top_left", "unit": "original_image_pixels", "bbox_format": "xyxy", "right_bottom_exclusive": True},
        "layout": {"type": "five_pick_completed", "confirmed_for_sample": True, "my_screen_side": "left", "order_source": "user_confirmed_layout"},
        "slots": slots, "revisions": [{"action": "manual_confirmation", "slot_id": "screen_left_1"}]}
    target = image.copy()
    target.putpixel((0, 0), (0, 0, 0))
    return document, raw, png_bytes(target)


def upload(client, headers, document, raw):
    return client.post("/api/annotations/import", headers=headers, files={
        "annotation": ("reviewed.json", json.dumps(document, ensure_ascii=False).encode(), "application/json"),
        "image": ("reference.png", raw, "image/png")})


def make_run(client, headers, reference_id, target):
    return client.post("/api/recognition/runs", headers=headers,
        data={"reference_annotation_id": reference_id, "layout_confirmed": "true"},
        files={"image": ("target.png", target, "image/png")})


def test_import_roundtrip_duplicate_and_revision(client, headers, labeled):
    document, raw, _ = labeled
    first = upload(client, headers, document, raw)
    assert first.status_code == 201, first.text
    summary = first.json()
    assert summary["label_count"] == 10 and summary["production_templates_enabled"] == 0
    duplicate = upload(client, headers, document, raw).json()
    assert duplicate["id"] == summary["id"] and duplicate["duplicate"] is True
    detail = client.get(f"/api/annotations/{summary['id']}").json()
    assert detail["original_annotation"]["revisions"] == document["revisions"]
    assert detail["slots"][3]["note"] == "照影"
    assert all(not slot["template_enabled"] for slot in detail["slots"])
    assert client.get(detail["slots"][0]["crop_url"]).status_code == 200
    changed = copy.deepcopy(document)
    changed["slots"][0]["note"] = "修订说明"
    revision = upload(client, headers, changed, raw).json()
    assert revision["revision"] == 2 and revision["id"] != summary["id"]
    with client.app.state.database.read() as session:
        assert session.scalar(select(func.count()).select_from(Evidence)) == 1
        assert session.scalar(select(func.count()).select_from(AnnotationSlot)) == 20


@pytest.mark.parametrize("kind", ["hash", "name", "bbox", "duplicate_slot", "template", "draft", "geometry"])
def test_invalid_annotation_is_not_registered(client, headers, labeled, kind):
    document, raw, _ = labeled
    changed = copy.deepcopy(document)
    if kind == "hash": changed["source"]["sha256"] = "0" * 64
    if kind == "name": changed["slots"][0]["character_name"] = "错误姓名"
    if kind == "bbox": changed["slots"][0]["bbox_px"][0] = -1
    if kind == "duplicate_slot": changed["slots"][1] = copy.deepcopy(changed["slots"][0])
    if kind == "template": changed["slots"][0]["template_enabled"] = True
    if kind == "draft": changed["annotation_status"] = "draft"
    if kind == "geometry": changed["slots"][0]["geometry_confirmed"] = False
    response = upload(client, headers, changed, raw)
    assert response.status_code == 422, response.text
    assert client.get("/api/annotations").json()["items"] == []
    assert client.get("/api/health").json()["counts"]["evidence"] == 0


def test_retrieval_review_conflicts_and_export(client, headers, labeled):
    document, raw, target = labeled
    reference_id = upload(client, headers, document, raw).json()["id"]
    assert make_run(client, headers, reference_id, raw).status_code == 409
    response = make_run(client, headers, reference_id, target)
    assert response.status_code == 201, response.text
    run = response.json()
    assert run["status"] == "succeeded" and len(run["slots"]) == 10
    assert run["corpus_character_count"] == 2 and run["reviewed_count"] == 0
    assert all(s["character_id"] is None and s["review"] is None for s in run["slots"])
    assert all(len({c["character_id"] for c in s["candidates"]}) == len(s["candidates"]) for s in run["slots"])
    assert make_run(client, headers, reference_id, target).json()["id"] == run["id"]
    assert client.get(run["slots"][0]["crop_url"]).status_code == 200
    assert client.get(f"/api/recognition/runs/{run['id']}/annotation").status_code == 422
    extra_id = str(uuid4())
    with client.app.state.database.write() as session:
        session.add(Character(id=extra_id, name="参考库外名士", source_name="fixture-extra", source_id="3",
                              source_url="https://example.test", source_sha256="b" * 64, verification_status="source_only"))
    for i, slot in enumerate(run["slots"]):
        body = {"slot_id": slot["slot_id"], "expected_revision": i,
                "outcome": "confirmed" if i == 0 else "unknown", "character_id": extra_id if i == 0 else None,
                "note": "人工确认参考库外身份" if i == 0 else "样本不足，保留未知", "bbox_reviewed": True}
        result = client.post(f"/api/recognition/runs/{run['id']}/reviews", headers=headers, json=body)
        assert result.status_code == 200, result.text
        assert result.json()["revision"] == i + 1
        if i == 0:
            assert client.post(f"/api/recognition/runs/{run['id']}/reviews", headers=headers, json=body).status_code == 409
    restored = client.get(f"/api/recognition/runs/{run['id']}").json()
    assert restored["reviewed_count"] == 10
    assert restored["slots"][0]["character_id"] is None
    assert restored["slots"][0]["review"]["character_id"] == extra_id
    output = client.get(f"/api/recognition/runs/{run['id']}/annotation").json()
    ReviewedAnnotation.model_validate(output)
    assert output["annotation_status"] == "reviewed_with_unknowns"
    assert upload(client, headers, output, target).status_code == 201
    with client.app.state.database.read() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 1
        assert session.scalar(select(func.count()).select_from(RecognitionRun)) == 1
        assert session.scalar(select(func.count()).select_from(RecognitionReview)) == 10
        assert all(not row.template_enabled for row in session.scalars(select(AnnotationSlot)))


def test_blank_target_produces_no_forced_identity(client, headers, labeled):
    document, raw, _ = labeled
    reference_id = upload(client, headers, document, raw).json()["id"]
    response = make_run(client, headers, reference_id, png_bytes(Image.new("RGB", (1000, 600), "black")))
    assert response.status_code == 201, response.text
    assert all(not s["candidates"] and s["character_id"] is None for s in response.json()["slots"])


def test_changed_reference_file_fails_without_using_corrupt_material(client, headers, labeled, settings):
    document, raw, target = labeled
    reference_id = upload(client, headers, document, raw).json()["id"]
    with client.app.state.database.read() as session:
        slot = session.scalar(select(AnnotationSlot).where(AnnotationSlot.annotation_id == reference_id))
        crop_path = settings.data_dir / slot.crop_relative_path
    crop_path.write_bytes(b"changed")
    response = make_run(client, headers, reference_id, target)
    assert response.status_code == 409
    with client.app.state.database.read() as session:
        job = session.scalar(select(Job))
        assert job.status == "failed" and job.error
