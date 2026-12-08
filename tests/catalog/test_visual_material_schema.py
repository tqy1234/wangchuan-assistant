"""Proposal constraints on synthetic in-memory fixtures; no user DB or images required."""

import sys as _sys
from pathlib import Path as _Path
_PROJECT = _Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(_PROJECT / 'backend/src'))
from pathlib import Path
import hashlib
import sqlite3
import unittest

SCHEMA = Path(__file__).resolve().parents[2] / "docs/schema/visual-materials.proposal.sql"


class VisualMaterialSchemaTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.execute("PRAGMA foreign_keys=ON")
        for table in ("characters", "visual_assets", "catalog_sources", "evidence", "annotation_slots", "recognition_reviews"):
            self.db.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)")
            self.db.execute(f"INSERT INTO {table} VALUES ('fixture')")
        self.db.executescript(SCHEMA.read_text(encoding="utf-8"))

    def tearDown(self):
        self.db.close()

    def material(self, identifier="m1", sha=None, role="bp_frame", appearance="unknown", character="fixture"):
        self.db.execute("""INSERT INTO character_visual_materials
            (id,character_id,image_role,appearance_kind,sha256,relative_path,width,height,
             label_state,geometry_state,created_at,updated_at)
            VALUES (?,?,?,?,?,'assets/fixture.png',32,64,'human_confirmed','human_confirmed','test','test')""",
            (identifier, character, role, appearance, sha or hashlib.sha256(identifier.encode()).hexdigest()))

    def test_many_images_and_independent_role_appearance(self):
        self.material(appearance="zhaoying")
        self.material("m2")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM character_visual_materials").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM character_visual_materials WHERE image_role='bp_frame' AND appearance_kind='zhaoying'").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError): self.material("bad-role", role="zhaoying")

    def test_duplicate_file_same_role_rejected_but_other_role_allowed(self):
        self.material(sha="a"*64)
        with self.assertRaises(sqlite3.IntegrityError): self.material("duplicate", sha="a"*64)
        self.material("avatar", sha="a"*64, role="avatar")
        self.assertEqual(self.db.execute("SELECT COUNT(*),COUNT(DISTINCT sha256) FROM character_visual_materials").fetchone(), (2, 1))

    def test_reference_gate_and_conflict_deactivation(self):
        self.material()
        with self.assertRaises(sqlite3.IntegrityError): self.db.execute("UPDATE character_visual_materials SET reference_state='enabled'")
        self.db.execute("UPDATE character_visual_materials SET role_confirmation='batch_confirmed',reference_state='enabled'")
        with self.assertRaises(sqlite3.IntegrityError): self.db.execute("UPDATE character_visual_materials SET label_state='conflict'")
        self.db.execute("UPDATE character_visual_materials SET label_state='conflict',reference_state='disabled'")
        self.assertEqual(self.db.execute("SELECT reference_state FROM character_visual_materials").fetchone()[0], "disabled")

    def test_character_foreign_key(self):
        with self.assertRaises(sqlite3.IntegrityError): self.material(character="missing")

    def test_wiki_provenance_requires_snapshot_and_url(self):
        self.material()
        sql = """INSERT INTO visual_material_origins
            (id,material_id,origin_key,source_kind,source_collection,page_context,legacy_asset_id,source_snapshot_id,source_url,created_at)
            VALUES ('origin','m1','wiki-key','wiki','wiki_main','wiki_art','fixture','fixture',?,'test')"""
        with self.assertRaises(sqlite3.IntegrityError): self.db.execute(sql, (None,))
        self.db.execute(sql, ("https://wcbk.top/images/fixture.png",))

    def test_grading_provenance_requires_revision_and_archived_documents(self):
        self.material()
        sql = """INSERT INTO visual_material_origins
            (id,material_id,origin_key,source_kind,source_collection,page_context,grading_batch_id,
             grading_item_id,decision_revision,grading_file_sha256,grading_file_relative_path,
             prediction_fingerprint,prediction_relative_path,evidence_id,source_bbox_json,created_at)
            VALUES ('grade','m1','grade-key','grading_review','game_bp','bp_complete','batch','item',?,
                    ?,? ,? ,? ,'fixture','[0,0,32,64]','test')"""
        with self.assertRaises(sqlite3.IntegrityError): self.db.execute(sql, (None, "a"*64, "grades/a.json", "b"*64, "grades/pred.json"))
        with self.assertRaises(sqlite3.IntegrityError): self.db.execute(sql, (1, "a"*64, None, "b"*64, "grades/pred.json"))
        self.db.execute(sql, (1, "a"*64, "grades/a.json", "b"*64, "grades/pred.json"))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_appearance_update_keeps_one_disabled_material(self):
        self.material()
        self.db.execute("UPDATE character_visual_materials SET appearance_kind='zhaoying',appearance_status='human_asserted',revision=revision+1")
        self.assertEqual(self.db.execute("SELECT COUNT(*),MAX(reference_state),MAX(revision) FROM character_visual_materials").fetchone(), (1, "disabled", 2))

    def test_duplicate_origin_key_does_not_add_another_source(self):
        self.material()
        sql = """INSERT INTO visual_material_origins (id,material_id,origin_key,source_kind,source_collection,
            page_context,evidence_id,annotation_slot_id,source_bbox_json,created_at)
            VALUES (?,'m1','same-decision','annotation','game_bp','bp_complete','fixture','fixture','[0,0,32,64]','test')"""
        self.db.execute(sql, ("first",))
        with self.assertRaises(sqlite3.IntegrityError): self.db.execute(sql, ("second",))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM visual_material_origins").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
