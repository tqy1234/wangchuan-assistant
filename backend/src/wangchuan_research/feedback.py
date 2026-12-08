"""One explicit, local feedback round; hypotheses never become game knowledge.

The database may be separate from CaseStore. Case dictionaries are frozen
snapshots, not handles to a writable case/knowledge store. No inference, model,
network, outcome-driven strategy discovery or retrospective advice is involved.
"""
from __future__ import annotations

from copy import deepcopy
import json

from .cases import _SQLiteStore, _fact_sha, _json, _revision, _sha, _text

POLICY_VERSION = "review-process-v1"


def _case_snapshot(case):
    if not isinstance(case, dict):
        raise ValueError("CaseStore.get snapshot required")
    for key in ("case_id", "batch_id", "match_id"):
        _text(case.get(key), key)
    _revision(case.get("revision"))
    raw = case.get("raw_record")
    meta = case.get("metadata", {})
    if (not isinstance(raw, dict) or raw.get("batch_id") != case["batch_id"]
            or raw.get("match_id") != case["match_id"]
            or case["case_id"] != "case_" + _sha([case["batch_id"], case["match_id"]])
            or meta.get("facts_sha256") != _fact_sha(raw)
            or not meta.get("sources")):
        raise ValueError("invalid case provenance")
    return json.loads(_json(case))


def _group(case):
    raw = case["raw_record"]
    side = raw.get("our_screen_side")
    if side not in ("left", "right") or raw.get("completeness", {}).get("association_confirmed") is not True:
        return None
    opponent = raw.get("players", {}).get("right" if side == "left" else "left", {})
    session = raw.get("session_id")
    identity = opponent.get("value") if opponent.get("status") == "confirmed" else None
    if not isinstance(session, str) or not session.strip() or not isinstance(identity, str) or not identity.strip():
        return None
    return session, identity


