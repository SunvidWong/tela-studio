"""Idempotent schema extensions owned by the pipeline module.

Core ``0001_initial.sql`` stays untouched; this helper adds the columns and
tables that the Series / Script / Storyboard module needs.
"""

from __future__ import annotations

import sqlite3

COLUMN_EXTENSIONS: dict[str, list[tuple[str, str]]] = {
    "series": [
        ("aspect", "TEXT NOT NULL DEFAULT '16:9'"),
        ("style_lora", "TEXT"),
        ("rule_set_version", "TEXT NOT NULL DEFAULT '2026-11'"),
        ("sampling_preset", "TEXT NOT NULL DEFAULT 'standard'"),
        ("segment_count", "INTEGER NOT NULL DEFAULT 9"),
        ("characters_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("version", "INTEGER NOT NULL DEFAULT 1"),
        ("created_at", "TEXT"),
        ("updated_at", "TEXT"),
    ],
    "episode": [
        ("number", "INTEGER"),
        ("title", "TEXT"),
        ("target_sentences_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("priority", "INTEGER NOT NULL DEFAULT 0"),
        ("current_script_version", "INTEGER NOT NULL DEFAULT 0"),
        ("created_at", "TEXT"),
    ],
    "shot": [
        ("position", "INTEGER"),
        ("mode", "TEXT NOT NULL DEFAULT 'I2VA'"),
        ("characters_json", "TEXT NOT NULL DEFAULT '[]'"),
    ],
    "prompt_task": [
        ("payload_json", "TEXT"),
    ],
}


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Add missing pipeline columns/tables. Safe to call repeatedly."""
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for table, columns in COLUMN_EXTENSIONS.items():
        if table not in tables:
            continue
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS script_version (
            id TEXT PRIMARY KEY,
            episode_id TEXT NOT NULL REFERENCES episode,
            version INTEGER NOT NULL,
            script_json TEXT NOT NULL CHECK(json_valid(script_json)),
            target_sentences_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(target_sentences_json)),
            validation_json TEXT CHECK(json_valid(validation_json)),
            source TEXT NOT NULL DEFAULT 'manual',
            generator TEXT,
            model TEXT,
            author_agent TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(episode_id, version)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS script_version_episode "
        "ON script_version(episode_id, version)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS episode_series_number "
        "ON episode(series_id, number) WHERE number IS NOT NULL"
    )
