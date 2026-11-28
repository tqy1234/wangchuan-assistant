"""0003 schema shared with the standard-library catalog builder."""
ANNOTATION_DDL = (
    """CREATE TABLE annotations (
        id VARCHAR(36) NOT NULL PRIMARY KEY, case_id VARCHAR(160) NOT NULL,
        file_sha256 VARCHAR(64) NOT NULL, relative_path TEXT NOT NULL,
        evidence_id VARCHAR(36) NOT NULL REFERENCES evidence(id), revision INTEGER NOT NULL,
        raw_json TEXT NOT NULL, status VARCHAR(40) NOT NULL, source_filename VARCHAR(255) NOT NULL,
        created_at VARCHAR(40) NOT NULL, UNIQUE(file_sha256), UNIQUE(evidence_id, revision))""",
    "CREATE INDEX ix_annotations_evidence_id ON annotations(evidence_id)",
    """CREATE TABLE annotation_slots (
        id VARCHAR(36) NOT NULL PRIMARY KEY, annotation_id VARCHAR(36) NOT NULL REFERENCES annotations(id),
        slot_id VARCHAR(80) NOT NULL, screen_side VARCHAR(10) NOT NULL, slot_index INTEGER NOT NULL,
        side VARCHAR(20), pick_index INTEGER, bbox_json TEXT NOT NULL,
        character_id VARCHAR(36) REFERENCES characters(id), geometry_confirmed BOOLEAN NOT NULL,
        annotation_status VARCHAR(40) NOT NULL, skin TEXT, note TEXT,
        crop_relative_path TEXT NOT NULL, crop_sha256 VARCHAR(64) NOT NULL,
        crop_width INTEGER NOT NULL, crop_height INTEGER NOT NULL, template_enabled BOOLEAN NOT NULL,
        UNIQUE(annotation_id, slot_id))""",
    "CREATE INDEX ix_annotation_slots_annotation_id ON annotation_slots(annotation_id)",
    "CREATE INDEX ix_annotation_slots_character_id ON annotation_slots(character_id)",
    """CREATE TABLE recognition_runs (
        id VARCHAR(36) NOT NULL PRIMARY KEY, reference_annotation_id VARCHAR(36) NOT NULL REFERENCES annotations(id),
        evidence_id VARCHAR(36) NOT NULL REFERENCES evidence(id), job_id VARCHAR(36) NOT NULL REFERENCES jobs(id),
        input_key VARCHAR(200) NOT NULL, status VARCHAR(30) NOT NULL, revision INTEGER NOT NULL,
        source_filename VARCHAR(255) NOT NULL, my_screen_side VARCHAR(10), layout_confirmed BOOLEAN NOT NULL,
        result_json TEXT, error TEXT, created_at VARCHAR(40) NOT NULL, started_at VARCHAR(40) NOT NULL,
        completed_at VARCHAR(40),
        UNIQUE(input_key), UNIQUE(job_id))""",
    "CREATE INDEX ix_recognition_runs_evidence_id ON recognition_runs(evidence_id)",
    """CREATE TABLE recognition_reviews (
        id VARCHAR(36) NOT NULL PRIMARY KEY, run_id VARCHAR(36) NOT NULL REFERENCES recognition_runs(id),
        slot_id VARCHAR(80) NOT NULL, revision INTEGER NOT NULL,
        character_id VARCHAR(36) REFERENCES characters(id), outcome VARCHAR(20) NOT NULL,
        note TEXT, bbox_reviewed BOOLEAN NOT NULL, created_at VARCHAR(40) NOT NULL,
        UNIQUE(run_id, revision))""",
    "CREATE INDEX ix_recognition_reviews_run_id ON recognition_reviews(run_id)",
)
ANNOTATION_TABLES = ("recognition_reviews", "recognition_runs", "annotation_slots", "annotations")
