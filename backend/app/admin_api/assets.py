"""Asset browser endpoints: list metadata, detail, safe content and thumbnails."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, Response

from ..core.auth import Principal
from ..core.errors import Error
from .common import (
    IMAGE_MEDIA_TYPES,
    MEDIA_TYPES,
    ensure_ready,
    load_json,
    principal_allows,
    relative_path,
    require_any,
    safe_path,
    sanitize_metadata,
    scrub,
    table_exists,
)

router = APIRouter(dependencies=[Depends(ensure_ready)])

ReaderOrAdmin = Annotated[Principal, Depends(require_any("read", "admin"))]

PLACEHOLDER_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180" role="img" aria-label="Tela Studio asset placeholder">
<rect width="320" height="180" fill="#111827"/>
<rect x="8" y="8" width="304" height="164" rx="12" fill="#1f2937" stroke="#374151"/>
<circle cx="128" cy="64" r="10" fill="#6b7280"/>
<path d="M126 116l24-30 18 22 12-14 24 30z" fill="#4b5563"/>
<text x="160" y="152" font-family="sans-serif" font-size="12" fill="#9ca3af" text-anchor="middle">TELA ASSET</text>
</svg>"""

_METADATA_IMAGE_KEYS = (
    "thumbnail_path",
    "thumb_path",
    "thumbnail",
    "thumb",
    "preview_path",
    "poster_path",
    "image_path",
    "contact_sheet_path",
)

# ``source`` on aggregate ``/assets`` views is the record-origin family label
# (audio_asset / delivery_artifact / render / voice_profile). It is
# intentionally distinct from ``library_asset.source`` (asset provenance shown
# by ``/library/assets``, e.g. "ACE-Step 1.5（MIT）").


def _query_filter(value: str | None, field: str, *, max_length: int = 120) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if (
        not text
        or len(text) > max_length
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise Error("invalid_input", 422, fields=[field])
    return text


def _matches_text(value: Any, wanted: str) -> bool:
    return str(value or "").strip().lower() == wanted.lower()


def _asset_urls(asset_id: str, primary_path: Any, data_root: Path) -> tuple[str | None, str, str | None]:
    encoded = quote(str(asset_id), safe="")
    content_url = None
    if relative_path(data_root, primary_path) is not None:
        resolved = safe_path(data_root, primary_path)
        if resolved is not None and resolved.is_file():
            content_url = f"/api/v1/assets/{encoded}/content"
    return content_url, f"/api/v1/assets/{encoded}/thumb", relative_path(data_root, primary_path)


def _metadata_image_paths(data_root: Path, metadata: Any) -> list[str]:
    if not isinstance(metadata, dict):
        return []
    candidates: list[str] = []
    for key in _METADATA_IMAGE_KEYS:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value)
    return candidates


def _series_from_episode(db, cache: dict[str, str | None], episode_id: Any) -> str | None:
    if not episode_id:
        return None
    key = str(episode_id)
    if key in cache:
        return cache[key]
    series_id = None
    if table_exists(db, "episode"):
        row = db.execute(
            "SELECT series_id FROM episode WHERE id=?", (key,)
        ).fetchone()
        if row is not None:
            series_id = row["series_id"]
    cache[key] = series_id
    return series_id


def _series_from_shot(db, cache: dict[str, str | None], shot_id: Any) -> str | None:
    if not shot_id:
        return None
    key = str(shot_id)
    if key in cache:
        return cache[key]
    series_id = None
    if table_exists(db, "shot") and table_exists(db, "episode"):
        row = db.execute(
            "SELECT e.series_id AS series_id FROM shot s JOIN episode e ON e.id=s.episode_id WHERE s.id=?",
            (key,),
        ).fetchone()
        if row is not None:
            series_id = row["series_id"]
    cache[key] = series_id
    return series_id


def _episode_from_shot(db, cache: dict[str, str | None], shot_id: Any) -> str | None:
    if not shot_id:
        return None
    key = str(shot_id)
    if key in cache:
        return cache[key]
    episode_id = None
    if table_exists(db, "shot"):
        row = db.execute(
            "SELECT episode_id FROM shot WHERE id=?", (key,)
        ).fetchone()
        if row is not None:
            episode_id = row["episode_id"]
    cache[key] = episode_id
    return episode_id


