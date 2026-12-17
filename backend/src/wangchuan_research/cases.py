"""Read-only match-records adapter and local, versioned research case storage.

Only the standard library is used. ``source_sha`` is the caller's SHA256 of
imported file bytes, not a re-encoding of the packet. No media or raw file is
opened. Reports are snapshots for the existing analysis context projection.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import RLock
from . import case_edits


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _sha(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} required")
    return value


def _revision(value):
    if type(value) is not int or value < 0:
        raise ValueError("nonnegative integer revision required")
    return value


class _SQLiteStore:
    """One connection guarded for its entire transaction; independent stores coexist."""

    def __init__(self, path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._db = sqlite3.connect(str(path), timeout=5, check_same_thread=False,
                                   isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._closed = False
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")

    @contextmanager
    def _transaction(self):
        with self._lock:
            if self._closed:
                raise ValueError("store is closed")
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def close(self):
        with self._lock:
            if not self._closed:
                self._db.close()
                self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _field(raw, key):
    """Wrapper status is authoritative; an unconfirmed value remains raw only."""
    wrapper = raw.get("fields", {}).get(key, {})
    if not isinstance(wrapper, dict):
        return {"value": None, "status": "unknown"}
    out = deepcopy(wrapper)
    if wrapper.get("status") != "confirmed":
        out["value"], out["status"] = None, "unknown"
    return out


def _evidence(raw):
    refs = {}

    def walk(value, role, confirmed):
        if isinstance(value, list):
            for item in value:
                walk(item, role, confirmed)
        elif isinstance(value, dict):
            frame = value.get("frame_id") or value.get("frameID")
            if frame:
                digest = value.get("sha256") or value.get("SHA")
                key = (frame, digest, role)
                page = value.get("page_hint", "unknown")
                level = value.get("evidence_level") or value.get("level")
                if page == "unknown":
                    page = {"history_row": "history", "match_end": "result",
                            "result_page": "result"}.get(level, "unknown")
                if page == "unknown":
                    source_role = value.get("role")
                    page = {"bp": "bp", "bp_process": "bp", "versus": "versus",
                            "battle": "battle", "result": "result", "history": "history"}.get(
                                source_role, "unknown")
                sequence = value.get("sequence", value.get("first_sequence"))
                known = type(sequence) is int and sequence >= 1
                ref = {"frame_id": frame, "sha256": digest,
                       "role": value.get("role", role), "sequence": sequence if known else None,
                       "sequence_status": "source" if known else "candidate",
                       "sequence_basis": "source" if known else "source_order_candidate",
                       "page_hint": page, "captured_at": value.get("captured_at"),
                       "path": value.get("path"), "elapsed_ms": value.get("elapsed_ms"),
                       "available": False, "status": "confirmed" if confirmed else "proposed"}
                if key not in refs:
                    refs[key] = ref
            for key, item in value.items():
                if key != "canonical_mapping":
                    walk(item, role, confirmed)

    for key in sorted(raw.get("fields", {})):
        wrapper = _field(raw, key)
        if wrapper.get("status") == "confirmed":
            walk(wrapper.get("value"), key, True)
    walk(raw.get("result_proposals", []), "result_proposal", False)
    walk(raw.get("source_frames", []), "collector_source", False)
    out = list(refs.values())
    for index, ref in enumerate(out, 1):
        if ref["sequence"] is None:
            # A deterministic sorting candidate, explicitly not a capture sequence.
            ref["sequence"] = index
    return out


def _projection(raw):
    side = raw.get("our_screen_side")
    mapped = side in ("left", "right")
    other = "right" if side == "left" else "left"
    lineup, bans, picks = {"our": [], "opponent": []}, [], []
    players = {"our": None, "opponent": None}
    missing = list(raw.get("missing", []))
    warnings = ["lifecycle_unknown", "media_availability_not_checked"]
    if not mapped:
        missing.extend(("our_screen_side", "lineup_our", "lineup_opponent", "bans", "pick_order"))
    for role, screen in (("our", side), ("opponent", other)) if mapped else ():
        player = raw.get("players", {}).get(screen, {})
        players[role] = deepcopy(player) if player.get("status") == "confirmed" else None
        for kind in ("lineup", "ban", "pick"):
            field = _field(raw, kind + "_" + screen)
            values = field.get("value")
            if not isinstance(values, list):
                missing.append(kind + "_" + role)
                continue
            if kind == "lineup":
                lineup[role] = deepcopy(values)
                if len(values) != 5 or any(not isinstance(v, dict) or not v.get('name') for v in values):
                    missing.append('lineup_' + role)
            else:
                for value in values:
                    item = deepcopy(value)
                    item["screen_side"] = screen
                    item["role"] = role
                    if kind == "pick":
                        # Final lineup and list position never establish pick order.
                        if item.get("order_status") == "unknown" or not item.get("pick_no"):
                            missing.append("pick_order_" + role)
                    (bans if kind == "ban" else picks).append(item)
    if any(value is None for value in players.values()):
        missing.append('player_identity')
    evidence = _evidence(raw)
    if any(e["sequence_status"] == "candidate" for e in evidence):
        warnings.append("evidence_sequence_is_source_order_candidate")
    completeness = raw.get("completeness", {})
    boundary = "confirmed" if completeness.get("association_confirmed") is True else "unknown"
    if boundary != "confirmed":
        missing.append("confirmed_boundary")
    result, mode = _field(raw, "result"), _field(raw, "mode")
    if result['status'] != 'confirmed':
        missing.append('result')
    else:
        missing = [m for m in missing if m != 'result']
    if mode['status'] != 'confirmed':
        missing.append('mode')
    else:
        missing = [m for m in missing if m != 'mode']
    if mapped and all(len(lineup[r]) == 5 and all(x.get('name') for x in lineup[r]) for r in ('our', 'opponent')):
        missing = [m for m in missing if m not in ('lineup', 'lineup_left', 'lineup_right', 'lineup_our', 'lineup_opponent')]
    # Keep the original result object (including manual_input/origin/source).
    # Do not create a source merely because a human entered a result.
    if isinstance(result.get("value"), dict):
        payload = result.pop("value")
        result.update(payload)
    pages = {e["page_hint"] for e in evidence}
    return {"lifecycle": "unknown", "boundary_status": boundary,
            "our_screen_side": side, "mode": mode, "players": players,
            "lineup": lineup, "bans": bans, "picks": picks, "result": result,
            "missing": sorted(set(missing)), "warnings": warnings, "evidence": evidence,
            "page_coverage": {p: p in pages for p in ("bp", "versus", "battle", "result")}}


def _quality(raw):
    fields = raw.get("fields", {})
    return {"kind": raw.get('source_kind', 'reviewed_match_records'), "confirmed_fields": sum(
            isinstance(v, dict) and v.get("status") == "confirmed" for v in fields.values()),
            "unknown_fields": sum(not isinstance(v, dict) or v.get("status") != "confirmed"
                                  for v in fields.values()),
            "association_confirmed": raw.get("completeness", {}).get("association_confirmed") is True,
            "lifecycle": "unknown", "media_verified": False}


def _fact_sha(raw):
    # Export revision and file/producer hashes are provenance, not new facts.
    facts = {k: v for k, v in raw.items() if k not in
             ("revision", "inputs", "content_sha256")}
    return _sha(facts)


class CaseStore(_SQLiteStore):
    """Persist all matches, with monotone source revisions and immutable fact history.

    import_records returns total/created/updated/unchanged counts. A newer source
    containing identical facts updates provenance, but not the case revision.
    Same-revision forks and older batch revisions reject the whole transaction.
    """

    def __init__(self, path):
        super().__init__(path)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS research_batches (
                batch_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, packet_sha TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS research_cases (
                case_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, match_id TEXT NOT NULL,
                revision INTEGER NOT NULL, source_revision INTEGER NOT NULL,
                facts_sha TEXT NOT NULL, raw_json TEXT NOT NULL, UNIQUE(batch_id, match_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS research_case_versions (
                case_id TEXT NOT NULL, revision INTEGER NOT NULL, source_revision INTEGER NOT NULL,
                source_sha TEXT NOT NULL, facts_sha TEXT NOT NULL, raw_json TEXT NOT NULL,
                PRIMARY KEY(case_id, revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS research_case_imports (
                case_id TEXT NOT NULL, source_revision INTEGER NOT NULL, source_sha TEXT NOT NULL,
                case_revision INTEGER NOT NULL, inputs_json TEXT NOT NULL,
                PRIMARY KEY(case_id, source_revision, source_sha))""")
            case_edits.install(db)

    def import_records(self, packet: dict, source_sha: str) -> dict:
        if (not isinstance(packet, dict) or packet.get("kind") != "match-records"
                or type(packet.get("schema_version")) is not int or packet["schema_version"] != 1):
            raise ValueError("match-records schema 1 required")
        if (not isinstance(source_sha, str) or len(source_sha) != 64
                or any(c not in "0123456789abcdefABCDEF" for c in source_sha)):
            raise ValueError("source_sha must be the imported file SHA256")
        source_sha = source_sha.lower()
        # Detach the caller's data before validation and persistence.
        packet = json.loads(_json(packet))
        batch = _text(packet.get("batch_id"), "batch_id")
        revision = _revision(packet.get("revision"))
        records = packet.get("records")
        if not isinstance(records, list):
            raise ValueError("records list required")
        seen = set()
        for raw in records:
            if not isinstance(raw, dict):
                raise ValueError("record must be an object")
            mid = _text(raw.get("match_id"), "match_id")
            if mid in seen:
                raise ValueError("duplicate match_id")
            seen.add(mid)
            if raw.get("batch_id") != batch or _revision(raw.get("revision")) != revision:
                raise ValueError("record batch/revision mismatch")
            if not isinstance(raw.get("fields", {}), dict):
                raise ValueError("fields must contain confirmation wrappers")
            _projection(raw)  # Fail before writing if the shape cannot be projected.
        packet_sha = _sha(packet)
        counts = dict(total=len(records), created=0, updated=0, unchanged=0)
        with self._transaction() as db:
            previous = db.execute("SELECT * FROM research_batches WHERE batch_id=?", (batch,)).fetchone()
            if previous:
                if revision < previous["revision"]:
                    raise ValueError("older source revision")
                if revision == previous["revision"] and packet_sha != previous["packet_sha"]:
                    raise ValueError("same source revision has different content")
            if packet.get('inputs', {}).get('source_kind') == 'collector_candidate_report':
                prior_ids = {row[0] for row in db.execute('SELECT match_id FROM research_cases WHERE batch_id=?', (batch,))}
                if prior_ids - seen:
                    raise ValueError('candidate grouping changed; reconcile removed cases before import')
            for raw in records:
                mid = raw["match_id"]
                cid = "case_" + _sha([batch, mid])
                old = db.execute("SELECT * FROM research_cases WHERE case_id=?", (cid,)).fetchone()
                raw = case_edits.sync_source(db, cid, raw)
                facts_sha, raw_json = _fact_sha(raw), _json(raw)
                changed = old is None or old["facts_sha"] != facts_sha
                version = (old["revision"] + int(changed)) if old else 1
                counts["created" if old is None else "updated" if changed else "unchanged"] += 1
                db.execute("""INSERT INTO research_cases VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT(case_id) DO UPDATE SET revision=excluded.revision,
                    source_revision=excluded.source_revision, facts_sha=excluded.facts_sha,
                    raw_json=excluded.raw_json""",
                    (cid, batch, mid, version, revision, facts_sha, raw_json))
                if changed:
                    db.execute("INSERT INTO research_case_versions VALUES (?,?,?,?,?,?)",
                               (cid, version, revision, source_sha, facts_sha, raw_json))
                db.execute("INSERT OR IGNORE INTO research_case_imports VALUES (?,?,?,?,?)",
                           (cid, revision, source_sha, version,
                            _json({"packet": packet.get("inputs", {}), "record": raw.get("inputs", {})})))
            db.execute("""INSERT INTO research_batches VALUES (?,?,?) ON CONFLICT(batch_id)
                DO UPDATE SET revision=excluded.revision, packet_sha=excluded.packet_sha""",
                       (batch, revision, packet_sha))
        return counts

    def review_fields(self, case_id, *, expected_revision, changes, reviewer):
        _text(reviewer, 'reviewer')
        if len(reviewer) > 100:
            raise ValueError('reviewer too long')
        with self._transaction() as db:
            row = db.execute('SELECT * FROM research_cases WHERE case_id=?', (case_id,)).fetchone()
            if row is None:
                raise KeyError(case_id)
            if type(expected_revision) is not int or row['revision'] != expected_revision:
                raise ValueError('case revision changed; reload before review')
            current = json.loads(row['raw_json'])
            patch = case_edits.validate_changes(current, changes)
            if case_edits.same_values(current, patch):
                return {'case_id': case_id, 'revision': row['revision'], 'changed': False}
            source = db.execute('SELECT * FROM research_case_sources WHERE case_id=?', (case_id,)).fetchone()
            edit = case_edits.append_edit(db, case_id, source['epoch'], patch, reviewer)
            updated = case_edits.compose(db, case_id, json.loads(source['raw_json']), source['epoch'])
            revision = row['revision'] + 1
            facts_sha = _fact_sha(updated)
            latest = db.execute('SELECT source_sha FROM research_case_imports WHERE case_id=? ORDER BY rowid DESC LIMIT 1', (case_id,)).fetchone()
            db.execute('UPDATE research_cases SET revision=?,facts_sha=?,raw_json=? WHERE case_id=?',
                       (revision, facts_sha, _json(updated), case_id))
            db.execute('INSERT INTO research_case_versions VALUES (?,?,?,?,?,?)',
                       (case_id, revision, row['source_revision'], latest['source_sha'], facts_sha, _json(updated)))
            return {'case_id': case_id, 'revision': revision, 'review_id': edit, 'changed': True}

    @staticmethod
    def _summary(row):
        raw = json.loads(row["raw_json"])
        projection = _projection(raw)
        return {k: row[k] for k in ("case_id", "match_id", "batch_id", "revision", "source_revision")} | {
            "result": projection["result"].get("value"), "mode": projection["mode"].get("value"),
            "missing": projection["missing"], "source_quality": _quality(raw)}

    def list_cases(self) -> list[dict]:
        with self._transaction() as db:
            return [self._summary(row) for row in db.execute(
                "SELECT * FROM research_cases ORDER BY batch_id, match_id")]

    def get(self, case_id) -> dict:
        with self._transaction() as db:
            row = db.execute("SELECT * FROM research_cases WHERE case_id=?", (case_id,)).fetchone()
            if row is None:
                raise KeyError(case_id)
            imports = [dict(r) for r in db.execute("""SELECT source_revision, source_sha,
                case_revision, inputs_json FROM research_case_imports WHERE case_id=?
                ORDER BY source_revision, rowid""", (case_id,))]
            for item in imports:
                item["inputs"] = json.loads(item.pop("inputs_json"))
            versions = [dict(r) for r in db.execute("""SELECT revision, source_revision,
                source_sha, facts_sha FROM research_case_versions WHERE case_id=? ORDER BY revision""", (case_id,))]
            source = db.execute('SELECT * FROM research_case_sources WHERE case_id=?', (case_id,)).fetchone()
            reviews = [dict(r) for r in db.execute('SELECT * FROM research_case_edits WHERE case_id=? ORDER BY rowid', (case_id,))]
            for review in reviews:
                review['changes'] = json.loads(review.pop('changes_json'))
                review['source_current'] = review['source_epoch'] == source['epoch']
            return self._summary(row) | {"raw_record": json.loads(row["raw_json"]), "source_record": json.loads(source['raw_json']), "metadata": {
                "facts_sha256": row["facts_sha"], "source_sha": imports[-1]["source_sha"],
                "sources": imports, "versions": versions, 'field_reviews': reviews,
                'source_epoch': source['epoch'], 'source_conflicts': json.loads(source['conflicts_json'])}}

    def report(self, case_id) -> dict:
        case = self.get(case_id)
        raw = case["raw_record"]
        interval = raw.get("observed_interval", {})
        session = "case:" + case_id
        record = _projection(raw) | {"schema_version": 1,
            "record_key": raw.get("record_key") or case_id, "session_id": session,
            "revision": case["revision"], "first_sequence": interval.get("first_sequence"),
            "last_sequence": interval.get("last_sequence"),
            "observed_start": interval.get("first_captured_at"),
            "observed_end": interval.get("last_captured_at"), "source": "reviewed_match_records"}
        record["content_sha256"] = _sha(record)
        report = {"kind": "local-session-report", "schema_version": 1,
            "session_id": session, "session_state": "snapshot", "revision": case["revision"],
            "started_at": record["observed_start"], "ended_at": record["observed_end"],
            "records": [record], "history_supplements": [], "unassigned": [],
            "unassigned_observations": [], "limitations": ["lifecycle_unknown", "no_media_check"]}
        report["content_sha256"] = _sha(report)
        return report
