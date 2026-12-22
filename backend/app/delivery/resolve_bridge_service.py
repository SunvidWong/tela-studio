"""Shared Resolve Bridge push orchestration and deliver auto-trigger.

``POST /episodes/{ep}/resolve-bridge`` and the deliver-time auto-trigger share
:func:`push_to_resolve`, which exports the frozen cut (FCPXML/EDL), invokes the
Resolve bridge script, records the receipt artifact/event and dispatches the
``resolve_bridge.completed`` webhooks.

Deliver auto-trigger
--------------------

When ``Settings.resolve_bridge_auto_on_deliver`` (env
``TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER``) is true — or the deliver request sets
``auto_resolve_bridge=true`` — a successful non-replay delivery schedules an
asynchronous ``resolve_bridge_auto_run`` row.  The worker runs the same push
orchestration; failures (Resolve not running, lock busy, import/render errors)
are recorded on the run row and **never** fail or block the delivery response.
Failed runs can be retried with ``POST /episodes/{ep}/resolve-bridge/auto/
{run_id}/retry`` and inspected with ``GET /episodes/{ep}/resolve-bridge/auto``.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ..core.config import Settings, adapter_flag, adapter_float, adapter_setting
from ..core.errors import Error
from .models import ResolveBridgeRequest
from .repo import (
    append_event,
    artifact_url,
    insert_artifact,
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
    sanitize_text,
    try_acquire_bridge_lock,
)
from .resolve_export import resolve_export
from .storage import file_info, now_iso, output_root, safe_segment
from .webhook import (
    build_resolve_bridge_payload,
    dispatch_webhook,
    store_webhook_outbox,
)
from .webhook_subscriptions import dispatch_managed_event

logger = logging.getLogger("tela.webhook")

AUTO_RUN_TABLE = "resolve_bridge_auto_run"
AUTO_RUN_STATUSES = ("queued", "running", "succeeded", "failed")
DEFAULT_AUTO_STALE_GRACE_SEC = 120.0


# --------------------------------------------------------------------------- helpers


def _srt_for_cut(db, episode_id: str, cut_id: str, cut_version: int) -> str | None:
    from .repo import artifact_row_to_dict, list_artifact_rows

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


def resolve_bridge_srt_path(db, settings, ep_row, cut_row, body) -> str | None:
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


def resolve_bridge_render_output_path(
    root: Path, export_path: Path, body: ResolveBridgeRequest
) -> Path | None:
    """Resolve the optional render output path inside the episode output root."""

    if not body.render:
        return None
    episode_root = Path(root).resolve()
    if body.render_output:
        raw = Path(body.render_output)
        target = raw.resolve() if raw.is_absolute() else (episode_root / raw).resolve()
        if not target.is_relative_to(episode_root):
            raise Error("invalid_path", 422, path=body.render_output)
        if (
            body.render_output.endswith(("/", "\\"))
            or target.is_dir()
            or (target.suffix == "" and not target.exists())
        ):
            target = target / f"{export_path.stem}.mp4"
    else:
        target = episode_root / "resolve" / "render" / f"{export_path.stem}.mp4"
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _bridge_summary(receipt: dict[str, Any] | None) -> dict[str, Any]:
    public = public_receipt(receipt) or {}
    return {
        "status": public.get("status"),
        "ok": bool(public.get("ok")),
        "verified": bool(public.get("verified")),
        "subtitles": public.get("subtitles"),
        "render": public.get("render"),
        "resolve": public.get("resolve"),
        "timeline": public.get("timeline"),
        "warnings": public.get("warnings") or [],
    }


# --------------------------------------------------------------------------- push


def push_to_resolve(
    database,
    settings: Settings,
    ep_row,
    cut_row,
    body: ResolveBridgeRequest,
    user,
    *,
    runner=None,
    transport=None,
    trigger: str = "manual",
) -> dict[str, Any]:
    """Export, push to Resolve, record receipt/event and dispatch webhooks."""

    with database.write() as db:
        export = resolve_export(
            db,
            settings,
            ep_row,
            cut_row,
            body.format,
            force=body.force,
            user=user,
        )
        subtitle_path = resolve_bridge_srt_path(db, settings, ep_row, cut_row, body)
        episode_id = ep_row["id"]
        series_id = ep_row["series_id"]
        cut_id = cut_row["id"]
        cut_version = int(cut_row["version"] or 1)
        render_output_path = resolve_bridge_render_output_path(
            output_root(settings.data_root, series_id, episode_id),
            Path(export["path"]),
            body,
        )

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
        launch_gui=bool(body.launch_gui),
        stop_resolve=bool(body.stop_resolve),
        delete_project=bool(body.delete_project),
        render=bool(body.render),
        render_output_path=render_output_path,
        render_format=body.render_format,
        render_codec=body.render_codec,
        render_mode=body.render_mode,
        render_subtitle_format=body.render_subtitle_format,
        render_timeout=body.render_timeout,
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
                "trigger": trigger,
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
        "render": public.get("render"),
        "resolve": public.get("resolve"),
        "verification": public.get("verification"),
        "warnings": public.get("warnings") or [],
    }
    response: dict[str, Any] = {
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
            trigger=trigger,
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
    return response


# --------------------------------------------------------------------------- auto run


def _loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def auto_run_stale_seconds(settings: Settings | None = None) -> float:
    """Age after which an in-flight auto run is considered orphaned."""

    bridge_timeout = adapter_float(
        settings, "TELA_RESOLVE_BRIDGE_TIMEOUT", 180.0, minimum=1.0, maximum=600.0
    )
    render_timeout = adapter_float(
        settings, "TELA_RESOLVE_RENDER_TIMEOUT", 600.0, minimum=1.0, maximum=1800.0
    )
    default = bridge_timeout + render_timeout + DEFAULT_AUTO_STALE_GRACE_SEC
    return adapter_float(
        settings,
        "TELA_RESOLVE_BRIDGE_AUTO_STALE_SEC",
        default,
        minimum=30.0,
        maximum=7200.0,
    )


def recover_interrupted_auto_runs(
    database,
    settings: Settings | None = None,
    *,
    force: bool = False,
    now: datetime | None = None,
    run_id: str | None = None,
    stale_after_sec: float | None = None,
) -> int:
    """Fail queued/running auto runs whose in-process thread cannot finish.

    ``force=True`` is used at app startup: every ``queued``/``running`` row
    belongs to a daemon thread from the previous process and is marked
    ``failed`` with ``error.code="interrupted"`` so it can be retried.
    ``force=False`` only reaps rows older than
    ``TELA_RESOLVE_BRIDGE_AUTO_STALE_SEC`` (default bridge + render timeout +
    120s grace), which lets a retry or list call recover a run whose thread was
    killed without a clean restart.
    """

    threshold = (
        float(stale_after_sec)
        if stale_after_sec is not None
        else auto_run_stale_seconds(settings)
    )
    current = now or datetime.now(UTC)
    try:
        with database.write() as db:
            sql = (
                "SELECT id,status,created_at,started_at,updated_at "
                "FROM resolve_bridge_auto_run WHERE status IN ('queued','running')"
            )
            params: tuple[Any, ...] = ()
            if run_id is not None:
                sql += " AND id=?"
                params = (run_id,)
            rows = list(db.execute(sql, params).fetchall())
            recovered = 0
            stamp = now_iso()
            for row in rows:
                if not force:
                    raw_ts = (
                        row["updated_at"]
                        or (
                            row["started_at"]
                            if row["status"] == "running"
                            else row["created_at"]
                        )
                        or row["created_at"]
                    )
                    parsed = _parse_iso_timestamp(raw_ts)
                    if parsed is not None and (current - parsed).total_seconds() < threshold:
                        continue
                error = {
                    "code": "interrupted",
                    "message": (
                        "resolve bridge auto run was interrupted by a process "
                        "restart; retry it"
                        if force
                        else "resolve bridge auto run exceeded the stale timeout "
                        f"({threshold:g}s) and was marked failed; retry it"
                    ),
                    "details": {
                        "reason": "interrupted",
                        "recovered_by": "startup" if force else "stale_timeout",
                    },
                }
                updated = db.execute(
                    """UPDATE resolve_bridge_auto_run
                       SET status='failed', ok=0, verified=0,
                           receipt_artifact_id=NULL, result_json='{}',
                           error_json=?, updated_at=?, finished_at=?
                       WHERE id=? AND status IN ('queued','running')""",
                    (
                        json.dumps(error, ensure_ascii=False, sort_keys=True),
                        stamp,
                        stamp,
                        row["id"],
                    ),
                )
                if updated.rowcount:
                    recovered += 1
            return recovered
    except Exception as exc:  # missing delivery schema on host without delivery use
        if "no such table" in str(exc).lower():
            return 0
        raise


def auto_bridge_effective_enabled(settings: Settings, body=None) -> tuple[bool, str]:
    """Return ``(enabled, source)`` for deliver auto-trigger."""

    override = getattr(body, "auto_resolve_bridge", None) if body is not None else None
    if override is not None:
        return bool(override), "request"
    enabled = bool(getattr(settings, "resolve_bridge_auto_on_deliver", False))
    if not enabled:
        enabled = adapter_flag(
            settings, "TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER", False
        )
    return enabled, "settings"


def auto_bridge_request_options(settings: Settings) -> dict[str, Any]:
    """Default ResolveBridgeRequest fields for unattended auto pushes."""

    launch_gui = adapter_flag(
        settings, "TELA_RESOLVE_BRIDGE_AUTO_LAUNCH_GUI", False
    )
    launch_nogui = adapter_flag(
        settings, "TELA_RESOLVE_BRIDGE_AUTO_LAUNCH_NOGUI", not launch_gui
    )
    if launch_gui:
        launch_nogui = False
    fmt = (adapter_setting(settings, "TELA_RESOLVE_BRIDGE_AUTO_FORMAT", "fcpxml") or "fcpxml").strip().lower()
    if fmt not in ("fcpxml", "edl"):
        fmt = "fcpxml"
    return {
        "format": fmt,
        "force": adapter_flag(settings, "TELA_RESOLVE_BRIDGE_AUTO_FORCE", False),
        "include_subtitles": adapter_flag(
            settings, "TELA_RESOLVE_BRIDGE_AUTO_SUBTITLES", True
        ),
        "include_subtitle_track": adapter_flag(
            settings, "TELA_RESOLVE_BRIDGE_AUTO_SUBTITLE_TRACK", False
        ),
        "launch_nogui": launch_nogui,
        "launch_gui": launch_gui,
        "stop_resolve": adapter_flag(
            settings, "TELA_RESOLVE_BRIDGE_AUTO_STOP_RESOLVE", True
        ),
        "delete_project": adapter_flag(
            settings, "TELA_RESOLVE_BRIDGE_AUTO_DELETE_PROJECT", False
        ),
        "render": adapter_flag(settings, "TELA_RESOLVE_BRIDGE_AUTO_RENDER", False),
        "render_output": None,
        "render_format": None,
        "render_codec": None,
        "render_mode": "single",
        "render_subtitle_format": None,
        "render_timeout": None,
    }


def serialize_auto_run(row) -> dict[str, Any]:
    if row is None:
        return {}
    data = dict(row)
    status = data.get("status")
    result = _loads(data.get("result_json"), {})
    error = _loads(data.get("error_json"), {})
    run_id = data.get("id")
    episode_id = data.get("episode_id")
    return {
        "run_id": run_id,
        "episode_id": episode_id,
        "series_id": data.get("series_id"),
        "delivery_id": data.get("delivery_id"),
        "cut_id": data.get("cut_id"),
        "cut_version": data.get("cut_version"),
        "status": status,
        "trigger": data.get("trigger"),
        "attempts": int(data.get("attempts") or 0),
        "format": data.get("format"),
        "ok": bool(data.get("ok")),
        "verified": bool(data.get("verified")),
        "receipt_artifact_id": data.get("receipt_artifact_id"),
        "result": result if isinstance(result, dict) else {},
        "error": error if isinstance(error, dict) and error else None,
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "started_at": data.get("started_at"),
        "finished_at": data.get("finished_at"),
        "retryable": status == "failed",
        "retry_endpoint": (
            f"/api/v1/episodes/{episode_id}/resolve-bridge/auto/{run_id}/retry"
            if episode_id and run_id
            else None
        ),
        "list_endpoint": (
            f"/api/v1/episodes/{episode_id}/resolve-bridge/auto"
            if episode_id
            else None
        ),
    }


def get_auto_run_row(db, run_id: str, episode_id: str | None = None):
    if episode_id is not None:
        return db.execute(
            "SELECT * FROM resolve_bridge_auto_run WHERE id=? AND episode_id=?",
            (run_id, episode_id),
        ).fetchone()
    return db.execute(
        "SELECT * FROM resolve_bridge_auto_run WHERE id=?", (run_id,)
    ).fetchone()


def list_auto_run_rows(db, episode_id: str, *, limit: int = 20) -> list[Any]:
    capped = max(1, min(int(limit), 100))
    return list(
        db.execute(
            """SELECT * FROM resolve_bridge_auto_run
               WHERE episode_id=?
               ORDER BY created_at DESC, rowid DESC
               LIMIT ?""",
            (episode_id, capped),
        )
    )


def _safe_error_payload(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, Error):
        raw_details = exc.details if isinstance(exc.details, dict) else {}
        message = raw_details.get("message") or exc.code.replace("_", " ")
        safe_details: dict[str, Any] = {}
        for key in (
            "hint",
            "bridge_error",
            "returncode",
            "timed_out",
            "waited_sec",
            "reason",
            "external_scripting",
            "cut_id",
            "cut_status",
            "required_status",
        ):
            if key not in raw_details:
                continue
            value = raw_details[key]
            if key == "external_scripting" and isinstance(value, dict):
                safe_details[key] = {
                    "required": value.get("required"),
                    "preference": value.get("preference"),
                    "detected": value.get("detected"),
                    "source": value.get("source"),
                    "ok": value.get("ok"),
                    "note": sanitize_text(value.get("note"))
                    if value.get("note")
                    else None,
                }
            elif isinstance(value, str):
                safe_details[key] = sanitize_text(value)
            else:
                safe_details[key] = value
        return {
            "code": exc.code,
            "message": sanitize_text(message),
            "details": safe_details,
        }
    return {
        "code": "resolve_bridge_auto_failed",
        "message": sanitize_text(f"{type(exc).__name__}: {exc}"),
        "details": {},
    }


def _auto_result_summary(response: dict[str, Any]) -> dict[str, Any]:
    bridge = response.get("resolve_bridge") or {}
    receipt = response.get("receipt") or {}
    return {
        "format": response.get("format"),
        "version": response.get("version"),
        "sha256": response.get("sha256"),
        "bridge_status": bridge.get("status"),
        "receipt_status": receipt.get("status") if isinstance(receipt, dict) else None,
        "ok": bool(bridge.get("ok")),
        "verified": bool(bridge.get("verified")),
        "project_name": bridge.get("project_name"),
        "timeline_name": bridge.get("timeline_name"),
        "receipt_artifact_id": bridge.get("receipt_artifact_id"),
        "receipt_url": bridge.get("receipt_url"),
        "receipt_sha256": bridge.get("receipt_sha256"),
        "subtitles": bridge.get("subtitles"),
        "render": bridge.get("render"),
        "resolve": bridge.get("resolve"),
        "timeline": bridge.get("timeline"),
        "warnings": bridge.get("warnings") or [],
    }


def _finish_auto_run(
    database,
    run_id: str,
    *,
    status: str,
    ok: bool = False,
    verified: bool = False,
    receipt_artifact_id: str | None = None,
    result: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
) -> None:
    stamp = now_iso()
    with database.write() as db:
        db.execute(
            """UPDATE resolve_bridge_auto_run
               SET status=?, ok=?, verified=?, receipt_artifact_id=?,
                   result_json=?, error_json=?, updated_at=?, finished_at=?
               WHERE id=?""",
            (
                status,
                1 if ok else 0,
                1 if verified else 0,
                receipt_artifact_id,
                json.dumps(result or {}, ensure_ascii=False, sort_keys=True),
                json.dumps(error or {}, ensure_ascii=False, sort_keys=True),
                stamp,
                stamp,
                run_id,
            ),
        )


def execute_auto_bridge_run(
    database,
    settings: Settings,
    run_id: str,
    *,
    runner=None,
    transport=None,
) -> dict[str, Any] | None:
    """Run one queued ``resolve_bridge_auto_run`` row to completion."""

    with database.write() as db:
        row = get_auto_run_row(db, run_id)
        if row is None:
            return None
        attempts = int(row["attempts"] or 0) + 1
        stamp = now_iso()
        db.execute(
            """UPDATE resolve_bridge_auto_run
               SET status='running', attempts=?, started_at=?, updated_at=?,
                   error_json='{}'
               WHERE id=?""",
            (attempts, stamp, stamp, run_id),
        )
        episode_id = row["episode_id"]
        cut_id = row["cut_id"]
        cut_version = row["cut_version"]
        request_payload = _loads(row["request_json"], {})
        created_by = row["created_by"]
    with database.connect() as db:
        episode = db.execute(
            "SELECT * FROM episode WHERE id=?", (episode_id,)
        ).fetchone()
        cut = (
            db.execute("SELECT * FROM episode_cut WHERE id=?", (cut_id,)).fetchone()
            if cut_id
            else None
        )
    if episode is None:
        _finish_auto_run(
            database,
            run_id,
            status="failed",
            error={
                "code": "not_found",
                "message": f"episode {episode_id} no longer exists",
                "details": {},
            },
        )
        return serialize_auto_run(
            _fetch_run(database, run_id)
        )
    if cut is None:
        _finish_auto_run(
            database,
            run_id,
            status="failed",
            error={
                "code": "not_found",
                "message": f"cut {cut_id} no longer exists",
                "details": {"cut_id": cut_id},
            },
        )
        return serialize_auto_run(_fetch_run(database, run_id))
    if cut_version is not None and int(cut["version"] or 1) != int(cut_version):
        _finish_auto_run(
            database,
            run_id,
            status="failed",
            error={
                "code": "cut_version_mismatch",
                "message": (
                    f"cut {cut_id} version changed ({cut_version} -> "
                    f"{cut['version']}); create a new delivery"
                ),
                "details": {"cut_id": cut_id},
            },
        )
        return serialize_auto_run(_fetch_run(database, run_id))
    ep_row = dict(episode)
    cut_row = cut
    if (cut_row["status"] or "draft") != "frozen":
        _finish_auto_run(
            database,
            run_id,
            status="failed",
            error={
                "code": "cut_not_frozen",
                "message": f"cut {cut_id} is not frozen",
                "details": {
                    "cut_id": cut_id,
                    "cut_status": cut_row["status"],
                    "required_status": "frozen",
                },
            },
        )
        return serialize_auto_run(_fetch_run(database, run_id))
    lock = try_acquire_bridge_lock(settings)
    if lock is None:
        _finish_auto_run(
            database,
            run_id,
            status="failed",
            error={
                "code": "resolve_bridge_busy",
                "message": "another Resolve bridge push is already running",
                "details": {"hint": "wait for it to finish, then retry"},
            },
        )
        return serialize_auto_run(_fetch_run(database, run_id))
    try:
        try:
            body = ResolveBridgeRequest(**request_payload)
        except Exception as exc:
            _finish_auto_run(
                database,
                run_id,
                status="failed",
                error={
                    "code": "invalid_input",
                    "message": sanitize_text(f"{type(exc).__name__}: {exc}"),
                    "details": {},
                },
            )
            return serialize_auto_run(_fetch_run(database, run_id))
        user = SimpleNamespace(
            id=created_by or "resolve-bridge-auto",
            agent="resolve-bridge-auto",
            check=lambda _series_id: None,
        )
        response = push_to_resolve(
            database,
            settings,
            ep_row,
            cut_row,
            body,
            user,
            runner=runner,
            transport=transport,
            trigger="deliver_auto",
        )
        summary = _auto_result_summary(response)
        bridge = response.get("resolve_bridge") or {}
        _finish_auto_run(
            database,
            run_id,
            status="succeeded",
            ok=True,
            verified=bool(bridge.get("verified")),
            receipt_artifact_id=bridge.get("receipt_artifact_id"),
            result=summary,
        )
    except Exception as exc:
        logger.warning(
            "resolve bridge auto run %s failed: %s",
            run_id,
            sanitize_text(str(exc))[:300],
        )
        _finish_auto_run(
            database,
            run_id,
            status="failed",
            error=_safe_error_payload(exc),
        )
    finally:
        lock.release()
    return serialize_auto_run(_fetch_run(database, run_id))


def _fetch_run(database, run_id: str):
    with database.connect() as db:
        return get_auto_run_row(db, run_id)


def _default_executor(fn) -> None:
    threading.Thread(
        target=fn, name="tela-resolve-bridge-auto", daemon=True
    ).start()


def schedule_auto_run(
    state,
    database,
    settings: Settings,
    run_id: str,
    *,
    runner=None,
    transport=None,
) -> None:
    executor = getattr(state, "resolve_bridge_auto_executor", None)
    execute = executor or _default_executor

    def job() -> None:
        try:
            execute_auto_bridge_run(
                database, settings, run_id, runner=runner, transport=transport
            )
        except Exception:  # pragma: no cover - defensive background guard
            logger.exception("resolve bridge auto run %s crashed", run_id)

    execute(job)


def schedule_deliver_auto_bridge(
    state,
    database,
    settings: Settings,
    ep_row,
    cut_row,
    *,
    delivery_id: str | None,
    user,
    body=None,
    trigger: str = "deliver",
) -> dict[str, Any]:
    """Create + schedule an auto push after delivery (never raises)."""

    enabled, source = auto_bridge_effective_enabled(settings, body)
    base = {
        "enabled": enabled,
        "source": source,
        "triggered": False,
        "run_id": None,
        "status": None,
        "ok": False,
        "verified": False,
        "error": None,
        "retry_endpoint": None,
        "list_endpoint": f"/api/v1/episodes/{ep_row['id']}/resolve-bridge/auto",
        "options": auto_bridge_request_options(settings),
    }
    if not enabled:
        return base
    try:
        options = auto_bridge_request_options(settings)
        run_id = new_id("rba")
        stamp = now_iso()
        with database.write() as db:
            db.execute(
                """INSERT INTO resolve_bridge_auto_run(
                       id, episode_id, series_id, delivery_id, cut_id, cut_version,
                       status, trigger, attempts, format, request_json,
                       created_by, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    ep_row["id"],
                    ep_row["series_id"],
                    delivery_id,
                    cut_row["id"],
                    int(cut_row["version"] or 1),
                    "queued",
                    trigger,
                    0,
                    options["format"],
                    json.dumps(options, ensure_ascii=False, sort_keys=True),
                    getattr(user, "agent", None),
                    stamp,
                    stamp,
                ),
            )
        runner = getattr(state, "resolve_bridge_runner", None)
        transport = getattr(state, "webhook_transport", None)
        schedule_auto_run(
            state,
            database,
            settings,
            run_id,
            runner=runner,
            transport=transport,
        )
        run = serialize_auto_run(_fetch_run(database, run_id))
        return {
            **base,
            "triggered": True,
            "run_id": run_id,
            "status": run.get("status"),
            "ok": run.get("ok"),
            "verified": run.get("verified"),
            "error": run.get("error"),
            "retry_endpoint": run.get("retry_endpoint"),
            "run": run,
        }
    except Exception as exc:  # never block deliver
        logger.exception("failed to schedule resolve bridge auto run")
        return {
            **base,
            "triggered": False,
            "error": _safe_error_payload(exc),
        }


