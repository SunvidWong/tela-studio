"""FastAPI routes for the Library / Cards / Uploads / License / Operations API."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBearer

from ..core import idempotency
from ..core.auth import Principal, require
from ..core.errors import Error
from . import ops, reports, schemas, service, similarity
from .models import (
    ASSET_KINDS,
    DEFAULT_UPLOAD_MAX_BYTES,
    LICENSE_STATUSES,
    MEDIA_TYPES,
    UPLOAD_LIMIT_ENV,
)

_bearer = HTTPBearer(auto_error=False)
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]


def require_any(*scopes: str):
    """Accept a token holding any one of ``scopes`` (core ``require`` rules)."""

    checks = tuple(require(scope) for scope in scopes)

    def authenticate(request: Request, credentials=Depends(_bearer)):
        if credentials is None:
            raise Error("unauthorized", 401)
        last: Error | None = None
        for check in checks:
            try:
                return check(request, credentials)
            except Error as exc:
                if exc.code not in ("unauthorized", "forbidden"):
                    raise
                last = exc
        raise last or Error("forbidden", 403)

    return authenticate


def ensure_ready(request: Request) -> None:
    state = request.app.state
    if getattr(state, "library_schema_ready", False):
        return
    from . import migrations

    migrations.ensure_schema(state.db)
    state.library_schema_ready = True


router = APIRouter(prefix="/api/v1", dependencies=[Depends(ensure_ready)])

Reader = Annotated[Principal, Depends(require_any("read", "admin"))]
Producer = Annotated[Principal, Depends(require_any("produce", "admin"))]
ModelWriter = Annotated[Principal, Depends(require_any("models", "train", "produce", "admin"))]
OpsReader = Annotated[Principal, Depends(require_any("read", "admin"))]
OpsAdmin = Annotated[Principal, Depends(require_any("admin"))]
LeaseWriter = Annotated[Principal, Depends(require_any("produce", "train", "admin"))]

PLACEHOLDER_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180" role="img" aria-label="Tela Studio library asset placeholder">
<rect width="320" height="180" fill="#111827"/>
<rect x="8" y="8" width="304" height="164" rx="12" fill="#1f2937" stroke="#374151"/>
<circle cx="128" cy="64" r="10" fill="#6b7280"/>
<path d="M126 116l24-30 18 22 12-14 24 30z" fill="#4b5563"/>
<text x="160" y="152" font-family="sans-serif" font-size="12" fill="#9ca3af" text-anchor="middle">TELA ASSET</text>
</svg>"""


def _data_root(request: Request) -> Path:
    return Path(request.app.state.settings.data_root).resolve()


def _upload_limit(request: Request) -> int:
    override = getattr(request.app.state, "library_upload_max_bytes", None)
    if override is not None:
        return int(override)
    raw = os.getenv(UPLOAD_LIMIT_ENV)
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return DEFAULT_UPLOAD_MAX_BYTES


def _run_write(request, user, key, content, action) -> JSONResponse:
    with request.app.state.db.write() as db:
        payload, status = idempotency.execute(db, user.id, key, content, lambda: action(db))
    return JSONResponse(payload, status_code=status)


def _content(method: str, path: str, body: Any | None) -> list[Any]:
    payload = body.model_dump(mode="json") if body is not None and hasattr(body, "model_dump") else body
    return [method, path, payload]


def _filter(value: str | None, field: str, allowed: tuple[str, ...] | None = None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text or len(text) > 120 or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise Error("invalid_input", 422, fields=[field])
    if allowed is not None and text not in allowed:
        raise Error("invalid_input", 422, fields=[field])
    return text


def _page_headers(response: Response, total: int, limit: int, offset: int, count: int) -> None:
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)
    next_offset = offset + count
    if next_offset < total:
        response.headers["X-Next-Offset"] = str(next_offset)


# -- characters ----------------------------------------------------------


@router.get("/library/characters")
def list_characters(
    request: Request,
    user: Reader,
    response: Response,
    status: str | None = None,
    tag: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    status = _filter(status, "status", ("active", "archived"))
    tag = _filter(tag, "tag")
    with request.app.state.db.connect() as db:
        views, total = service.list_characters(
            db, user, status=status, tag=tag, limit=limit, offset=offset
        )
    _page_headers(response, total, limit, offset, len(views))
    return views


@router.post("/library/characters")
def create_character(
    request: Request,
    user: Producer,
    body: schemas.CharacterCreate,
    key: OptionalKey = None,
):
    content = _content("POST", "/api/v1/library/characters", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.create_character(db, _data_root(request), user, body),
            201,
        ),
    )


