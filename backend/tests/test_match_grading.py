from contextlib import closing
import copy
import hashlib
import io
import json
import sqlite3

import pytest
from PIL import Image

from wangchuan.match_grading import evidence_plan, fingerprint, joint_candidates, source_path, versus_boxes


@pytest.fixture
def evidence(tmp_path):
    with closing(sqlite3.connect(tmp_path / "assistant.db")) as connection, connection:
        connection.execute("CREATE TABLE characters(id TEXT,name TEXT)")
        connection.execute("INSERT INTO characters VALUES ('character','名士')")
        connection.execute("CREATE TABLE capture_frames(session_id TEXT,position INT,data_json TEXT)")
        for sequence in range(1, 9):
            output = io.BytesIO()
            Image.new("RGB", (640, 360), (sequence, 10, 10)).save(output, "PNG")
            raw = output.getvalue()
            relative = f"frame-{sequence}.png"
            (tmp_path / relative).write_bytes(raw)
            frame = {"id": f"frame-{sequence}", "sequence": sequence, "sha256": hashlib.sha256(raw).hexdigest(),
                     "relative_path": relative, "captured_at": "2026-11-29T12:00:00+00:00",
                     "elapsed_ms": sequence * 1000, "width": 640, "height": 360}
            connection.execute("INSERT INTO capture_frames VALUES (?,?,?)", ("session", sequence, json.dumps(frame)))
    selection = {"session_id": "session", "source": "assistant_visual_review_unconfirmed", "history_sequence": 8,
                 "source_frames": {str(sequence): {"frame_id": f"frame-{sequence}",
                                                    "sha256": hashlib.sha256((tmp_path / f"frame-{sequence}.png").read_bytes()).hexdigest()}
                                   for sequence in range(1, 9)},
                 "matches": [{"first_sequence": 1, "last_sequence": 4, "lineup_sequence": 1,
                              "versus_sequence": 2, "battle_sequence": 3, "result_sequence": 4},
                             {"first_sequence": 5, "last_sequence": 8, "lineup_sequence": 5,
                              "versus_sequence": 6, "battle_sequence": 7, "result_sequence": None}]}
    return tmp_path, selection


def test_plan_is_readonly_and_history_stays_unconfirmed(evidence):
    directory, selection = evidence
    before = (directory / "assistant.db").read_bytes()
    plan = evidence_plan(directory, selection)
    assert len(plan["matches"]) == 2
    assert all(len(match["evidence"]) == 4 for match in plan["matches"])
    assert plan["matches"][1]["evidence"][-1]["role"] == "history"
    assert all(not slot["association_confirmed"] for match in plan["matches"] for slot in match["evidence"])
    assert (directory / "assistant.db").read_bytes() == before
    assert plan["matches"][0]["observed_span_seconds"] == 3


def set_pages(directory, pages):
    with closing(sqlite3.connect(directory / "assistant.db")) as connection, connection:
        for sequence, fields in pages.items():
            row = connection.execute("SELECT data_json FROM capture_frames WHERE position=?", (sequence,)).fetchone()
            frame = {**json.loads(row[0]), **fields}
            connection.execute("UPDATE capture_frames SET data_json=? WHERE position=?", (json.dumps(frame), sequence))


def test_latest_bp_before_versus_and_not_other_group(evidence):
    directory, selection = evidence
    selection["matches"][0].update(versus_sequence=3, battle_sequence=None)
    set_pages(directory, {1: {"page_type": "bp"}, 2: {"page_type": "unknown", "page_hint": "bp"},
                          4: {"page_type": "bp"}, 5: {"page_hint": "bp"}})
    plan = evidence_plan(directory, selection)
    match = plan["matches"][0]
    assert match["evidence"][0]["sequence"] == 2
    assert match["lineup_selection"] == {"rule": "last_bp_before_versus_v1", "sequence": 2,
        "requested_sequence": 1, "bp_candidate_count": 2, "basis": "page_hint", "completion": "unknown"}
    assert plan["matches"][1]["evidence"][0]["sequence"] == 5


