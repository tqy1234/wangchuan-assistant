"""BP clip -> analysis inbox contract, synthetic data only."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from wangchuan_research.workspace import ResearchWorkspace


@pytest.fixture
def workspace(tmp_path):
    value = ResearchWorkspace(tmp_path / "research")
    yield value
    value.close()


def test_finished_clip_is_visible_as_pending_analysis_until_reviewed(workspace):
    entry = workspace.register_bp_clip(
        "clip-123",
        frame_count=12,
        manifest_sha256="a" * 64,
        collector_id="device-1",
    )
    assert entry["status"] == "needs_review"
    assert entry["session_id"] == "clip-123"
    assert "case_id" not in entry
    assert set(entry["missing"]) >= {"case", "battle_version_id", "reviewed_fields"}
    assert workspace.list_bp_analysis_entries() == [entry]


def test_clip_binding_requires_reviewed_case_and_verified_version(workspace):
    row = {
        "batch_id": "batch-1",
        "match_id": "m1",
        "revision": 1,
        "our_screen_side": "left",
        "fields": {
            "mode": {"status": "confirmed", "value": "target"},
            "lineup_left": {"status": "confirmed", "value": []},
        },
        "observed_interval": {
            "first_captured_at": "2026-12-19T10:00:00+08:00",
            "last_captured_at": "2026-12-19T10:01:00+08:00",
        },
    }
    workspace.cases.import_records(
        {"kind": "match-records", "schema_version": 1, "batch_id": "batch-1",
         "revision": 1, "records": [row]},
        "b" * 64,
    )
    case_id = workspace.cases.list_cases()[0]["case_id"]
    workspace.register_bp_clip("clip-123", frame_count=2, manifest_sha256="c" * 64)

    blocked = workspace.bind_bp_clip("clip-123", case_id, expected_revision=1)
    assert blocked["status"] == "needs_review"
    assert "reviewed_fields" in blocked["missing"]

    workspace.review_case(
        case_id,
        expected_revision=1,
        changes={
            "lineup_left": ["李白", "杜甫", "武则天", "勾践", "王昭君"],
            "lineup_right": ["苏轼", "李清照", "嬴政", "韩非", "项羽"],
                "ban_left": [], "ban_right": [],
                "pick_left": ["李白", "杜甫", "武则天", "勾践", "王昭君"],
                "pick_right": ["苏轼", "李清照", "嬴政", "韩非", "项羽"],
            "result": "win",
        },
        reviewer="synthetic",
    )
    # Explicit confirmation supplies the local scope and lets VersionBook decide readiness.
    from wangchuan_research.coach import Coach
    from wangchuan_research.versions import VersionBook
    VersionBook(workspace.directory).confirm(
        "国服", "target", "2026-12-19T10:00:00+08:00", "synthetic version"
    )
    Coach(workspace).confirm_case(case_id, expected_revision=2)
    bound = workspace.bind_bp_clip("clip-123", case_id, expected_revision=workspace.cases.get(case_id)["revision"])
    assert bound["status"] == "ready"
    assert bound["case_id"] == case_id
    assert bound["battle_version_id"]


def test_offline_clip_analysis_keeps_fact_review_and_trace_metadata(workspace):
    from wangchuan_research.coach import Coach
    from wangchuan_research.versions import VersionBook
    row = {
        "batch_id": "batch-1", "match_id": "m1", "revision": 1,
        "our_screen_side": "left",
        "fields": {
            "mode": {"status": "confirmed", "value": "target"},
            "lineup_left": {"status": "confirmed", "value": [{"name": n, "status": "manual"} for n in ["李白", "杜甫", "武则天", "勾践", "王昭君"]]},
            "lineup_right": {"status": "confirmed", "value": [{"name": n, "status": "manual"} for n in ["苏轼", "李清照", "嬴政", "韩非", "项羽"]]},
            "ban_left": {"status": "confirmed", "value": [{"name": "曹操", "blocked_for": "right", "status": "manual"}]},
            "ban_right": {"status": "confirmed", "value": [{"name": "王羲之", "blocked_for": "left", "status": "manual"}]},
            "pick_left": {"status": "confirmed", "value": [{"name": n, "pick_no": i, "order_status": "confirmed"} for i, n in enumerate(["李白", "杜甫", "武则天", "勾践", "王昭君"], 1)]},
            "pick_right": {"status": "confirmed", "value": [{"name": n, "pick_no": i, "order_status": "confirmed"} for i, n in enumerate(["苏轼", "李清照", "嬴政", "韩非", "项羽"], 1)]},
            "result": {"status": "confirmed", "value": "win", "manual_input": True, "origin": "human_reported"},
        },
        "observed_interval": {"first_captured_at": "2026-12-19T10:00:00+08:00", "last_captured_at": "2026-12-19T10:01:00+08:00"},
    }
    workspace.cases.import_records({"kind": "match-records", "schema_version": 1, "batch_id": "batch-1", "revision": 1, "records": [row]}, "e" * 64)
    case_id = workspace.cases.list_cases()[0]["case_id"]
    workspace.review_case(case_id, expected_revision=1,
                          changes={"lineup_left": ["李白", "杜甫", "武则天", "勾践", "王昭君"],
                                   "lineup_right": ["苏轼", "李清照", "嬴政", "韩非", "项羽"],
                                   "result": "win"}, reviewer="test")
    VersionBook(workspace.directory).confirm("国服", "target", "2026-12-19T10:00:00+08:00", "test")
    current_revision = workspace.cases.get(case_id)["revision"]
    Coach(workspace).confirm_case(case_id, expected_revision=current_revision)
    workspace.register_bp_clip("clip-123", frame_count=1, manifest_sha256="d" * 64)
    bound = workspace.bind_bp_clip("clip-123", case_id, expected_revision=current_revision)
    assert bound["status"] == "ready"
    entry = workspace.analyze_bp_clip("clip-123")
    assert entry["status"] == "offline"
    assert entry["model_used"] is False
    assert entry["candidates"] == []
    assert entry["response_ms"] is None
    assert entry["input_fingerprint"]
    assert entry["request_version"]
    assert entry["claims"] == []
    assert entry["validation_status"] == "validated"
    assert entry["adoption_status"] == "unreviewed"
    assert workspace.list_bp_analysis_entries()[0]["analysis"]["status"] == "offline"