@router.get("/library/characters/{character_id}")
def get_character(request: Request, character_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_character(db, user, character_id)


@router.get("/library/characters/{character_id}/refs/{ref_index}/content")
def get_character_ref_content(
    request: Request, character_id: str, ref_index: int, user: Reader
):
    with request.app.state.db.connect() as db:
        path, media_type, filename = service.reference_image_content(
            db, _data_root(request), user, "character", character_id, ref_index
        )
    return FileResponse(
        str(path),
        media_type=media_type,
        filename=filename,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=60",
        },
    )


@router.patch("/library/characters/{character_id}")
def patch_character(
    request: Request,
    character_id: str,
    user: Producer,
    body: schemas.CharacterUpdate,
    key: OptionalKey = None,
):
    content = _content("PATCH", f"/api/v1/library/characters/{character_id}", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.update_character(db, _data_root(request), user, character_id, body),
            200,
        ),
    )


@router.delete("/library/characters/{character_id}")
def delete_character(request: Request, character_id: str, user: Producer, key: OptionalKey = None):
    content = ["DELETE", f"/api/v1/library/characters/{character_id}", None]
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (service.delete_character(db, user, character_id), 200),
    )


@router.post("/library/characters/{character_id}/similarity")
def character_similarity(
    request: Request,
    character_id: str,
    user: Producer,
    body: schemas.CharacterSimilarityRequest | None = None,
):
    """Score this character against other cards (optional external embedding)."""

    payload = body or schemas.CharacterSimilarityRequest()
    with request.app.state.db.connect() as db:
        prepared = similarity.prepare_similarity(
            db,
            _data_root(request),
            user,
            character_id,
            candidate_ids=payload.candidate_ids,
            threshold=payload.threshold,
            mode=payload.mode,
            include_details=payload.include_details,
        )
    return similarity.finish_similarity(prepared)


# -- scenes --------------------------------------------------------------


@router.get("/library/scenes")
def list_scenes(
    request: Request,
    user: Reader,
    response: Response,
    status: str | None = None,
    tag: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    status = _filter(status, "status", ("active", "archived"))
    tag = _filter(tag, "tag")
    with request.app.state.db.connect() as db:
        views, total = service.list_scenes(
            db, user, status=status, tag=tag, limit=limit, offset=offset
        )
    _page_headers(response, total, limit, offset, len(views))
    return views


@router.post("/library/scenes")
def create_scene(
    request: Request,
    user: Producer,
    body: schemas.SceneCreate,
    key: OptionalKey = None,
):
    content = _content("POST", "/api/v1/library/scenes", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.create_scene(db, _data_root(request), user, body),
            201,
        ),
    )


@router.get("/library/scenes/{scene_id}")
def get_scene(request: Request, scene_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_scene(db, user, scene_id)


@router.get("/library/scenes/{scene_id}/refs/{ref_index}/content")
def get_scene_ref_content(
    request: Request, scene_id: str, ref_index: int, user: Reader
):
    with request.app.state.db.connect() as db:
        path, media_type, filename = service.reference_image_content(
            db, _data_root(request), user, "scene", scene_id, ref_index
        )
    return FileResponse(
        str(path),
        media_type=media_type,
        filename=filename,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=60",
        },
    )


@router.patch("/library/scenes/{scene_id}")
def patch_scene(
    request: Request,
    scene_id: str,
    user: Producer,
    body: schemas.SceneUpdate,
    key: OptionalKey = None,
):
    content = _content("PATCH", f"/api/v1/library/scenes/{scene_id}", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.update_scene(db, _data_root(request), user, scene_id, body),
            200,
        ),
    )


@router.delete("/library/scenes/{scene_id}")
def delete_scene(request: Request, scene_id: str, user: Producer, key: OptionalKey = None):
    content = ["DELETE", f"/api/v1/library/scenes/{scene_id}", None]
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (service.delete_scene(db, user, scene_id), 200),
    )


# -- model registry (checkpoints / loras) --------------------------------


def _register_model(request, user, body, kind, key):
    content = _content("POST", request.url.path, body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.register_model(
                db,
                _data_root(request),
                user,
                body,
                kind,
                state=request.app.state,
            ),
            201,
        ),
    )


def _list_model_views(request, kind, response, status, license_status, limit, offset):
    status = _filter(status, "status")
    license_status = _filter(license_status, "license_status", LICENSE_STATUSES)
    with request.app.state.db.connect() as db:
        views, total = service.list_models(
            db,
            _data_root(request),
            kind=kind,
            status=status,
            license_status=license_status,
            limit=limit,
            offset=offset,
        )
    _page_headers(response, total, limit, offset, len(views))
    return views