def _record_base(
    *,
    view: dict,
    series_id: str | None,
    file_paths: list[str],
    image_paths: list[str],
) -> dict:
    return {
        "view": view,
        "series_id": series_id,
        "file_paths": file_paths,
        "image_paths": image_paths,
    }


def _audio_record(db, data_root: Path, row, series_cache: dict) -> dict:
    data = dict(row)
    asset_id = data.get("id")
    metadata_raw = load_json(data.get("metadata_json"), {})
    if not isinstance(metadata_raw, dict):
        metadata_raw = {}
    series_id = data.get("series_id") or _series_from_episode(
        db, series_cache, data.get("episode_id")
    )
    primary = data.get("path")
    content_url, thumb_url, safe_relative = _asset_urls(asset_id, primary, data_root)
    view = {
        "id": asset_id,
        "kind": "audio_asset",
        "source": "audio_asset",
        "type": data.get("type"),
        "asset_type": data.get("type"),
        "version": data.get("version"),
        "status": data.get("status"),
        "license_status": data.get("license_status") or "unverified",
        "series_id": series_id,
        "episode_id": data.get("episode_id"),
        "shot_id": data.get("shot_id"),
        "voice_id": data.get("voice_id"),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "model_snapshot": data.get("model_snapshot"),
        "source_request_id": data.get("source_request_id"),
        "prompt": data.get("prompt"),
        "lyrics": data.get("lyrics"),
        "language": data.get("language"),
        "duration_sec": data.get("duration_sec"),
        "lufs": data.get("lufs"),
        "true_peak_db": data.get("true_peak_db"),
        "sha256": data.get("sha256"),
        "path": safe_relative,
        "content_url": content_url,
        "thumb_url": thumb_url,
        "metadata": sanitize_metadata(data_root, metadata_raw),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "stale_at": data.get("stale_at"),
    }
    primary_list = [primary] if isinstance(primary, str) and primary.strip() else []
    image_paths = _metadata_image_paths(data_root, metadata_raw) + primary_list
    return _record_base(
        view=scrub(view),
        series_id=series_id,
        file_paths=primary_list,
        image_paths=image_paths,
    )


def _artifact_record(db, data_root: Path, row, series_cache: dict) -> dict:
    data = dict(row)
    asset_id = data.get("id")
    metadata_raw = load_json(data.get("metadata_json"), {})
    if not isinstance(metadata_raw, dict):
        metadata_raw = {}
    series_id = data.get("series_id") or _series_from_episode(
        db, series_cache, data.get("episode_id")
    )
    primary = data.get("path")
    content_url, thumb_url, safe_relative = _asset_urls(asset_id, primary, data_root)
    kind = data.get("kind")
    view = {
        "id": asset_id,
        "kind": "delivery_artifact",
        "source": "delivery_artifact",
        "type": kind,
        "artifact_kind": kind,
        "version": data.get("version"),
        "status": "ready",
        "series_id": series_id,
        "episode_id": data.get("episode_id"),
        "cut_id": data.get("cut_id"),
        "cut_version": data.get("cut_version"),
        "sha256": data.get("sha256"),
        "size_bytes": data.get("size_bytes"),
        "path": safe_relative,
        "content_url": content_url,
        "thumb_url": thumb_url,
        "metadata": sanitize_metadata(data_root, metadata_raw),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
    }
    primary_list = [primary] if isinstance(primary, str) and primary.strip() else []
    image_paths = _metadata_image_paths(data_root, metadata_raw) + primary_list
    return _record_base(
        view=scrub(view),
        series_id=series_id,
        file_paths=primary_list,
        image_paths=image_paths,
    )


