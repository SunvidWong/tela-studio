"""Idempotent schema additions owned by the video face swap / face edit API."""

from __future__ import annotations

SCHEMA_VERSION = "0001_face_swap_job"

NEW_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS face_swap_job (
        id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        mode TEXT NOT NULL,
        source_asset_id TEXT,
        source_filename TEXT,
        reference_asset_id TEXT,
        reference_source TEXT,
        cuts_json TEXT,
        cuts_method TEXT,
        params_json TEXT,
        request_json TEXT,
        video_json TEXT,
        shots_json TEXT,
        progress_json TEXT,
        comfy_prompt_id TEXT,
        error_json TEXT,
        created_by TEXT,
        created_at TEXT,
        updated_at TEXT,
        started_at TEXT,
        finished_at TEXT,
        duration_ms REAL
    )
    """,
)

# Columns added after the first release are applied with ALTER TABLE so an
# existing database upgrades in place (SQLite has no ADD COLUMN IF NOT EXISTS).
ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("result_json", "TEXT"),
    ("qa_json", "TEXT"),
    ("cancel_requested", "INTEGER NOT NULL DEFAULT 0"),
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS face_swap_job_created_idx ON face_swap_job(created_at)",
    "CREATE INDEX IF NOT EXISTS face_swap_job_status_idx ON face_swap_job(status)",
    "CREATE INDEX IF NOT EXISTS face_swap_job_prompt_idx ON face_swap_job(comfy_prompt_id)",
)


def _existing_columns(db, table: str) -> set[str]:
    try:
        rows = db.execute(f"PRAGMA table_info({table})").fetchall()
    except Exception:  # pragma: no cover - defensive
        return set()
    columns: set[str] = set()
    for row in rows:
        try:
            columns.add(str(row["name"]))
        except (KeyError, TypeError, IndexError):
            try:
                columns.add(str(row[1]))
            except (KeyError, TypeError, IndexError):  # pragma: no cover
                continue
    return columns


def apply(db) -> None:
    """Create face swap tables/indexes; call inside a write transaction."""

    for statement in NEW_TABLES:
        db.execute(statement)
    existing = _existing_columns(db, "face_swap_job")
    for column, definition in ADDED_COLUMNS:
        if existing and column not in existing:
            db.execute(f"ALTER TABLE face_swap_job ADD COLUMN {column} {definition}")
    for statement in INDEXES:
        db.execute(statement)


__all__ = ["SCHEMA_VERSION", "apply"]