@router.get("/library/models")
def list_all_models(
    request: Request,
    user: Reader,
    response: Response,
    kind: str | None = None,
    status: str | None = None,
    license_status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    kind = _filter(kind, "kind", ("checkpoint", "lora"))
    return _list_model_views(request, kind, response, status, license_status, limit, offset)


@router.get("/library/models/{model_id}")
def get_any_model(request: Request, model_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_model(db, _data_root(request), model_id)


@router.get("/library/checkpoints")
def list_checkpoints(
    request: Request,
    user: Reader,
    response: Response,
    status: str | None = None,
    license_status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    return _list_model_views(
        request, "checkpoint", response, status, license_status, limit, offset
    )


@router.post("/library/checkpoints")
def register_checkpoint(
    request: Request,
    user: ModelWriter,
    body: schemas.ModelCreate,
    key: OptionalKey = None,
):
    return _register_model(request, user, body, "checkpoint", key)


@router.get("/library/checkpoints/{model_id}")
def get_checkpoint(request: Request, model_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_model(db, _data_root(request), model_id, "checkpoint")


@router.patch("/library/checkpoints/{model_id}")
def patch_checkpoint(
    request: Request,
    model_id: str,
    user: ModelWriter,
    body: schemas.ModelUpdate,
    key: OptionalKey = None,
):
    content = _content("PATCH", f"/api/v1/library/checkpoints/{model_id}", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.update_model(
                db,
                _data_root(request),
                user,
                model_id,
                "checkpoint",
                body,
                state=request.app.state,
            ),
            200,
        ),
    )


@router.delete("/library/checkpoints/{model_id}")
def delete_checkpoint(request: Request, model_id: str, user: ModelWriter, key: OptionalKey = None):
    content = ["DELETE", f"/api/v1/library/checkpoints/{model_id}", None]
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (service.delete_model(db, user, model_id, "checkpoint"), 200),
    )


@router.get("/library/loras")
def list_loras(
    request: Request,
    user: Reader,
    response: Response,
    status: str | None = None,
    license_status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    return _list_model_views(
        request, "lora", response, status, license_status, limit, offset
    )


@router.post("/library/loras")
def register_lora(
    request: Request,
    user: ModelWriter,
    body: schemas.ModelCreate,
    key: OptionalKey = None,
):
    return _register_model(request, user, body, "lora", key)


@router.get("/library/loras/{model_id}")
def get_lora(request: Request, model_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_model(db, _data_root(request), model_id, "lora")


@router.patch("/library/loras/{model_id}")
def patch_lora(
    request: Request,
    model_id: str,
    user: ModelWriter,
    body: schemas.ModelUpdate,
    key: OptionalKey = None,
):
    content = _content("PATCH", f"/api/v1/library/loras/{model_id}", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.update_model(
                db,
                _data_root(request),
                user,
                model_id,
                "lora",
                body,
                state=request.app.state,
            ),
            200,
        ),
    )


@router.delete("/library/loras/{model_id}")
def delete_lora(request: Request, model_id: str, user: ModelWriter, key: OptionalKey = None):
    content = ["DELETE", f"/api/v1/library/loras/{model_id}", None]
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (service.delete_model(db, user, model_id, "lora"), 200),
    )


# -- uploads / assets ----------------------------------------------------


@router.post("/library/uploads")
def upload_asset(
    request: Request,
    user: Producer,
    body: schemas.UploadRequest,
    key: OptionalKey = None,
):
    content = _content("POST", "/api/v1/library/uploads", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: service.upload_asset(
            db,
            _data_root(request),
            user,
            body,
            max_bytes=_upload_limit(request),
        ),
    )


@router.get("/library/assets")
def list_assets(
    request: Request,
    user: Reader,
    response: Response,
    kind: str | None = None,
    episode_id: str | None = None,
    license_status: str | None = None,
    status: str | None = None,
    source: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    kind = _filter(kind, "kind", ASSET_KINDS)
    episode_id = _filter(episode_id, "episode_id")
    license_status = _filter(license_status, "license_status", LICENSE_STATUSES)
    status = _filter(status, "status", ("active", "archived"))
    source = _filter(source, "source")
    with request.app.state.db.connect() as db:
        views, total = service.list_assets(
            db,
            user,
            kind=kind,
            episode_id=episode_id,
            license_status=license_status,
            status=status,
            source=source,
            limit=limit,
            offset=offset,
        )
    _page_headers(response, total, limit, offset, len(views))
    return views


@router.get("/library/assets/{asset_id}")
def get_asset(request: Request, asset_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_asset(db, user, asset_id)


@router.get("/library/assets/{asset_id}/content")
def get_asset_content(request: Request, asset_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        path, row = service.asset_content_path(db, _data_root(request), user, asset_id)
    media_type = row.get("content_type") or MEDIA_TYPES.get(
        path.suffix.lower(), "application/octet-stream"
    )
    return FileResponse(
        str(path),
        media_type=media_type,
        filename=row.get("filename") or path.name,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/library/assets/{asset_id}/thumb")
def get_asset_thumb(request: Request, asset_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        row = service.get_asset(db, user, asset_id)
        if row.get("kind") == "image":
            path, _ = service.asset_content_path(db, _data_root(request), user, asset_id)
        else:
            path = None
    if path is not None:
        media_type = MEDIA_TYPES.get(path.suffix.lower(), "image/png")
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


@router.delete("/library/assets/{asset_id}")
def delete_asset(
    request: Request,
    asset_id: str,
    user: Producer,
    purge: bool = Query(default=False),
    key: OptionalKey = None,
):
    content = [request.method, request.url.path, {"purge": bool(purge)}]
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.delete_asset(db, _data_root(request), user, asset_id, purge=purge),
            200,
        ),
    )


@router.post("/library/assets/{asset_id}/license")
@router.post("/assets/{asset_id}/license")
def set_asset_license(
    request: Request,
    asset_id: str,
    user: Producer,
    body: schemas.LicenseUpdate,
    key: OptionalKey = None,
):
    content = _content("POST", f"/api/v1/library/assets/{asset_id}/license", body)
    return _run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            service.set_license(db, _data_root(request), user, asset_id, body),
            200,
        ),
    )


# -- operations (read-only) ----------------------------------------------


@router.get("/system/disk")
def system_disk(request: Request, user: OpsReader):
    return ops.disk_usage(_data_root(request), state=request.app.state)


@router.get("/system/c-scan")
def system_c_scan(request: Request, user: OpsReader):
    return ops.c_scan_status(_data_root(request))


@router.get("/system/c-scan/history")
def system_c_scan_history(
    request: Request,
    user: OpsReader,
    limit: int = Query(default=20, ge=1, le=100),
    include_findings: bool = Query(default=False),
    alerts_only: bool = Query(default=False),
):
    """Stored C: scan history entries with latest diff and alerts."""

    return ops.c_scan_history(
        _data_root(request),
        limit=limit,
        include_findings=include_findings,
        alerts_only=alerts_only,
    )


@router.get("/system/backups")
def system_backups(request: Request, user: OpsReader):
    return ops.backups_status(_data_root(request))


@router.get("/system/gpu")
def system_gpu(request: Request, user: OpsReader):
    return ops.gpu_metrics(state=request.app.state, data_root=_data_root(request))


@router.get("/system/gpu/history")
def system_gpu_history(
    request: Request,
    user: OpsReader,
    hours: float | None = Query(default=None, ge=0.05, le=720),
    limit: int = Query(default=200, ge=1, le=5000),
    gpu_index: int | None = Query(default=None, ge=0, le=64),
):
    """Stored GPU metric time series (bounded retention window)."""

    return ops.gpu_history(
        _data_root(request), hours=hours, limit=limit, gpu_index=gpu_index
    )


@router.get("/system/openapi-summary")
def system_openapi_summary(request: Request, user: OpsReader):
    """Read-only summary of the backend OpenAPI document."""

    return ops.openapi_summary(request.app.openapi())


@router.get("/system/status")
def system_status(
    request: Request,
    user: OpsReader,
    recent_limit: int = Query(default=5, ge=0, le=50),
):
    """Aggregate read-only system/ops snapshot (disk, GPU, scans, backups, jobs)."""

    # Collect disk/GPU/scan/backup sections before opening SQLite: GPU probing
    # may spawn nvidia-smi (up to two timeouts) and must not hold a DB handle.
    snapshot = ops.system_status(_data_root(request), state=request.app.state)
    with request.app.state.db.connect() as db:
        snapshot["jobs"] = ops.system_jobs_summary(
            db,
            series_scope=user.series,
            recent_limit=recent_limit,
        )
    return snapshot


@router.get("/system/principal")
def system_principal(user: OpsReader):
    scopes = sorted(user.scopes)
    return {
        "agent": user.agent,
        "scopes": scopes,
        "admin": "admin" in user.scopes,
        "series_restricted": user.series is not None,
    }


@router.post("/system/c-scan:run", status_code=202)
@router.post("/system/disk/scan", status_code=202)
def system_c_scan_run(
    request: Request,
    user: OpsAdmin,
    body: schemas.CScanRunRequest | None = None,
):
    """Admin-triggered C: zero-write scan (fixed script; async with receipt)."""

    params = (body or schemas.CScanRunRequest()).model_dump(mode="json")
    return ops.start_c_scan_run(
        request.app.state,
        _data_root(request),
        actor=user.agent,
        **params,
    )


@router.post("/system/backups:run", status_code=202)
def system_backups_run(
    request: Request,
    user: OpsAdmin,
    body: schemas.BackupRunRequest | None = None,
):
    """Admin-triggered daily backup / restore verification (async with receipt)."""

    params = (body or schemas.BackupRunRequest()).model_dump(mode="json")
    return ops.start_backup_run(
        request.app.state,
        _data_root(request),
        actor=user.agent,
        **params,
    )


@router.get("/system/ops/runs")
def system_ops_runs(
    request: Request,
    user: OpsReader,
    kind: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
):
    kind = _filter(kind, "kind", ("c_scan", "backup"))
    return ops.list_ops_runs(
        _data_root(request), request.app.state, kind=kind, limit=limit
    )


@router.get("/system/ops/runs/{run_id}")
def system_ops_run(request: Request, run_id: str, user: OpsReader):
    return ops.get_ops_run(_data_root(request), request.app.state, run_id)


@router.post("/system/reports:daily")
def system_daily_report_run(
    request: Request,
    user: OpsAdmin,
    body: schemas.DailyReportRequest | None = None,
):
    """Generate (and optionally push) the daily operations report."""

    params = body or schemas.DailyReportRequest()
    reports.ensure_report_schema(request.app.state.db)
    transport = getattr(request.app.state, "webhook_transport", None)
    return reports.generate_daily_report(
        request.app.state.db,
        _data_root(request),
        request.app.state,
        day=params.day,
        trigger="api",
        generated_by=getattr(user, "agent", None),
        push=bool(params.push),
        settings=request.app.state.settings,
        transport=transport,
    )


@router.get("/system/reports/daily")
def system_daily_report_get(
    request: Request,
    user: OpsReader,
    day: str | None = Query(default=None),
    refresh: bool = Query(default=False),
):
    """Return the stored daily report or lazily compute a live summary."""

    return reports.get_daily_report(
        request.app.state.db,
        _data_root(request),
        request.app.state,
        day=day,
        refresh=refresh,
        generated_by=getattr(user, "agent", None),
    )


@router.get("/gpu/leases")
def gpu_leases(
    request: Request,
    user: OpsReader,
    state: str | None = None,
    job_type: str | None = None,
    active: bool | None = None,
    limit: int = Query(default=200, ge=1, le=500),
):
    state = _filter(state, "state")
    job_type = _filter(job_type, "job_type")
    with request.app.state.db.connect() as db:
        return ops.gpu_leases(
            db, state=state, job_type=job_type, active=active, limit=limit
        )


@router.post("/gpu/leases", status_code=201)
def gpu_lease_acquire(
    request: Request,
    user: LeaseWriter,
    body: schemas.GpuLeaseCreateRequest,
):
    """Acquire a GPU lease through the shared core GpuLeaseManager."""

    wants_exclusive = body.mode == "exclusive" or body.job_type.strip().lower() in (
        "train",
        "training",
    )
    if wants_exclusive and not (
        user.has_scope("train") or user.has_scope("admin")
    ):
        raise Error(
            "forbidden",
            403,
            required_scopes=["train", "admin"],
            reason="exclusive or training GPU leases require train or admin scope",
        )
    with request.app.state.db.write() as db:
        return ops.acquire_gpu_lease(
            request.app.state,
            db,
            job_type=body.job_type,
            target=body.target,
            vram_mb=body.vram_mb,
            mode=body.mode,
            preemptible=body.preemptible,
            ttl_sec=body.ttl_sec,
            gpu_index=body.gpu_index,
            actor=getattr(user, "agent", None),
        )


@router.delete("/gpu/leases/{lease_id}")
def gpu_lease_release(
    request: Request,
    lease_id: str,
    user: LeaseWriter,
):
    """Release a GPU lease by its public lease id (never the secret token)."""

    with request.app.state.db.write() as db:
        return ops.release_gpu_lease(
            request.app.state,
            db,
            lease_id,
            actor=getattr(user, "agent", None),
            is_admin=user.has_scope("admin"),
        )
