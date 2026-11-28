"""Build the application's real SQLite database using only Python's standard library."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from .catalog_assets import plan_assets
from .catalog_snapshots import load_snapshots
from .offline_schema import ensure_schema

INDEX_URL = "https://wcbk.top/api/jinge/wiki/public/mingshi-index.json"


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def packed(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def identity(value: str) -> str:
    return str(uuid5(NAMESPACE_URL, value))


def store_source(data_dir: Path, snapshot: dict) -> str:
    suffix = Path(snapshot["filename"]).suffix
    relative = Path("assets/sources") / (snapshot["sha256"] + suffix)
    destination = data_dir / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != snapshot["sha256"]:
            raise ValueError("已保存来源快照校验失败，未覆盖原文件")
    else:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                temporary = Path(output.name)
                output.write(snapshot["raw"])
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(destination)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)
    return relative.as_posix()


def register_sources(connection: sqlite3.Connection, data_dir: Path, snapshots: dict) -> None:
    for key, snapshot in snapshots.items():
        relative = store_source(data_dir, snapshot)
        connection.execute("""INSERT INTO catalog_sources
            (id, name, source_url, sha256, relative_path, acquired_at, imported_at)
            VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
            (snapshot["sha256"], key, snapshot["source_url"], snapshot["sha256"],
             relative, snapshot["acquired_at"], timestamp()))


def import_characters(connection: sqlite3.Connection, snapshots: dict) -> tuple[dict, dict]:
    by_id, by_name = {}, {}
    for row in snapshots["mingshi-index"]["data"]:
        source_id = str(row["id"])
        existing = connection.execute("SELECT id, source_sha256 FROM characters WHERE source_name=? AND source_id=?",
                                      ("wcbk.top", source_id)).fetchone()
        if existing and existing["source_sha256"] != snapshots["mingshi-index"]["sha256"]:
            raise ValueError(f"名士来源快照冲突：{row['name']}，未覆盖原记录")
        character_id = existing["id"] if existing else identity(INDEX_URL + "#" + source_id)
        connection.execute("""INSERT INTO characters
            (id, name, source_name, source_id, source_url, source_sha256, verification_status)
            VALUES (?, ?, 'wcbk.top', ?, ?, ?, 'source_only') ON CONFLICT(source_name, source_id) DO NOTHING""",
            (character_id, row["name"], source_id, INDEX_URL, snapshots["mingshi-index"]["sha256"]))
        connection.execute("""INSERT INTO character_source_mappings
            (id, character_id, source_name, source_id) VALUES (?, ?, 'wcbk.top', ?)
            ON CONFLICT(source_name, source_id) DO NOTHING""", (character_id, character_id, source_id))
        by_id[source_id] = character_id
        by_name[row["name"]] = character_id
    return by_id, by_name


def import_details(connection: sqlite3.Connection, snapshots: dict, by_id: dict) -> None:
    source_id = snapshots["mingshi"]["sha256"]
    for row in snapshots["mingshi"]["data"]:
        character_id = by_id[str(row["id"])]
        detail_id = identity(f"{character_id}|{source_id}")
        connection.execute("""INSERT INTO character_details
            (id, character_id, source_snapshot_id, rarity, role, dynasty, panel_json,
             release_date, skill_updated_on, raw_json, verification_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'source_only')
            ON CONFLICT(character_id, source_snapshot_id) DO NOTHING""",
            (detail_id, character_id, source_id, row.get("rarityName"), row.get("roleName"),
             row.get("dynasty"), packed(row.get("panel", {})), row.get("releaseDate"),
             row.get("skillUpdatedOn"), packed(row)))
        for position, skill in enumerate(row.get("skills", [])):
            connection.execute("""INSERT INTO character_skills
                (id, detail_id, position, name, kind, raw_json) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(detail_id, position) DO NOTHING""",
                (identity(f"{detail_id}|{position}"), detail_id, position,
                 skill.get("name", ""), skill.get("kind"), packed(skill)))
    for kind in ("lingshi", "lingqi"):
        for row in snapshots[kind]["data"]:
            source_entity_id = str(row["suitid"] if kind == "lingqi" else row["id"])
            snapshot_id = snapshots[kind]["sha256"]
            connection.execute("""INSERT INTO catalog_items
                (id, kind, source_id, source_snapshot_id, name, raw_json, verification_status)
                VALUES (?, ?, ?, ?, ?, ?, 'source_only')
                ON CONFLICT(kind, source_id, source_snapshot_id) DO NOTHING""",
                (identity(f"{kind}|{source_entity_id}|{snapshot_id}"), kind, source_entity_id,
                 snapshot_id, row.get("name", ""), packed(row)))


