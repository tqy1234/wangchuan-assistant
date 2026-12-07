"""G27: materialize verified review facts, without OCR, HTTP or database access.

The adapter must first recompute the review with its frozen packet/state engine.
This module consumes that verified export, never promotes a proposal to a fact,
and never creates player identities. All matches, including unknowns, survive.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
import unicodedata

RULE_VERSION = "match-records-v1"
SIDES = ("left", "right")
FIELDS = ("mode", "lineup_left", "lineup_right", "pick_left", "pick_right",
          "ban_left", "ban_right", "result")


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def _unique(rows: list[dict], key: str) -> dict:
    out = {}
    for row in rows:
        value = row[key]
        if value in out:
            raise ValueError(f"duplicate {key}")
        out[value] = row
    return out


def _identity(name: str, server: str | None) -> str:
    def normalize(text):
        return "".join(c for c in unicodedata.normalize("NFKC", text or "")
                       if not c.isspace() and c not in "()（）[]【】、,，.。")
    return normalize(name) + "|" + normalize(server)


def _player(entry, side, store, batch, revision, review_sha, role):
    saved = (entry.get("players") or {}).get(side)
    if not saved:
        return {"value": None, "status": "unknown", "reason": "player_not_confirmed"}
    if (saved.get("confirmed_by") != "human_reviewer" or not saved.get("confirmed_at")
            or saved.get("origin") not in ("manual", "ocr_confirmed") or not saved.get("name")):
        raise ValueError("invalid player confirmation")
    wanted = _identity(saved["name"], saved.get("server"))
    hits = []
    for player in store.get("players", []):
        for s in player.get("sightings", []):
            if (s.get("batch_id") == batch and s.get("match_id") == entry["match_id"]
                    and s.get("screen_side") == side and s.get("role") == role
                    and s.get("identity_key") == wanted and s.get("revision") == revision
                    and s.get("export_sha256") == review_sha
                    and s.get("confirmed_at") == saved["confirmed_at"]
                    and s.get("confirmed_by") == "human_reviewer"):
                hits.append(player["player_key"])
    if len(set(hits)) != 1:
        return {"value": None, "status": "unknown", "reason": "identity_store_not_current"}
    return {"value": hits[0], "status": "confirmed", "source": {
        "kind": "human_player_confirmation", "screen_side": side,
        "confirmed_at": saved["confirmed_at"], "origin": saved["origin"]}}


def _field(entry, key):
    value = deepcopy(entry.get("human_record", {}).get(key))
    grade = entry.get("field_verdicts", {}).get(key, "unreviewed")
    score = entry.get("review", {}).get("fields", {}).get(key, {})
    reviewed = grade not in ("unreviewed", "stale") and not score.get("recheck_required")
    if not reviewed:
        value = None
    known = value is not None
    if key == "mode":
        known = value not in (None, "unknown")
    if key == "result":
        known = isinstance(value, dict) and value.get("value") in ("win", "loss")
    if isinstance(value, list):
        known = bool(value) and all(p.get("character_id") or
                                   key.startswith("ban_") and p.get("ban_state") == "none" for p in value)
    return {"value": value, "status": "confirmed" if known else "unknown",
            "review_status": "reviewed" if reviewed else "pending", "verdict": grade,
            "binding": score.get("binding"), "origin": "explicit_human_review"}


def _validate_sources(value, frames, session, first, last, *, history=False):
    """Validate source identity and locality; historical result rows may be later."""
    if isinstance(value, list):
        for item in value:
            _validate_sources(item, frames, session, first, last, history=history)
    elif isinstance(value, dict):
        if value.get("frame_id"):
            f = frames.get(value["frame_id"])
            if not f or value.get("sha256") != f["sha256"]:
                raise ValueError("field source frame/SHA mismatch")
            if f["session_id"] != session:
                raise ValueError("field source belongs to another session")
            is_history = history and (value.get("evidence_level") or value.get("level")) == "history_row"
            if not is_history and not first <= f["sequence"] <= last:
                raise ValueError(f"field source outside match interval: sequence {f['sequence']} not in {first}..{last}")
        for key, item in value.items():
            if key not in ("canonical_mapping",):
                _validate_sources(item, frames, session, first, last, history=history)


def _people_complete(field, kind):
    rows = field["value"]
    if field["status"] != "confirmed" or not isinstance(rows, list):
        return False
    if kind in ("lineup", "pick"):
        if len(rows) != 5 or len({r.get("character_id") for r in rows}) != 5:
            return False
        if kind == "pick" and (set(r.get("pick_no") for r in rows) != set(range(1, 6))
                               or any(r.get("order_status") == "unknown" for r in rows)):
            return False
    elif not rows or any(r.get("action_by") not in SIDES for r in rows):
        return False
    return all(r.get("character_id") or kind == "ban" and r.get("ban_state") == "none" for r in rows)


def _result_proposals(entry, evidence, frames, session, first, last):
    row = next((p for p in (evidence or {}).get("proposals", [])
                if p["match_id"] == entry["match_id"]), None)
    out = []
    for item in (row or {}).get("evidence", []):
        _validate_sources(item, frames, session, first, last, history=True)
        # Names/OCR text stay in the evidence/identity stores, not this record.
        out.append({k: deepcopy(item[k]) for k in ("level", "result", "frame_id", "sha256",
                    "row_index", "bbox_px", "sequence") if k in item})
    return out


def materialize(review: dict, identities: dict, evidence: dict | None, *,
                review_sha256: str, identity_sha256: str, evidence_sha256: str | None = None) -> dict:
    """Assemble a verified snapshot; no mutation, guessing, identity ingest or I/O."""
    if (review.get("kind") != "capture-review" or review.get("schema_version") != 3
            or review.get("record_binding_version") != "field-v1"):
        raise ValueError("verified schema3/field-v1 review required")
    if identities.get("kind") != "player-identities" or identities.get("schema_version") != 1:
        raise ValueError("player-identities v1 store required")
    revision = review.get("revision")
    if type(revision) is not int or revision < 0:
        raise ValueError("invalid review revision")
    batch = review["batch_id"]
    frames = _unique(review["frame_reviews"], "frame_id")
    entries = _unique(review["assembled_matches"], "match_id")
    matches = _unique(review["structured_matches"], "match_id")
    if not entries or set(entries) != set(matches) or set(entries) != set(review["matches"]):
        raise ValueError("assembled/structured/state match coverage differs")
    if evidence:
        fp = evidence.get("inputs", {}).get("fingerprint")
        if (evidence.get("batch_id") != batch or
                evidence.get("manifest_fingerprint") != review.get("manifest_fingerprint") or
                fp != review.get("result_evidence_fingerprint") or
                evidence.get("automatic_confirmation") is not False):
            raise ValueError("frozen result evidence binding mismatch")
        _unique(evidence.get("proposals", []), "match_id")
    inputs = {"review_sha256": review_sha256, "identity_sha256": identity_sha256,
              "evidence_sha256": evidence_sha256,
              "manifest_fingerprint": review["manifest_fingerprint"],
              "assembly_fingerprint": review["assembly_fingerprint"],
              "record_fingerprint": review["record_fingerprint"],
              "rule_version": RULE_VERSION}
    records = []
    for mid, entry in entries.items():
        m = matches[mid]
        first, last, session = m["first_sequence"], m["last_sequence"], m["session_id"]
        if type(first) is not int or type(last) is not int or first < 1 or last < first:
            raise ValueError("invalid match interval")
        side = m.get("our_side")
        fields = {k: _field(entry, k) for k in FIELDS}
        for key, field in fields.items():
            _validate_sources(field["value"], frames, session, first, last, history=key == "result")
        proposals = _result_proposals(entry, evidence, frames, session, first, last)
        result = fields["result"]["value"] or {}
        source = result.get("source")
        if source and source.get("evidence_level"):
            if not evidence or not any(p.get("frame_id") == source.get("frame_id")
                    and p.get("sha256") == source.get("sha256")
                    and p.get("level") == source.get("evidence_level")
                    and p.get("row_index") == source.get("row_index")
                    and p.get("result") == result.get("value") for p in proposals):
                raise ValueError("adopted result not in frozen evidence for this match")
            if source.get("result_evidence_fingerprint") != review.get("result_evidence_fingerprint"):
                raise ValueError("adopted evidence fingerprint mismatch")
        players = {s: _player(entry, s, identities, batch, revision, review_sha256,
                   "unknown" if side not in SIDES else "self" if s == side else "opponent") for s in SIDES}
        association_binding = fingerprint(["field-v1", session, mid, first, last])
        association = (entry.get("review", {}).get("association") == "confirmed" and side in SIDES
                       and entry["review"].get("association_binding") == association_binding)
        lineup = all(_people_complete(fields["lineup_" + s], "lineup") for s in SIDES)
        picks = all(_people_complete(fields["pick_" + s], "pick") for s in SIDES)
        if picks and lineup:
            picks = all({p["character_id"] for p in fields["pick_" + s]["value"]} ==
                        {p["character_id"] for p in fields["lineup_" + s]["value"]} for s in SIDES)
        bans = all(_people_complete(fields["ban_" + s], "ban") for s in SIDES)
        identity_complete = all(p["status"] == "confirmed" for p in players.values())
        basic = association and identity_complete and lineup and fields["mode"]["value"] == "target" and fields["result"]["status"] == "confirmed"
        def event_proven(p):
            prior = frames.get(p.get("previous_frame_id"))
            current = frames.get((p.get("source") or {}).get("frame_id"))
            return bool(p.get("order_basis") == "single_reveal_between_clear_snapshots"
                        and prior and current and prior["session_id"] == session
                        and first <= prior["sequence"] < current["sequence"] <= last)
        locks = picks and all(event_proven(p) for s in SIDES for p in fields["pick_" + s]["value"])
        direct_sources = all(p.get("source") for s in SIDES for kind in ("lineup", "ban")
                             for p in (fields[kind + "_" + s]["value"] or []))
        # Lifecycle resolution and actual split lineage are G27d, never inferred from a known result.
        completeness = {"review_complete": bool(entry.get("review_complete")),
            "association_confirmed": association, "identity_complete": identity_complete,
            "lineup_complete": lineup, "picks_complete": picks, "bans_complete": bans,
            "basic_record_ready": basic, "bp_facts_complete": basic and picks and bans,
            "lifecycle_resolved": False, "lock_events_proven": locks,
            "image_evidence_sufficient": bool(basic and picks and bans and locks and direct_sources and source)}
        missing = [k for k, v in completeness.items() if not v and k != "review_complete"]
        values = {p["result"] for p in proposals}
        conflict = len(values) > 1 or bool(result.get("value") and values and result["value"] not in values)
        todos = []
        for s, p in players.items():
            if p["status"] != "confirmed":
                todos.append({"kind": p["reason"], "field": "player_" + s})
        for key, field in fields.items():
            if key not in ("mode", "result") and not _people_complete(field, key.split("_")[0]):
                todos.append({"kind": "missing_fact", "field": key,
                              "review_status": field["review_status"]})
        if conflict:
            todos.append({"kind": "result_conflict", "field": "result"})
        elif proposals and not source:
            todos.append({"kind": "bind_known_result" if result.get("value") else "review_result_proposal", "field": "result"})
        elif not result.get("value"):
            todos.append({"kind": "result_without_evidence", "field": "result"})
        hints = [r for r in (evidence or {}).get("uncaptured_rows", []) if mid in (r.get("hint") or {}).get("match_ids", [])]
        if hints:
            todos.append({"kind": "possible_bp_forfeit_boundary", "field": "outcome_type"})
        observed = [f.get("captured_at") for f in frames.values() if f["session_id"] == session
                    and first <= f["sequence"] <= last and f.get("captured_at")]
        record = {"schema_version": 1, "record_key": "mr_" + fingerprint([batch, mid])[:32],
            "batch_id": batch, "match_id": mid, "revision": revision, "session_id": session,
            "observed_interval": {"first_sequence": first, "last_sequence": last,
                                  "first_captured_at": min(observed) if observed else None,
                                  "last_captured_at": max(observed) if observed else None,
                                  "kind": "capture_observation_not_game_time"},
            "our_screen_side": side, "outcome_type": {"value": None, "status": "unknown"},
            "players": players, "fields": fields, "result_proposals": proposals,
            "completeness": completeness, "missing": missing, "review_tasks": todos,
            "legacy_completeness": {k: bool(entry.get(k)) for k in ("analysis_ready", "facts_complete", "evidence_complete")},
            "lineage": {"parent_record_key": None, "supersedes": []}, "inputs": inputs}
        record["content_sha256"] = fingerprint(record)
        records.append(record)
    summary = {"matches": len(records), **{k: sum(r["completeness"][k] for r in records)
                for k in records[0]["completeness"]},
               "review_tasks": dict(Counter(t["kind"] for r in records for t in r["review_tasks"]))}
    return {"kind": "match-records", "schema_version": 1, "batch_id": batch,
            "revision": revision, "inputs": inputs, "records": records, "summary": summary,
            "automatic_confirmation": False, "fingerprint": fingerprint([inputs, records])}
