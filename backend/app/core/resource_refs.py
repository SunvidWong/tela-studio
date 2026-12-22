"""Shared-path checks used by artifact/render purge before unlinking files."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _table_exists(db, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _table_columns(db, table: str) -> set[str]:
    if not _table_exists(db, table):
        return set()
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _resolve_target(value: Any, root: Path) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        return str(candidate.resolve())
    except OSError:
        return None


def path_shared_with_active_resource(
    db,
    root: Path,
    target: Path,
    *,
    exclude_render_id: str | None = None,
    exclude_artifact_ids: set[str] | None = None,
) -> bool:
    """True if a live artifact or render still points at ``target``.

    Deleted rows (``deleted_at`` set or status ``deleted``) are ignored.
    Relative paths are resolved against ``root`` before comparison.
    """

    target_text = str(target)
    excluded_artifacts = exclude_artifact_ids or set()

    if _table_exists(db, "delivery_artifact"):
        columns = _table_columns(db, "delivery_artifact")
        query = "SELECT id, path FROM delivery_artifact"
        if "deleted_at" in columns:
            query += " WHERE deleted_at IS NULL"
        for row in db.execute(query).fetchall():
            if row["id"] in excluded_artifacts:
                continue
            if _resolve_target(row["path"], root) == target_text:
                return True

    if _table_exists(db, "gen_render"):
        columns = _table_columns(db, "gen_render")
        selected = [
            name
            for name in ("output_path", "sidecar_path", "engine_sidecar_path")
            if name in columns
        ]
        if selected:
            query = f"SELECT id, {', '.join(selected)} FROM gen_render"
            clauses: list[str] = []
            if "deleted_at" in columns:
                clauses.append("deleted_at IS NULL")
            if "status" in columns:
                clauses.append("COALESCE(status, '') <> 'deleted'")
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            for row in db.execute(query).fetchall():
                if exclude_render_id is not None and row["id"] == exclude_render_id:
                    continue
                for index in range(1, len(row)):
                    if _resolve_target(row[index], root) == target_text:
                        return True

    if _table_exists(db, "render"):
        columns = _table_columns(db, "render")
        if "path" in columns:
            query = "SELECT id, path FROM render"
            clauses = []
            if "deleted_at" in columns:
                clauses.append("deleted_at IS NULL")
            if "status" in columns:
                clauses.append("COALESCE(status, '') <> 'deleted'")
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            for row in db.execute(query).fetchall():
                if exclude_render_id is not None and row["id"] == exclude_render_id:
                    continue
                if _resolve_target(row["path"], root) == target_text:
                    return True
    return False
