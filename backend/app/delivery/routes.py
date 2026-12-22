"""FastAPI routes for the Delivery API (prefix ``/api/v1``)."""

from __future__ import annotations

import json
import logging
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
from .deletion import delete_artifact_request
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
    ResolveBridgeRequest,
    SubtitlesRequest,
    TracksPatchRequest,
)
from .repo import (
    append_event,
    artifact_row_to_dict,
    artifact_url,
    cut_to_dict,
    episode_row,
    fetch_cut_row,
    get_artifact_row,
    insert_artifact,
    latest_cut_row,
    list_artifact_rows,
    list_cut_rows,
    new_id,
    next_artifact_version,
)
from .resolve_bridge import (
    RECEIPT_ARTIFACT_KIND,
    bridge_failure_error,
    default_project_name,
    execute_bridge,
    public_receipt,
    resolve_bridge_block,
    try_acquire_bridge_lock,
)
from .resolve_export import resolve_export
from .storage import file_info, now_iso, output_root, safe_segment
from .subtitles import generate_subtitles
from .templates import list_templates
from .webhook import (
    build_delivery_payload,
    build_resolve_bridge_payload,
    dispatch_webhook,
    get_webhook_outbox,
    list_webhook_outbox,
    replay_webhook_receipt,
    store_webhook_outbox,
    update_webhook_outbox,
)
from .webhook_subscriptions import (
    MANAGED_EVENTS,
    SubscriptionCreate,
    SubscriptionUpdate,
    build_test_payload,
    create_subscription,
    delete_subscription,
    dispatch_managed_event,
    get_subscription,
    has_managed_subscriptions,
    list_deliveries,
    list_subscriptions,
    serialize_subscription,
    skipped_managed_summary,
    update_subscription,
)

logger = logging.getLogger("tela.webhook")

router = APIRouter(
    prefix="/api/v1", responses={409: {"model": ApiError}, 422: {"model": ApiError}}
)
audit_router = APIRouter(
    prefix="/api/v1", responses={409: {"model": ApiError}, 422: {"model": ApiError}}
)

Reader = Annotated[object, Depends(require("read"))]
Producer = Annotated[object, Depends(require("produce"))]
Admin = Annotated[object, Depends(require("admin"))]
ProduceOrReview = Annotated[object, Depends(require_any("produce", "review"))]
ReadOrProduce = Annotated[object, Depends(require_any("read", "produce"))]
DeleteUser = Annotated[object, Depends(require_any("produce", "admin"))]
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
    database = _db(request)
    settings = _settings(request)
    content = _body_content(request, body)

    def action(db):
        ep_row = episode_row(db, ep, user)
        return deliver_episode(
            db,
            settings,
            ep_row,
            user,
            body,
            request=request,
            request_id=getattr(request.state, "request_id", None),
        )

    replay_from_idempotency = False
    with database.write() as db:
        if key and key.strip():
            replay_from_idempotency = (
                db.execute(
                    "SELECT 1 FROM idempotency WHERE scope=? AND key=?",
                    (user.id, key),
                ).fetchone()
                is not None
            )
        data, status = idempotency.execute(
            db,
            user.id,
            key,
            content,
            lambda: (action(db), 200),
        )
    if status == 200 and isinstance(data, dict):
        transport = getattr(request.app.state, "webhook_transport", None)
        if replay_from_idempotency or data.get("idempotent_replay"):
            data["webhook"] = replay_webhook_receipt(settings, "episode.delivered")
            if has_managed_subscriptions(database, "episode.delivered"):
                data["webhooks"] = skipped_managed_summary("episode.delivered")
        else:
            payload = build_delivery_payload(data)
            receipt = dispatch_webhook(
                settings, "episode.delivered", payload, transport=transport
            )
            if receipt.get("status") in ("failed", "blocked"):
                try:
                    with database.write() as db:
                        outbox_id = store_webhook_outbox(
                            db,
                            episode_id=data.get("episode_id"),
                            event="episode.delivered",
                            payload=payload,
                            receipt=receipt,
                        )
                    receipt["outbox_id"] = outbox_id
                except Exception:  # pragma: no cover - defensive
                    logger.exception("failed to persist delivery webhook outbox row")
            data["webhook"] = receipt
            try:
                managed = dispatch_managed_event(
                    settings,
                    database,
                    "episode.delivered",
                    payload,
                    transport=transport,
                    trigger="delivery",
                )
                if managed.get("attempted"):
                    data["webhooks"] = managed
            except Exception:  # pragma: no cover - defensive
                logger.exception("managed delivery webhook dispatch failed")
                data["webhooks"] = {
                    "event": "episode.delivered",
                    "attempted": 0,
                    "delivered": 0,
                    "failed": 0,
                    "blocked": 0,
                    "subscriptions": [],
                    "error": "dispatch_failed",
                }
    return JSONResponse(data, status)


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


