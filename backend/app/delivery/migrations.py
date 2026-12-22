"""Idempotent Delivery schema additions (core ``0001_initial.sql`` untouched).

Core already creates ``episode_cut`` with id / episode_id / render_ids_json /
tracks_json / version / status / approved_by / created_at.  Delivery needs a
few extra columns plus three small tables:

* ``episode_cut`` extra columns: ``approved_at``, ``stale``, ``stale_reason``,
  ``timeline_json`` (trim/fade/intro/outro edits), ``note``, ``created_by``,
  ``updated_at`` and ``author_agent`` / ``author_model`` (also added by the
  reviews migration with the same names, so both stay compatible).
* ``episode_tracks``: episode-level working audio lanes with its own
  optimistic ``version`` (``native`` / ``dialogue`` / ``music`` / ``sfx``).
* ``delivery_artifact``: versioned generated files (SRT/ASS/stems/audit/
  delivery manifest/FCPXML/EDL) with sha256 + metadata JSON.
* ``delivery_receipt``: one immutable delivery receipt per frozen cut version
  (unique on episode_id + cut_id + cut_version) used for idempotent replay.
* ``webhook_outbox``: failed/blocked delivery webhook payloads for manual
  resend (``GET/POST /api/v1/webhooks/outbox*``).
* ``webhook_subscription`` / ``webhook_delivery``: managed webhook
  subscriptions (``/api/v1/webhooks*`` CRUD + test send) and per-attempt
  delivery receipts.  The subscription secret is stored server-side only and
  never returned by list/get endpoints (create/rotate returns it once).
* ``resolve_bridge_auto_run``: deliver-triggered Resolve Bridge pushes
  (queued/running/succeeded/failed) with retry bookkeeping and a safe result
  summary so asynchronous bridge failures never block delivery.

All statements are idempotent and can be applied repeatedly.
"""

from __future__ import annotations

import sqlite3

SCHEMA_NAME = "0001_delivery"

EPISODE_CUT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("approved_at", "TEXT"),
    ("stale", "INTEGER NOT NULL DEFAULT 0"),
    ("stale_reason", "TEXT"),
    ("timeline_json", "TEXT"),
    ("note", "TEXT"),
    ("created_by", "TEXT"),
    ("updated_at", "TEXT"),
    ("author_agent", "TEXT"),
    ("author_model", "TEXT"),
)

ARTIFACT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("deleted_at", "TEXT"),
    ("deleted_by", "TEXT"),
)

