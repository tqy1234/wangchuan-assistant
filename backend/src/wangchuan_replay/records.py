"""Deterministic candidate grouping from durable observations, not match truth."""
from __future__ import annotations

import hashlib
import json

VERSION = "local-replay-v1"
PAGES = frozenset(("bp", "versus", "battle", "result"))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def project_session(session: dict, frames: list[dict]) -> dict:
    """Every recognised run survives; ambiguous boundaries and missing fields stay explicit.

    History pages belong to a session supplement, never auto-attached to a match.
    Page hints are candidates only. No result, player, lineup or forfeit is invented.
    """
    records, supplements, unassigned = [], [], []
    current = None
    seen_ids = set()
    previous_sequence = 0
    for f in sorted(frames, key=lambda row: row["sequence"]):
        if f["session_id"] != session["id"] or f["frame_id"] in seen_ids:
            raise ValueError("invalid observation ownership or duplicate")
        if f["sequence"] <= previous_sequence:
            raise ValueError("duplicate observation sequence")
        seen_ids.add(f["frame_id"])
        previous_sequence = f["sequence"]
        page = f.get("page_hint", "unknown")
        ref = {k: f[k] for k in ("frame_id", "sequence", "sha256", "captured_at", "elapsed_ms", "path")}
        ref.update(page_hint=page, available=not bool(f.get("released")), status="proposed")
        if page == "history":
            supplements.append(ref)
            continue
        if page not in PAGES:
            unassigned.append({"frame_id": f["frame_id"], "sequence": f["sequence"], "page_hint": page})
            continue
        pages = {x["page_hint"] for x in current["evidence"]} if current else set()
        new_run = current is None or (page == "bp" and bool(pages & {"battle", "result"})) or (
            page == "versus" and "result" in pages)
        if new_run:
            current = {"record_key": "local_" + digest([session["id"], f["frame_id"]])[:32],
                       "session_id": session["id"], "first_frame_id": f["frame_id"],
                       "boundary_status": "proposed", "evidence": [], "warnings": []}
            records.append(current)
        elif page == "versus" and "battle" in pages:
            if "versus_after_battle_boundary_uncertain" not in current["warnings"]:
                current["warnings"].append("versus_after_battle_boundary_uncertain")
        current["evidence"].append(ref)
    for index, record in enumerate(records):
        evidence = record["evidence"]
        pages = {f["page_hint"] for f in evidence}
        last = index == len(records) - 1
        active = last and session["state"] == "recording" and "result" not in pages
        record.update(schema_version=1, rule_version=VERSION,
            first_sequence=evidence[0]["sequence"], last_sequence=evidence[-1]["sequence"],
            observed_start=evidence[0]["captured_at"], observed_end=evidence[-1]["captured_at"],
            lifecycle="in_progress" if active else "unknown",
            report_status="updating" if active else "needs_review",
            mode={"value": None, "status": "unknown"},
            players={"our": None, "opponent": None},
            lineup={"our": [], "opponent": []}, bans=[], picks=[],
            result={"value": None, "status": "unknown", "source": None},
            missing=["player_identity", "lineup", "bans", "pick_order", "result", "confirmed_boundary"],
            page_coverage={p: p in pages for p in sorted(PAGES)},
            source="collector_page_hints_not_human_truth")
        if "bp" not in pages:
            record["warnings"].append("bp_not_observed")
        if pages <= {"bp", "versus"}:
            record["warnings"].append("no_battle_evidence_not_proof_of_forfeit")
        if "result" not in pages and not active:
            record["warnings"].append("result_page_missing")
        if any(not e["available"] for e in evidence):
            record["warnings"].append("some_local_images_released")
        record["content_sha256"] = digest(record)
    return {"kind": "local-session-report", "schema_version": 1, "rule_version": VERSION,
            "session_id": session["id"], "session_state": session["state"],
            "started_at": session["started_at"], "ended_at": session.get("ended_at"),
            "records": records, "history_supplements": supplements,
            "unassigned_observations": unassigned,
            "limitations": ["automatic_page_grouping_only", "no_character_or_result_OCR",
                            "bp_restart_inside_same_segment_not_resolved", "no_automatic_confirmation"]}
