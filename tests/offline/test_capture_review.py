"""Contract tests for the static capture review page builder."""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
_sys.path.insert(0, str(_PROJECT / 'tools/offline'))
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
import sys

from build_capture_review import build, bundle_result_evidence, safe_relative_url


class CaptureReviewBuilderTest(unittest.TestCase):
    def test_builds_hash_bound_page_with_relative_evidence_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            proposal = Path(tmp) / "runtime-data" / "capture-proposals" / "batch"
            assembly = proposal / "assemblies" / "assembly"
            assembly.mkdir(parents=True)
            (Path(tmp) / "runtime-data" / "evidence").mkdir()
            evidence = Path(tmp) / "runtime-data" / "evidence" / "a.png"
            evidence.write_bytes(b"png")
            sha = hashlib.sha256(b"png").hexdigest()
            frame = {"frame_id": "f1", "session_id": "s1", "sequence": 1, "relative_path": "evidence/a.png", "sha256": sha, "page_proposal": "battle", "mode_proposal": "target", "should_capture": "yes", "selected_for_match": True, "full_model": {"page_type": "battle", "max_softmax": 0.9}, "session_excluded_model": {"page_type": "battle", "max_softmax": 0.8}}
            (proposal / "manifest.json").write_text(json.dumps({"fingerprint": "m", "config": {}, "disabled_for_production": True, "frames": [frame]}), encoding="utf-8")
            (assembly / "frames.jsonl").write_text(json.dumps(frame) + "\n", encoding="utf-8")
            (assembly / "matches.json").write_text(json.dumps({"fingerprint": "a", "matches": [{"match_id": "m1", "session_id": "s1", "first_sequence": 1, "last_sequence": 1, "frame_ids": ["f1"], "evidence": {"battle": {"frame_id": "f1"}}}], "ungrouped_frame_ids": []}), encoding="utf-8")
            output = Path(tmp) / "review.html"
            result = build(proposal, output)
            self.assertEqual(result["frames"], 1)
            self.assertEqual(result["matches"], 1)
            html = output.read_text(encoding="utf-8")
            self.assertNotIn("__CAPTURE_REVIEW_DATA__", html)
            self.assertIn("capture-review-batch", html)
            self.assertIn("evidence/a.png", html)
            evidence.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "SHA256 mismatch"):
                build(proposal, output)


    def test_frozen_candidates_reject_tampered_crop_and_source(self):
        from build_capture_candidates import fingerprint, verify_packet
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "source.png").write_bytes(b"source")
            (root / "crop.png").write_bytes(b"crop")
            packet = {"sources": [{"relative_path": "source.png", "sha256": hashlib.sha256(b"source").hexdigest()}],
                      "items": [{"crop_path": "crop.png", "crop_sha256": hashlib.sha256(b"crop").hexdigest(), "candidates": []}]}
            packet["fingerprint"] = fingerprint(packet)
            verify_packet(packet, root, root)
            (root / "crop.png").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "crop SHA256"):
                verify_packet(packet, root, root)
            (root / "crop.png").write_bytes(b"crop")
            (root / "source.png").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "source SHA256"):
                verify_packet(packet, root, root)
            packet["sources"] = []
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                verify_packet(packet, root, root)

    def test_evidence_path_cannot_escape_data_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            page = data / "review.html"
            with self.assertRaises(ValueError):
                safe_relative_url(page, data, "../outside.png")


