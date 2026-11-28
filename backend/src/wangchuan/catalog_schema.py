"""SQLite catalog extension shared by Alembic and the dependency-free builder."""

CATALOG_DDL = (
    """CREATE TABLE catalog_sources (
        id VARCHAR(64) NOT NULL PRIMARY KEY, name VARCHAR(160) NOT NULL,
        source_url TEXT NOT NULL, sha256 VARCHAR(64) NOT NULL,
        relative_path TEXT NOT NULL, acquired_at VARCHAR(40), imported_at VARCHAR(40) NOT NULL
    )""",
    """CREATE TABLE character_source_mappings (
        id VARCHAR(36) NOT NULL PRIMARY KEY, character_id VARCHAR(36) NOT NULL REFERENCES characters(id),
        source_name VARCHAR(80) NOT NULL, source_id VARCHAR(80) NOT NULL,
        UNIQUE(source_name, source_id)
    )""",
    "CREATE INDEX ix_character_source_mappings_character_id ON character_source_mappings(character_id)",
    """INSERT INTO character_source_mappings (id, character_id, source_name, source_id)
        SELECT id, id, source_name, source_id FROM characters""",
    """CREATE TABLE character_details (
        id VARCHAR(36) NOT NULL PRIMARY KEY, character_id VARCHAR(36) NOT NULL REFERENCES characters(id),
        source_snapshot_id VARCHAR(64) NOT NULL REFERENCES catalog_sources(id),
        rarity VARCHAR(40), role VARCHAR(80), dynasty VARCHAR(80), panel_json TEXT NOT NULL,
        release_date VARCHAR(40), skill_updated_on VARCHAR(40), raw_json TEXT NOT NULL,
        verification_status VARCHAR(40) NOT NULL, UNIQUE(character_id, source_snapshot_id)
    )""",
    "CREATE INDEX ix_character_details_character_id ON character_details(character_id)",
    """CREATE TABLE character_skills (
        id VARCHAR(36) NOT NULL PRIMARY KEY, detail_id VARCHAR(36) NOT NULL REFERENCES character_details(id),
        position INTEGER NOT NULL, name VARCHAR(160) NOT NULL, kind VARCHAR(80),
        raw_json TEXT NOT NULL, UNIQUE(detail_id, position)
    )""",
    """CREATE TABLE catalog_items (
        id VARCHAR(36) NOT NULL PRIMARY KEY, kind VARCHAR(40) NOT NULL, source_id VARCHAR(80) NOT NULL,
        source_snapshot_id VARCHAR(64) NOT NULL REFERENCES catalog_sources(id), name VARCHAR(160) NOT NULL,
        raw_json TEXT NOT NULL, verification_status VARCHAR(40) NOT NULL,
        UNIQUE(kind, source_id, source_snapshot_id)
    )""",
    """CREATE TABLE visual_assets (
        id VARCHAR(36) NOT NULL PRIMARY KEY, character_id VARCHAR(36) NOT NULL REFERENCES characters(id),
        source_snapshot_id VARCHAR(64) NOT NULL REFERENCES catalog_sources(id), source_url TEXT NOT NULL,
        asset_kind VARCHAR(40) NOT NULL, skin_name VARCHAR(160), page_type VARCHAR(40) NOT NULL,
        status VARCHAR(40) NOT NULL, relative_path TEXT, sha256 VARCHAR(64),
        width INTEGER, height INTEGER, byte_size INTEGER, media_type VARCHAR(40),
        fetched_at VARCHAR(40), error TEXT, verification_status VARCHAR(40) NOT NULL,
        UNIQUE(character_id, source_url)
    )""",
    "CREATE INDEX ix_visual_assets_character_id ON visual_assets(character_id)",
)

CATALOG_TABLES = ("visual_assets", "character_skills", "character_details",
                  "character_source_mappings", "catalog_items", "catalog_sources")
