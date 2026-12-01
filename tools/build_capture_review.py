"""Build a static, hash-bound review page for a capture proposal batch.

The page is deliberately independent from the runtime database. It reads the
frozen frame and match proposal files, renders images by relative URL, and
stores only human review state in a downloadable sidecar.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def safe_relative_url(page: Path, data_dir: Path, relative_path: str) -> str:
    source = (data_dir / relative_path).resolve()
    if not source.is_relative_to(data_dir.resolve()):
        raise ValueError(f"evidence path escapes data directory: {relative_path}")
    return Path(__import__("os").path.relpath(source, page.parent)).as_posix()


def build(proposal_dir: Path, output: Path) -> dict:
    manifest = load_json(proposal_dir / "manifest.json")
    frames_path = proposal_dir / "assemblies"
    folders = sorted(path for path in frames_path.iterdir() if path.is_dir())
    if len(folders) != 1:
        raise ValueError("expected exactly one frozen assembly")
    assembly_dir = folders[0]
    frames = load_jsonl(assembly_dir / "frames.jsonl")
    matches = load_json(assembly_dir / "matches.json")
    if not frames or not matches.get("matches"):
        raise ValueError("proposal batch has no frames or candidate matches")
    data_dir = proposal_dir.parent.parent
    manifest_frames = {row["frame_id"]: row for row in manifest.get("frames", [])}
    if len(manifest_frames) != len(frames):
        raise ValueError("frozen manifest and assembly frame counts differ")
    for frame in frames:
        original = manifest_frames.get(frame["frame_id"])
        if not original or (frame["sha256"], frame["relative_path"], frame["session_id"], frame["sequence"]) != (
                original["sha256"], original["relative_path"], original["session_id"], original["sequence"]):
            raise ValueError(f"frame differs from frozen manifest: {frame['frame_id']}")
        source = (data_dir / frame["relative_path"]).resolve()
        if not source.is_relative_to(data_dir.resolve()):
            raise ValueError("evidence path escapes data directory")
        sha = hashlib.sha256()
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                sha.update(chunk)
        if sha.hexdigest() != frame["sha256"]:
            raise ValueError(f"evidence SHA256 mismatch: {frame['frame_id']}")
        frame["image_url"] = safe_relative_url(output, data_dir, frame["relative_path"])
    by_id = {frame["frame_id"]: frame for frame in frames}
    for match in matches["matches"]:
        for role, evidence in match.get("evidence", {}).items():
            if evidence["frame_id"] not in by_id:
                raise ValueError(f"match evidence not found: {evidence['frame_id']}")
            evidence["image_url"] = by_id[evidence["frame_id"]]["image_url"]
    bundle = {
        "batch": {
            "kind": "capture-review-batch",
            "schema_version": 1,
            "batch_id": proposal_dir.name,
            "manifest_fingerprint": manifest["fingerprint"],
            "assembly_fingerprint": matches["fingerprint"],
            "frame_count": len(frames),
            "match_count": len(matches["matches"]),
            "model_disabled_for_production": bool(manifest.get("disabled_for_production")),
            "config": manifest.get("config", {}),
        },
        "frames": frames,
        "matches": matches["matches"],
        "ungrouped_frame_ids": matches.get("ungrouped_frame_ids", []),
    }
    template = Path(__file__).with_name("capture_review.template.html").read_text(encoding="utf-8")
    script = Path(__file__).with_name("capture_review.js").read_text(encoding="utf-8")
    payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    if template.count("__CAPTURE_REVIEW_DATA__") != 1 or template.count("__CAPTURE_REVIEW_JS__") != 1:
        raise ValueError("review template placeholders are invalid")
    page = template.replace("__CAPTURE_REVIEW_DATA__", payload).replace("__CAPTURE_REVIEW_JS__", script)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page, encoding="utf-8")
    return {"output": str(output), "frames": len(frames), "matches": len(matches["matches"]),
            "manifest_fingerprint": manifest["fingerprint"], "assembly_fingerprint": matches["fingerprint"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proposal-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.proposal_dir.resolve(), args.output.resolve()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