class FeedbackStore(_SQLiteStore):
    """Feedback → proposed → evaluated → active, with an auditable rollback.

    Each candidate has at most one evaluation input set. Repeating identical
    work returns the stored result. A changed KB needs a new candidate/round.
    active and history are read-only properties containing decoded dictionaries.
    """

    def __init__(self, path):
        super().__init__(path)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS research_feedback (
                id TEXT PRIMARY KEY, case_id TEXT NOT NULL, case_revision INTEGER NOT NULL,
                analysis_context_sha TEXT NOT NULL, rating TEXT NOT NULL, reason TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS research_policies (
                id TEXT PRIMARY KEY, text TEXT NOT NULL, status TEXT NOT NULL,
                knowledge_version TEXT NOT NULL, payload_json TEXT NOT NULL,
                evaluation_json TEXT, evaluation_sha TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS research_policy_history (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL,
                policy_id TEXT NOT NULL, previous_policy_id TEXT, reviewer TEXT NOT NULL,
                knowledge_version TEXT NOT NULL)""")

    def add_feedback(self, case_id, case_revision, analysis_context_sha, rating, reason) -> str:
        _text(case_id, "case_id")
        _revision(case_revision)
        _text(analysis_context_sha, "analysis_context_sha")
        _text(reason, "reason")
        if rating not in ("useful", "wrong", "insufficient"):
            raise ValueError("rating must be useful/wrong/insufficient")
        fields = [case_id, case_revision, analysis_context_sha, rating, reason]
        fid = "feedback_" + _sha(fields)
        with self._transaction() as db:
            db.execute("INSERT OR IGNORE INTO research_feedback VALUES (?,?,?,?,?,?)", (fid, *fields))
        return fid

    def list_feedback(self, case_id=None) -> list[dict]:
        with self._transaction() as db:
            if case_id is None:
                rows = db.execute("SELECT * FROM research_feedback ORDER BY rowid")
            else:
                rows = db.execute("SELECT * FROM research_feedback WHERE case_id=? ORDER BY rowid", (case_id,))
            return [dict(r) for r in rows]

    def propose(self, case: dict, feedback_id, knowledge_version) -> str:
        case = _case_snapshot(case)
        _text(knowledge_version, "knowledge_version")
        with self._transaction() as db:
            feedback = db.execute("SELECT * FROM research_feedback WHERE id=?", (feedback_id,)).fetchone()
            if feedback is None:
                raise KeyError(feedback_id)
            if (feedback["case_id"], feedback["case_revision"]) != (case["case_id"], case["revision"]):
                raise ValueError("feedback case/revision mismatch")
            category = "data_quality" if case["missing"] or feedback["rating"] == "insufficient" else "review_process"
            text = ("复盘前列出未确认字段、局关联及证据来源；先补核对项，再解释已审核事实。"
                    if category == "data_quality" else
                    "复盘时逐项引用已审核事实和来源，明确未知项，并记录人工对解释是否有用的评价。")
            pid = "policy_" + _sha([case["case_id"], case["revision"],
                                      case["metadata"]["facts_sha256"], feedback_id,
                                      knowledge_version, POLICY_VERSION])
            payload = {"policy_version": POLICY_VERSION, "version": 1, "round": 1,
                "category": category, "hypothesis": True, "feedback_id": feedback_id,
                "analysis_context_sha": feedback["analysis_context_sha"],
                "case_id": case["case_id"], "case_revision": case["revision"],
                "source_sha": case["metadata"]["source_sha"],
                "source_revision": case["source_revision"],
                "knowledge_version": knowledge_version, "case_snapshot": case,
                "limitations": ["no_new_game_mechanics", "no_causal_or_counter_claims",
                                "one_round_only", "human_review_required"]}
            db.execute("INSERT OR IGNORE INTO research_policies VALUES (?,?,?,?,?,NULL,NULL)",
                       (pid, text, "proposed", knowledge_version, _json(payload)))
            return pid

    @staticmethod
    def _policy(row):
        return {"id": row["id"], "text": row["text"], "status": row["status"],
                **json.loads(row["payload_json"]),
                "evaluation": json.loads(row["evaluation_json"]) if row["evaluation_json"] else None}

    def policies(self) -> list[dict]:
        with self._transaction() as db:
            return [self._policy(r) for r in db.execute("SELECT * FROM research_policies ORDER BY rowid")]

    def evaluate(self, policy_id, cases: list[dict], knowledge_version) -> dict:
        _text(knowledge_version, "knowledge_version")
        if not isinstance(cases, list):
            raise ValueError("case snapshots list required")
        snapshots = sorted((_case_snapshot(c) for c in cases), key=lambda c: c["case_id"])
        if len({c["case_id"] for c in snapshots}) != len(snapshots):
            raise ValueError("duplicate evaluation case")
        # Provenance is part of the frozen evaluation input, including file hashes.
        evaluation_sha = _sha([policy_id, knowledge_version, snapshots])
        with self._transaction() as db:
            row = db.execute("SELECT * FROM research_policies WHERE id=?", (policy_id,)).fetchone()
            if row is None:
                raise KeyError(policy_id)
            if row["knowledge_version"] != knowledge_version:
                raise ValueError("knowledge version changed; propose a new policy")
            if row["evaluation_json"]:
                if row["evaluation_sha"] != evaluation_sha:
                    raise ValueError("one evaluation round only; inputs changed")
                return json.loads(row["evaluation_json"])
            seed = json.loads(row["payload_json"])["case_snapshot"]
            seed_group = _group(seed)
            groups = [_group(c) for c in snapshots]
            isolation_known = bool(snapshots) and seed_group is not None and all(g is not None for g in groups)
            held_out = []
            excluded = []
            if isolation_known:
                for case, group in zip(snapshots, groups):
                    # Both axes must differ, including from every case used to propose.
                    same = (case["case_id"] == seed["case_id"] or group[0] == seed_group[0]
                            or group[1] == seed_group[1])
                    (excluded if same else held_out).append(case["case_id"])
            result = {"policy_id": policy_id, "policy_version": POLICY_VERSION,
                "knowledge_version": knowledge_version, "round": 1, "status": "evaluated",
                "input_sha256": evaluation_sha, "case_count": len(snapshots),
                "cases": [{"case_id": c["case_id"], "case_revision": c["revision"],
                           "source_revision": c["source_revision"],
                           "sources": c["metadata"]["sources"],
                           "facts_sha256": c["metadata"]["facts_sha256"]} for c in snapshots],
                "data_quality": {"status": "measured" if snapshots else "unmeasured",
                    "cases_with_missing": sum(bool(c["missing"]) for c in snapshots),
                    "missing_field_count": sum(len(c["missing"]) for c in snapshots)},
                "session_opponent_isolation": {
                    "status": "measured" if isolation_known else "unmeasured",
                    "held_out_case_ids": held_out, "excluded_case_ids": excluded,
                    "reason": None if isolation_known else "missing_confirmed_session_or_opponent_groups"},
                "system_advice": {"status": "unmeasured", "reason": "no_registered_historical_system_advice"},
                "policy_effect": {"status": "unmeasured", "reason": "no_prospective_policy_comparison"},
                "win_rate": {"status": "unmeasured", "reason": "outcomes_do_not_establish_policy_effect"},
                "causality": {"status": "unmeasured"},
                "applied_to_cases": False, "applied_to_knowledge": False}
            db.execute("""UPDATE research_policies SET status='evaluated', evaluation_json=?,
                evaluation_sha=? WHERE id=?""", (_json(result), evaluation_sha, policy_id))
            return deepcopy(result)

    def activate(self, policy_id, reviewer, knowledge_version) -> None:
        _text(reviewer, "explicit reviewer")
        _text(knowledge_version, "knowledge_version")
        with self._transaction() as db:
            row = db.execute("SELECT * FROM research_policies WHERE id=?", (policy_id,)).fetchone()
            if row is None:
                raise KeyError(policy_id)
            if row["knowledge_version"] != knowledge_version:
                raise ValueError("knowledge version changed; old policy cannot be activated")
            if row["status"] == "active":
                return
            if row["status"] != "evaluated" or not row["evaluation_json"]:
                raise ValueError("only an evaluated policy can be activated")
            active = db.execute("SELECT id FROM research_policies WHERE status='active'").fetchone()
            previous = active["id"] if active else None
            db.execute("UPDATE research_policies SET status='inactive' WHERE status='active'")
            db.execute("UPDATE research_policies SET status='active' WHERE id=?", (policy_id,))
            db.execute("""INSERT INTO research_policy_history
                (action,policy_id,previous_policy_id,reviewer,knowledge_version) VALUES (?,?,?,?,?)""",
                       ("activate", policy_id, previous, reviewer, knowledge_version))

    def rollback(self, reviewer) -> None:
        """Undo the current activation, restoring its predecessor (or no policy)."""
        _text(reviewer, "explicit reviewer")
        with self._transaction() as db:
            last = db.execute("SELECT * FROM research_policy_history ORDER BY sequence DESC LIMIT 1").fetchone()
            # Repeating rollback is a no-op, rather than unwinding multiple rounds.
            if last is None or last["action"] == "rollback":
                return
            active = db.execute("SELECT * FROM research_policies WHERE status='active'").fetchone()
            if active is None:
                return
            previous = last["previous_policy_id"]
            if previous:
                prior = db.execute("SELECT * FROM research_policies WHERE id=?", (previous,)).fetchone()
                # A rollback cannot silently reactivate a different knowledge version.
                if prior["knowledge_version"] != active["knowledge_version"]:
                    previous = None
            db.execute("UPDATE research_policies SET status='rolled_back' WHERE id=?", (active["id"],))
            if previous:
                db.execute("UPDATE research_policies SET status='active' WHERE id=?", (previous,))
            db.execute("""INSERT INTO research_policy_history
                (action,policy_id,previous_policy_id,reviewer,knowledge_version) VALUES (?,?,?,?,?)""",
                       ("rollback", active["id"], previous, reviewer, active["knowledge_version"]))

    @property
    def active(self) -> dict | None:
        with self._transaction() as db:
            row = db.execute("SELECT * FROM research_policies WHERE status='active'").fetchone()
            return self._policy(row) if row else None

    @property
    def history(self) -> list[dict]:
        with self._transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM research_policy_history ORDER BY sequence")]
