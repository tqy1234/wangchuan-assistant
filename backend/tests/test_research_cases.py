"""Portable research prototype checks: synthetic facts only, no images/network/ADB."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from wangchuan_research.cases import CaseStore
from wangchuan_research.feedback import FeedbackStore
from wangchuan_replay.analysis import analysis_context, prepare_analysis, validate_context
from wangchuan_replay.reporting import html_report, markdown


def wrapper(value=None, confirmed=False):
    return {"value": value, "status": "confirmed" if confirmed else "unknown",
            "review_status": "reviewed" if confirmed else "pending",
            "origin": "explicit_human_review"}


def record(mid="match-a", *, side="left", known=True, revision=1, batch="batch-a"):
    fields = {"mode": wrapper("target", known),
              "result": wrapper({"value": "win", "origin": "manual_input",
                                  "manual_input": True, "source": None}, known)}
    for screen in ("left", "right"):
        fields["lineup_" + screen] = wrapper([{
            "character_id": "unit-shared", "name": "Synthetic Shared",
            "source": {"frame_id": "frame-" + screen, "sha256": "e" * 64,
                       "sequence": 21 if screen == "left" else 22,
                       "role": "lineup", "page_hint": "versus"}}], known)
        fields["ban_" + screen] = wrapper([{"character_id": "unit-ban-" + screen,
            "action_by": screen, "blocked_for": "right" if screen == "left" else "left"}], known)
        fields["pick_" + screen] = wrapper(None)
    return {"schema_version": 1, "record_key": "mr-" + mid, "batch_id": batch,
            "match_id": mid, "revision": revision, "session_id": "session-a",
            "observed_interval": {"first_sequence": 20, "last_sequence": 30,
                                  "first_captured_at": None, "last_captured_at": None},
            "our_screen_side": side, "outcome_type": wrapper(),
            "players": {"left": wrapper("player-self", known),
                        "right": wrapper("player-other", known)},
            "fields": fields, "result_proposals": [],
            "completeness": {"association_confirmed": known,
                             "lifecycle_resolved": False, "picks_complete": False},
            "missing": ["lifecycle_resolved", "picks_complete"], "review_tasks": [],
            "inputs": {"review_sha256": "r" * 64}, "content_sha256": "producer-hash"}


def packet(*rows, revision=1, batch="batch-a"):
    return {"kind": "match-records", "schema_version": 1, "batch_id": batch,
            "revision": revision, "records": list(rows), "automatic_confirmation": False,
            "inputs": {"review_sha256": "r" * 64}}


def source_sha(data, *, indent=None):
    return hashlib.sha256(json.dumps(data, indent=indent).encode()).hexdigest()


def advance(data, revision):
    out = deepcopy(data)
    out["revision"] = revision
    out["inputs"]["review_sha256"] = str(revision) * 64
    for raw in out["records"]:
        raw["revision"] = revision
        raw["inputs"] = deepcopy(out["inputs"])
        raw["content_sha256"] = "new-producer-hash"
    return out


class CasesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "cases.sqlite3"
        self.store = CaseStore(self.path)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def ingest(self, data):
        return self.store.import_records(data, source_sha(data))

    def test_incomplete_full_import_keeps_every_unknown_and_raw_file(self):
        data = packet(record(), record("unknown", known=False, side=None),
                      {"batch_id": "batch-a", "match_id": "empty", "revision": 1})
        original = deepcopy(data)
        source = self.root / "source.json"
        source.write_text(json.dumps(data), encoding="utf-8")
        before_bytes = source.read_bytes()
        digest = hashlib.sha256(before_bytes).hexdigest()
        self.assertEqual(self.store.import_records(data, digest),
                         {"total": 3, "created": 3, "updated": 0, "unchanged": 0})
        self.assertEqual(data, original)
        self.assertEqual(source.read_bytes(), before_bytes)
        rows = {r["match_id"]: r for r in self.store.list_cases()}
        self.assertEqual(len(rows), 3)
        unknown = self.store.get(rows["unknown"]["case_id"])
        self.assertIsNone(unknown["result"])
        self.assertIsNone(unknown["mode"])
        self.assertEqual(unknown["raw_record"], data["records"][1])
        self.assertEqual(unknown["metadata"]["source_sha"], digest)
        r = self.store.report(unknown["case_id"])["records"][0]
        self.assertEqual(r["lineup"], {"our": [], "opponent": []})
        self.assertEqual(r["evidence"], [])
        self.assertEqual(r["lifecycle"], "unknown")
        self.assertEqual(r["boundary_status"], "unknown")
        self.assertFalse(any(r["page_coverage"].values()))
        self.assertIsNone(r["result"]["value"])
        # Mutating returned data must never affect storage.
        unknown["raw_record"]["fields"].clear()
        self.assertTrue(self.store.get(unknown["case_id"])["raw_record"]["fields"])

    def test_left_right_mirror_and_manual_result_without_result_image(self):
        left = record("left", side="left")
        right = record("right", side="right")
        self.ingest(packet(left, right))
        for case in self.store.list_cases():
            report = self.store.report(case["case_id"])
            r = report["records"][0]
            screen = "left" if case["match_id"] == "left" else "right"
            self.assertEqual(r["lineup"]["our"][0]["source"]["frame_id"], "frame-" + screen)
            self.assertEqual(r["lineup"]["our"][0]["character_id"],
                             r["lineup"]["opponent"][0]["character_id"])
            self.assertEqual(next(b for b in r["bans"] if b["role"] == "our")["action_by"], screen)
            self.assertEqual(r["picks"], [])
            self.assertEqual(r["result"]["value"], "win")
            self.assertEqual(r["result"]["origin"], "manual_input")
            self.assertIsNone(r["result"]["source"])
            self.assertFalse(r["page_coverage"]["result"])
            self.assertEqual(r["boundary_status"], "confirmed")
            self.assertEqual(r["lifecycle"], "unknown")
            self.assertEqual(report["session_id"], "case:" + case["case_id"])
            self.assertEqual(report["revision"], case["revision"])
            validate_context(analysis_context(report))
            validate_context(prepare_analysis(report, knowledge_version="kb-1"))
            self.assertIn("frame-left", markdown(report))
            self.assertIn("frame-left", html_report(report, {}))

    def test_source_sequence_aliases_candidates_and_unavailable_media(self):
        raw = record()
        source = raw["fields"]["lineup_left"]["value"][0]["source"]
        source.update(frameID=source.pop("frame_id"), SHA=source.pop("sha256"))
        source.pop("sequence")
        source["path"] = "/synthetic/not-opened.png"
        raw["result_proposals"] = [{"frame_id": "history-candidate", "sha256": "f" * 64,
                                   "sequence": 100, "level": "history_row", "result": "loss"}]
        self.ingest(packet(raw))
        report = self.store.report(self.store.list_cases()[0]["case_id"])
        evidence = report["records"][0]["evidence"]
        left = next(e for e in evidence if e["frame_id"] == "frame-left")
        right = next(e for e in evidence if e["frame_id"] == "frame-right")
        self.assertEqual(left["sha256"], "e" * 64)
        self.assertEqual(left["sequence_basis"], "source_order_candidate")
        self.assertEqual(right["sequence"], 22)
        self.assertEqual(report["records"][0]["first_sequence"], 20)
        self.assertTrue(all(e["available"] is False and e["captured_at"] is None for e in evidence))
        self.assertEqual(next(e for e in evidence if e["frame_id"] == "history-candidate")["status"], "proposed")
        self.assertEqual(report["records"][0]["result"]["value"], "win")
        self.assertFalse(report["records"][0]["page_coverage"]["result"])

    def test_duplicate_revision_conflict_and_unchanged_facts(self):
        data = packet(record())
        self.ingest(data)
        cid = self.store.list_cases()[0]["case_id"]
        first = self.store.report(cid)
        self.assertEqual(self.ingest(data)["unchanged"], 1)
        self.store.import_records(data, source_sha(data, indent=2))
        self.assertEqual(len(self.store.get(cid)["metadata"]["sources"]), 2)
        newer = advance(data, 4)
        self.assertEqual(self.ingest(newer)["unchanged"], 1)
        self.assertEqual(self.store.get(cid)["revision"], 1)
        self.assertEqual(self.store.get(cid)["source_revision"], 4)
        self.assertEqual(self.store.report(cid), first)
        with self.assertRaisesRegex(ValueError, "older"):
            self.ingest(data)
        fork = deepcopy(newer)
        fork["records"][0]["fields"]["result"]["value"]["value"] = "loss"
        with self.assertRaisesRegex(ValueError, "same source revision"):
            self.ingest(fork)
        changed = advance(fork, 5)
        self.assertEqual(self.ingest(changed)["updated"], 1)
        case = self.store.get(cid)
        self.assertEqual((case["revision"], case["source_revision"], case["result"]), (2, 5, "loss"))
        self.assertEqual(len(case["metadata"]["versions"]), 2)
        self.assertNotEqual(self.store.report(cid)["content_sha256"], first["content_sha256"])

    def test_validation_atomicity_and_batch_separation(self):
        data = packet(record())
        self.ingest(data)
        original = self.store.list_cases()
        invalid = advance(packet(record(), record("b")), 2)
        invalid["records"][1]["batch_id"] = "wrong-batch"
        with self.assertRaises(ValueError):
            self.ingest(invalid)
        self.assertEqual(self.store.list_cases(), original)
        for bad in ({**data, "kind": "other"}, {**data, "schema_version": True},
                    {**data, "revision": True}, packet(record(), record())):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.ingest(bad)
        with self.assertRaises(ValueError):
            self.store.import_records(data, "not-a-file-sha")
        self.ingest(packet(record(batch="batch-b"), batch="batch-b"))
        self.assertEqual(len({c["case_id"] for c in self.store.list_cases()}), 2)
        with self.assertRaises(KeyError):
            self.store.get("missing")

    def test_real_materializer_output_and_role_only_evidence(self):
        from wangchuan.match_records import materialize, fingerprint
        source = {"frame_id": "synthetic-frame", "sha256": "synthetic-sha", "role": "bp"}
        human = {"mode": "target", "result": {"value": "loss", "origin": "human_reported", "source": None},
                 "lineup_left": [{"character_id": "unit-one", "source": source}],
                 "lineup_right": [{"character_id": "unit-one", "source": source}]}
        entry = {"match_id": "synthetic-match", "human_record": human,
                 "field_verdicts": {k: "correct" for k in human},
                 "review": {"association": "confirmed", "association_binding": fingerprint(
                     ["field-v1", "synthetic-session", "synthetic-match", 1, 4])}}
        review = {"kind": "capture-review", "schema_version": 3, "record_binding_version": "field-v1",
                  "revision": 3, "batch_id": "synthetic-batch", "manifest_fingerprint": "mf",
                  "assembly_fingerprint": "af", "record_fingerprint": "rf",
                  "frame_reviews": [{"frame_id": "synthetic-frame", "sha256": "synthetic-sha",
                                     "session_id": "synthetic-session", "sequence": 2}],
                  "assembled_matches": [entry], "structured_matches": [{"match_id": "synthetic-match",
                      "session_id": "synthetic-session", "our_side": "right",
                      "first_sequence": 1, "last_sequence": 4}], "matches": {"synthetic-match": {}}}
        data = materialize(review, {"kind": "player-identities", "schema_version": 1, "players": []},
                           None, review_sha256="review", identity_sha256="identities")
        self.assertEqual(self.ingest(data)["created"], 1)
        case = self.store.get(self.store.list_cases()[0]["case_id"])
        self.assertEqual(case["raw_record"], data["records"][0])
        projected = self.store.report(case["case_id"])
        r = projected["records"][0]
        self.assertEqual(r["result"]["origin"], "human_reported")
        self.assertEqual(r["result"]["value"], "loss")
        self.assertTrue(r["page_coverage"]["bp"])
        self.assertFalse(r["page_coverage"]["result"])
        self.assertEqual(r["picks"], [])
        self.assertEqual(r["evidence"][0]["sequence_status"], "candidate")
        validate_context(analysis_context(projected))

    def test_wal_persistence_and_concurrent_connections(self):
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.store._db.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        data = packet(record())
        with CaseStore(self.path) as second:
            def work(i):
                store = self.store if i % 2 else second
                store.import_records(data, source_sha(data))
                return store.get(store.list_cases()[0]["case_id"])
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(work, range(24)))
        self.assertTrue(all(c["revision"] == 1 for c in results))
        self.store.close()
        self.store.close()
        self.store = CaseStore(self.path)
        self.assertEqual(len(self.store.list_cases()), 1)
        self.assertEqual(len(self.store.get(results[0]["case_id"])["metadata"]["sources"]), 1)


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cases = CaseStore(self.root / "cases.sqlite3")
        self.path = self.root / "feedback.sqlite3"
        self.store = FeedbackStore(self.path)
        data = packet(record())
        self.cases.import_records(data, source_sha(data))
        self.case = self.cases.get(self.cases.list_cases()[0]["case_id"])

    def tearDown(self):
        self.store.close()
        self.cases.close()
        self.temp.cleanup()

    def candidate(self, *, rating="insufficient", kb="kb-1"):
        fid = self.store.add_feedback(self.case["case_id"], self.case["revision"],
                                      "analysis-context-sha", rating, "需要更清楚的来源说明")
        return fid, self.store.propose(self.case, fid, kb)

    def new_case(self, mid, session, opponent, *, known=True):
        raw = record(mid, known=known)
        raw["session_id"] = session
        raw["players"]["right"] = wrapper(opponent, known)
        data = packet(raw, batch="batch-a")
        # Distinct batches let independently frozen test snapshots coexist.
        data["batch_id"] = "batch-" + mid
        raw["batch_id"] = data["batch_id"]
        self.cases.import_records(data, source_sha(data))
        return self.cases.get(next(c["case_id"] for c in self.cases.list_cases() if c["match_id"] == mid))

    def test_feedback_candidate_evaluation_activation_rollback_persistence(self):
        before = self.cases.get(self.case["case_id"])
        fid, pid = self.candidate()
        self.assertEqual(self.candidate(), (fid, pid))
        self.assertEqual(len(self.store.list_feedback()), 1)
        self.assertEqual(self.store.list_feedback(self.case["case_id"])[0]["id"], fid)
        self.assertEqual(self.store.list_feedback("missing"), [])
        policy = self.store.policies()[0]
        self.assertEqual(policy["status"], "proposed")
        self.assertEqual(policy["category"], "data_quality")
        self.assertEqual(policy["source_sha"], before["metadata"]["source_sha"])
        with self.assertRaisesRegex(ValueError, "evaluated"):
            self.store.activate(pid, "reviewer-a", "kb-1")
        result = self.store.evaluate(pid, [self.case], "kb-1")
        self.assertEqual(result, self.store.evaluate(pid, [self.case], "kb-1"))
        for key in ("system_advice", "policy_effect", "win_rate", "causality"):
            self.assertEqual(result[key]["status"], "unmeasured")
        self.assertFalse(result["applied_to_cases"])
        with self.assertRaises(ValueError):
            self.store.activate(pid, "  ", "kb-1")
        with self.assertRaisesRegex(ValueError, "knowledge version"):
            self.store.activate(pid, "reviewer-a", "kb-2")
        self.assertIsNone(self.store.active)
        self.store.activate(pid, "reviewer-a", "kb-1")
        self.store.activate(pid, "reviewer-a", "kb-1")
        self.assertEqual(self.store.active["id"], pid)
        self.assertEqual(len(self.store.history), 1)
        self.store.close()
        self.store = FeedbackStore(self.path)
        self.assertEqual(self.store.active["id"], pid)
        self.assertEqual(len(self.store.list_feedback()), 1)
        self.store.rollback("reviewer-b")
        self.store.rollback("reviewer-b")
        self.assertIsNone(self.store.active)
        self.assertEqual(len(self.store.history), 2)
        self.assertEqual(self.store.policies()[0]["status"], "rolled_back")
        self.assertEqual(self.cases.get(self.case["case_id"]), before)

    def test_session_and_opponent_isolation_and_unknowns(self):
        same_session = self.new_case("same-session", "session-a", "opponent-new")
        same_opponent = self.new_case("same-opponent", "session-b", "player-other")
        isolated = self.new_case("isolated", "session-c", "opponent-new")
        _, pid = self.candidate()
        result = self.store.evaluate(pid, [self.case, same_session, same_opponent, isolated], "kb-1")
        isolation = result["session_opponent_isolation"]
        self.assertEqual(isolation["status"], "measured")
        self.assertEqual(isolation["held_out_case_ids"], [isolated["case_id"]])
        self.assertEqual(len(isolation["excluded_case_ids"]), 3)
        with self.assertRaisesRegex(ValueError, "one evaluation round"):
            self.store.evaluate(pid, [isolated], "kb-1")
        unknown = self.new_case("unknown", None, None, known=False)
        _, next_pid = self.candidate(kb="kb-2")
        unmeasured = self.store.evaluate(next_pid, [unknown], "kb-2")
        self.assertEqual(unmeasured["session_opponent_isolation"]["status"], "unmeasured")
        self.assertEqual(unmeasured["session_opponent_isolation"]["held_out_case_ids"], [])
        self.assertEqual(unmeasured["system_advice"]["status"], "unmeasured")

    def test_version_binding_validation_and_new_round(self):
        fid, pid = self.candidate()
        with self.assertRaisesRegex(ValueError, "knowledge version"):
            self.store.evaluate(pid, [self.case], "kb-2")
        with self.assertRaises(ValueError):
            self.store.add_feedback(self.case["case_id"], 1, "sha", "bad", "reason")
        with self.assertRaises(ValueError):
            self.store.add_feedback(self.case["case_id"], 1, "", "wrong", "reason")
        mismatch = deepcopy(self.case)
        mismatch["revision"] += 1
        with self.assertRaisesRegex(ValueError, "revision mismatch"):
            self.store.propose(mismatch, fid, "kb-1")
        forged = deepcopy(self.case)
        forged["raw_record"]["fields"]["mode"] = wrapper("changed", True)
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.store.propose(forged, fid, "kb-1")
        with self.assertRaises(ValueError):
            self.store.evaluate(pid, [self.case, self.case], "kb-1")
        self.store.evaluate(pid, [], "kb-1")
        self.store.activate(pid, "reviewer-a", "kb-1")
        new_pid = self.store.propose(self.case, fid, "kb-2")
        self.assertNotEqual(new_pid, pid)
        self.store.evaluate(new_pid, [self.case], "kb-2")
        self.store.activate(new_pid, "reviewer-a", "kb-2")
        self.store.rollback("reviewer-b")
        # Rollback must not activate an old knowledge version.
        self.assertIsNone(self.store.active)
        self.assertEqual(len(self.store.history), 3)

    def test_rollback_restores_same_version_and_concurrent_idempotency(self):
        _, first = self.candidate()
        self.store.evaluate(first, [self.case], "kb-1")
        self.store.activate(first, "reviewer-a", "kb-1")
        with FeedbackStore(self.path) as second:
            def work(i):
                store = self.store if i % 2 else second
                fid = store.add_feedback(self.case["case_id"], 1, "context-two", "wrong", "核对流程")
                return store.propose(self.case, fid, "kb-1")
            with ThreadPoolExecutor(max_workers=6) as pool:
                ids = list(pool.map(work, range(18)))
        self.assertEqual(len(set(ids)), 1)
        next_pid = ids[0]
        self.store.evaluate(next_pid, [self.case], "kb-1")
        self.store.activate(next_pid, "reviewer-b", "kb-1")
        self.store.rollback("reviewer-c")
        self.assertEqual(self.store.active["id"], first)
        self.assertEqual(len(self.store.history), 3)


if __name__ == "__main__":
    unittest.main()