TABLES: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS delivery_schema (
        name TEXT PRIMARY KEY,
        applied_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS episode_tracks (
        episode_id TEXT PRIMARY KEY REFERENCES episode(id),
        tracks_json TEXT NOT NULL DEFAULT '[]',
        version INTEGER NOT NULL DEFAULT 1,
        updated_by TEXT,
        updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS delivery_artifact (
        id TEXT PRIMARY KEY,
        episode_id TEXT NOT NULL,
        series_id TEXT,
        cut_id TEXT,
        cut_version INTEGER,
        kind TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        path TEXT,
        sha256 TEXT,
        size_bytes INTEGER,
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_by TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        deleted_at TEXT,
        deleted_by TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS delivery_receipt (
        id TEXT PRIMARY KEY,
        episode_id TEXT NOT NULL,
        cut_id TEXT NOT NULL,
        cut_version INTEGER NOT NULL,
        version INTEGER NOT NULL,
        manifest_path TEXT,
        audit_report_path TEXT,
        response_json TEXT NOT NULL,
        created_by TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(episode_id, cut_id, cut_version)
    )""",
    """CREATE TABLE IF NOT EXISTS webhook_outbox (
        id TEXT PRIMARY KEY,
        episode_id TEXT,
        event TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'failed',
        attempts INTEGER NOT NULL DEFAULT 0,
        last_status_code INTEGER,
        last_error TEXT,
        receipt_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
        delivered_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS webhook_subscription (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        url TEXT NOT NULL,
        secret TEXT,
        events_json TEXT NOT NULL DEFAULT '[]',
        description TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_by TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_delivery_at TEXT,
        last_status TEXT,
        last_status_code INTEGER,
        last_error TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS webhook_delivery (
        id TEXT PRIMARY KEY,
        subscription_id TEXT NOT NULL,
        event TEXT NOT NULL,
        payload_id TEXT,
        status TEXT NOT NULL,
        delivered INTEGER NOT NULL DEFAULT 0,
        status_code INTEGER,
        attempts INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER,
        error TEXT,
        receipt_json TEXT NOT NULL DEFAULT '{}',
        trigger TEXT,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS resolve_bridge_auto_run (
        id TEXT PRIMARY KEY,
        episode_id TEXT NOT NULL,
        series_id TEXT,
        delivery_id TEXT,
        cut_id TEXT,
        cut_version INTEGER,
        status TEXT NOT NULL DEFAULT 'queued',
        trigger TEXT NOT NULL DEFAULT 'deliver',
        attempts INTEGER NOT NULL DEFAULT 0,
        format TEXT NOT NULL DEFAULT 'fcpxml',
        request_json TEXT NOT NULL DEFAULT '{}',
        result_json TEXT NOT NULL DEFAULT '{}',
        error_json TEXT NOT NULL DEFAULT '{}',
        receipt_artifact_id TEXT,
        ok INTEGER NOT NULL DEFAULT 0,
        verified INTEGER NOT NULL DEFAULT 0,
        created_by TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT
    )""",
)

INDEXES: tuple[str, ...] = (
    (
        "CREATE INDEX IF NOT EXISTS delivery_artifact_episode_idx "
        "ON delivery_artifact(episode_id, kind, version)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS delivery_artifact_cut_idx "
        "ON delivery_artifact(cut_id, cut_version)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS delivery_receipt_episode_idx "
        "ON delivery_receipt(episode_id, version)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS webhook_outbox_status_idx "
        "ON webhook_outbox(status, created_at)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS webhook_outbox_episode_idx "
        "ON webhook_outbox(episode_id, event)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS webhook_subscription_enabled_idx "
        "ON webhook_subscription(enabled, created_at)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS webhook_delivery_subscription_idx "
        "ON webhook_delivery(subscription_id, created_at)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS webhook_delivery_event_idx "
        "ON webhook_delivery(event, created_at)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS resolve_bridge_auto_run_episode_idx "
        "ON resolve_bridge_auto_run(episode_id, created_at)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS resolve_bridge_auto_run_delivery_idx "
        "ON resolve_bridge_auto_run(delivery_id)"
    ),
)


def _table_names(db) -> set[str]:
    return {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def _columns(db, table: str) -> set[str]:
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def _pending(
    db,
) -> tuple[
    list[tuple[str, str]],
    list[tuple[str, str]],
    list[str],
    list[str],
]:
    tables = _table_names(db)
    if "episode_cut" not in tables:
        raise sqlite3.OperationalError("core episode_cut table is missing")
    cols = _columns(db, "episode_cut")
    missing_cols = [(name, ddl) for name, ddl in EPISODE_CUT_COLUMNS if name not in cols]
    artifact_cols = (
        _columns(db, "delivery_artifact")
        if "delivery_artifact" in tables
        else set()
    )
    missing_artifact_cols = (
        [
            (name, ddl)
            for name, ddl in ARTIFACT_COLUMNS
            if name not in artifact_cols
        ]
        if "delivery_artifact" in tables
        else []
    )
    missing_tables = []
    for statement in TABLES:
        # Extract table name cheaply from the CREATE TABLE statement.
        name = statement.split("EXISTS", 1)[1].split("(", 1)[0].strip()
        if name not in tables:
            missing_tables.append(statement)
    missing_indexes = []
    existing_indexes = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    for statement in INDEXES:
        name = statement.split("EXISTS", 1)[1].split("ON", 1)[0].strip()
        if name not in existing_indexes:
            missing_indexes.append(statement)
    return missing_cols, missing_artifact_cols, missing_tables, missing_indexes


def ensure_schema(database) -> bool:
    """Apply Delivery schema additions if needed; return True when changed."""

    with database.connect() as db:
        missing_cols, missing_artifact_cols, missing_tables, missing_indexes = _pending(db)
    if (
        not missing_cols
        and not missing_artifact_cols
        and not missing_tables
        and not missing_indexes
    ):
        return False
    with database.write() as db:
        # Re-check inside the single-writer transaction for race safety.
        missing_cols, missing_artifact_cols, missing_tables, missing_indexes = _pending(db)
        for name, ddl in missing_cols:
            db.execute(f"ALTER TABLE episode_cut ADD COLUMN {name} {ddl}")
        for name, ddl in missing_artifact_cols:
            db.execute(f"ALTER TABLE delivery_artifact ADD COLUMN {name} {ddl}")
        for statement in missing_tables:
            db.execute(statement)
        for statement in missing_indexes:
            db.execute(statement)
        db.execute(
            "INSERT OR IGNORE INTO delivery_schema(name) VALUES(?)", (SCHEMA_NAME,)
        )
    return True
