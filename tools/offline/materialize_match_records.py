"""Materialize all reviewed matches, including unknown/incomplete ones (G27b).

Runs the trusted JS state engine against the frozen review packet, verifies source
images, joins only current identity sightings and atomically writes one local JSON.
No OCR, identity ingest, database update or automatic confirmation is performed.
"""
from __future__ import annotations

import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'backend/src'), str(Path(__file__).resolve().parent)]


import argparse
import hashlib
from html.parser import HTMLParser
import json
import subprocess

from wangchuan.match_records import materialize, fingerprint
from wangchuan.match_record_store import save_snapshot


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class PacketParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "capture-review-data":
            self.active = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)


def load_packet(page):
    parser = PacketParser()
    parser.feed(page)
    return json.loads("".join(parser.parts))


def evidence_signature(evidence):
    """Compare frozen fact proposals while ignoring presentation URLs."""
    keys = ("level", "result", "frame_id", "sha256", "row_index", "bbox_px", "sequence")
    return {p["match_id"]: [{k: e[k] for k in keys if k in e} for e in p.get("evidence", [])]
            for p in evidence.get("proposals", [])}


def verify_images(records, packet, data_dir):
    frames = {f["frame_id"]: f for f in packet["frames"]}
    refs = {}

    def collect(value):
        if isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            if value.get("previous_frame_id"):
                previous = frames.get(value["previous_frame_id"])
                if not previous:
                    raise ValueError("pick event previous frame missing")
                refs[previous["frame_id"]] = previous["sha256"]
            if value.get("frame_id") and value.get("sha256"):
                fid = value["frame_id"]
                if fid in refs and refs[fid] != value["sha256"]:
                    raise ValueError("conflicting source hashes")
                refs[fid] = value["sha256"]
            for item in value.values():
                collect(item)
    for record in records:
        collect(record["fields"])
        collect(record["result_proposals"])
    for fid, expected in refs.items():
        frame = frames[fid]
        relative = frame.get("relative_path")
        if not relative:
            # Frozen packets use a relative URL from the review page to the original image.
            raise ValueError("frozen frame lacks its data-root relative_path")
        target = (data_dir / relative).resolve()
        if not target.is_relative_to(data_dir.resolve()):
            raise ValueError("source image path escapes data directory")
        if sha(target.read_bytes()) != expected:
            raise ValueError("source image content SHA mismatch")
    return len(refs)


def run(args):
    review_raw = args.review.read_bytes()
    identity_raw = args.identities.read_bytes()
    page_raw = args.review_page.read_bytes()
    evidence_raw = args.evidence.read_bytes() if args.evidence else None
    evidence = json.loads(evidence_raw) if evidence_raw else None
    packet = load_packet(page_raw.decode("utf-8"))
    if evidence:
        frozen = packet.get("result_evidence")
        if (not frozen or frozen.get("fingerprint") != evidence.get("inputs", {}).get("fingerprint")
                or evidence_signature(frozen) != evidence_signature(evidence)):
            raise ValueError("result evidence differs from frozen review packet")
    proc = subprocess.run([args.node, str(ROOT / "tools/review/verify_capture_review.cjs"),
                           str(args.review_page), str(args.review)],
                          capture_output=True, timeout=45)
    if proc.returncode:
        raise ValueError(proc.stderr.decode("utf-8", errors="replace").strip())
    review = json.loads(proc.stdout)
    snapshot = materialize(review, json.loads(identity_raw), evidence,
                          review_sha256=sha(review_raw), identity_sha256=sha(identity_raw),
                          evidence_sha256=sha(evidence_raw) if evidence_raw else None)
    # Changes in either Python semantics or the JS confirmation rules invalidate derived output.
    code_files = [ROOT / "backend/src/wangchuan/match_records.py",
                  ROOT / "backend/src/wangchuan_replay/identities.py",
                  ROOT / "backend/src/wangchuan/match_record_store.py", Path(__file__),
                  *[ROOT / "tools/review" / name for name in ("verify_capture_review.cjs", "capture_review.js",
                      "capture_record_review.js", "capture_record_review_v4.js", "capture_result_evidence_v5.js")]]
    snapshot["inputs"]["implementation_sha256"] = fingerprint({f.name: sha(f.read_bytes()) for f in code_files})
    snapshot["inputs"]["review_page_sha256"] = sha(page_raw)
    for record in snapshot["records"]:
        record.pop("content_sha256")
        record["content_sha256"] = fingerprint(record)
    snapshot["source_images_verified"] = verify_images(snapshot["records"], packet, args.data_dir)
    snapshot["fingerprint"] = fingerprint([snapshot["inputs"], snapshot["records"]])
    protected = [args.review, args.identities, args.review_page, args.evidence]
    if any(p and args.output.resolve() == p.resolve() for p in protected):
        raise ValueError("output must not replace an input")
    changed = save_snapshot(args.output, snapshot)
    return {"changed": changed, "revision": review["revision"], "summary": snapshot["summary"],
            "source_images_verified": snapshot["source_images_verified"], "fingerprint": snapshot["fingerprint"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--review-page", type=Path, required=True)
    parser.add_argument("--identities", type=Path, required=True)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args), ensure_ascii=False))
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"materialization failed: {error}\n")


if __name__ == "__main__":
    main()