def test_single_bp_and_unknown_fallback(evidence):
    directory, selection = evidence
    assert evidence_plan(directory, selection)["matches"][0]["lineup_selection"]["basis"] == "manual_proposal"
    set_pages(directory, {1: {"page_hint": "bp"}})
    assert evidence_plan(directory, selection)["matches"][0]["lineup_selection"]["bp_candidate_count"] == 1
    set_pages(directory, {1: {"page_type": "battle"}})
    assert evidence_plan(directory, selection)["matches"][0]["lineup_selection"]["bp_candidate_count"] == 0


@pytest.mark.parametrize("change", ["missing_binding", "bad_binding", "bad_image"])
def test_new_tail_requires_bound_verified_source(evidence, change):
    directory, selection = evidence
    selection["matches"][0].update(versus_sequence=3, battle_sequence=None)
    set_pages(directory, {2: {"page_hint": "bp"}})
    if change == "missing_binding":
        del selection["source_frames"]["2"]
    elif change == "bad_binding":
        selection["source_frames"]["2"]["frame_id"] = "foreign"
    else:
        (directory / "frame-2.png").write_bytes(b"changed")
    with pytest.raises(ValueError, match="指纹|哈希"):
        evidence_plan(directory, selection)


def test_lineup_after_versus_is_rejected_and_missing_stays_missing(evidence):
    directory, selection = evidence
    selection["matches"][0]["lineup_sequence"] = 3
    with pytest.raises(ValueError, match="对决之前"):
        evidence_plan(directory, selection)
    selection["matches"][0]["lineup_sequence"] = None
    match = evidence_plan(directory, selection)["matches"][0]
    assert not any(slot["role"] == "lineup" for slot in match["evidence"])
    assert match["lineup_selection"]["sequence"] is None


@pytest.mark.parametrize("change", ["overlap", "gap", "foreign_frame", "changed_hash"])
def test_invalid_evidence_is_rejected(evidence, change):
    directory, selection = evidence
    if change == "overlap":
        selection["matches"][1]["first_sequence"] = 4
    elif change == "gap":
        selection["matches"][0]["first_sequence"] = 2
    elif change == "foreign_frame":
        selection["matches"][0]["lineup_sequence"] = 5
    else:
        (directory / "frame-1.png").write_bytes(b"changed")
    with pytest.raises(ValueError):
        evidence_plan(directory, selection)


def test_source_path_rejects_escape(tmp_path):
    with pytest.raises(ValueError):
        source_path(tmp_path, "../private.png")


def test_changed_selection_binding_is_rejected(evidence):
    directory, selection = evidence
    selection["source_frames"]["1"]["sha256"] = "not-the-selected-image"
    with pytest.raises(ValueError, match="指纹"):
        evidence_plan(directory, selection)


def test_full_versus_layout_has_ten_portraits_and_rejects_old_aspect():
    boxes = versus_boxes(2560, 1440)
    assert len(boxes) == 10
    assert boxes[0]["bbox_px"] == [104, 597, 264, 845]
    assert all(0 <= box["bbox_px"][0] < box["bbox_px"][2] <= 2560
               and 0 <= box["bbox_px"][1] < box["bbox_px"][3] <= 1440 for box in boxes)
    with pytest.raises(ValueError):
        versus_boxes(648, 299)


def test_joint_assignment_never_forces_weak_or_duplicate_names():
    candidate = lambda identity, score, supported=True: {
        "character_id": identity, "geometry_score": score, "geometry_supported": supported}
    items = [{"item_id": "one", "candidates": [candidate("same", 10), candidate("other", 8)]},
             {"item_id": "two", "candidates": [candidate("same", 9)]},
             {"item_id": "three", "candidates": [candidate("weak", 100, False)]}]
    before = copy.deepcopy(items)
    assert joint_candidates(items) == {"one": "other", "two": "same", "three": None}
    assert items == before


def test_fingerprint_handles_cross_language_numeric_forms():
    assert fingerprint({"score": 5.0, "names": ["名士"]}) == fingerprint({"names": ["名士"], "score": 5})
    assert fingerprint({"score": 5}) != fingerprint({"score": "4014000000000000"})
    with pytest.raises(ValueError):
        fingerprint({"score": float("nan")})