def verify_catalog(connection: sqlite3.Connection, data_dir: Path) -> dict:
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    foreign_keys = [tuple(row) for row in connection.execute("PRAGMA foreign_key_check")]
    if integrity != "ok" or foreign_keys:
        raise ValueError("数据库完整性或外键检查未通过")
    counts = {name: connection.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
              for name in ("characters", "character_source_mappings", "character_details", "character_skills", "visual_assets")}
    counts.update({kind: connection.execute("SELECT COUNT(*) FROM catalog_items WHERE kind=?", (kind,)).fetchone()[0]
                   for kind in ("lingshi", "lingqi")})
    image_states = [dict(row) for row in connection.execute(
        "SELECT asset_kind, status, verification_status, COUNT(*) AS count FROM visual_assets GROUP BY asset_kind, status, verification_status")]
    missing_files = []
    rows = list(connection.execute("SELECT id, relative_path, sha256 FROM catalog_sources"))
    rows += list(connection.execute("SELECT id, relative_path, sha256 FROM visual_assets WHERE status='downloaded'"))
    for row in rows:
        path = (data_dir / row["relative_path"]).resolve()
        if (not path.is_relative_to(data_dir.resolve()) or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]):
            missing_files.append(row["id"])
    failures = [dict(row) for row in connection.execute(
        "SELECT id, source_url, error FROM visual_assets WHERE status='failed'")]
    return {"integrity": integrity, "foreign_key_errors": foreign_keys, "counts": counts,
            "image_states": image_states, "invalid_files": missing_files, "failed_downloads": failures}


def build_catalog(source_dir: Path, data_dir: Path, download_images: bool = False, include_cats: bool = False) -> dict:
    snapshots = load_snapshots(source_dir)
    data_dir = data_dir.expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    database_path = data_dir / "assistant.db"
    connection = sqlite3.connect(database_path, timeout=30, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        ensure_schema(connection)
        connection.execute("BEGIN IMMEDIATE")
        try:
            register_sources(connection, data_dir, snapshots)
            by_id, by_name = import_characters(connection, snapshots)
            import_details(connection, snapshots, by_id)
            planned = plan_assets(connection, snapshots, by_id, by_name, include_cats)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        if download_images:
            from .catalog_download import download_assets
            download_assets(connection, data_dir)
        report = {"generated_at": timestamp(), "database": str(database_path),
                  "source_snapshot_date": "2026-11-26", **planned,
                  **verify_catalog(connection, data_dir)}
        report["source_characters"] = connection.execute(
            "SELECT COUNT(*) FROM characters WHERE source_name='wcbk.top'").fetchone()[0]
        report["image_decode_complete"] = all(row["status"] == "downloaded" and
            row["verification_status"] == "decoded" for row in report["image_states"])
        report["status"] = "partial" if (report["source_characters"] != 146 or report["invalid_files"] or
            report["failed_downloads"] or report["warnings"] or not report["image_decode_complete"]) else "complete"
        report_path = data_dir / "catalog-build-report.json"
        temporary = report_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(report_path)
        return report
    finally:
        connection.close()
