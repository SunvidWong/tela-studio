"""Business logic for library cards, model registry, uploads and licensing."""

from __future__ import annotations

import base64
import binascii
import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core import events
from ..core.auth import Principal
from ..core.errors import Error
from . import paths, repository
from .models import (
    DEFAULT_MODEL_HASH_MAX_BYTES,
    MEDIA_TYPES,
    MODEL_HASH_LIMIT_ENV,
    UPLOAD_DIR,
    default_content_type,
    derive_asset_kind,
    dumps,
    load_json,
    now_iso,
    scrub,
)
from .repository import check_series, has_scope, principal_allows

_MEDIA_TYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)
_REFERENCE_META_KEYS = ("caption", "kind", "label", "notes", "source")
REFERENCE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}


# -- shared helpers ------------------------------------------------------


def _prepare_reference_images(
    data_root: Path | str,
    items: list[dict[str, Any]],
    *,
    series_id: str | None = None,
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for entry in items or []:
        relative, _ = paths.validate_reference_inside(
            data_root,
            entry.get("path"),
            field="reference_images",
            series_id=series_id,
        )
        normalized: dict[str, Any] = {"path": relative}
        for key in _REFERENCE_META_KEYS:
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                normalized[key] = value.strip()
        prepared.append(normalized)
    return prepared


def _require_version(row, body) -> int:
    current = int(row["version"] or 1)
    expected = getattr(body, "expected_version", None)
    if expected is not None and expected != current:
        raise Error("stale_version", 409, current_version=current)
    return current


def _check_series_visibility(user: Principal, series_id: str | None) -> None:
    if not principal_allows(user, series_id):
        raise Error("forbidden", 403)


# -- characters ----------------------------------------------------------


def _character_payload(data_root, body, *, series_id: str | None = None) -> dict[str, Any]:
    payload = body.model_dump(mode="json", exclude_unset=True)
    payload.pop("expected_version", None)
    if "prompt_tokens" in payload and payload["prompt_tokens"] is None:
        payload["prompt_tokens"] = []
    if "tags" in payload and payload["tags"] is None:
        payload["tags"] = []
    if "reference_images" in payload:
        effective_series = (
            series_id if series_id is not None else payload.get("series_id")
        )
        payload["reference_images"] = _prepare_reference_images(
            data_root,
            payload["reference_images"] or [],
            series_id=effective_series,
        )
    return payload


def create_character(db, data_root: Path | str, user: Principal, body) -> dict[str, Any]:
    payload = _character_payload(data_root, body)
    check_series(user, payload.get("series_id"))
    existing = repository.name_taken(db, "library_character", payload["name"])
    if existing is not None:
        raise Error(
            "name_conflict",
            409,
            resource="character",
            name=payload["name"],
            existing_id=existing,
        )
    now = now_iso()
    character_id = "char_" + uuid4().hex
    try:
        db.execute(
            "INSERT INTO library_character(id,name,role,description,appearance,"
            "prompt_tokens_json,reference_images_json,voice_id,tags_json,status,notes,"
            "series_id,version,created_by,updated_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
            (
                character_id,
                payload["name"],
                payload.get("role"),
                payload.get("description"),
                payload.get("appearance"),
                dumps(payload.get("prompt_tokens") or []),
                dumps(payload.get("reference_images") or []),
                payload.get("voice_id"),
                dumps(payload.get("tags") or []),
                payload.get("status") or "active",
                payload.get("notes"),
                payload.get("series_id"),
                user.agent,
                user.agent,
                now,
                now,
            ),
        )
    except Exception as exc:  # pragma: no cover - unique index safety net
        if "UNIQUE" in str(exc).upper():
            raise Error("name_conflict", 409, resource="character", name=payload["name"]) from exc
        raise
    events.append(
        db,
        "library.character.created",
        character_id,
        {
            "character_id": character_id,
            "name": payload["name"],
            "status": payload.get("status") or "active",
            "created_by": user.agent,
            "agent": user.agent,
        },
        payload.get("series_id"),
    )
    return repository.serialize_character(
        repository.fetch_row(db, "library_character", character_id)
    )


def update_character(
    db, data_root: Path | str, user: Principal, character_id: str, body
) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_character", character_id)
    if row is None:
        raise Error("not_found", 404, resource="character", id=character_id)
    check_series(user, row["series_id"])
    _require_version(row, body)
    payload = _character_payload(data_root, body, series_id=row["series_id"])
    if "name" in payload:
        existing = repository.name_taken(
            db, "library_character", payload["name"], exclude_id=character_id
        )
        if existing is not None:
            raise Error(
                "name_conflict",
                409,
                resource="character",
                name=payload["name"],
                existing_id=existing,
            )
    columns = {
        "name": "name",
        "role": "role",
        "description": "description",
        "appearance": "appearance",
        "prompt_tokens": "prompt_tokens_json",
        "reference_images": "reference_images_json",
        "voice_id": "voice_id",
        "tags": "tags_json",
        "status": "status",
        "notes": "notes",
    }
    assignments: list[str] = []
    params: list[Any] = []
    changed: list[str] = []
    for field, column in columns.items():
        if field not in payload:
            continue
        value = payload[field]
        if field in ("prompt_tokens", "reference_images", "tags"):
            value = dumps(value or [])
        assignments.append(f"{column}=?")
        params.append(value)
        changed.append(field)
    now = now_iso()
    assignments.extend(["updated_by=?", "updated_at=?", "version=COALESCE(version,1)+1"])
    params.extend([user.agent, now, character_id])
    db.execute(
        f"UPDATE library_character SET {', '.join(assignments)} WHERE id=?", params
    )
    events.append(
        db,
        "library.character.updated",
        character_id,
        {
            "character_id": character_id,
            "changed": sorted(changed),
            "updated_by": user.agent,
            "agent": user.agent,
        },
        row["series_id"],
    )
    return repository.serialize_character(
        repository.fetch_row(db, "library_character", character_id)
    )


def delete_character(db, user: Principal, character_id: str) -> dict[str, Any]:
    row = repository.fetch_row(
        db, "library_character", character_id, include_deleted=True
    )
    if row is None:
        raise Error("not_found", 404, resource="character", id=character_id)
    check_series(user, row["series_id"])
    if row["deleted_at"] is not None:
        return {
            "id": character_id,
            "deleted": True,
            "already_deleted": True,
            "deleted_at": row["deleted_at"],
            "event": "library.character.deleted",
        }
    now = now_iso()
    db.execute(
        "UPDATE library_character SET deleted_at=?, deleted_by=?, updated_by=?, "
        "updated_at=?, version=COALESCE(version,1)+1 WHERE id=?",
        (now, user.agent, user.agent, now, character_id),
    )
    events.append(
        db,
        "library.character.deleted",
        character_id,
        {"character_id": character_id, "deleted_by": user.agent, "agent": user.agent},
        row["series_id"],
    )
    return {
        "id": character_id,
        "deleted": True,
        "already_deleted": False,
        "deleted_at": now,
        "event": "library.character.deleted",
    }


def list_characters(
    db,
    user: Principal,
    *,
    status: str | None = None,
    tag: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    query = "SELECT * FROM library_character WHERE deleted_at IS NULL"
    params: list[Any] = []
    if status is not None:
        query += " AND status=?"
        params.append(status)
    query += " ORDER BY created_at DESC, id"
    rows = db.execute(query, params).fetchall()
    views = [
        repository.serialize_character(row)
        for row in rows
        if principal_allows(user, row["series_id"])
    ]
    if tag is not None:
        wanted = tag.strip().lower()
        views = [v for v in views if wanted in {str(t).lower() for t in v.get("tags", [])}]
    total = len(views)
    return views[offset : offset + limit], total


def get_character(db, user: Principal, character_id: str) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_character", character_id)
    if row is None:
        raise Error("not_found", 404, resource="character", id=character_id)
    _check_series_visibility(user, row["series_id"])
    return repository.serialize_character(row)


def reference_image_content(
    db,
    data_root: Path | str,
    user: Principal,
    kind: str,
    record_id: str,
    ref_index: int,
) -> tuple[Path, str, str]:
    """Resolve one character/scene reference image for the content endpoint."""

    if kind == "character":
        table = "library_character"
    elif kind == "scene":
        table = "library_scene"
    else:  # pragma: no cover - internal programmer error
        raise ValueError(f"unsupported reference kind {kind!r}")
    row = repository.fetch_row(db, table, record_id)
    if row is None:
        raise Error("not_found", 404, resource=kind, id=record_id)
    _check_series_visibility(user, row["series_id"])
    items = load_json(row["reference_images_json"], [])
    if not isinstance(items, list):
        items = []
    if ref_index < 0 or ref_index >= len(items):
        raise Error(
            "not_found",
            404,
            resource="reference_image",
            kind=kind,
            id=record_id,
            ref_index=ref_index,
            reference_count=len(items),
        )
    entry = items[ref_index]
    raw_path = entry.get("path") if isinstance(entry, dict) else None
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise Error(
            "not_found",
            404,
            resource="reference_image",
            kind=kind,
            id=record_id,
            ref_index=ref_index,
        )
    try:
        relative, resolved = paths.resolve_inside(
            data_root, raw_path, field="reference_images"
        )
    except Error:
        raise Error(
            "not_found",
            404,
            resource="reference_image",
            kind=kind,
            id=record_id,
            ref_index=ref_index,
        ) from None
    violation = paths.reference_path_violation(relative, row["series_id"])
    if violation:
        raise Error(
            "forbidden",
            403,
            resource="reference_image",
            kind=kind,
            id=record_id,
            ref_index=ref_index,
            reason=f"reference image path is not allowed ({violation})",
        )
    if not resolved.is_file():
        raise Error(
            "not_found",
            404,
            resource="reference_image",
            kind=kind,
            id=record_id,
            ref_index=ref_index,
        )
    media_type = REFERENCE_MEDIA_TYPES.get(resolved.suffix.lower())
    if media_type is None:
        raise Error(
            "unsupported_media_type",
            415,
            kind=kind,
            id=record_id,
            ref_index=ref_index,
            content_type=MEDIA_TYPES.get(resolved.suffix.lower(), "application/octet-stream"),
            allowed=sorted(REFERENCE_MEDIA_TYPES),
        )
    return resolved, media_type, resolved.name


# -- scenes --------------------------------------------------------------


def _scene_payload(data_root, body, *, series_id: str | None = None) -> dict[str, Any]:
    payload = body.model_dump(mode="json", exclude_unset=True)
    payload.pop("expected_version", None)
    if "prompt_tokens" in payload and payload["prompt_tokens"] is None:
        payload["prompt_tokens"] = []
    if "tags" in payload and payload["tags"] is None:
        payload["tags"] = []
    if "reference_images" in payload:
        effective_series = (
            series_id if series_id is not None else payload.get("series_id")
        )
        payload["reference_images"] = _prepare_reference_images(
            data_root,
            payload["reference_images"] or [],
            series_id=effective_series,
        )
    return payload


def create_scene(db, data_root: Path | str, user: Principal, body) -> dict[str, Any]:
    payload = _scene_payload(data_root, body)
    check_series(user, payload.get("series_id"))
    existing = repository.name_taken(db, "library_scene", payload["name"])
    if existing is not None:
        raise Error(
            "name_conflict",
            409,
            resource="scene",
            name=payload["name"],
            existing_id=existing,
        )
    now = now_iso()
    scene_id = "scene_" + uuid4().hex
    try:
        db.execute(
            "INSERT INTO library_scene(id,name,location,time_of_day,lighting,description,"
            "prompt_tokens_json,reference_images_json,tags_json,status,notes,series_id,"
            "version,created_by,updated_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
            (
                scene_id,
                payload["name"],
                payload.get("location"),
                payload.get("time_of_day"),
                payload.get("lighting"),
                payload.get("description"),
                dumps(payload.get("prompt_tokens") or []),
                dumps(payload.get("reference_images") or []),
                dumps(payload.get("tags") or []),
                payload.get("status") or "active",
                payload.get("notes"),
                payload.get("series_id"),
                user.agent,
                user.agent,
                now,
                now,
            ),
        )
    except Exception as exc:  # pragma: no cover - unique index safety net
        if "UNIQUE" in str(exc).upper():
            raise Error("name_conflict", 409, resource="scene", name=payload["name"]) from exc
        raise
    events.append(
        db,
        "library.scene.created",
        scene_id,
        {
            "scene_id": scene_id,
            "name": payload["name"],
            "status": payload.get("status") or "active",
            "created_by": user.agent,
            "agent": user.agent,
        },
        payload.get("series_id"),
    )
    return repository.serialize_scene(repository.fetch_row(db, "library_scene", scene_id))


def update_scene(
    db, data_root: Path | str, user: Principal, scene_id: str, body
) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_scene", scene_id)
    if row is None:
        raise Error("not_found", 404, resource="scene", id=scene_id)
    check_series(user, row["series_id"])
    _require_version(row, body)
    payload = _scene_payload(data_root, body, series_id=row["series_id"])
    if "name" in payload:
        existing = repository.name_taken(
            db, "library_scene", payload["name"], exclude_id=scene_id
        )
        if existing is not None:
            raise Error(
                "name_conflict",
                409,
                resource="scene",
                name=payload["name"],
                existing_id=existing,
            )
    columns = {
        "name": "name",
        "location": "location",
        "time_of_day": "time_of_day",
        "lighting": "lighting",
        "description": "description",
        "prompt_tokens": "prompt_tokens_json",
        "reference_images": "reference_images_json",
        "tags": "tags_json",
        "status": "status",
        "notes": "notes",
    }
    assignments: list[str] = []
    params: list[Any] = []
    changed: list[str] = []
    for field, column in columns.items():
        if field not in payload:
            continue
        value = payload[field]
        if field in ("prompt_tokens", "reference_images", "tags"):
            value = dumps(value or [])
        assignments.append(f"{column}=?")
        params.append(value)
        changed.append(field)
    now = now_iso()
    assignments.extend(["updated_by=?", "updated_at=?", "version=COALESCE(version,1)+1"])
    params.extend([user.agent, now, scene_id])
    db.execute(f"UPDATE library_scene SET {', '.join(assignments)} WHERE id=?", params)
    events.append(
        db,
        "library.scene.updated",
        scene_id,
        {
            "scene_id": scene_id,
            "changed": sorted(changed),
            "updated_by": user.agent,
            "agent": user.agent,
        },
        row["series_id"],
    )
    return repository.serialize_scene(repository.fetch_row(db, "library_scene", scene_id))


def delete_scene(db, user: Principal, scene_id: str) -> dict[str, Any]:
    row = repository.fetch_row(
        db, "library_scene", scene_id, include_deleted=True
    )
    if row is None:
        raise Error("not_found", 404, resource="scene", id=scene_id)
    check_series(user, row["series_id"])
    if row["deleted_at"] is not None:
        return {
            "id": scene_id,
            "deleted": True,
            "already_deleted": True,
            "deleted_at": row["deleted_at"],
            "event": "library.scene.deleted",
        }
    now = now_iso()
    db.execute(
        "UPDATE library_scene SET deleted_at=?, deleted_by=?, updated_by=?, "
        "updated_at=?, version=COALESCE(version,1)+1 WHERE id=?",
        (now, user.agent, user.agent, now, scene_id),
    )
    events.append(
        db,
        "library.scene.deleted",
        scene_id,
        {"scene_id": scene_id, "deleted_by": user.agent, "agent": user.agent},
        row["series_id"],
    )
    return {
        "id": scene_id,
        "deleted": True,
        "already_deleted": False,
        "deleted_at": now,
        "event": "library.scene.deleted",
    }


def list_scenes(
    db,
    user: Principal,
    *,
    status: str | None = None,
    tag: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    query = "SELECT * FROM library_scene WHERE deleted_at IS NULL"
    params: list[Any] = []
    if status is not None:
        query += " AND status=?"
        params.append(status)
    query += " ORDER BY created_at DESC, id"
    rows = db.execute(query, params).fetchall()
    views = [
        repository.serialize_scene(row)
        for row in rows
        if principal_allows(user, row["series_id"])
    ]
    if tag is not None:
        wanted = tag.strip().lower()
        views = [v for v in views if wanted in {str(t).lower() for t in v.get("tags", [])}]
    total = len(views)
    return views[offset : offset + limit], total


def get_scene(db, user: Principal, scene_id: str) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_scene", scene_id)
    if row is None:
        raise Error("not_found", 404, resource="scene", id=scene_id)
    _check_series_visibility(user, row["series_id"])
    return repository.serialize_scene(row)


# -- model registry ------------------------------------------------------


def _model_hash_limit(state=None) -> int:
    override = getattr(state, "library_model_hash_max_bytes", None)
    if override is not None:
        return int(override)
    raw = os.getenv(MODEL_HASH_LIMIT_ENV)
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_MODEL_HASH_MAX_BYTES


def _inspect_model_path(
    data_root: Path | str,
    raw_path: str,
    *,
    provided_sha: str | None,
    provided_size: int | None,
    hash_limit: int,
) -> dict[str, Any]:
    relative, resolved = paths.resolve_inside(data_root, raw_path, field="path")
    if resolved.exists() and not resolved.is_file():
        raise Error("invalid_path", 422, field="path", reason="not_a_file")
    available = resolved.is_file()
    size_bytes = provided_size
    sha256 = provided_sha
    if available:
        if size_bytes is None:
            size_bytes = resolved.stat().st_size
        if sha256 is None and size_bytes <= hash_limit:
            sha256 = paths.sha256_file(resolved)
    return {
        "path": relative,
        "availability": available,
        "size_bytes": size_bytes,
        "sha256": sha256,
    }


def register_model(
    db,
    data_root: Path | str,
    user: Principal,
    body,
    kind: str,
    *,
    state=None,
) -> dict[str, Any]:
    if body.kind is not None and body.kind != kind:
        raise Error(
            "invalid_input",
            422,
            fields=["kind"],
            detail=f"this endpoint registers {kind} models only",
        )
    info = _inspect_model_path(
        data_root,
        body.path,
        provided_sha=body.sha256,
        provided_size=body.size_bytes,
        hash_limit=_model_hash_limit(state),
    )
    conflict = repository.model_conflict(db, kind, body.name, info["path"])
    if conflict is not None:
        field, existing_id = conflict
        raise Error(
            "model_conflict",
            409,
            field=field,
            kind=kind,
            existing_id=existing_id,
            name=body.name,
        )
    now = now_iso()
    model_id = "mdl_" + uuid4().hex
    db.execute(
        "INSERT INTO library_model(id,name,kind,path,base_model,sha256,size_bytes,"
        "trigger_word,recommended_strength,license_status,status,notes,tags_json,"
        "metadata_json,availability,version,created_by,updated_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
        (
            model_id,
            body.name,
            kind,
            info["path"],
            body.base_model,
            info["sha256"],
            info["size_bytes"],
            body.trigger_word,
            body.recommended_strength,
            body.license_status,
            body.status,
            body.notes,
            dumps(body.tags or []),
            dumps(scrub(body.metadata or {})),
            int(info["availability"]),
            user.agent,
            user.agent,
            now,
            now,
        ),
    )
    events.append(
        db,
        "library.model.registered",
        model_id,
        {
            "model_id": model_id,
            "name": body.name,
            "kind": kind,
            "path": info["path"],
            "base_model": body.base_model,
            "availability": info["availability"],
            "license_status": body.license_status,
            "created_by": user.agent,
            "agent": user.agent,
        },
    )
    return repository.serialize_model(
        repository.fetch_row(db, "library_model", model_id), data_root
    )


def update_model(
    db,
    data_root: Path | str,
    user: Principal,
    model_id: str,
    expected_kind: str | None,
    body,
    *,
    state=None,
) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_model", model_id)
    if row is None or (expected_kind is not None and row["kind"] != expected_kind):
        raise Error("not_found", 404, resource="model", id=model_id)
    _require_version(row, body)
    payload = body.model_dump(mode="json", exclude_unset=True)
    payload.pop("expected_version", None)
    if "path" in payload:
        info = _inspect_model_path(
            data_root,
            payload["path"],
            provided_sha=payload.get("sha256"),
            provided_size=payload.get("size_bytes"),
            hash_limit=_model_hash_limit(state),
        )
        payload["path"] = info["path"]
        payload["availability"] = info["availability"]
        payload["sha256"] = info["sha256"]
        payload["size_bytes"] = info["size_bytes"]
    new_name = payload.get("name", row["name"])
    new_path = payload.get("path", row["path"])
    conflict = repository.model_conflict(
        db, row["kind"], new_name, new_path, exclude_id=model_id
    )
    if conflict is not None:
        field, existing_id = conflict
        raise Error(
            "model_conflict",
            409,
            field=field,
            kind=row["kind"],
            existing_id=existing_id,
            name=new_name,
        )
    columns = {
        "name": "name",
        "path": "path",
        "base_model": "base_model",
        "sha256": "sha256",
        "size_bytes": "size_bytes",
        "trigger_word": "trigger_word",
        "recommended_strength": "recommended_strength",
        "status": "status",
        "notes": "notes",
        "tags": "tags_json",
        "metadata": "metadata_json",
        "availability": "availability",
    }
    assignments: list[str] = []
    params: list[Any] = []
    changed: list[str] = []
    for field, column in columns.items():
        if field not in payload:
            continue
        value = payload[field]
        if field == "tags":
            value = dumps(value or [])
        elif field == "metadata":
            value = dumps(scrub(value or {}))
        elif field == "availability":
            value = int(bool(value))
        assignments.append(f"{column}=?")
        params.append(value)
        changed.append(field)
    if "path" in payload:
        changed.append("availability")
    now = now_iso()
    assignments.extend(["updated_by=?", "updated_at=?", "version=COALESCE(version,1)+1"])
    params.extend([user.agent, now, model_id])
    db.execute(f"UPDATE library_model SET {', '.join(assignments)} WHERE id=?", params)
    events.append(
        db,
        "library.model.updated",
        model_id,
        {
            "model_id": model_id,
            "kind": row["kind"],
            "changed": sorted(set(changed)),
            "updated_by": user.agent,
            "agent": user.agent,
        },
    )
    return repository.serialize_model(
        repository.fetch_row(db, "library_model", model_id), data_root
    )


def delete_model(db, user: Principal, model_id: str, expected_kind: str | None = None) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_model", model_id, include_deleted=True)
    if row is None or (expected_kind is not None and row["kind"] != expected_kind):
        raise Error("not_found", 404, resource="model", id=model_id)
    if row["deleted_at"] is not None:
        return {
            "id": model_id,
            "deleted": True,
            "already_deleted": True,
            "deleted_at": row["deleted_at"],
            "event": "library.model.deleted",
        }
    now = now_iso()
    db.execute(
        "UPDATE library_model SET deleted_at=?, deleted_by=?, updated_by=?, "
        "updated_at=?, version=COALESCE(version,1)+1 WHERE id=?",
        (now, user.agent, user.agent, now, model_id),
    )
    events.append(
        db,
        "library.model.deleted",
        model_id,
        {
            "model_id": model_id,
            "kind": row["kind"],
            "deleted_by": user.agent,
            "agent": user.agent,
        },
    )
    return {
        "id": model_id,
        "deleted": True,
        "already_deleted": False,
        "deleted_at": now,
        "event": "library.model.deleted",
    }


def list_models(
    db,
    data_root: Path | str,
    *,
    kind: str | None = None,
    status: str | None = None,
    license_status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    query = "SELECT * FROM library_model WHERE deleted_at IS NULL"
    params: list[Any] = []
    if kind is not None:
        query += " AND kind=?"
        params.append(kind)
    if status is not None:
        query += " AND status=?"
        params.append(status)
    if license_status is not None:
        query += " AND license_status=?"
        params.append(license_status)
    query += " ORDER BY created_at DESC, id"
    rows = db.execute(query, params).fetchall()
    views = [repository.serialize_model(row, data_root) for row in rows]
    total = len(views)
    return views[offset : offset + limit], total


def get_model(
    db, data_root: Path | str, model_id: str, expected_kind: str | None = None
) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_model", model_id)
    if row is None or (expected_kind is not None and row["kind"] != expected_kind):
        raise Error("not_found", 404, resource="model", id=model_id)
    return repository.serialize_model(row, data_root)


# -- uploads / assets ----------------------------------------------------


def _decode_upload(body, max_bytes: int) -> tuple[bytes, str | None]:
    raw = body.data_base64.strip()
    media_hint: str | None = None
    if raw.startswith("data:"):
        header, sep, payload = raw.partition(",")
        if not sep or ";base64" not in header.lower():
            raise Error("invalid_base64", 422, fields=["data_base64"])
        media_hint = header[5:].split(";", 1)[0].strip() or None
        raw = payload
    compact = "".join(raw.split())
    if not compact:
        raise Error("invalid_input", 422, fields=["data_base64"])
    # Reject oversized payloads before decoding allocates the full buffer.
    if len(compact) > ((max_bytes + 2) // 3) * 4 + 16:
        raise Error(
            "payload_too_large",
            413,
            limit_bytes=max_bytes,
            approximate_bytes=len(compact) * 3 // 4,
        )
    try:
        data = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise Error("invalid_base64", 422, fields=["data_base64"]) from exc
    if not data:
        raise Error("invalid_input", 422, fields=["data_base64"])
    if len(data) > max_bytes:
        raise Error(
            "payload_too_large",
            413,
            limit_bytes=max_bytes,
            size_bytes=len(data),
        )
    return data, media_hint


def _normalize_content_type(raw: str | None, media_hint: str | None, filename: str) -> str:
    candidate = (raw or media_hint or default_content_type(filename)).strip()
    if not candidate or len(candidate) > 120:
        raise Error("invalid_input", 422, fields=["content_type"])
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in candidate):
        raise Error("invalid_input", 422, fields=["content_type"])
    media = candidate.split(";", 1)[0].strip()
    if not _MEDIA_TYPE_RE.match(media):
        raise Error("invalid_input", 422, fields=["content_type"])
    return candidate


def upload_asset(
    db,
    data_root: Path | str,
    user: Principal,
    body,
    *,
    max_bytes: int,
) -> tuple[dict[str, Any], int]:
    data, media_hint = _decode_upload(body, max_bytes)
    filename = paths.sanitize_filename(body.filename)
    content_type = _normalize_content_type(body.content_type, media_hint, filename)
    kind = derive_asset_kind(filename, content_type)
    series_id = None
    if body.episode_id:
        if repository.table_exists(db, "episode"):
            episode = db.execute(
                "SELECT id, series_id FROM episode WHERE id=?", (body.episode_id,)
            ).fetchone()
            if episode is None:
                raise Error("not_found", 404, resource="episode", id=body.episode_id)
            series_id = episode["series_id"]
            check_series(user, series_id)
        else:
            check_series(user, None)
    sha256 = paths.sha256_bytes(data)
    existing = repository.asset_by_hash_filename(db, sha256, filename)
    if existing is not None:
        view = repository.serialize_asset(existing)
        view["reused"] = True
        return view, 200
    relative = f"{UPLOAD_DIR}/{sha256[:2]}/{sha256}/{filename}"
    paths.atomic_write_inside(data_root, relative, data)
    now = now_iso()
    asset_id = "asset_" + uuid4().hex
    source = body.source or "upload"
    db.execute(
        "INSERT INTO library_asset(id,kind,filename,content_type,size_bytes,sha256,path,"
        "source,license_status,episode_id,series_id,tags_json,metadata_json,notes,status,"
        "version,created_by,updated_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,'unverified',?,?,?,?,?,'active',1,?,?,?,?)",
        (
            asset_id,
            kind,
            filename,
            content_type,
            len(data),
            sha256,
            relative,
            source,
            body.episode_id,
            series_id,
            dumps(body.tags or []),
            dumps(scrub(body.metadata or {})),
            body.notes,
            user.agent,
            user.agent,
            now,
            now,
        ),
    )
    events.append(
        db,
        "library.asset.uploaded",
        asset_id,
        {
            "asset_id": asset_id,
            "kind": kind,
            "filename": filename,
            "sha256": sha256,
            "size_bytes": len(data),
            "source": source,
            "episode_id": body.episode_id,
            "license_status": "unverified",
            "created_by": user.agent,
            "agent": user.agent,
        },
        series_id,
    )
    view = repository.serialize_asset(repository.fetch_row(db, "library_asset", asset_id))
    view["reused"] = False
    return view, 201


def list_assets(
    db,
    user: Principal,
    *,
    kind: str | None = None,
    episode_id: str | None = None,
    license_status: str | None = None,
    status: str | None = None,
    source: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    query = "SELECT * FROM library_asset WHERE deleted_at IS NULL"
    params: list[Any] = []
    for field, value in (
        ("kind", kind),
        ("episode_id", episode_id),
        ("license_status", license_status),
        ("status", status),
        ("source", source),
    ):
        if value is not None:
            query += f" AND {field}=?"
            params.append(value)
    query += " ORDER BY created_at DESC, id"
    rows = db.execute(query, params).fetchall()
    views = [
        repository.serialize_asset(row)
        for row in rows
        if principal_allows(user, row["series_id"])
    ]
    total = len(views)
    return views[offset : offset + limit], total


def get_asset(db, user: Principal, asset_id: str) -> dict[str, Any]:
    row = repository.fetch_row(db, "library_asset", asset_id)
    if row is None:
        raise Error("not_found", 404, resource="asset", id=asset_id)
    _check_series_visibility(user, row["series_id"])
    return repository.serialize_asset(row)


def asset_content_path(
    db, data_root: Path | str, user: Principal, asset_id: str
) -> tuple[Path, dict[str, Any]]:
    row = repository.fetch_row(db, "library_asset", asset_id)
    if row is None:
        raise Error("not_found", 404, resource="asset", id=asset_id)
    _check_series_visibility(user, row["series_id"])
    resolved = paths.existing_file(data_root, row["path"], field="path")
    if resolved is None:
        raise Error("asset_content_missing", 404, id=asset_id)
    return resolved, dict(row)


def _purge_asset_file(db, data_root: Path | str, row) -> bool:
    """Remove the stored file only when it lives under library/uploads and is unreferenced."""

    try:
        relative, resolved = paths.resolve_inside(data_root, row["path"], field="path")
    except Error:
        return False
    upload_prefix = UPLOAD_DIR + "/"
    if not relative.startswith(upload_prefix):
        return False
    others = db.execute(
        "SELECT COUNT(*) FROM library_asset WHERE path=? AND deleted_at IS NULL AND id!=?",
        (row["path"], row["id"]),
    ).fetchone()[0]
    if others:
        return False
    if not resolved.is_file():
        return False
    try:
        resolved.unlink()
    except OSError:
        return False
    # Best-effort cleanup of empty content-addressed directories.
    upload_root = (Path(data_root).resolve() / UPLOAD_DIR)
    parent = resolved.parent
    while parent != upload_root and parent.is_relative_to(upload_root):
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
    return True


def delete_asset(
    db,
    data_root: Path | str,
    user: Principal,
    asset_id: str,
    *,
    purge: bool = False,
) -> dict[str, Any]:
    if purge and not has_scope(db, user, "admin"):
        raise Error("forbidden", 403)
    row = repository.fetch_row(db, "library_asset", asset_id, include_deleted=True)
    if row is None:
        raise Error("not_found", 404, resource="asset", id=asset_id)
    _check_series_visibility(user, row["series_id"])
    if row["deleted_at"] is not None:
        purged = False
        if purge:
            purged = _purge_asset_file(db, data_root, row)
        return {
            "id": asset_id,
            "deleted": True,
            "already_deleted": True,
            "purged": purged,
            "status": row["status"],
            "deleted_at": row["deleted_at"],
            "event": "library.asset.deleted",
        }
    now = now_iso()
    db.execute(
        "UPDATE library_asset SET status='deleted', deleted_at=?, deleted_by=?, "
        "updated_by=?, updated_at=?, version=COALESCE(version,1)+1 WHERE id=?",
        (now, user.agent, user.agent, now, asset_id),
    )
    purged = False
    if purge:
        row = repository.fetch_row(
            db, "library_asset", asset_id, include_deleted=True
        )
        purged = _purge_asset_file(db, data_root, row)
    events.append(
        db,
        "library.asset.deleted",
        asset_id,
        {
            "asset_id": asset_id,
            "sha256": row["sha256"],
            "purge_requested": bool(purge),
            "purged": purged,
            "deleted_by": user.agent,
            "agent": user.agent,
        },
        row["series_id"],
    )
    return {
        "id": asset_id,
        "deleted": True,
        "already_deleted": False,
        "purged": purged,
        "status": "deleted",
        "deleted_at": now,
        "event": "library.asset.deleted",
    }


# -- license status ------------------------------------------------------


def set_license(
    db,
    data_root: Path | str,
    user: Principal,
    asset_id: str,
    body,
) -> dict[str, Any]:
    now = now_iso()
    status = body.license_status
    evidence = scrub(body.evidence) if body.evidence is not None else None
    evidence_json = dumps(evidence) if evidence is not None else None
    asset_row = repository.fetch_row(db, "library_asset", asset_id)
    model_row = repository.fetch_row(db, "library_model", asset_id)
    audio_row = None
    if repository.table_exists(db, "audio_asset"):
        audio_row = db.execute(
            "SELECT id FROM audio_asset WHERE id=?", (asset_id,)
        ).fetchone()
    artifact_row = None
    if repository.table_exists(db, "delivery_artifact"):
        artifact_row = db.execute(
            "SELECT id FROM delivery_artifact WHERE id=?", (asset_id,)
        ).fetchone()
    if asset_row is None and model_row is None and audio_row is None and artifact_row is None:
        raise Error("not_found", 404, resource="asset", id=asset_id)
    if body.expected_version is not None:
        versions = []
        if asset_row is not None:
            versions.append(int(asset_row["version"] or 1))
        if model_row is not None:
            versions.append(int(model_row["version"] or 1))
        if any(version != body.expected_version for version in versions):
            raise Error(
                "stale_version",
                409,
                current_version=versions[0] if versions else None,
            )
    synced: list[str] = []
    skipped: list[dict[str, str]] = []
    if asset_row is not None:
        db.execute(
            "UPDATE library_asset SET license_status=?, license_evidence_json=?, "
            "license_notes=?, license_verified_by=?, license_verified_at=?, "
            "updated_by=?, updated_at=?, version=COALESCE(version,1)+1 WHERE id=?",
            (
                status,
                evidence_json,
                body.notes,
                user.agent,
                now,
                user.agent,
                now,
                asset_id,
            ),
        )
        synced.append("library_asset")
    if model_row is not None:
        db.execute(
            "UPDATE library_model SET license_status=?, license_evidence_json=?, "
            "license_notes=?, license_verified_by=?, license_verified_at=?, "
            "updated_by=?, updated_at=?, version=COALESCE(version,1)+1 WHERE id=?",
            (
                status,
                evidence_json,
                body.notes,
                user.agent,
                now,
                user.agent,
                now,
                asset_id,
            ),
        )
        synced.append("library_model")
    if audio_row is not None:
        columns = repository.table_columns(db, "audio_asset")
        if "license_status" in columns:
            if "updated_at" in columns:
                db.execute(
                    "UPDATE audio_asset SET license_status=?, updated_at=? WHERE id=?",
                    (status, now, asset_id),
                )
            else:
                db.execute(
                    "UPDATE audio_asset SET license_status=? WHERE id=?",
                    (status, asset_id),
                )
            synced.append("audio_asset")
        else:  # pragma: no cover - core schema always has license_status
            skipped.append(
                {"table": "audio_asset", "reason": "license_status_column_missing"}
            )
    if artifact_row is not None:
        columns = repository.table_columns(db, "delivery_artifact")
        if "license_status" in columns:
            db.execute(
                "UPDATE delivery_artifact SET license_status=? WHERE id=?",
                (status, asset_id),
            )
            synced.append("delivery_artifact")
        else:
            skipped.append(
                {
                    "table": "delivery_artifact",
                    "reason": "license_status_column_missing",
                }
            )
    evidence_hash = paths.sha256_bytes(evidence_json.encode("utf8")) if evidence_json else None
    events.append(
        db,
        "library.license.updated",
        asset_id,
        {
            "asset_id": asset_id,
            "license_status": status,
            "notes": body.notes,
            "verified_by": user.agent,
            "verified_at": now,
            "synced": synced,
            "skipped": [item["table"] for item in skipped],
            "evidence_present": evidence is not None,
            "evidence_sha256": evidence_hash,
            "agent": user.agent,
        },
    )
    result: dict[str, Any] = {
        "id": asset_id,
        "license_status": status,
        "evidence": evidence,
        "notes": body.notes,
        "verified_by": user.agent,
        "verified_at": now,
        "synced": synced,
        "skipped": skipped,
        "asset": None,
        "model": None,
        "event": "library.license.updated",
    }
    if asset_row is not None:
        result["asset"] = repository.serialize_asset(
            repository.fetch_row(db, "library_asset", asset_id)
        )
    if model_row is not None:
        result["model"] = repository.serialize_model(
            repository.fetch_row(db, "library_model", asset_id), data_root
        )
    return result