def _render_record(
    db,
    data_root: Path,
    row,
    series_cache: dict,
    *,
    from_gen: bool,
    episode_cache: dict[str, str | None] | None = None,
) -> dict:
    data = dict(row)
    asset_id = data.get("id")
    episode_id = data.get("episode_id") or _episode_from_shot(
        db, episode_cache if episode_cache is not None else {}, data.get("shot_id")
    )
    if from_gen:
        series_id = data.get("series_id") or _series_from_shot(
            db, series_cache, data.get("shot_id")
        )
        primary = data.get("output_path") or data.get("path")
        render_type = data.get("type")
        metadata = {
            "lora": load_json(data.get("lora_json"), []),
            "sampling": load_json(data.get("sampling_json"), {}),
            "refs": load_json(data.get("refs_json"), []),
            "seed": data.get("seed"),
            "frames": data.get("frames"),
            "fps": data.get("fps"),
            "engine": data.get("engine"),
            "engine_version": data.get("engine_version"),
            "checkpoint": data.get("checkpoint"),
            "preset": data.get("preset"),
            "job_id": data.get("job_id"),
            "elapsed": data.get("elapsed"),
            "error": data.get("error"),
        }
        status = data.get("status")
        stale = bool(data.get("stale"))
        version = data.get("version")
    else:
        series_id = (
            _series_from_shot(db, series_cache, data.get("shot_id"))
            if data.get("series_id") is None
            else data.get("series_id")
        )
        primary = data.get("path")
        render_type = data.get("type")
        metadata = {
            "prompt_id": data.get("prompt_id"),
        }
        status = data.get("status")
        stale = False
        version = data.get("version")
    content_url, thumb_url, safe_relative = _asset_urls(asset_id, primary, data_root)
    view = {
        "id": asset_id,
        "kind": "render",
        "source": "render",
        "type": render_type,
        "render_type": render_type,
        "version": version,
        "status": status,
        "stale": stale,
        "stale_reason": data.get("stale_reason"),
        "series_id": series_id,
        "episode_id": episode_id,
        "shot_id": data.get("shot_id"),
        "path": safe_relative,
        "content_url": content_url,
        "thumb_url": thumb_url,
        "metadata": sanitize_metadata(data_root, metadata),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at") or data.get("finished_at"),
    }
    primary_list = [primary] if isinstance(primary, str) and primary.strip() else []
    image_paths = _metadata_image_paths(data_root, metadata) + primary_list
    return _record_base(
        view=scrub(view),
        series_id=series_id,
        file_paths=primary_list,
        image_paths=image_paths,
    )


def _voice_record(db, data_root: Path, row) -> dict:
    data = dict(row)
    asset_id = data.get("id")
    metadata_raw = load_json(data.get("metadata_json"), {})
    if not isinstance(metadata_raw, dict):
        metadata_raw = {}
    primary = data.get("ref_audio_path")
    content_url, thumb_url, safe_relative = _asset_urls(asset_id, primary, data_root)
    consent_scope = data.get("consent_scope")
    if isinstance(consent_scope, str):
        consent_scope = load_json(consent_scope, consent_scope)
    view = {
        "id": asset_id,
        "kind": "voice_profile",
        "source": "voice_profile",
        "type": "voice",
        "name": data.get("name"),
        "role": data.get("role"),
        "language": data.get("language"),
        "description": data.get("description"),
        "style": data.get("style"),
        "provider": data.get("provider"),
        "model": data.get("model"),
        "model_snapshot": data.get("model_snapshot"),
        "status": data.get("status"),
        "clone_status": data.get("clone_status"),
        "path": safe_relative,
        "content_url": content_url,
        "thumb_url": thumb_url,
        "consent_hash_present": bool(data.get("consent_hash")),
        "consent_scope": sanitize_metadata(data_root, consent_scope),
        "consent_signed_at": data.get("consent_signed_at"),
        "expires_at": data.get("expires_at"),
        "revoked_at": data.get("revoked_at"),
        "metadata": sanitize_metadata(data_root, metadata_raw),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }
    primary_list = [primary] if isinstance(primary, str) and primary.strip() else []
    image_paths = _metadata_image_paths(data_root, metadata_raw)
    return _record_base(
        view=scrub(view),
        series_id=None,
        file_paths=primary_list,
        image_paths=image_paths,
    )


def _row_deleted(row) -> bool:
    data = dict(row)
    if data.get("deleted_at"):
        return True
    return str(data.get("status") or "").strip().lower() == "deleted"


