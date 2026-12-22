"""Idempotent schema extensions for the Training Skill workshop (W2).

The core migration (``app/core/migrations/0001_initial.sql``) already creates
minimal ``dataset``, ``dataset_item``, ``training_job``, ``skill`` and
``approval_request`` tables.  The training API extends them with the columns
described in plan v4.7 (sections 8/17/22) plus the training-only tables
``training_checkpoint``, ``training_eval`` and ``skill_bake``.

``apply(db)`` is safe to run on every start / first request: it creates the
new tables with ``CREATE TABLE IF NOT EXISTS`` and only adds columns that are
missing (checked via ``PRAGMA table_info``).  Added columns never use
non-constant defaults because SQLite's ``ALTER TABLE ADD COLUMN`` forbids
expressions such as ``CURRENT_TIMESTAMP``.  The core migration is never
modified.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

SCHEMA_VERSION = "0004_training_blind_review_creator_id"

NEW_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS training_checkpoint (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        step INTEGER,
        epoch INTEGER,
        path TEXT,
        sha256 TEXT,
        metrics_json TEXT,
        size_bytes INTEGER,
        placeholder INTEGER DEFAULT 1,
        meta_path TEXT,
        created_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS training_eval (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        skill_id TEXT,
        eval_set_json TEXT,
        eval_set_hash TEXT,
        seed INTEGER,
        metrics_json TEXT,
        threshold_json TEXT,
        verdict TEXT,
        sample_path TEXT,
        reviewer TEXT,
        evaluator TEXT,
        status TEXT,
        created_by TEXT,
        created_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS skill_bake (
        id TEXT PRIMARY KEY,
        skill_id TEXT NOT NULL,
        kind TEXT,
        quant TEXT,
        base_checkpoint TEXT,
        lora_sha256 TEXT,
        model_sha256 TEXT,
        checkpoint_path TEXT,
        command_json TEXT,
        metadata_json TEXT,
        placeholder INTEGER DEFAULT 1,
        created_by TEXT,
        created_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS training_schema (
        name TEXT PRIMARY KEY,
        applied_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blind_review_session (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        job_id TEXT,
        skill_id TEXT,
        series_id TEXT,
        salt TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        item_count INTEGER NOT NULL DEFAULT 0,
        created_by TEXT,
        created_by_id TEXT,
        created_at TEXT,
        updated_at TEXT,
        closed_by TEXT,
        closed_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blind_review_item (
        id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        pair_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        prompt TEXT,
        base_image TEXT NOT NULL,
        candidate_image TEXT NOT NULL,
        base_sha256 TEXT NOT NULL,
        candidate_sha256 TEXT NOT NULL,
        a_is_candidate INTEGER NOT NULL,
        created_at TEXT,
        UNIQUE(session_id, pair_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blind_review_vote (
        id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        item_id TEXT NOT NULL,
        reviewer_id TEXT NOT NULL,
        reviewer TEXT,
        vote TEXT NOT NULL CHECK(vote IN ('a','b','tie','both_bad','skip')),
        created_at TEXT,
        updated_at TEXT,
        UNIQUE(session_id, item_id, reviewer_id)
    )
    """,
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS dataset_series_idx ON dataset(series_id)",
    "CREATE INDEX IF NOT EXISTS dataset_item_dataset_idx ON dataset_item(dataset_id)",
    "CREATE INDEX IF NOT EXISTS dataset_item_sha_idx ON dataset_item(dataset_id, sha256)",
    "CREATE INDEX IF NOT EXISTS training_job_dataset_idx ON training_job(dataset_id)",
    "CREATE INDEX IF NOT EXISTS training_job_status_idx ON training_job(status)",
    "CREATE INDEX IF NOT EXISTS training_checkpoint_job_idx ON training_checkpoint(job_id, step)",
    "CREATE INDEX IF NOT EXISTS training_eval_job_idx ON training_eval(job_id)",
    "CREATE INDEX IF NOT EXISTS training_eval_skill_idx ON training_eval(skill_id)",
    "CREATE INDEX IF NOT EXISTS skill_trigger_idx ON skill(trigger_word)",
    "CREATE INDEX IF NOT EXISTS skill_status_idx ON skill(status)",
    "CREATE INDEX IF NOT EXISTS skill_bake_skill_idx ON skill_bake(skill_id)",
    "CREATE INDEX IF NOT EXISTS blind_review_session_status_idx ON blind_review_session(status, created_at)",
    "CREATE INDEX IF NOT EXISTS blind_review_item_session_idx ON blind_review_item(session_id, position)",
    "CREATE INDEX IF NOT EXISTS blind_review_vote_session_idx ON blind_review_vote(session_id, item_id)",
    "CREATE INDEX IF NOT EXISTS blind_review_vote_reviewer_idx ON blind_review_vote(session_id, reviewer_id)",
)

