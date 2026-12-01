"""Contract tests for the static capture review page builder."""
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_capture_review import build, safe_relative_url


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

    def test_evidence_path_cannot_escape_data_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            page = data / "review.html"
            with self.assertRaises(ValueError):
                safe_relative_url(page, data, "../outside.png")


if __name__ == "__main__":
    unittest.main()