def _live_rows(db, table: str):
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    query = f"SELECT * FROM {table}"
    clauses: list[str] = []
    if "deleted_at" in columns:
        clauses.append("deleted_at IS NULL")
    if "status" in columns:
        clauses.append("COALESCE(status,'')<>'deleted'")
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY id"
    return db.execute(query).fetchall()


def _collect_records(db, data_root: Path) -> list[dict]:
    records: list[dict] = []
    seen: set[str] = set()
    series_cache: dict[str, str | None] = {}
    episode_cache: dict[str, str | None] = {}

    if table_exists(db, "audio_asset"):
        for row in db.execute("SELECT * FROM audio_asset ORDER BY id"):
            record = _audio_record(db, data_root, row, series_cache)
            asset_id = str(record["view"]["id"])
            if asset_id in seen:
                continue
            seen.add(asset_id)
            records.append(record)

    if table_exists(db, "delivery_artifact"):
        for row in _live_rows(db, "delivery_artifact"):
            record = _artifact_record(db, data_root, row, series_cache)
            asset_id = str(record["view"]["id"])
            if asset_id in seen:
                continue
            seen.add(asset_id)
            records.append(record)

    if table_exists(db, "gen_render"):
        for row in _live_rows(db, "gen_render"):
            record = _render_record(
                db,
                data_root,
                row,
                series_cache,
                from_gen=True,
                episode_cache=episode_cache,
            )
            asset_id = str(record["view"]["id"])
            if asset_id in seen:
                continue
            seen.add(asset_id)
            records.append(record)

    if table_exists(db, "render"):
        for row in _live_rows(db, "render"):
            asset_id = str(dict(row).get("id"))
            if asset_id in seen:
                continue
            record = _render_record(
                db,
                data_root,
                row,
                series_cache,
                from_gen=False,
                episode_cache=episode_cache,
            )
            seen.add(asset_id)
            records.append(record)

    if table_exists(db, "voice_profile"):
        for row in db.execute("SELECT * FROM voice_profile ORDER BY id"):
            record = _voice_record(db, data_root, row)
            asset_id = str(record["view"]["id"])
            if asset_id in seen:
                continue
            seen.add(asset_id)
            records.append(record)

    records.sort(
        key=lambda r: (
            str(r["view"].get("updated_at") or r["view"].get("created_at") or ""),
            str(r["view"].get("kind") or ""),
            str(r["view"].get("id") or ""),
        ),
        reverse=True,
    )
    return records


def _load_record(db, data_root: Path, asset_id: str) -> dict | None:
    series_cache: dict[str, str | None] = {}
    episode_cache: dict[str, str | None] = {}
    if table_exists(db, "audio_asset"):
        row = db.execute("SELECT * FROM audio_asset WHERE id=?", (asset_id,)).fetchone()
        if row is not None:
            return _audio_record(db, data_root, row, series_cache)
    if table_exists(db, "delivery_artifact"):
        row = db.execute(
            "SELECT * FROM delivery_artifact WHERE id=?", (asset_id,)
        ).fetchone()
        if row is not None and not _row_deleted(row):
            return _artifact_record(db, data_root, row, series_cache)
        if row is not None:
            return None
    if table_exists(db, "gen_render"):
        row = db.execute("SELECT * FROM gen_render WHERE id=?", (asset_id,)).fetchone()
        if row is not None and not _row_deleted(row):
            return _render_record(
                db,
                data_root,
                row,
                series_cache,
                from_gen=True,
                episode_cache=episode_cache,
            )
        if row is not None:
            return None
    if table_exists(db, "render"):
        row = db.execute("SELECT * FROM render WHERE id=?", (asset_id,)).fetchone()
        if row is not None and not _row_deleted(row):
            return _render_record(
                db,
                data_root,
                row,
                series_cache,
                from_gen=False,
                episode_cache=episode_cache,
            )
        if row is not None:
            return None
    if table_exists(db, "voice_profile"):
        row = db.execute(
            "SELECT * FROM voice_profile WHERE id=?", (asset_id,)
        ).fetchone()
        if row is not None:
            return _voice_record(db, data_root, row)
    return None


def _check_visibility(user: Principal, series_id: str | None) -> None:
    if not principal_allows(user, series_id):
        raise Error("forbidden", 403)


