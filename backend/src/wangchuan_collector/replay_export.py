"""Portable, atomic evidence/report ZIP. Sources are pinned by LocalReplay first."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import zipfile

from wangchuan_replay.analysis import analysis_context
from wangchuan_replay.reporting import markdown
from .match_page import portable_page

MAX_IMAGE_BYTES = 20 * 1024**2


def export_report(report: dict, directory: Path, destination: Path) -> Path:
    destination, directory = Path(destination), Path(directory).resolve()
    if destination.suffix.lower() != ".zip":
        raise ValueError("报告请导出为ZIP，包内含HTML、Markdown、JSON和证据图片")
    destination.parent.mkdir(parents=True, exist_ok=True)
    refs = [e for r in report["records"] for e in r["evidence"]] + report["history_supplements"]
    media, urls, paths = {}, {}, {}
    for e in refs:
        if not e["available"]:
            continue
        path = (directory / e["path"]).resolve()
        if (not path.is_relative_to(directory / "images") or not path.is_file()
                or path.stat().st_size > MAX_IMAGE_BYTES):
            raise ValueError("报告引用图片缺失或路径无效，未生成报告包")
        hasher, size = hashlib.sha256(), 0
        with path.open('rb') as source:
            while chunk := source.read(1024**2):
                size += len(chunk)
                if size > MAX_IMAGE_BYTES:
                    raise ValueError('报告图片超出大小限制')
                hasher.update(chunk)
        if hasher.hexdigest() != e['sha256']:
            raise ValueError('报告图片SHA校验失败，未生成报告包')
        relative = f"media/{e['sha256']}.png"
        urls[e["frame_id"]] = relative
        media.setdefault(e["sha256"], path)
        paths[e["frame_id"]] = relative
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".replay-", suffix=".zip", delete=False) as temp:
            name = temp.name
        with zipfile.ZipFile(name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            manifest = []
            for sha, path in media.items():
                hasher, size = hashlib.sha256(), 0
                member = "media/" + sha + ".png"
                with path.open("rb") as source, archive.open(member, "w") as target:
                    while chunk := source.read(1024**2):
                        size += len(chunk)
                        if size > MAX_IMAGE_BYTES:
                            raise ValueError("报告图片超出大小限制")
                        hasher.update(chunk)
                        target.write(chunk)
                if hasher.hexdigest() != sha:
                    raise ValueError("报告图片SHA校验失败，未生成报告包")
                manifest.append({"path": member, "sha256": sha, "bytes": size})
            archive.writestr("report.html", portable_page(report, urls))
            archive.writestr("report.md", markdown(report))
            archive.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2))
            archive.writestr("analysis-context.json", json.dumps(analysis_context(report), ensure_ascii=False, indent=2))
            archive.writestr("manifest.json", json.dumps({"kind": "local-replay-bundle", "schema_version": 1,
                "session_id": report["session_id"], "report_revision": report["revision"],
                "report_sha256": report["content_sha256"], "media": manifest,
                "frame_paths": paths, "not_a_capture_protocol_v1_bundle": True}, ensure_ascii=False, indent=2))
        with open(name, "r+b") as temp:
            os.fsync(temp.fileno())
        os.replace(name, destination)
        name = None
        return destination
    finally:
        if name:
            Path(name).unlink(missing_ok=True)
