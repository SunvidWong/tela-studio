"""Idempotent schema additions owned by the Library / Cards / Uploads API.

Core ``app/core/migrations/0001_initial.sql`` stays untouched.  ``apply(db)``
creates the four library tables plus ``library_schema`` and indexes with
``CREATE TABLE/INDEX IF NOT EXISTS``; ``ensure_schema(database)`` runs it once
per database (mirroring the training/reviews migration helpers).
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = "0004_gpu_lease_gpu_index"

# Additional metadata added to the core ``gpu_lease`` table so HTTP-created
# leases can be distinguished from render/training leases and released only by
# their owner (or an admin).
GPU_LEASE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("origin", "TEXT"),
    ("owner", "TEXT"),
    ("gpu_index", "INTEGER"),
)

NEW_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS library_schema (
        name TEXT PRIMARY KEY,
        applied_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS library_character (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        role TEXT,
        description TEXT,
        appearance TEXT,
        prompt_tokens_json TEXT NOT NULL DEFAULT '[]',
        reference_images_json TEXT NOT NULL DEFAULT '[]',
        voice_id TEXT,
        tags_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','archived')),
        notes TEXT,
        series_id TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        created_by TEXT,
        updated_by TEXT,
        created_at TEXT,
        updated_at TEXT,
        deleted_at TEXT,
        deleted_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS library_scene (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        location TEXT,
        time_of_day TEXT,
        lighting TEXT,
        description TEXT,
        prompt_tokens_json TEXT NOT NULL DEFAULT '[]',
        reference_images_json TEXT NOT NULL DEFAULT '[]',
        tags_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','archived')),
        notes TEXT,
        series_id TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        created_by TEXT,
        updated_by TEXT,
        created_at TEXT,
        updated_at TEXT,
        deleted_at TEXT,
        deleted_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS library_model (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('checkpoint','lora')),
        path TEXT NOT NULL,
        base_model TEXT,
        sha256 TEXT,
        size_bytes INTEGER,
        trigger_word TEXT,
        recommended_strength REAL,
        license_status TEXT NOT NULL DEFAULT 'unverified'
            CHECK(license_status IN ('unverified','verified','restricted','rejected')),
        license_evidence_json TEXT,
        license_notes TEXT,
        license_verified_by TEXT,
        license_verified_at TEXT,
        status TEXT NOT NULL DEFAULT 'registered',
        notes TEXT,
        tags_json TEXT NOT NULL DEFAULT '[]',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        availability INTEGER NOT NULL DEFAULT 0,
        version INTEGER NOT NULL DEFAULT 1,
        created_by TEXT,
        updated_by TEXT,
        created_at TEXT,
        updated_at TEXT,
        deleted_at TEXT,
        deleted_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS library_asset (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK(kind IN ('image','audio','video','text','other')),
        filename TEXT NOT NULL,
        content_type TEXT,
        size_bytes INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        path TEXT NOT NULL,
        source TEXT,
        license_status TEXT NOT NULL DEFAULT 'unverified'
            CHECK(license_status IN ('unverified','verified','restricted','rejected')),
        license_evidence_json TEXT,
        license_notes TEXT,
        license_verified_by TEXT,
        license_verified_at TEXT,
        episode_id TEXT,
        series_id TEXT,
        tags_json TEXT NOT NULL DEFAULT '[]',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        notes TEXT,
        status TEXT NOT NULL DEFAULT 'active'
            CHECK(status IN ('active','archived','deleted')),
        version INTEGER NOT NULL DEFAULT 1,
        created_by TEXT,
        updated_by TEXT,
        created_at TEXT,
        updated_at TEXT,
        deleted_at TEXT,
        deleted_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ops_daily_report (
        day TEXT PRIMARY KEY,
        report_id TEXT NOT NULL,
        generated_at TEXT NOT NULL,
        trigger TEXT NOT NULL,
        generated_by TEXT,
        revision INTEGER NOT NULL DEFAULT 1,
        summary_json TEXT NOT NULL,
        webhook_receipt_json TEXT,
        updated_at TEXT NOT NULL
    )
    """,
)

INDEXES: tuple[str, ...] = (
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS library_character_name_idx "
        "ON library_character(lower(name)) WHERE deleted_at IS NULL"
    ),
    "CREATE INDEX IF NOT EXISTS library_character_status_idx ON library_character(status)",
    "CREATE INDEX IF NOT EXISTS library_character_series_idx ON library_character(series_id)",
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS library_scene_name_idx "
        "ON library_scene(lower(name)) WHERE deleted_at IS NULL"
    ),
    "CREATE INDEX IF NOT EXISTS library_scene_status_idx ON library_scene(status)",
    "CREATE INDEX IF NOT EXISTS library_scene_series_idx ON library_scene(series_id)",
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS library_model_name_kind_idx "
        "ON library_model(kind, lower(name)) WHERE deleted_at IS NULL"
    ),
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS library_model_path_idx "
        "ON library_model(lower(path)) WHERE deleted_at IS NULL"
    ),
    "CREATE INDEX IF NOT EXISTS library_model_kind_idx ON library_model(kind, status)",
    "CREATE INDEX IF NOT EXISTS library_asset_sha_idx ON library_asset(sha256)",
    "CREATE INDEX IF NOT EXISTS library_asset_episode_idx ON library_asset(episode_id)",
    "CREATE INDEX IF NOT EXISTS library_asset_license_idx ON library_asset(license_status)",
    "CREATE INDEX IF NOT EXISTS library_asset_status_idx ON library_asset(status)",
)


def ensure_gpu_lease_columns(db) -> None:
    """Add ``origin``/``owner`` columns to core ``gpu_lease`` (idempotent)."""

    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gpu_lease'"
    ).fetchone()
    if exists is None:
        return
    columns = {row[1] for row in db.execute("PRAGMA table_info(gpu_lease)").fetchall()}
    for name, ddl in GPU_LEASE_COLUMNS:
        if name not in columns:
            db.execute(f"ALTER TABLE gpu_lease ADD COLUMN {name} {ddl}")


def apply(db) -> None:
    """Create library tables/columns/indexes; call inside a write transaction."""

    for statement in NEW_TABLES:
        db.execute(statement)
    for statement in INDEXES:
        db.execute(statement)
    ensure_gpu_lease_columns(db)
    db.execute(
        "INSERT OR IGNORE INTO library_schema(name) VALUES(?)", (SCHEMA_VERSION,)
    )


def ensure_schema(database) -> None:
    """Apply library additions once per database (idempotent)."""

    with database.connect() as db:
        try:
            if db.execute(
                "SELECT 1 FROM library_schema WHERE name=?", (SCHEMA_VERSION,)
            ).fetchone():
                return
        except sqlite3.OperationalError:
            pass

    database.init()
    with database.write() as db:
        apply(db)