def retry_auto_bridge_run(
    state,
    database,
    settings: Settings,
    ep_row,
    run_id: str,
) -> dict[str, Any]:
    """Re-queue a failed auto run (raises ``Error`` for missing/busy runs)."""

    with database.connect() as db:
        existing = get_auto_run_row(db, run_id, ep_row["id"])
    if existing is None:
        raise Error(
            "not_found",
            404,
            resource="resolve_bridge_auto_run",
            id=run_id,
        )
    # Reap a stale queued/running row whose in-process thread is gone (crash
    # without a clean restart) so it becomes retryable instead of 409 forever.
    recover_interrupted_auto_runs(
        database, settings, force=False, run_id=run_id
    )
    with database.write() as db:
        row = get_auto_run_row(db, run_id, ep_row["id"])
        if row is None:
            raise Error(
                "not_found",
                404,
                resource="resolve_bridge_auto_run",
                id=run_id,
            )
        if row["status"] in ("queued", "running"):
            raise Error(
                "resolve_bridge_auto_running",
                409,
                run_id=run_id,
                run_status=row["status"],
                message="this Resolve bridge auto run is already queued or running",
            )
        if row["status"] != "failed":
            raise Error(
                "resolve_bridge_auto_not_failed",
                409,
                run_id=run_id,
                run_status=row["status"],
                message="only failed Resolve bridge auto runs can be retried",
            )
        stamp = now_iso()
        db.execute(
            """UPDATE resolve_bridge_auto_run
               SET status='queued', ok=0, verified=0, receipt_artifact_id=NULL,
                   result_json='{}', error_json='{}', finished_at=NULL, updated_at=?
               WHERE id=?""",
            (stamp, run_id),
        )
    runner = getattr(state, "resolve_bridge_runner", None)
    transport = getattr(state, "webhook_transport", None)
    schedule_auto_run(
        state, database, settings, run_id, runner=runner, transport=transport
    )
    return serialize_auto_run(_fetch_run(database, run_id))


__all__ = [
    "AUTO_RUN_STATUSES",
    "AUTO_RUN_TABLE",
    "auto_bridge_effective_enabled",
    "auto_bridge_request_options",
    "auto_run_stale_seconds",
    "execute_auto_bridge_run",
    "get_auto_run_row",
    "list_auto_run_rows",
    "push_to_resolve",
    "recover_interrupted_auto_runs",
    "resolve_bridge_render_output_path",
    "resolve_bridge_srt_path",
    "retry_auto_bridge_run",
    "schedule_deliver_auto_bridge",
    "serialize_auto_run",
]