# table -> {column: sqlite type/default fragment}
EXTRA_COLUMNS: Mapping[str, Mapping[str, str]] = {
    "dataset": {
        "name": "TEXT",
        "series_id": "TEXT",
        "kind": "TEXT",
        "description": "TEXT",
        "license": "TEXT",
        "consent_json": "TEXT",
        "item_count": "INTEGER DEFAULT 0",
        "manifest_hash": "TEXT",
        "manifest_json": "TEXT",
        "frozen_at": "TEXT",
        "version": "INTEGER DEFAULT 1",
        "created_by": "TEXT",
        "created_at": "TEXT",
        "updated_at": "TEXT",
    },
    "dataset_item": {
        "source_type": "TEXT",
        "source_id": "TEXT",
        "path": "TEXT",
        "sha256": "TEXT",
        "split": "TEXT",
        "negative": "INTEGER DEFAULT 0",
        "caption": "TEXT",
        "tags_json": "TEXT",
        "license": "TEXT",
        "consent_json": "TEXT",
        "approved_by": "TEXT",
        "source_meta_json": "TEXT",
        "status": "TEXT",
        "created_by": "TEXT",
        "created_at": "TEXT",
        "updated_at": "TEXT",
    },
    "training_job": {
        "series_id": "TEXT",
        "skill_type": "TEXT",
        "skill_name": "TEXT",
        "base_model": "TEXT",
        "base_checkpoint": "TEXT",
        "trainer_adapter": "TEXT",
        "trainer_version": "TEXT",
        "config_hash": "TEXT",
        "manifest_hash": "TEXT",
        "priority": "INTEGER DEFAULT 0",
        "budget_json": "TEXT",
        "progress": "REAL DEFAULT 0",
        "current_step": "INTEGER DEFAULT 0",
        "total_steps": "INTEGER DEFAULT 0",
        "loss": "REAL",
        "metrics_json": "TEXT",
        "result_json": "TEXT",
        "model_sha256": "TEXT",
        "artifact_json": "TEXT",
        "error": "TEXT",
        "error_code": "TEXT",
        "gpu_lease_token": "TEXT",
        "gpu_lease_id": "TEXT",
        "gpu_mode": "TEXT",
        "vram_mb": "INTEGER",
        "approval_id": "TEXT",
        "approval_status": "TEXT",
        "latest_checkpoint": "TEXT",
        "checkpoint_count": "INTEGER DEFAULT 0",
        "retry_count": "INTEGER DEFAULT 0",
        "cancel_requested": "INTEGER DEFAULT 0",
        "created_by": "TEXT",
        "created_at": "TEXT",
        "started_at": "TEXT",
        "finished_at": "TEXT",
        "updated_at": "TEXT",
        "version": "INTEGER DEFAULT 1",
    },
    "skill": {
        "dataset_id": "TEXT",
        "kind": "TEXT",
        "base_model": "TEXT",
        "config_hash": "TEXT",
        "model_sha256": "TEXT",
        "trigger_word": "TEXT",
        "known_failures_json": "TEXT",
        "prohibited_uses_json": "TEXT",
        "compatible_engine_versions_json": "TEXT",
        "license": "TEXT",
        "series_id": "TEXT",
        "last_eval_id": "TEXT",
        "last_eval_metrics_json": "TEXT",
        "approval_id": "TEXT",
        "promoted_by": "TEXT",
        "promoted_at": "TEXT",
        "baked_json": "TEXT",
        "retired_at": "TEXT",
        "retire_reason": "TEXT",
        "notes": "TEXT",
        "tags_json": "TEXT",
        "created_by": "TEXT",
        "created_at": "TEXT",
        "updated_at": "TEXT",
        "version": "INTEGER DEFAULT 1",
    },
    "approval_request": {
        "payload_json": "TEXT",
        "decided_at": "TEXT",
        "updated_at": "TEXT",
    },
    "blind_review_session": {
        "created_by_id": "TEXT",
    },
}


def apply(db) -> None:
    """Create training API tables/columns; call inside a write transaction."""

    for statement in NEW_TABLES:
        db.execute(statement)
    for table, columns in EXTRA_COLUMNS.items():
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if not existing:
            raise RuntimeError(
                f"core table {table!r} is missing; run core migrations first"
            )
        for name, ddl in columns.items():
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    for statement in INDEXES:
        db.execute(statement)
    db.execute(
        "INSERT OR IGNORE INTO training_schema(name) VALUES(?)", (SCHEMA_VERSION,)
    )


def ensure_schema(database) -> None:
    """Apply Training Skill additions once per database (idempotent)."""

    with database.connect() as db:
        try:
            if db.execute(
                "SELECT 1 FROM training_schema WHERE name=?", (SCHEMA_VERSION,)
            ).fetchone():
                return
        except sqlite3.OperationalError:
            pass

    database.init()
    with database.write() as db:
        apply(db)