def _srt_for_cut(db, episode_id: str, cut_id: str, cut_version: int) -> str | None:
    rows = list_artifact_rows(db, episode_id, kinds=("srt",))
    for row in rows:
        item = artifact_row_to_dict(row)
        metadata = item.get("metadata") or {}
        if metadata.get("cut_id") != cut_id:
            continue
        if int(metadata.get("cut_version") or 0) != int(cut_version):
            continue
        path = item.get("path")
        if path and Path(path).is_file():
            return str(path)
    return None


def _resolve_bridge_srt_path(db, settings, ep_row, cut_row, body) -> str | None:
    if body.srt_path:
        root = Path(settings.data_root).resolve()
        episode_root = output_root(
            settings.data_root, ep_row["series_id"], ep_row["id"]
        ).resolve()
        raw = Path(body.srt_path)
        target = raw.resolve() if raw.is_absolute() else (root / raw).resolve()
        if not target.is_relative_to(episode_root):
            raise Error("invalid_path", 422, path=body.srt_path)
        if not target.is_file():
            raise Error("not_found", 404, path=body.srt_path)
        return str(target)
    if not body.include_subtitles:
        return None
    return _srt_for_cut(db, ep_row["id"], cut_row["id"], int(cut_row["version"] or 1))


@router.post("/episodes/{ep}/resolve-bridge")
def resolve_bridge_route(
    request: Request,
    ep: str,
    user: Producer,
    body: ResolveBridgeRequest | None = None,
    key: OptionalKey = None,
):
    """Push the FCPXML/EDL export into DaVinci Resolve and record a receipt."""

    body = body or ResolveBridgeRequest()
    settings = _settings(request)
    database = _db(request)
    lock = try_acquire_bridge_lock(settings)
    if lock is None:
        raise Error(
            "resolve_bridge_busy",
            409,
            message="another Resolve bridge push is already running",
            hint="wait for it to finish, then retry",
        )
    try:
        content = _body_content(request, body)
        replay = None
        if key is not None:
            with database.connect() as db:
                replay = idempotency.lookup(db, user.id, key, content)
        if replay is not None:
            replay_body, replay_status = replay
            if isinstance(replay_body, dict):
                replay_body = dict(replay_body)
                replay_body["idempotent_replay"] = True
                replay_body["webhook"] = replay_webhook_receipt(
                    settings, "resolve_bridge.completed"
                )
                if has_managed_subscriptions(database, "resolve_bridge.completed"):
                    replay_body["webhooks"] = skipped_managed_summary(
                        "resolve_bridge.completed"
                    )
            return JSONResponse(replay_body, replay_status)

        with database.write() as db:
            ep_row = episode_row(db, ep, user)
            cut_row = resolve_episode_cut(
                db, ep_row, body.cut_id, require_frozen=True, user=user
            )
            export = resolve_export(
                db,
                settings,
                ep_row,
                cut_row,
                body.format,
                force=body.force,
                user=user,
            )
            subtitle_path = _resolve_bridge_srt_path(
                db, settings, ep_row, cut_row, body
            )
            episode_id = ep_row["id"]
            series_id = ep_row["series_id"]
            cut_id = cut_row["id"]
            cut_version = int(cut_row["version"] or 1)

        export_path = Path(export["path"])
        project_name = (
            body.project_name
            if body.project_name
            else default_project_name(episode_id, cut_id, cut_version, body.format)
        )
        timeline_name = body.timeline_name or export_path.stem
        bridge_dir = (
            output_root(settings.data_root, series_id, episode_id)
            / "resolve"
            / "bridge"
        ).resolve()
        bridge_dir.mkdir(parents=True, exist_ok=True)
        receipt_path = bridge_dir / (
            f"{safe_segment(export_path.stem, 'export')}_receipt_{new_id('rcpt')}.json"
        )
        runner = getattr(request.app.state, "resolve_bridge_runner", None)
        outcome = execute_bridge(
            settings,
            export_path=export_path,
            fmt=body.format,
            project_name=project_name,
            timeline_name=timeline_name,
            receipt_path=receipt_path,
            subtitle_path=Path(subtitle_path) if subtitle_path else None,
            include_subtitle_track=bool(body.include_subtitle_track),
            expected_frames=int(export["timeline"]["total_frames"]),
            launch_nogui=bool(body.launch_nogui),
            stop_resolve=bool(body.stop_resolve),
            delete_project=bool(body.delete_project),
            runner=runner,
        )
        if not outcome["ok"]:
            raise bridge_failure_error(outcome)
        receipt = outcome["receipt"]
        if not receipt_path.is_file():
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(
                json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf8",
            )
        receipt_info = file_info(receipt_path)
        receipt_ok = bool(receipt.get("ok"))
        receipt_verification = (
            receipt.get("verification")
            if isinstance(receipt.get("verification"), dict)
            else {}
        )
        if "verified" in receipt_verification:
            receipt_verified = bool(receipt_verification.get("verified"))
        else:
            receipt_verified = bool(receipt.get("verified"))
        with database.write() as db:
            receipt_version = next_artifact_version(
                db, episode_id, (RECEIPT_ARTIFACT_KIND,)
            )
            artifact = insert_artifact(
                db,
                episode_id=episode_id,
                series_id=series_id,
                kind=RECEIPT_ARTIFACT_KIND,
                version=receipt_version,
                cut_id=cut_id,
                cut_version=cut_version,
                path=str(receipt_path),
                sha256=receipt_info["sha256"],
                size_bytes=receipt_info["size_bytes"],
                metadata={
                    "format": body.format,
                    "cut_id": cut_id,
                    "cut_version": cut_version,
                    "export_version": export["version"],
                    "export_path": str(export_path),
                    "export_sha256": export["sha256"],
                    "bridge_status": receipt.get("status"),
                    "ok": receipt_ok,
                    "verified": receipt_verified,
                    "project": receipt.get("project"),
                    "timeline": receipt.get("timeline"),
                    "generated_at": receipt.get("generated_at") or now_iso(),
                    "receipt": receipt,
                },
                created_by=getattr(user, "agent", None),
                artifact_id=new_id("art"),
            )
            event_cursor = append_event(
                db,
                "resolve_bridge.completed",
                episode_id,
                {
                    "episode_id": episode_id,
                    "cut_id": cut_id,
                    "cut_version": cut_version,
                    "format": body.format,
                    "export_version": export["version"],
                    "export_sha256": export["sha256"],
                    "project": (receipt.get("project") or {}).get("name"),
                    "timeline": (receipt.get("timeline") or {}).get("name"),
                    "receipt_artifact_id": artifact["id"],
                    "bridge_status": receipt.get("status"),
                    "ok": receipt_ok,
                    "verified": receipt_verified,
                    "by": getattr(user, "agent", None),
                },
                series_id,
            )
            bridge_block = resolve_bridge_block(
                settings,
                db,
                episode_id,
                cut_id=cut_id,
                cut_version=cut_version,
                fmt=body.format,
                export_sha256=export["sha256"],
            )
        public = public_receipt(receipt) or {}
        bridge_response = {
            **bridge_block,
            "ok": receipt_ok,
            "verified": receipt_verified,
            "project_name": project_name,
            "timeline_name": (receipt.get("timeline") or {}).get("name")
            or timeline_name,
            "receipt_artifact_id": artifact["id"],
            "receipt_url": artifact_url(episode_id, artifact["id"]),
            "receipt_sha256": receipt_info["sha256"],
            "receipt_size_bytes": receipt_info["size_bytes"],
            "project": public.get("project"),
            "timeline": public.get("timeline"),
            "subtitles": public.get("subtitles"),
            "resolve": public.get("resolve"),
            "verification": public.get("verification"),
            "warnings": public.get("warnings") or [],
        }
        response = {
            "episode_id": episode_id,
            "series_id": series_id,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "format": body.format,
            "version": export["version"],
            "export_url": export["url"],
            "sha256": export["sha256"],
            "project_name": project_name,
            "timeline_name": bridge_response["timeline_name"],
            "resolve_bridge": bridge_response,
            "receipt": public,
            "events": [{"type": "resolve_bridge.completed", "cursor": event_cursor}],
        }
        payload = build_resolve_bridge_payload(response)
        transport = getattr(request.app.state, "webhook_transport", None)
        webhook_receipt = dispatch_webhook(
            settings,
            "resolve_bridge.completed",
            payload,
            transport=transport,
        )
        if webhook_receipt.get("status") in ("failed", "blocked"):
            try:
                with database.write() as db:
                    outbox_id = store_webhook_outbox(
                        db,
                        episode_id=episode_id,
                        event="resolve_bridge.completed",
                        payload=payload,
                        receipt=webhook_receipt,
                    )
                webhook_receipt["outbox_id"] = outbox_id
            except Exception:  # pragma: no cover - defensive
                logger.exception("failed to persist bridge webhook outbox row")
        response["webhook"] = webhook_receipt
        try:
            managed = dispatch_managed_event(
                settings,
                database,
                "resolve_bridge.completed",
                payload,
                transport=transport,
                trigger="resolve_bridge",
            )
            if managed.get("attempted"):
                response["webhooks"] = managed
        except Exception:  # pragma: no cover - defensive
            logger.exception("managed bridge webhook dispatch failed")
            response["webhooks"] = {
                "event": "resolve_bridge.completed",
                "attempted": 0,
                "delivered": 0,
                "failed": 0,
                "blocked": 0,
                "subscriptions": [],
                "error": "dispatch_failed",
            }
        if key is not None:
            with database.write() as db:
                idempotency.remember(db, user.id, key, content, response, 200)
        return JSONResponse(response, 200)
    finally:
        lock.release()