class ResultEvidenceBundleTest(unittest.TestCase):
    """G26: frozen result evidence is verified against the batch before it reaches the workbench."""

    def packet(self, root: Path, **overrides):
        evidence_dir = root / "result-evidence" / "abc"
        (evidence_dir / "crops").mkdir(parents=True, exist_ok=True)
        (evidence_dir / "crops" / "row.png").write_bytes(b"crop")
        (evidence_dir / "crops" / "banner.png").write_bytes(b"crop")
        row = {"time_text": "3分钟前", "bbox_px": [0, 0, 1, 1], "result": "win", "opponent_name": "Beta",
               "opponent_server": "South", "row_group_id": "row-1", "crop": "crops/row.png", "glyph_saturation": 0.3}
        packet = {"kind": "capture-result-evidence", "schema_version": 1, "manifest_fingerprint": "m",
                  "automatic_confirmation": False, "revision": 7, "thresholds": {},
                  "inputs": {"manifest_fingerprint": "m", "fingerprint": "f" * 64},
                  "settlements": [{"frame_id": "f1", "sha256": "s1", "crop": "crops/banner.png", "redness": 0.3}],
                  "histories": [{"frame_id": "f2", "sha256": "s2", "rows": [row]}],
                  "proposals": [{"match_id": "m1", "status": "proposal_for_unknown", "human_result": None, "evidence": [
                      {"level": "history_row", "result": "win", "frame_id": "f2", "sha256": "s2", "row_index": 0,
                       "bbox_px": [0, 0, 1, 1], "alignment": {"name": True}},
                      {"level": "settlement_tone", "result": "win", "frame_id": "f1", "sha256": "s1", "bbox_px": [0, 0, 1, 1]}]}],
                  "uncaptured_rows": [{"row_group_id": "row-1", "result": "win", "opponent_name": "Beta",
                                       "hint": {"kind": "possible_bp_forfeit_inside_match", "match_ids": ["m1"]},
                                       "occurrences": [{"frame_id": "f2", "row_index": 0, "sequence": 9}]}],
                  "players": {"m1": {"left": {"name": "Alpha", "server": "North", "votes": 3, "frames": 3}}},
                  "layout_checks": []}
        packet.update(overrides)
        path = evidence_dir / "result-evidence.json"
        path.write_text(json.dumps(packet), encoding="utf-8")
        return path

    def test_bundle_keeps_crops_relative_and_rejects_foreign_or_broken_packets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frames = {"f1": {"frame_id": "f1", "sha256": "s1", "session_id": "a"},
                      "f2": {"frame_id": "f2", "sha256": "s2", "session_id": "a"}}
            output = root / "review.html"
            bundle = bundle_result_evidence(self.packet(root), output, {"fingerprint": "m"}, frames, {"m1"})
            evidence = bundle["proposals"][0]["evidence"]
            self.assertEqual(evidence[0]["crop_url"], "result-evidence/abc/crops/row.png")
            self.assertEqual((evidence[0]["opponent_name"], evidence[0]["time_text"]), ("Beta", "3分钟前"))
            self.assertEqual(evidence[1]["crop_url"], "result-evidence/abc/crops/banner.png")
            self.assertEqual(bundle["uncaptured_rows"][0]["occurrences"][0]["sha256"], "s2")
            self.assertEqual(bundle["fingerprint"], "f" * 64)
            with self.assertRaises(ValueError):
                bundle_result_evidence(self.packet(root), output, {"fingerprint": "other"}, frames, {"m1"})
            with self.assertRaises(ValueError):
                bundle_result_evidence(self.packet(root), output, {"fingerprint": "m"}, frames, {"m2"})
            with self.assertRaises(ValueError):
                bundle_result_evidence(self.packet(root), output, {"fingerprint": "m"},
                                       {**frames, "f2": {**frames["f2"], "sha256": "changed"}}, {"m1"})
            with self.assertRaises(ValueError):
                bundle_result_evidence(self.packet(root, automatic_confirmation=True), output, {"fingerprint": "m"}, frames, {"m1"})
            path = self.packet(root)
            (path.parent / "crops" / "row.png").unlink()
            with self.assertRaises(ValueError):
                bundle_result_evidence(path, output, {"fingerprint": "m"}, frames, {"m1"})

    def test_player_sources_and_alternatives_are_bound_to_frames_and_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"frame_id": "f1", "sha256": "s1", "sequence": 1, "page_type": "versus",
                      "bbox_px": [1340, 810, 1730, 960], "name": "Beta", "server": "South",
                      "ocr_text": "Beta\nSouth", "confidence": .9}
            alternative = {**source, "frame_id": "f2", "sha256": "s2", "sequence": 2, "name": "Beta2"}
            candidate = {"name": "Beta", "server": "South", "votes": 1, "frames": 2, "sources": [source],
                         "alternatives": [{"name": "Beta2", "server": "South", "votes": 1, "sources": [alternative]}]}
            frames = {"f1": {"frame_id": "f1", "sha256": "s1", "session_id": "a", "sequence": 1},
                      "f2": {"frame_id": "f2", "sha256": "s2", "session_id": "a", "sequence": 2}}
            ranges = {"m1": {"session_id": "a", "first_sequence": 1, "last_sequence": 2}}
            def bundle(c=candidate, bounds=ranges):
                return bundle_result_evidence(self.packet(root, players={"m1": {"right": c}}), root / "review.html",
                                              {"fingerprint": "m"}, frames, {"m1"}, bounds)
            self.assertEqual(bundle()["players"]["m1"]["right"], candidate)
            for changes in ({"sha256": "forged"}, {"sequence": 99}, {"bbox_px": [0, 0, 0, 1]}):
                with self.assertRaises(ValueError):
                    bundle({**candidate, "alternatives": [{**candidate["alternatives"][0], "sources": [{**alternative, **changes}]}]})
            with self.assertRaises(ValueError):
                bundle(bounds={"m1": {"session_id": "a", "first_sequence": 1, "last_sequence": 1}})


if __name__ == "__main__":
    unittest.main()
