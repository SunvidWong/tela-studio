"""Idempotent schema additions owned by the production orchestrator.

Core ``0001_initial.sql`` is not modified.  The production MVP needs two new
tables:

* ``production_job``: one row per ``POST /episodes/{ep}/produce`` request
  (status, episode/script version, request payload, result snapshot).
* ``production_stage``: per-stage status rows (``validate``, ``prompt_tasks``,
  ``renders``, ``reviews``) with a JSON details document and timestamps.

``apply(db)`` / ``ensure_schema(db)`` are safe to call repeatedly; a
``production_schema`` marker table records the applied schema name.
"""

from __future__ import annotations

import sqlite3

SCHEMA_NAME = "0001_production"

STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS production_schema (
        name TEXT PRIMARY KEY,
        applied_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS production_job (
        id TEXT PRIMARY KEY,
        episode_id TEXT NOT NULL REFERENCES episode(id),
        series_id TEXT NOT NULL REFERENCES series(id),
        script_version INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        current_stage TEXT,
        priority INTEGER NOT NULL DEFAULT 0,
        until TEXT,
        review TEXT,
        dry_run INTEGER NOT NULL DEFAULT 0,
        requested_by TEXT,
        request_json TEXT NOT NULL DEFAULT '{}',
        result_json TEXT,
        error TEXT,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS production_stage (
        production_id TEXT NOT NULL REFERENCES production_job(id),
        name TEXT NOT NULL,
        position INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        details_json TEXT NOT NULL DEFAULT '{}',
        started_at TEXT,
        finished_at TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (production_id, name)
    )""",
    "CREATE INDEX IF NOT EXISTS production_job_episode_idx "
    "ON production_job(episode_id, created_at)",
    "CREATE INDEX IF NOT EXISTS production_job_status_idx "
    "ON production_job(status)",
    "CREATE INDEX IF NOT EXISTS production_stage_production_idx "
    "ON production_stage(production_id, position)",
)


def apply(db: sqlite3.Connection) -> None:
    """Create production tables/indexes; safe to call inside a write transaction."""

    for statement in STATEMENTS:
        db.execute(statement)
    db.execute(
        "INSERT OR IGNORE INTO production_schema(name) VALUES(?)", (SCHEMA_NAME,)
    )


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Alias matching the pipeline migrations helper convention."""

    apply(conn)
