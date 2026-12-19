"""Database access + response serializers for the library module."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..core.auth import Principal
from . import paths
from .models import load_json, scrub


def table_exists(db, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def table_columns(db, table: str) -> set[str]:
    if not table_exists(db, table):
        return set()
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def principal_allows(user: Principal, series_id: str | None) -> bool:
    if user.series is None or series_id is None:
        return True
    try:
        allowed = json.loads(user.series)
    except (TypeError, ValueError):
        return False
    return isinstance(allowed, list) and series_id in allowed


def check_series(user: Principal, series_id: str | None) -> None:
    if series_id is not None:
        user.check(series_id)


def has_scope(db, user: Principal, scope: str) -> bool:
    row = db.execute("SELECT scopes FROM api_key WHERE id=?", (user.id,)).fetchone()
    if row is None:
        return False
    scopes = load_json(row["scopes"], [])
    return isinstance(scopes, list) and scope in scopes


def fetch_row(
    db, table: str, record_id: str, *, include_deleted: bool = False
):
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (record_id,)).fetchone()
    if row is None:
        return None
    if not include_deleted and row["deleted_at"] is not None:
        return None
    return row


def name_taken(
    db, table: str, name: str, *, exclude_id: str | None = None
) -> str | None:
    query = f"SELECT id FROM {table} WHERE lower(name)=lower(?) AND deleted_at IS NULL"
    params: list[Any] = [name]
    if exclude_id is not None:
        query += " AND id!=?"
        params.append(exclude_id)
    row = db.execute(query + " LIMIT 1", params).fetchone()
    return row["id"] if row is not None else None


def model_conflict(
    db,
    kind: str,
    name: str,
    path: str,
    *,
    exclude_id: str | None = None,
) -> tuple[str, str] | None:
    """Return ``(field, existing_id)`` when name or path is already registered."""

    params: list[Any] = [kind, name]
    query = (
        "SELECT id FROM library_model WHERE kind=? AND lower(name)=lower(?) "
        "AND deleted_at IS NULL"
    )
    if exclude_id is not None:
        query += " AND id!=?"
        params.append(exclude_id)
    row = db.execute(query + " LIMIT 1", params).fetchone()
    if row is not None:
        return "name", row["id"]
    params = [path]
    query = "SELECT id FROM library_model WHERE lower(path)=lower(?) AND deleted_at IS NULL"
    if exclude_id is not None:
        query += " AND id!=?"
        params.append(exclude_id)
    row = db.execute(query + " LIMIT 1", params).fetchone()
    if row is not None:
        return "path", row["id"]
    return None


def asset_by_hash_filename(
    db, sha256: str, filename: str, *, exclude_id: str | None = None
):
    query = (
        "SELECT * FROM library_asset WHERE sha256=? AND lower(filename)=lower(?) "
        "AND deleted_at IS NULL AND status='active'"
    )
    params: list[Any] = [sha256, filename]
    if exclude_id is not None:
        query += " AND id!=?"
        params.append(exclude_id)
    return db.execute(query + " ORDER BY created_at, id LIMIT 1", params).fetchone()


# -- serializers ---------------------------------------------------------


def _list_field(row, column: str) -> list[Any]:
    value = load_json(row[column], [])
    return value if isinstance(value, list) else []


def _dict_field(row, column: str) -> dict[str, Any]:
    value = load_json(row[column], {})
    return value if isinstance(value, dict) else {}


def serialize_character(row: Any) -> dict[str, Any]:
    data = dict(row)
    view = {
        "id": data.get("id"),
        "kind": "character",
        "name": data.get("name"),
        "role": data.get("role"),
        "description": data.get("description"),
        "appearance": data.get("appearance"),
        "prompt_tokens": _list_field(data, "prompt_tokens_json"),
        "reference_images": _list_field(data, "reference_images_json"),
        "voice_id": data.get("voice_id"),
        "tags": _list_field(data, "tags_json"),
        "status": data.get("status"),
        "notes": data.get("notes"),
        "series_id": data.get("series_id"),
        "version": int(data.get("version") or 1),
        "created_by": data.get("created_by"),
        "updated_by": data.get("updated_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }
    return scrub(view)


def serialize_scene(row: Any) -> dict[str, Any]:
    data = dict(row)
    view = {
        "id": data.get("id"),
        "kind": "scene",
        "name": data.get("name"),
        "location": data.get("location"),
        "time_of_day": data.get("time_of_day"),
        "lighting": data.get("lighting"),
        "description": data.get("description"),
        "prompt_tokens": _list_field(data, "prompt_tokens_json"),
        "reference_images": _list_field(data, "reference_images_json"),
        "tags": _list_field(data, "tags_json"),
        "status": data.get("status"),
        "notes": data.get("notes"),
        "series_id": data.get("series_id"),
        "version": int(data.get("version") or 1),
        "created_by": data.get("created_by"),
        "updated_by": data.get("updated_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }
    return scrub(view)


def serialize_model(row: Any, data_root: Path | str) -> dict[str, Any]:
    data = dict(row)
    available = paths.existing_file(data_root, data.get("path")) is not None
    evidence = load_json(data.get("license_evidence_json"), None)
    view = {
        "id": data.get("id"),
        "kind": data.get("kind"),
        "name": data.get("name"),
        "path": data.get("path"),
        "base_model": data.get("base_model"),
        "sha256": data.get("sha256"),
        "size_bytes": data.get("size_bytes"),
        "trigger_word": data.get("trigger_word"),
        "recommended_strength": data.get("recommended_strength"),
        "license_status": data.get("license_status") or "unverified",
        "license": {
            "status": data.get("license_status") or "unverified",
            "evidence": scrub(evidence) if evidence is not None else None,
            "notes": data.get("license_notes"),
            "verified_by": data.get("license_verified_by"),
            "verified_at": data.get("license_verified_at"),
        },
        "status": data.get("status"),
        "notes": data.get("notes"),
        "tags": _list_field(data, "tags_json"),
        "metadata": scrub(_dict_field(data, "metadata_json")),
        "availability": available,
        "version": int(data.get("version") or 1),
        "created_by": data.get("created_by"),
        "updated_by": data.get("updated_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }
    return scrub(view)


def asset_urls(asset_id: str) -> tuple[str, str]:
    encoded = quote(str(asset_id), safe="")
    return (
        f"/api/v1/library/assets/{encoded}/content",
        f"/api/v1/library/assets/{encoded}/thumb",
    )


def serialize_asset(row: Any) -> dict[str, Any]:
    data = dict(row)
    content_url, thumb_url = asset_urls(data.get("id") or "")
    evidence = load_json(data.get("license_evidence_json"), None)
    view = {
        "id": data.get("id"),
        "kind": data.get("kind"),
        "filename": data.get("filename"),
        "content_type": data.get("content_type"),
        "size_bytes": data.get("size_bytes"),
        "sha256": data.get("sha256"),
        "path": data.get("path"),
        "content_url": content_url,
        "thumb_url": thumb_url,
        "source": data.get("source"),
        "license_status": data.get("license_status") or "unverified",
        "license": {
            "status": data.get("license_status") or "unverified",
            "evidence": scrub(evidence) if evidence is not None else None,
            "notes": data.get("license_notes"),
            "verified_by": data.get("license_verified_by"),
            "verified_at": data.get("license_verified_at"),
        },
        "episode_id": data.get("episode_id"),
        "series_id": data.get("series_id"),
        "tags": _list_field(data, "tags_json"),
        "metadata": scrub(_dict_field(data, "metadata_json")),
        "notes": data.get("notes"),
        "status": data.get("status"),
        "version": int(data.get("version") or 1),
        "created_by": data.get("created_by"),
        "updated_by": data.get("updated_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "deleted_at": data.get("deleted_at"),
    }
    return scrub(view)



