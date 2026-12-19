"""Idempotent schema additions owned by the Admin / Assets / Audit API.

Core ``app/core/migrations/0001_initial.sql`` stays untouched.  The core
``api_key`` table already has every security-relevant column (``key_hash``,
``scopes``, ``series_scope``, limits, ``status``, ``last_used_at``); Admin API
only adds optional display/audit metadata: ``name``, ``key_prefix``,
``created_at``, ``created_by``, ``revoked_at`` and ``revoked_by``.

``apply(db)`` is safe to run repeatedly and never stores plaintext keys or
full key hashes in the new columns.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

SCHEMA_NAME = "0001_admin_api"

EXTRA_COLUMNS: Mapping[str, Mapping[str, str]] = {
    "api_key": {
        "name": "TEXT",
        "key_prefix": "TEXT",
        "created_at": "TEXT",
        "created_by": "TEXT",
        "revoked_at": "TEXT",
        "revoked_by": "TEXT",
    },
}

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS api_key_agent_idx ON api_key(agent_name)",
    "CREATE INDEX IF NOT EXISTS api_key_status_idx ON api_key(status)",
)


def apply(db) -> None:
    """Create admin API columns/indexes; call inside a write transaction."""

    tables = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for table, columns in EXTRA_COLUMNS.items():
        if table not in tables:
            raise sqlite3.OperationalError(
                f"core table {table!r} is missing; run core migrations first"
            )
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    # Lightweight, safe backfill for rows provisioned by core.auth.provision
    # before this schema existed.  No secret material is touched.
    db.execute("UPDATE api_key SET name = agent_name WHERE name IS NULL")
    db.execute(
        "UPDATE api_key SET created_at = datetime('now') WHERE created_at IS NULL"
    )
    for statement in INDEXES:
        db.execute(statement)