@router.get("/webhooks/outbox")
def webhook_outbox_list_route(
    request: Request,
    user: Reader,
    status: str | None = Query(None),
    episode_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    database = _db(request)
    with database.connect() as db:
        if episode_id:
            episode_row(db, episode_id, user)
        rows = list_webhook_outbox(
            db,
            user=user,
            status=status,
            episode_id=episode_id,
            limit=limit,
        )
    return {"count": len(rows), "items": rows}


@router.post("/webhooks/outbox/{outbox_id}/resend")
def webhook_outbox_resend_route(request: Request, outbox_id: str, user: Producer):
    database = _db(request)
    settings = _settings(request)
    with database.write() as db:
        row = get_webhook_outbox(db, outbox_id)
        if row is None:
            raise Error("not_found", 404, outbox_id=outbox_id)
        if row.get("episode_id"):
            episode_row(db, row["episode_id"], user)
        elif getattr(user, "series", None) is not None:
            raise Error("forbidden", 403)
        if row["status"] == "delivered":
            raise Error("webhook_already_delivered", 409, outbox_id=outbox_id)
        if row["status"] == "sending":
            raise Error("webhook_resend_in_progress", 409, outbox_id=outbox_id)
        claimed = db.execute(
            "UPDATE webhook_outbox SET status='sending', updated_at=? "
            "WHERE id=? AND status NOT IN ('delivered','sending')",
            (now_iso(), outbox_id),
        ).rowcount
        if not claimed:
            raise Error("webhook_resend_in_progress", 409, outbox_id=outbox_id)
    transport = getattr(request.app.state, "webhook_transport", None)
    try:
        receipt = dispatch_webhook(
            settings, row["event"], row["payload"], transport=transport
        )
    except Exception:
        with database.write() as db:
            update_webhook_outbox(
                db,
                outbox_id,
                {
                    "status": "failed",
                    "delivered": False,
                    "event": row["event"],
                    "attempts": [],
                    "attempt_count": 0,
                    "duration_ms": 0,
                    "error": "resend_exception",
                },
            )
        raise
    with database.write() as db:
        update_webhook_outbox(db, outbox_id, receipt)
        updated = get_webhook_outbox(db, outbox_id)
    summary = {
        key: value
        for key, value in (updated or {}).items()
        if key != "payload"
    }
    return {"outbox_id": outbox_id, "event": row["event"], "webhook": receipt, "item": summary}


# ---------------------------------------------------------------------------
# Managed webhook subscriptions (admin only; legacy env/YAML webhook remains)
# ---------------------------------------------------------------------------


def _webhook_event_filter(event: str | None) -> str | None:
    if event is None:
        return None
    text = event.strip().lower()
    if not text:
        return None
    if text != "*" and text not in MANAGED_EVENTS:
        raise Error(
            "invalid_input",
            422,
            fields=["event"],
            allowed=["*", *MANAGED_EVENTS],
        )
    return text


def _webhook_not_found(webhook_id: str) -> Error:
    return Error("webhook_not_found", 404, webhook_id=webhook_id)


@router.get("/webhooks")
def webhook_subscriptions_list_route(
    request: Request,
    user: Admin,
    enabled: bool | None = Query(None),
    event: str | None = Query(None),
    limit: int = Query(100, ge=1, le=200),
):
    database = _db(request)
    event_filter = _webhook_event_filter(event)
    with database.connect() as db:
        return list_subscriptions(
            db,
            _settings(request),
            enabled=enabled,
            event=event_filter,
            limit=limit,
        )


@router.post("/webhooks", status_code=201)
def webhook_subscription_create_route(
    request: Request,
    user: Admin,
    body: SubscriptionCreate,
):
    # Deliberately no Idempotency-Key persistence: the generated signing secret
    # is returned once and must not be stored in the idempotency response cache.
    database = _db(request)
    with database.write() as db:
        created = create_subscription(
            db, _settings(request), body, actor=getattr(user, "agent", None)
        )
    return JSONResponse(created, 201)


@router.get("/webhooks/{webhook_id}")
def webhook_subscription_detail_route(
    request: Request,
    webhook_id: str,
    user: Admin,
):
    database = _db(request)
    with database.connect() as db:
        item = get_subscription(db, webhook_id)
    if item is None:
        raise _webhook_not_found(webhook_id)
    return item


@router.patch("/webhooks/{webhook_id}")
def webhook_subscription_update_route(
    request: Request,
    webhook_id: str,
    user: Admin,
    body: SubscriptionUpdate,
):
    database = _db(request)
    with database.write() as db:
        updated = update_subscription(
            db,
            _settings(request),
            webhook_id,
            body,
            actor=getattr(user, "agent", None),
        )
    return updated


@router.delete("/webhooks/{webhook_id}")
def webhook_subscription_delete_route(
    request: Request,
    webhook_id: str,
    user: Admin,
):
    database = _db(request)
    with database.write() as db:
        deleted = delete_subscription(
            db, webhook_id, actor=getattr(user, "agent", None)
        )
    return deleted


@router.post("/webhooks/{webhook_id}/test")
def webhook_subscription_test_route(
    request: Request,
    webhook_id: str,
    user: Admin,
):
    database = _db(request)
    with database.connect() as db:
        row = db.execute(
            "SELECT * FROM webhook_subscription WHERE id=?", (webhook_id,)
        ).fetchone()
    if row is None:
        raise _webhook_not_found(webhook_id)
    public = serialize_subscription(row)
    payload = build_test_payload(public)
    transport = getattr(request.app.state, "webhook_transport", None)
    summary = dispatch_managed_event(
        _settings(request),
        database,
        "webhook.test",
        payload,
        transport=transport,
        subscription_id=webhook_id,
        bypass_filter=True,
        trigger="test",
    )
    receipt = (
        summary["subscriptions"][0]
        if summary["subscriptions"]
        else {
            "configured": True,
            "subscription_id": webhook_id,
            "event": "webhook.test",
            "status": "failed",
            "delivered": False,
            "error": "dispatch_failed",
            "attempt_count": 0,
            "attempts": [],
        }
    )
    with database.connect() as db:
        updated = get_subscription(db, webhook_id)
    return {
        "webhook_id": webhook_id,
        "event": "webhook.test",
        "webhook": receipt,
        "delivery_id": receipt.get("delivery_id"),
        "subscription": updated,
    }


@router.get("/webhooks/{webhook_id}/deliveries")
def webhook_subscription_deliveries_route(
    request: Request,
    webhook_id: str,
    user: Admin,
    limit: int = Query(50, ge=1, le=200),
):
    database = _db(request)
    with database.connect() as db:
        if get_subscription(db, webhook_id) is None:
            raise _webhook_not_found(webhook_id)
        return list_deliveries(db, webhook_id, limit=limit)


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


@router.delete("/artifacts/{id}")
def delete_artifact_route(
    request: Request,
    id: str,
    user: DeleteUser,
    cascade: bool = Query(False),
    force: bool = Query(False),
    force_unblock: bool = Query(False),
    unblock_reason: str | None = Query(None, min_length=3, max_length=240),
):
    database = _db(request)
    return delete_artifact_request(
        database,
        _settings(request),
        user,
        id,
        cascade=cascade,
        force=force,
        force_unblock=force_unblock,
        unblock_reason=unblock_reason,
    )


@router.delete("/episodes/{ep}/artifacts/{artifact_id}")
def delete_episode_artifact_route(
    request: Request,
    ep: str,
    artifact_id: str,
    user: DeleteUser,
    cascade: bool = Query(False),
    force: bool = Query(False),
    force_unblock: bool = Query(False),
    unblock_reason: str | None = Query(None, min_length=3, max_length=240),
):
    database = _db(request)
    with database.connect() as db:
        episode_row(db, ep, user)
    return delete_artifact_request(
        database,
        _settings(request),
        user,
        artifact_id,
        cascade=cascade,
        force=force,
        force_unblock=force_unblock,
        unblock_reason=unblock_reason,
        expected_episode_id=ep,
    )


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
