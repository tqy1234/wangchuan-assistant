"""Dependency-free checks: python -I tests/catalog/test_base_database.py"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))

import hashlib
import json
import sqlite3
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]

from wangchuan.base_catalog import import_characters, import_details, register_sources, verify_catalog
from wangchuan.catalog_assets import asset_url, plan_assets
from wangchuan.catalog_download import inspect_image
from wangchuan.catalog_snapshots import portrait_overrides, skin_entries
from wangchuan.offline_schema import FOUNDATION_DDL, ensure_schema


def snapshots():
    data = {
        "mingshi-index": [{"id": 1, "name": "合成测试名士"}],
        "mingshi": [{"id": 1, "name": "合成测试名士", "panel": {"speed": 100},
                     "skills": [{"name": "测试技能", "kind": "普攻", "levels": []}]}],
        "lingqi": [{"suitid": 1, "name": "测试灵器"}],
        "lingshi": [{"id": 1, "name": "测试九世灵"}],
        "images": {"mingshi": {"1": "1.webp"}},
    }
    result = {}
    for key, value in data.items():
        raw = json.dumps(value, ensure_ascii=False).encode()
        result[key] = {"data": value, "raw": raw, "sha256": hashlib.sha256(raw).hexdigest(),
                       "filename": key + ".json", "source_url": "https://example.test/" + key,
                       "acquired_at": "2026-11-26"}
    return result


class BaseDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.directory.name)
        self.db = sqlite3.connect(self.data_dir / "test.db", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        ensure_schema(self.db)

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    def test_import_is_idempotent_and_sources_are_preserved(self):
        source = snapshots()
        for _ in range(2):
            self.db.execute("BEGIN IMMEDIATE")
            register_sources(self.db, self.data_dir, source)
            by_id, by_name = import_characters(self.db, source)
            import_details(self.db, source, by_id)
            plan_assets(self.db, source, by_id, by_name)
            self.db.commit()
        report = verify_catalog(self.db, self.data_dir)
        self.assertEqual(report["counts"]["characters"], 1)
        self.assertEqual(report["counts"]["character_details"], 1)
        self.assertEqual(report["counts"]["character_skills"], 1)
        self.assertEqual(report["counts"]["visual_assets"], 1)
        self.assertEqual(report["invalid_files"], [])
        self.assertEqual(self.db.execute("SELECT verification_status FROM characters").fetchone()[0], "source_only")

    def test_upgrade_preserves_existing_characters(self):
        old = sqlite3.connect(":memory:", isolation_level=None)
        old.execute("PRAGMA foreign_keys=ON")
        for sql in FOUNDATION_DDL:
            old.execute(sql)
        old.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        old.execute("INSERT INTO alembic_version VALUES ('0001')")
        old.execute("INSERT INTO characters VALUES ('before', '已有名士', 'fixture', '1', 'https://example.test', 'a', 'source_only')")
        ensure_schema(old)
        self.assertEqual(old.execute("SELECT character_id FROM character_source_mappings").fetchone()[0], "before")
        self.assertEqual(old.execute("SELECT version_num FROM alembic_version").fetchone()[0], "0005")
        old.close()

    def test_unmanaged_database_is_not_modified(self):
        unknown = sqlite3.connect(":memory:", isolation_level=None)
        unknown.execute("CREATE TABLE important (value TEXT)")
        with self.assertRaises(ValueError):
            ensure_schema(unknown)
        self.assertEqual(unknown.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0], 1)
        unknown.close()

    def test_frontend_picture_overrides_are_kept(self):
        source = {"wiki-script": {"data": 'if(String(e)===`2178`)return a(`images/mingshi/special.webp?v=2`);'},
                  "skin-script": {"data": '{mingshi:`合成名士`,name:`测试皮肤`,file:`pf_001.webp`,image:`/assets/special.webp`}'}}
        self.assertEqual(portrait_overrides(source)["2178"], "images/mingshi/special.webp?v=2")
        self.assertEqual(skin_entries(source)[0]["image"], "/assets/special.webp")

    def test_image_header_dimensions_and_format_rejection(self):
        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff)
        raw = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        raw += chunk(b"IDAT", zlib.compress(b"\x00\x14\x64\x46")) + chunk(b"IEND", b"")
        self.assertEqual(inspect_image(raw)[:4], ("png", "image/png", 1, 1))
        with self.assertRaises(ValueError):
            inspect_image(b"<html>not an image</html>")

    def test_only_observed_wiki_image_origins_are_allowed(self):
        self.assertEqual(asset_url("images/mingshi/1.webp"), "https://wcbk.top/images/mingshi/1.webp")
        for url in ("http://wcbk.top/images/a.png", "https://example.test/images/a.png", "file:///tmp/a"):
            with self.assertRaises(ValueError):
                asset_url(url)


if __name__ == "__main__":
    unittest.main()
