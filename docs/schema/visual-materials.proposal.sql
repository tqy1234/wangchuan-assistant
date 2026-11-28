-- DESIGN PROPOSAL ONLY. Not an Alembic migration; do not execute against the live database.
-- Preserve existing characters, visual_assets, annotation and recognition tables unchanged.
PRAGMA foreign_keys = ON;

CREATE TABLE character_visual_materials (
    id TEXT PRIMARY KEY NOT NULL,
    character_id VARCHAR(36) NOT NULL REFERENCES characters(id),
    image_role TEXT NOT NULL CHECK(image_role IN ('full_art','avatar','bp_frame','versus_card')),
    appearance_kind TEXT NOT NULL DEFAULT 'unknown'
        CHECK(appearance_kind IN ('unknown','base','zhaoying','skin')),
    appearance_name TEXT,
    appearance_status TEXT NOT NULL DEFAULT 'unknown'
        CHECK(appearance_status IN ('unknown','source_asserted','human_asserted','conflict')),
    sha256 VARCHAR(64) NOT NULL CHECK(length(sha256)=64),
    relative_path TEXT NOT NULL,
    width INTEGER NOT NULL CHECK(width>0),
    height INTEGER NOT NULL CHECK(height>0),
    label_state TEXT NOT NULL CHECK(label_state IN ('source_mapped','human_confirmed','needs_review','conflict','rejected')),
    role_confirmation TEXT NOT NULL DEFAULT 'derived'
        CHECK(role_confirmation IN ('derived','batch_confirmed','human_confirmed')),
    geometry_state TEXT NOT NULL CHECK(geometry_state IN ('full_image','derived','human_confirmed','invalid')),
    quality_flags_json TEXT NOT NULL DEFAULT '[]',
    reference_state TEXT NOT NULL DEFAULT 'disabled'
        CHECK(reference_state IN ('disabled','enabled','retired')),
    revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>=1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(character_id,sha256,image_role),
    CHECK(reference_state<>'enabled' OR (
        label_state IN ('source_mapped','human_confirmed')
        AND role_confirmation IN ('batch_confirmed','human_confirmed')
        AND geometry_state IN ('full_image','human_confirmed')
    ))
);
CREATE INDEX ix_material_character_role ON character_visual_materials(character_id,image_role);
CREATE INDEX ix_material_sha ON character_visual_materials(sha256);
CREATE INDEX ix_material_appearance ON character_visual_materials(character_id,appearance_kind);

CREATE TABLE visual_material_origins (
    id TEXT PRIMARY KEY NOT NULL,
    material_id TEXT NOT NULL REFERENCES character_visual_materials(id),
    origin_key TEXT NOT NULL UNIQUE,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('wiki','annotation','recognition_review','grading_review','manual')),
    source_collection TEXT NOT NULL,
    page_context TEXT NOT NULL,
    legacy_asset_id VARCHAR(36) REFERENCES visual_assets(id),
    source_snapshot_id VARCHAR(64) REFERENCES catalog_sources(id),
    source_url TEXT,
    evidence_id VARCHAR(36) REFERENCES evidence(id),
    annotation_slot_id VARCHAR(36) REFERENCES annotation_slots(id),
    recognition_review_id VARCHAR(36) REFERENCES recognition_reviews(id),
    grading_batch_id TEXT,
    grading_item_id TEXT,
    decision_revision INTEGER,
    grading_file_sha256 VARCHAR(64),
    grading_file_relative_path TEXT,
    prediction_fingerprint VARCHAR(64),
    prediction_relative_path TEXT,
    source_image_sha256 VARCHAR(64),
    source_bbox_json TEXT,
    origin_state TEXT NOT NULL DEFAULT 'active' CHECK(origin_state IN ('active','superseded','rejected')),
    superseded_by TEXT REFERENCES visual_material_origins(id),
    note TEXT,
    created_at TEXT NOT NULL,
    CHECK (
        (source_kind='wiki' AND legacy_asset_id IS NOT NULL AND source_snapshot_id IS NOT NULL AND source_url IS NOT NULL)
        OR (source_kind='annotation' AND annotation_slot_id IS NOT NULL AND evidence_id IS NOT NULL AND source_bbox_json IS NOT NULL)
        OR (source_kind='recognition_review' AND recognition_review_id IS NOT NULL AND evidence_id IS NOT NULL AND source_bbox_json IS NOT NULL)
        OR (source_kind='grading_review' AND grading_batch_id IS NOT NULL AND grading_item_id IS NOT NULL
            AND decision_revision IS NOT NULL AND decision_revision>=1 AND grading_file_sha256 IS NOT NULL
            AND grading_file_relative_path IS NOT NULL AND prediction_fingerprint IS NOT NULL
            AND prediction_relative_path IS NOT NULL AND evidence_id IS NOT NULL AND source_bbox_json IS NOT NULL)
        OR (source_kind='manual' AND evidence_id IS NOT NULL)
    )
);
CREATE INDEX ix_origin_material ON visual_material_origins(material_id);
CREATE INDEX ix_origin_legacy ON visual_material_origins(legacy_asset_id);
CREATE INDEX ix_origin_grading ON visual_material_origins(grading_batch_id,grading_item_id,decision_revision);

CREATE TABLE visual_appearance_claims (
    id TEXT PRIMARY KEY NOT NULL,
    material_id TEXT NOT NULL REFERENCES character_visual_materials(id),
    origin_id TEXT NOT NULL REFERENCES visual_material_origins(id),
    appearance_kind TEXT NOT NULL CHECK(appearance_kind IN ('unknown','base','zhaoying','skin')),
    appearance_name TEXT,
    claim_state TEXT NOT NULL DEFAULT 'active' CHECK(claim_state IN ('active','superseded','rejected')),
    note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(origin_id,appearance_kind)
);
CREATE INDEX ix_appearance_material ON visual_appearance_claims(material_id);

CREATE TABLE visual_material_revisions (
    id TEXT PRIMARY KEY NOT NULL,
    material_id TEXT NOT NULL REFERENCES character_visual_materials(id),
    revision INTEGER NOT NULL CHECK(revision>=1),
    action TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT NOT NULL,
    actor TEXT,
    reason TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(material_id,revision)
);
-- Service validation must additionally check: source IDs refer to the same evidence/crop,
-- actual file SHA/dimensions match, origin keys are idempotent, and conflicting identities
-- cannot enter an enabled reference snapshot. These rules cannot be established by CHECK alone.
