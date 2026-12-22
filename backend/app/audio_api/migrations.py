"""Idempotent schema extensions for the audio / voice / dubbing API.

The core migration (``app/core/migrations/0001_initial.sql``) already creates
``voice_profile``, ``audio_asset``, ``dubbing_job``, ``approval_request`` and
``provider_call`` but with only the columns needed for the MVP contracts.  The
audio API extends those tables with the extra columns described in plan v4.7
(sections 8/18/19/22) without touching the core migration.

``apply(db)`` is safe to run on every start / first request: it creates the
audio-only tables with ``CREATE TABLE IF NOT EXISTS`` and only adds columns
that are missing (checked via ``PRAGMA table_info``).  Added columns never use
non-constant defaults because SQLite's ``ALTER TABLE ADD COLUMN`` forbids
expressions such as ``CURRENT_TIMESTAMP``.
"""

from __future__ import annotations

from collections.abc import Mapping

NEW_TABLES: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS audio_generation (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK(kind IN ('music','sfx')),
        status TEXT NOT NULL,
        episode_id TEXT,
        series_id TEXT,
        provider TEXT,
        model TEXT,
        model_snapshot TEXT,
        request_id TEXT,
        route TEXT,
        request_json TEXT NOT NULL,
        result_json TEXT,
        asset_id TEXT REFERENCES audio_asset,
        error TEXT,
        created_by TEXT,
        created_at TEXT,
        started_at TEXT,
        finished_at TEXT,
        updated_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS music_selection (
        id TEXT PRIMARY KEY,
        episode_id TEXT NOT NULL,
        asset_id TEXT NOT NULL REFERENCES audio_asset,
        track_type TEXT NOT NULL,
        cut_id TEXT,
        cut_version INTEGER,
        previous_tracks_json TEXT,
        tracks_json TEXT,
        created_by TEXT,
        created_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS voice_consent (
        id TEXT PRIMARY KEY,
        voice_id TEXT NOT NULL REFERENCES voice_profile,
        consent_hash TEXT NOT NULL,
        consent_scope TEXT NOT NULL,
        signed_at TEXT,
        expires_at TEXT,
        document_path TEXT,
        granted_by TEXT,
        created_by TEXT,
        created_at TEXT,
        revoked_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS series_glossary (
        series_id TEXT PRIMARY KEY,
        entries_json TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        updated_by TEXT,
        updated_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS lipsync_job (
        id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        episode_id TEXT,
        series_id TEXT,
        dubbing_job_id TEXT,
        video_path TEXT NOT NULL,
        audio_path TEXT NOT NULL,
        backend TEXT,
        provider TEXT,
        model TEXT,
        model_snapshot TEXT,
        provider_request_id TEXT,
        asset_id TEXT REFERENCES audio_asset,
        request_json TEXT,
        qa_json TEXT,
        result_json TEXT,
        error TEXT,
        created_by TEXT,
        created_at TEXT,
        started_at TEXT,
        finished_at TEXT,
        updated_at TEXT
    )
    """,
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS audio_generation_episode ON audio_generation(episode_id)",
    "CREATE INDEX IF NOT EXISTS audio_generation_asset ON audio_generation(asset_id)",
    "CREATE INDEX IF NOT EXISTS music_selection_episode ON music_selection(episode_id)",
    "CREATE INDEX IF NOT EXISTS voice_consent_voice ON voice_consent(voice_id)",
    "CREATE INDEX IF NOT EXISTS audio_asset_type_license ON audio_asset(type, license_status)",
    "CREATE INDEX IF NOT EXISTS audio_asset_episode ON audio_asset(episode_id)",
    "CREATE INDEX IF NOT EXISTS dubbing_job_episode ON dubbing_job(episode_id)",
    "CREATE INDEX IF NOT EXISTS lipsync_job_episode ON lipsync_job(episode_id)",
    "CREATE INDEX IF NOT EXISTS lipsync_job_status ON lipsync_job(status)",
)

# table -> {column: sqlite type/default fragment}
EXTRA_COLUMNS: Mapping[str, Mapping[str, str]] = {
    "voice_profile": {
        "role": "TEXT",
        "language": "TEXT",
        "description": "TEXT",
        "style": "TEXT",
        "ref_audio_path": "TEXT",
        "model": "TEXT",
        "model_snapshot": "TEXT",
        "clone_status": "TEXT",
        "voice_design_json": "TEXT",
        "metadata_json": "TEXT",
        "consent_signed_at": "TEXT",
        "tags_json": "TEXT",
        "version": "INTEGER DEFAULT 1",
        "created_by": "TEXT",
        "created_at": "TEXT",
        "updated_at": "TEXT",
    },
    "voice_consent": {
        "purpose": "TEXT",
        "attachment_json": "TEXT",
    },
    "audio_asset": {
        "series_id": "TEXT",
        "episode_id": "TEXT",
        "shot_id": "TEXT",
        "provider": "TEXT",
        "model": "TEXT",
        "model_snapshot": "TEXT",
        "source_request_id": "TEXT",
        "prompt": "TEXT",
        "lyrics": "TEXT",
        "language": "TEXT",
        "duration_sec": "REAL",
        "lufs": "REAL",
        "true_peak_db": "REAL",
        "sha256": "TEXT",
        "metadata_json": "TEXT",
        "stale_at": "TEXT",
        "created_by": "TEXT",
        "created_at": "TEXT",
        "updated_at": "TEXT",
    },
    "dubbing_job": {
        "series_id": "TEXT",
        "lip_sync": "INTEGER DEFAULT 0",
        "lines_json": "TEXT",
        "results_json": "TEXT",
        "stems_json": "TEXT",
        "metrics_json": "TEXT",
        "error": "TEXT",
        "provider": "TEXT",
        "model": "TEXT",
        "provider_request_id": "TEXT",
        "version": "INTEGER DEFAULT 1",
        "stale_at": "TEXT",
        "stale_reason": "TEXT",
        "created_by": "TEXT",
        "created_at": "TEXT",
        "started_at": "TEXT",
        "finished_at": "TEXT",
        "updated_at": "TEXT",
    },
    "approval_request": {
        "payload_json": "TEXT",
        "decided_at": "TEXT",
        "updated_at": "TEXT",
    },
    "provider_call": {
        "model_snapshot": "TEXT",
        "usage_json": "TEXT",
        "episode_id": "TEXT",
    },
}


def apply(db) -> None:
    """Create audio API tables/columns; call inside a write transaction."""

    for statement in NEW_TABLES:
        db.execute(statement)
    for table, columns in EXTRA_COLUMNS.items():
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if not existing:
            raise RuntimeError(f"core table {table!r} is missing; run core migrations first")
        for name, ddl in columns.items():
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    for statement in INDEXES:
        db.execute(statement)
