"""Idempotent schema additions for the Review Center.

Core migration ``0001_initial.sql`` already creates the ``review`` table with
the base columns (id, subject_type, subject_id, expected_version, gate,
verdict, reason, tags, evidence_json, reviewer, confidence, created_at).

The Review Center needs a few extra columns (queue status, mode, reviewer
agent/model, notes, contact sheet, series scoping, timestamps) plus optional
render/cut author columns used by the self-review rule. They are added here
with idempotent ``ALTER TABLE``/``CREATE INDEX`` statements instead of editing
the core migration.
"""

from __future__ import annotations

import sqlite3

SCHEMA_VERSION = "0001_reviews_center"

# (column, SQLite column definition) applied with ALTER TABLE ... ADD COLUMN.
REVIEW_COLUMNS: tuple[tuple[str, str], ...] = (
    ("series_id", "TEXT"),
    ("status", "TEXT NOT NULL DEFAULT 'pending'"),
    ("mode", "TEXT NOT NULL DEFAULT 'manual'"),
    ("authoritative", "INTEGER NOT NULL DEFAULT 1"),
    ("notes", "TEXT"),
    ("agent_name", "TEXT"),
    ("model_name", "TEXT"),
    ("contact_sheet_url", "TEXT"),
    ("supersedes_id", "TEXT"),
    ("updated_at", "TEXT"),
)

# Plan v4.7 stores render author_agent/model in the render sidecar and uses it
# for the self-review rule. Core's minimal render/episode_cut tables do not
# have these columns yet, so add nullable columns idempotently.
AUTHOR_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "render": (("author_agent", "TEXT"), ("author_model", "TEXT")),
    "episode_cut": (("author_agent", "TEXT"), ("author_model", "TEXT")),
}

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS review_queue_idx ON review(status, gate, subject_type, subject_id)",
    "CREATE INDEX IF NOT EXISTS review_subject_idx ON review(subject_type, subject_id, gate)",
    "CREATE INDEX IF NOT EXISTS review_series_idx ON review(series_id)",
)


def _columns(db, table: str) -> set[str]:
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def _apply(db) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS reviews_schema (
            name TEXT PRIMARY KEY,
            applied_at TEXT DEFAULT CURRENT_TIMESTAMP
        )"""
    )

    review_columns = _columns(db, "review")
    if not review_columns:
        # Core migrations should have created ``review``. If not, fail loudly
        # rather than silently operating on a missing table.
        raise sqlite3.OperationalError("core review table is missing")
    for name, ddl in REVIEW_COLUMNS:
        if name not in review_columns:
            db.execute(f"ALTER TABLE review ADD COLUMN {name} {ddl}")

    for table, columns in AUTHOR_COLUMNS.items():
        existing = _columns(db, table)
        if not existing:
            continue
        for name, ddl in columns:
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    for statement in INDEXES:
        db.execute(statement)

    db.execute(
        "INSERT OR IGNORE INTO reviews_schema(name) VALUES(?)", (SCHEMA_VERSION,)
    )


def ensure_schema(database) -> None:
    """Apply Review Center additions once per database (idempotent)."""

    with database.connect() as db:
        try:
            if db.execute(
                "SELECT 1 FROM reviews_schema WHERE name=?", (SCHEMA_VERSION,)
            ).fetchone():
                return
        except sqlite3.OperationalError:
            pass

    # Make sure core tables exist first (no-op once core migrations ran).
    database.init()
    with database.write() as db:
        _apply(db)
