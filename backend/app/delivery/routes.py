"""FastAPI routes for the Delivery API (prefix ``/api/v1``)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from ..core import idempotency
from ..core.auth import require
from ..core.errors import Error
from ..core.models import ApiError
from .assemble import create_assemble_plan, resolve_episode_cut
from .audit import audit_report_full, build_episode_audit
from .auth import require_any
from .cuts import (
    approve_cut,
    create_cut,
    get_tracks,
    patch_cut,
    patch_tracks,
)
from .deliver import deliver_episode
from .dialogue import run_dialogue_check
from .ffmpeg_runner import resolve_runner
from .impact import compute_impact
from .metadata_flow import read_embedded_metadata
from .migrations import ensure_schema
from .models import (
    AssembleRequest,
    CutApproveRequest,
    CutCreateRequest,
    CutPatchRequest,
    DeliverRequest,
    DialogueCheckRequest,
    ImpactRequest,
    SubtitlesRequest,
    TracksPatchRequest,
)
from .repo import (
    artifact_row_to_dict,
    artifact_url,
    cut_to_dict,
    episode_row,
    fetch_cut_row,
    get_artifact_row,
    latest_cut_row,
    list_artifact_rows,
    list_cut_rows,
)
from .resolve_export import resolve_export
from .subtitles import generate_subtitles
from .templates import list_templates

router = APIRouter(
    prefix="/api/v1", responses={409: {"model": ApiError}, 422: {"model": ApiError}}
)
audit_router = APIRouter(
    prefix="/api/v1", responses={409: {"model": ApiError}, 422: {"model": ApiError}}
)

Reader = Annotated[object, Depends(require("read"))]
Producer = Annotated[object, Depends(require("produce"))]
ProduceOrReview = Annotated[object, Depends(require_any("produce", "review"))]
ReadOrProduce = Annotated[object, Depends(require_any("read", "produce"))]
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]


def _db(request: Request):
    database = request.app.state.db
    ensure_schema(database)
    return database


def _settings(request: Request):
    return request.app.state.settings


def _body_content(request: Request, body=None, extra=None):
    payload = {
        "method": request.method,
        "path": request.url.path,
        "body": body.model_dump(mode="json") if body is not None else None,
    }
    if extra:
        payload["extra"] = extra
    return payload


def _write(request: Request, user, key: str | None, body, action):
    database = _db(request)
    content = _body_content(request, body)
    with database.write() as db:
        data, status = idempotency.execute(
            db,
            user.id,
            key,
            content,
            lambda: (action(db), 200),
        )
    return JSONResponse(data, status)


# ---------------------------------------------------------------------------
# Cuts / tracks
# ---------------------------------------------------------------------------


@router.get("/delivery-templates")
def delivery_templates_route(request: Request, user: Reader):
    del user
    templates = list_templates()
    configured = getattr(_settings(request), "delivery_template", None)
    return {
        "count": len(templates),
        "templates": templates,
        "configured_default": configured,
    }


@router.get("/episodes/{ep}/cuts")
def episodes_cuts(request: Request, ep: str, user: Reader):
    database = _db(request)
    with database.connect() as db:
        ep_row = episode_row(db, ep, user)
        rows = list_cut_rows(db, ep)
        cuts = [cut_to_dict(db, row) for row in rows]
    frozen = [cut for cut in cuts if cut["status"] == "frozen"]
    return {
        "episode_id": ep_row["id"],
        "series_id": ep_row["series_id"],
        "count": len(cuts),
        "cuts": cuts,
        "latest_cut_id": cuts[-1]["id"] if cuts else None,
        "latest_frozen_id": frozen[-1]["id"] if frozen else None,
    }


@router.post("/episodes/{ep}/cuts")
def create_cut_route(
    request: Request,
    ep: str,
    user: Producer,
    body: CutCreateRequest | None = None,
    key: OptionalKey = None,
):
    body = body or CutCreateRequest()

    def action(db):
        ep_row = episode_row(db, ep, user)
        return create_cut(
            db,
            _settings(request),
            ep_row,
            user,
            body,
            request_id=getattr(request.state, "request_id", None),
        )

    return _write(request, user, key, body, action)


@router.patch("/cuts/{id}")
def patch_cut_route(
    request: Request,
    id: str,
    user: Producer,
    body: CutPatchRequest,
    key: OptionalKey = None,
):
    def action(db):
        cut_row = fetch_cut_row(db, id, user)
        return patch_cut(
            db,
            _settings(request),
            cut_row,
            user,
            body,
            request_id=getattr(request.state, "request_id", None),
        )

    return _write(request, user, key, body, action)


@router.post("/cuts/{id}/approve")
def approve_cut_route(
    request: Request,
    id: str,
    user: ProduceOrReview,
    body: CutApproveRequest,
    key: OptionalKey = None,
):
    def action(db):
        cut_row = fetch_cut_row(db, id, user)
        return approve_cut(
            db,
            _settings(request),
            cut_row,
            user,
            body,
            request_id=getattr(request.state, "request_id", None),
        )

    return _write(request, user, key, body, action)


@router.post("/cuts/{id}/impact")
def impact_route(request: Request, id: str, user: Reader, body: ImpactRequest):
    database = _db(request)
    with database.connect() as db:
        cut_row = fetch_cut_row(db, id, user)
        ep_row = {"id": cut_row["episode_id"], "series_id": cut_row["series_id"]}
        return compute_impact(db, _settings(request), ep_row, cut_row, body)


@router.get("/episodes/{ep}/tracks")
def get_tracks_route(request: Request, ep: str, user: Reader):
    database = _db(request)
    with database.connect() as db:
        ep_row = episode_row(db, ep, user)
        return get_tracks(db, ep_row, user)


@router.patch("/episodes/{ep}/tracks")
def patch_tracks_route(
    request: Request,
    ep: str,
    user: Producer,
    body: TracksPatchRequest,
    key: OptionalKey = None,
):
    def action(db):
        ep_row = episode_row(db, ep, user)
        return patch_tracks(
            db,
            _settings(request),
            ep_row,
            user,
            body,
            request_id=getattr(request.state, "request_id", None),
        )

    return _write(request, user, key, body, action)


# ---------------------------------------------------------------------------
# Assemble / subtitles / dialogue-check / deliver
# ---------------------------------------------------------------------------


@router.post("/episodes/{ep}/assemble")
def assemble_route(
    request: Request,
    ep: str,
    user: Producer,
    body: AssembleRequest | None = None,
    key: OptionalKey = None,
):
    body = body or AssembleRequest()

    def action(db):
        ep_row = episode_row(db, ep, user)
        return create_assemble_plan(
            db,
            _settings(request),
            ep_row,
            user,
            body,
            request=request,
            request_id=getattr(request.state, "request_id", None),
            idem_key=key,
        )

    return _write(request, user, key, body, action)


def _optional_cut_row(db, ep_row, cut_id: str | None, user):
    if cut_id:
        row = fetch_cut_row(db, cut_id, user)
        if row["episode_id"] != ep_row["id"]:
            raise Error("not_found", 404, cut_id=cut_id, episode_id=ep_row["id"])
        return row
    return latest_cut_row(db, ep_row["id"], frozen_only=True) or latest_cut_row(
        db, ep_row["id"]
    )


@router.post("/episodes/{ep}/subtitles")
def subtitles_route(
    request: Request,
    ep: str,
    user: Producer,
    body: SubtitlesRequest | None = None,
    key: OptionalKey = None,
):
    body = body or SubtitlesRequest()

    def action(db):
        ep_row = episode_row(db, ep, user)
        cut_row = _optional_cut_row(db, ep_row, body.cut_id, user)
        return generate_subtitles(
            db,
            _settings(request),
            ep_row,
            cut_row,
            user,
            body,
            request=request,
            record_event=True,
        )

    return _write(request, user, key, body, action)


@router.post("/episodes/{ep}/dialogue-check")
def dialogue_check_route(
    request: Request,
    ep: str,
    user: ReadOrProduce,
    body: DialogueCheckRequest | None = None,
    key: OptionalKey = None,
):
    body = body or DialogueCheckRequest()

    def action(db):
        ep_row = episode_row(db, ep, user)
        cut_row = _optional_cut_row(db, ep_row, body.cut_id, user)
        return run_dialogue_check(
            db,
            _settings(request),
            ep_row,
            cut_row,
            user,
            body,
            request=request,
        )

    return _write(request, user, key, body, action)


@router.post("/episodes/{ep}/deliver")
def deliver_route(
    request: Request,
    ep: str,
    user: Producer,
    body: DeliverRequest | None = None,
    key: OptionalKey = None,
):
    body = body or DeliverRequest()

    def action(db):
        ep_row = episode_row(db, ep, user)
        return deliver_episode(
            db,
            _settings(request),
            ep_row,
            user,
            body,
            request=request,
            request_id=getattr(request.state, "request_id", None),
        )

    return _write(request, user, key, body, action)


# ---------------------------------------------------------------------------
# Resolve export / artifacts / audit report
# ---------------------------------------------------------------------------


@router.get("/episodes/{ep}/resolve-export")
def resolve_export_route(
    request: Request,
    ep: str,
    user: Reader,
    format: str = Query("fcpxml"),
    force: bool = Query(False),
    cut_id: str | None = Query(None),
):
    if format not in ("fcpxml", "edl"):
        raise Error("invalid_format", 422, format=format, allowed=["fcpxml", "edl"])
    database = _db(request)
    with database.write() as db:
        ep_row = episode_row(db, ep, user)
        cut_row = resolve_episode_cut(db, ep_row, cut_id, require_frozen=True, user=user)
        return resolve_export(
            db,
            _settings(request),
            ep_row,
            cut_row,
            format,
            force=force,
            user=user,
        )


@router.get("/episodes/{ep}/artifacts")
def artifacts_route(
    request: Request,
    ep: str,
    user: Reader,
    kind: str | None = Query(None),
):
    database = _db(request)
    with database.connect() as db:
        episode_row(db, ep, user)
        rows = list_artifact_rows(db, ep, kinds=[kind] if kind else None)
        items = []
        for row in rows:
            item = artifact_row_to_dict(row)
            item["url"] = artifact_url(ep, item["id"])
            item["download_url"] = item["url"]
            items.append(item)
        return {"episode_id": ep, "count": len(items), "artifacts": items}


@router.get("/episodes/{ep}/artifacts/{artifact_id}")
def artifact_metadata_route(request: Request, ep: str, artifact_id: str, user: Reader):
    database = _db(request)
    with database.connect() as db:
        episode_row(db, ep, user)
        row = get_artifact_row(db, ep, artifact_id)
        item = artifact_row_to_dict(row)
        item["url"] = artifact_url(ep, item["id"])
        item["download_url"] = item["url"]
        return item


@router.get("/episodes/{ep}/artifacts/{artifact_id}/embedded-metadata")
def artifact_embedded_metadata_route(
    request: Request, ep: str, artifact_id: str, user: Reader
):
    """Read the embedded MP4 ``comment`` / PNG ``iTXt`` copy of an artifact.

    The sidecar artifact metadata stays primary: when the embedded copy is
    absent, unreadable or not our schema, the response marks
    ``source="sidecar"`` and still returns the structured sidecar metadata.
    """

    database = _db(request)
    with database.connect() as db:
        episode_row(db, ep, user)
        row = get_artifact_row(db, ep, artifact_id)
        item = artifact_row_to_dict(row)
    item["url"] = artifact_url(ep, item["id"])
    item["download_url"] = item["url"]
    path_value = item.get("path")
    if not path_value:
        raise Error("artifact_has_no_file", 404, artifact_id=artifact_id)
    settings = _settings(request)
    root = Path(settings.data_root).resolve()
    target = Path(path_value).resolve()
    if not target.is_relative_to(root):
        raise Error("invalid_path", 422, path=path_value)
    if not target.is_file():
        raise Error("not_found", 404, artifact_id=artifact_id, path=path_value)
    embedded = read_embedded_metadata(target, runner=resolve_runner(settings, request))
    return {
        "artifact_id": artifact_id,
        "episode_id": ep,
        "kind": item.get("kind"),
        "version": item.get("version"),
        "path": str(target),
        "sha256": item.get("sha256"),
        "source": "embedded" if embedded.get("recognized") else "sidecar",
        "embedded": embedded,
        "sidecar": item.get("metadata") or {},
    }


_MEDIA_TYPES = {
    ".json": "application/json",
    ".srt": "text/plain; charset=utf-8",
    ".ass": "text/plain; charset=utf-8",
    ".edl": "text/plain; charset=utf-8",
    ".fcpxml": "application/xml; charset=utf-8",
    ".mp4": "video/mp4",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}


@router.get("/episodes/{ep}/artifacts/{artifact_id}/content")
def artifact_content_route(
    request: Request, ep: str, artifact_id: str, user: Reader
):
    database = _db(request)
    root = Path(_settings(request).data_root).resolve()
    with database.connect() as db:
        episode_row(db, ep, user)
        row = get_artifact_row(db, ep, artifact_id)
        path_value = row["path"]
    if not path_value:
        raise Error("artifact_has_no_file", 404, artifact_id=artifact_id)
    target = Path(path_value).resolve()
    if not target.is_relative_to(root):
        raise Error("invalid_path", 422, path=path_value)
    if not target.is_file():
        raise Error("not_found", 404, artifact_id=artifact_id, path=path_value)
    suffix = target.suffix.lower()
    media_type = _MEDIA_TYPES.get(suffix, "application/octet-stream")
    return FileResponse(
        str(target), media_type=media_type, filename=target.name
    )


@router.get("/episodes/{ep}/delivery-audit")
def delivery_audit_route(
    request: Request,
    ep: str,
    user: Reader,
    cut_id: str | None = Query(None),
    verify_files: bool = Query(True),
):
    """Unified single-episode audit report (reviews + delivery + media facts).

    The Review Center keeps ``GET /episodes/{ep}/audit-report``; this endpoint
    is Delivery's read-only superset used as the delivery receipt report.
    """

    database = _db(request)
    with database.connect() as db:
        ep_row = episode_row(db, ep, user)
        cut_row = None
        if cut_id:
            cut_row = fetch_cut_row(db, cut_id, user)
            if cut_row["episode_id"] != ep_row["id"]:
                raise Error("not_found", 404, cut_id=cut_id, episode_id=ep_row["id"])
        return audit_report_full(
            request, db, ep_row, cut_row=cut_row, verify_files=verify_files
        )


@audit_router.get("/episodes/{ep}/audit-report")
def audit_report_route(request: Request, ep: str, user: Reader):
    database = _db(request)
    with database.connect() as db:
        ep_row = episode_row(db, ep, user)
        return build_episode_audit(request, db, ep_row)


def _get_route_paths(app) -> set[str]:
    paths: set[str] = set()

    def walk(routes, prefix: str = "") -> None:
        for route in routes:
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None) or set()
            if path and "GET" in methods:
                paths.add(prefix + path)
            original = getattr(route, "original_router", None)
            if original is not None:
                original_prefix = getattr(original, "prefix", "") or ""
                walk(getattr(original, "routes", []), prefix + original_prefix)

    walk(getattr(app, "routes", []))
    return paths


def include_delivery_router(app):
    """Mount Delivery routes; skip audit-report if another router already owns it.

    Idempotent: calling it again on an app that already mounted Delivery (for
    example the test fixtures that call ``include_delivery_router`` on an app
    returned by ``create_app``) does not register duplicate routes.
    """

    state = getattr(app, "state", None)
    if getattr(state, "delivery_router_mounted", False):
        return app
    app.include_router(router)
    if "/api/v1/episodes/{ep}/audit-report" not in _get_route_paths(app):
        app.include_router(audit_router)
    if state is not None:
        state.delivery_router_mounted = True
    return app