def _data_root(request: Request) -> Path:
    return Path(request.app.state.settings.data_root).resolve()


@router.get("/assets")
def list_assets(
    request: Request,
    user: ReaderOrAdmin,
    response: Response,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    kind: str | None = Query(default=None),
    episode_id: str | None = Query(default=None),
    license_status: str | None = Query(default=None),
    status: str | None = Query(default=None),
    source: str | None = Query(
        default=None,
        description=(
            "Aggregate record-origin family (audio_asset/delivery_artifact/"
            "render/voice_profile); distinct from library_asset provenance "
            "used by /library/assets?source=."
        ),
    ),
):
    kind = _query_filter(kind, "kind", max_length=100)
    episode_id = _query_filter(episode_id, "episode_id")
    license_status = _query_filter(license_status, "license_status")
    status = _query_filter(status, "status")
    source = _query_filter(source, "source")
    data_root = _data_root(request)
    with request.app.state.db.connect() as db:
        records = _collect_records(db, data_root)
    visible = [
        record
        for record in records
        if principal_allows(user, record["series_id"])
    ]
    if kind is not None:
        wanted = kind.lower()
        visible = [
            record
            for record in visible
            if wanted
            in {
                str(record["view"].get("kind") or "").lower(),
                str(record["view"].get("type") or "").lower(),
                str(record["view"].get("artifact_kind") or "").lower(),
            }
        ]
    if episode_id is not None:
        visible = [
            record
            for record in visible
            if str(record["view"].get("episode_id") or "").strip() == episode_id
        ]
    if license_status is not None:
        visible = [
            record
            for record in visible
            if _matches_text(record["view"].get("license_status"), license_status)
        ]
    if status is not None:
        visible = [
            record
            for record in visible
            if _matches_text(record["view"].get("status"), status)
        ]
    if source is not None:
        visible = [
            record
            for record in visible
            if _matches_text(record["view"].get("source"), source)
        ]
    total = len(visible)
    page = visible[offset : offset + limit]
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)
    next_offset = offset + len(page)
    if next_offset < total:
        response.headers["X-Next-Offset"] = str(next_offset)
    return [record["view"] for record in page]


@router.get("/assets/{asset_id}")
def get_asset(request: Request, asset_id: str, user: ReaderOrAdmin):
    data_root = _data_root(request)
    with request.app.state.db.connect() as db:
        record = _load_record(db, data_root, asset_id)
    if record is None:
        raise Error("not_found", 404, resource="asset", id=asset_id)
    _check_visibility(user, record["series_id"])
    return record["view"]


@router.get("/assets/{asset_id}/thumb")
def get_asset_thumb(request: Request, asset_id: str, user: ReaderOrAdmin):
    data_root = _data_root(request)
    with request.app.state.db.connect() as db:
        record = _load_record(db, data_root, asset_id)
    if record is None:
        raise Error("not_found", 404, resource="asset", id=asset_id)
    _check_visibility(user, record["series_id"])
    for raw in record["image_paths"]:
        path = safe_path(data_root, raw)
        if path is None or not path.is_file():
            continue
        media_type = IMAGE_MEDIA_TYPES.get(path.suffix.lower())
        if media_type is None:
            continue
        return FileResponse(
            str(path),
            media_type=media_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=60",
            },
        )
    return Response(
        content=PLACEHOLDER_SVG,
        media_type="image/svg+xml",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/assets/{asset_id}/content")
def get_asset_content(request: Request, asset_id: str, user: ReaderOrAdmin):
    data_root = _data_root(request)
    with request.app.state.db.connect() as db:
        record = _load_record(db, data_root, asset_id)
    if record is None:
        raise Error("not_found", 404, resource="asset", id=asset_id)
    _check_visibility(user, record["series_id"])
    for raw in record["file_paths"]:
        path = safe_path(data_root, raw)
        if path is None or not path.is_file():
            continue
        media_type = MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
        return FileResponse(
            str(path),
            media_type=media_type,
            filename=path.name,
            headers={"X-Content-Type-Options": "nosniff"},
        )
    raise Error("not_found", 404, resource="asset_content", id=asset_id)
