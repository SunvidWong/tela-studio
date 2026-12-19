"""Tolerant produce -> delivery stage bridges.

Delivery (merged on main) owns cuts, ffmpeg assemble, subtitles and
dialogue-check.  Produce calls those public services and wraps them so every
stage returns a structured status document instead of raising through the
produce API.  Nothing here approves/freezes a cut, marks Q2/Q3, or delivers:
production stops at ``awaiting_human_review``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core.errors import Error

ASSEMBLE_DEGRADABLE_CODES = {
    "cut_not_frozen",
    "missing_track",
    "stale_tracks",
    "track_version_mismatch",
}


def ensure_delivery_schema(database) -> bool:
    """Apply delivery's additive schema (episode_cut columns + artifact tables)."""

    try:
        from ..delivery import ensure_schema as delivery_ensure_schema

        return bool(delivery_ensure_schema(database))
    except Exception:  # noqa: BLE001 - schema may already exist / be unavailable
        return False


def _settings(request):
    return request.app.state.settings


def _request_id(request) -> str | None:
    return getattr(getattr(request, "state", None), "request_id", None)


def _ep_row(ctx: Mapping[str, Any]) -> dict[str, Any]:
    episode = dict(ctx["episode"])
    episode["id"] = episode["id"]
    episode["series_id"] = ctx["series"]["id"]
    return episode


def _error_doc(exc: Error) -> dict[str, Any]:
    return {"code": exc.code, "status": exc.status, "details": dict(exc.details or {})}


def _safe_error(exc: BaseException) -> dict[str, Any]:
    return {"code": type(exc).__name__, "message": str(exc)[:400]}


def _cut_summary(cut: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": cut.get("id"),
        "version": cut.get("version"),
        "status": cut.get("status"),
        "stale": cut.get("stale"),
        "stale_reason": cut.get("stale_reason"),
        "render_ids": list(cut.get("render_ids") or []),
        "tracks": list(cut.get("tracks") or []),
        "tracks_fingerprint": cut.get("tracks_fingerprint"),
        "approved_by": cut.get("approved_by"),
        "approved_at": cut.get("approved_at"),
        "note": cut.get("note"),
    }


def _artifact_summary(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "artifact_id": item.get("artifact_id") or item.get("id"),
        "kind": item.get("kind"),
        "version": item.get("version"),
        "path": item.get("path"),
        "sha256": item.get("sha256"),
        "size_bytes": item.get("size_bytes"),
        "url": item.get("url"),
        "cut_id": item.get("cut_id"),
        "cut_version": item.get("cut_version"),
        "placeholder": item.get("placeholder"),
    }


# --------------------------------------------------------------------------- cut_draft


def _completed_render_ids(
    db, episode_id: str, shot_ids: list[str]
) -> tuple[list[str], dict[str, str], list[str]]:
    rows = db.execute(
        """SELECT r.id, r.shot_id, r.status, r.stale, r.version
           FROM gen_render r JOIN shot s ON s.id = r.shot_id
           WHERE s.episode_id = ? AND r.type = 'video' AND r.status = 'succeeded'
                 AND COALESCE(r.stale, 0) = 0
           ORDER BY COALESCE(s.position, 0), s.rowid, r.rowid""",
        (episode_id,),
    ).fetchall()
    latest: dict[str, Any] = {}
    for row in rows:
        latest[row["shot_id"]] = row
    ordered: list[str] = []
    per_shot: dict[str, str] = {}
    missing: list[str] = []
    for shot_id in shot_ids:
        row = latest.get(shot_id)
        if row is None:
            missing.append(shot_id)
            continue
        ordered.append(row["id"])
        per_shot[shot_id] = row["id"]
    return ordered, per_shot, missing


def run_cut_draft_stage(
    database,
    request,
    user,
    ctx: Mapping[str, Any],
    production_id: str,
    *,
    render_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create (or reuse) one draft ``episode_cut`` from non-stale renders."""

    ensure_delivery_schema(database)
    episode_id = ctx["episode"]["id"]
    shot_ids = [shot["id"] for shot in ctx["shots"]]
    with database.connect() as db:
        from ..delivery.repo import current_episode_tracks

        render_ids, per_shot, missing = _completed_render_ids(db, episode_id, shot_ids)
        current_tracks, _tracks_version, _source, _row = current_episode_tracks(
            db, episode_id
        )
        current_fp = current_tracks.fingerprint()
    base = {
        "render_ids": render_ids,
        "per_shot": per_shot,
        "missing_shot_ids": missing,
        "tracks_fingerprint": current_fp,
        "tracks": current_tracks.to_list(),
    }
    if not render_ids:
        return {
            "status": "skipped",
            "reason": "no_completed_renders",
            "created": False,
            "reused": False,
            "cut_id": None,
            "cut": None,
            "frozen": False,
            **base,
        }
    partial = bool(missing)
    with database.connect() as db:
        from ..delivery.repo import cut_to_dict, list_cut_rows

        existing_cut = None
        for row in reversed(list_cut_rows(db, episode_id)):
            cut = cut_to_dict(db, row)
            if cut.get("stale"):
                continue
            if list(cut.get("render_ids") or []) != render_ids:
                continue
            if cut.get("tracks_fingerprint") != current_fp:
                continue
            existing_cut = cut
            break
    if existing_cut is not None:
        return {
            "status": "partial" if partial else "succeeded",
            "reason": "reused_existing_cut",
            "created": False,
            "reused": True,
            "cut_id": existing_cut["id"],
            "cut": _cut_summary(existing_cut),
            "frozen": existing_cut.get("status") == "frozen",
            **base,
        }
    try:
        from ..delivery.cuts import create_cut
        from ..delivery.models import CutCreateRequest

        body = CutCreateRequest(
            render_ids=render_ids,
            note=f"Auto draft created by production {production_id}; human approval required before freeze.",
        )
        with database.write() as db:
            cut = create_cut(
                db,
                _settings(request),
                _ep_row(ctx),
                user,
                body,
                request_id=_request_id(request),
            )
    except Error as exc:
        return {
            "status": "failed",
            "reason": "cut_create_failed",
            "created": False,
            "reused": False,
            "cut_id": None,
            "cut": None,
            "frozen": False,
            "error": _error_doc(exc),
            "reasons": [_error_doc(exc)],
            "strict_failure": {
                "code": exc.code,
                "status": exc.status if exc.status in (409, 422) else 422,
                "details": dict(exc.details or {}),
            },
            **base,
        }
    except Exception as exc:  # noqa: BLE001 - stage must not 500 produce
        error = _safe_error(exc)
        return {
            "status": "failed",
            "reason": "cut_create_failed",
            "created": False,
            "reused": False,
            "cut_id": None,
            "cut": None,
            "frozen": False,
            "error": error,
            "reasons": [{**error, "code": "cut_create_failed"}],
            "strict_failure": {"code": "cut_create_failed", "status": 422, "details": {}},
            **base,
        }
    return {
        "status": "partial" if partial else "succeeded",
        "reason": "created_draft",
        "created": True,
        "reused": False,
        "cut_id": cut["id"],
        "cut": _cut_summary(cut),
        "frozen": cut.get("status") == "frozen",
        **base,
    }


# --------------------------------------------------------------------------- assemble


def _existing_assemble_artifact(
    database, episode_id: str, cut_id: str, cut_version: int, execute: bool
) -> dict[str, Any] | None:
    with database.connect() as db:
        from ..delivery.repo import artifact_row_to_dict, list_artifact_rows

        rows = list_artifact_rows(
            db, episode_id, kinds=("assembled_video", "assemble_plan")
        )
    for row in rows:
        item = artifact_row_to_dict(row)
        if item.get("cut_id") != cut_id or int(item.get("cut_version") or 0) != int(cut_version):
            continue
        meta = item.get("metadata") or {}
        execution = meta.get("execution") if isinstance(meta.get("execution"), Mapping) else {}
        requested = bool(execution.get("requested"))
        executed = bool(meta.get("executed"))
        if execute and not requested:
            continue
        if not execute and requested:
            continue
        if execute and executed and not Path(str(item.get("path") or "")).is_file():
            continue
        return item
    return None


def _assemble_doc_from_artifact(item: Mapping[str, Any], *, reused: bool) -> dict[str, Any]:
    meta = dict(item.get("metadata") or {})
    execution = dict(meta.get("execution") or {})
    execute = bool(execution.get("requested"))
    executed = bool(meta.get("executed"))
    reasons = list(execution.get("reasons") or [])
    degraded = execute and not executed
    if executed:
        status = "succeeded"
    elif execute:
        status = "degraded"
    else:
        status = "succeeded"
    doc: dict[str, Any] = {
        "status": status,
        "reason": "reused_existing_artifact",
        "created": False,
        "reused": True,
        "cut_id": meta.get("cut_id") or item.get("cut_id"),
        "cut_version": meta.get("cut_version") or item.get("cut_version"),
        "job_id": meta.get("job_id"),
        "execute_requested": execute,
        "executed": executed,
        "degraded": degraded,
        "plan_only": not execute,
        "reasons": reasons,
        "warnings": list(meta.get("warnings") or []),
        "execution": execution,
        "media": dict(meta.get("media") or {}),
        "stems": list(meta.get("stems") or []),
        "expected_frames": meta.get("expected_frames"),
        "expected_duration_sec": meta.get("expected_duration_sec"),
        "artifact": _artifact_summary(item),
        "artifacts": [_artifact_summary(item)],
    }
    if degraded:
        doc["strict_failure"] = {
            "code": "assemble_preflight_failed",
            "status": 422,
            "reasons": reasons,
            "details": {"cut_id": doc["cut_id"], "reasons": reasons},
        }
    return doc


def run_assemble_stage(
    database,
    request,
    user,
    ctx: Mapping[str, Any],
    production_id: str,
    cut_info: Mapping[str, Any],
    *,
    execute: bool,
    priority: int = 0,
) -> dict[str, Any]:
    """Call delivery assemble for the draft/frozen cut without faking success."""

    cut_id = cut_info.get("cut_id")
    cut_version = (cut_info.get("cut") or {}).get("version")
    if not cut_id:
        return {
            "status": "skipped",
            "reason": cut_info.get("reason") or "no_cut",
            "created": False,
            "reused": False,
            "cut_id": None,
            "execute_requested": bool(execute),
            "executed": False,
            "degraded": False,
            "plan_only": not execute,
            "reasons": [],
        }
    ensure_delivery_schema(database)
    episode_id = ctx["episode"]["id"]
    existing = _existing_assemble_artifact(
        database, episode_id, str(cut_id), int(cut_version or 1), bool(execute)
    )
    if existing is not None:
        doc = _assemble_doc_from_artifact(existing, reused=True)
        if doc.get("status") == "degraded":
            # A prior degraded attempt is reused for idempotency but keeps its
            # structured reasons; strict callers still see the conflict.
            if (cut_info.get("cut") or {}).get("status") != "frozen":
                doc["strict_failure"] = {
                    "code": "cut_not_frozen",
                    "status": 409,
                    "details": {
                        "cut_id": cut_id,
                        "cut_status": (cut_info.get("cut") or {}).get("status"),
                    },
                }
        return doc
    try:
        from ..delivery.assemble import create_assemble_plan
        from ..delivery.models import AssembleRequest

        body = AssembleRequest(
            cut_id=str(cut_id),
            execute=bool(execute),
            strict=False,
            priority=int(priority or 0),
        )
        with database.write() as db:
            result = create_assemble_plan(
                db,
                _settings(request),
                _ep_row(ctx),
                user,
                body,
                request=request,
                request_id=_request_id(request),
                idem_key=f"produce:{production_id}:{cut_id}",
            )
    except Error as exc:
        error = _error_doc(exc)
        degradable = exc.code in ASSEMBLE_DEGRADABLE_CODES
        doc: dict[str, Any] = {
            "status": "degraded" if degradable else "failed",
            "reason": exc.code,
            "created": False,
            "reused": False,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "execute_requested": bool(execute),
            "executed": False,
            "degraded": bool(degradable),
            "plan_only": False,
            "reasons": [error],
            "error": error,
            "warnings": [],
        }
        if degradable:
            doc["needs_human_action"] = "cut_approve_freeze"
        doc["strict_failure"] = {
            "code": exc.code,
            "status": exc.status if exc.status in (409, 422) else 422,
            "details": dict(exc.details or {}),
        }
        if exc.code == "cut_not_frozen":
            doc["strict_failure"]["status"] = 409
        return doc
    except Exception as exc:  # noqa: BLE001
        error = _safe_error(exc)
        return {
            "status": "failed",
            "reason": "assemble_failed",
            "created": False,
            "reused": False,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "execute_requested": bool(execute),
            "executed": False,
            "degraded": False,
            "plan_only": False,
            "reasons": [{**error, "code": "assemble_failed"}],
            "error": error,
            "strict_failure": {"code": "assemble_failed", "status": 422, "details": {}},
        }
    execution = dict(result.get("execution") or {})
    executed = bool(result.get("executed"))
    reasons = list(result.get("issues") or execution.get("reasons") or [])
    degraded = bool(execute) and not executed
    if executed:
        status = "succeeded"
    elif degraded:
        status = "degraded"
    else:
        status = "succeeded"
    plan = dict(result.get("plan") or {})
    artifact = dict(result.get("artifact") or {})
    artifacts = [
        {**_artifact_summary(artifact), "kind": artifact.get("kind")},
        *[_artifact_summary(item) for item in result.get("artifacts") or []],
    ]
    doc = {
        "status": status,
        "reason": "planned" if not execute else ("executed" if executed else "execute_unavailable"),
        "created": True,
        "reused": False,
        "cut_id": result.get("cut_id"),
        "cut_version": result.get("cut_version"),
        "job_id": result.get("job_id"),
        "job_status": (result.get("job") or {}).get("status") or result.get("status"),
        "execute_requested": bool(execute),
        "executed": executed,
        "degraded": degraded,
        "plan_only": not execute,
        "reasons": reasons,
        "warnings": list(result.get("warnings") or []),
        "execution": execution,
        "media": dict(result.get("media") or {}),
        "stems": list(result.get("stems") or []),
        "expected_frames": plan.get("expected_frames"),
        "expected_duration_sec": plan.get("expected_duration_sec"),
        "plan": {
            "commands": len(plan.get("commands") or []),
            "warnings": list(plan.get("warnings") or []),
            "execute_requested": bool(plan.get("execute_requested")),
            "expected_frames": plan.get("expected_frames"),
            "expected_duration_sec": plan.get("expected_duration_sec"),
        },
        "output": dict(result.get("output") or {}),
        "artifact": _artifact_summary(artifact),
        "artifacts": artifacts,
        "events": result.get("events") or [],
    }
    if degraded:
        doc["needs_human_action"] = (
            "cut_approve_freeze"
            if (cut_info.get("cut") or {}).get("status") != "frozen"
            else "inspect_assemble_reasons"
        )
        doc["strict_failure"] = {
            "code": "assemble_preflight_failed",
            "status": 422,
            "reasons": reasons,
            "details": {"cut_id": doc["cut_id"], "reasons": reasons},
        }
    return doc


# --------------------------------------------------------------------------- subtitles


def _existing_cut_artifacts(
    database, episode_id: str, cut_id: str, cut_version: int, kinds: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    with database.connect() as db:
        from ..delivery.repo import artifact_row_to_dict, list_artifact_rows

        rows = list_artifact_rows(db, episode_id, kinds=kinds)
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = artifact_row_to_dict(row)
        if item.get("cut_id") != cut_id:
            continue
        if int(item.get("cut_version") or 0) != int(cut_version):
            continue
        kind = item.get("kind")
        if kind in found:
            continue
        path = item.get("path")
        if path and not Path(str(path)).is_file():
            continue
        found[kind] = item
    return found


def run_subtitles_stage(
    database,
    request,
    user,
    ctx: Mapping[str, Any],
    production_id: str,
    cut_info: Mapping[str, Any],
    *,
    retime: bool = True,
) -> dict[str, Any]:
    """Generate (or reuse) draft SRT/ASS through delivery's subtitles service."""

    cut_id = cut_info.get("cut_id")
    cut_version = int((cut_info.get("cut") or {}).get("version") or 1)
    if not cut_id:
        return {
            "status": "skipped",
            "reason": cut_info.get("reason") or "no_cut",
            "created": False,
            "reused": False,
            "cut_id": None,
            "reasons": [],
        }
    ensure_delivery_schema(database)
    episode_id = ctx["episode"]["id"]
    existing = _existing_cut_artifacts(database, episode_id, str(cut_id), cut_version, ("srt", "ass"))
    if "srt" in existing and "ass" in existing:
        meta = dict(existing["srt"].get("metadata") or {})
        return {
            "status": "succeeded",
            "reason": "reused_existing_artifacts",
            "created": False,
            "reused": True,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "version": existing["srt"].get("version"),
            "count": meta.get("count"),
            "warnings": [],
            "alignment": meta.get("alignment"),
            "whisper": meta.get("whisper"),
            "retime": meta.get("retime"),
            "srt": _artifact_summary(existing["srt"]),
            "ass": _artifact_summary(existing["ass"]),
            "artifacts": [
                _artifact_summary(existing["srt"]),
                _artifact_summary(existing["ass"]),
            ],
        }
    try:
        from ..delivery.models import SubtitlesRequest
        from ..delivery.repo import fetch_cut_row
        from ..delivery.subtitles import generate_subtitles

        body = SubtitlesRequest(cut_id=str(cut_id), retime=bool(retime))
        with database.write() as db:
            cut_row = fetch_cut_row(db, str(cut_id), user)
            result = generate_subtitles(
                db,
                _settings(request),
                _ep_row(ctx),
                cut_row,
                user,
                body,
                request=request,
                record_event=True,
            )
    except Error as exc:
        error = _error_doc(exc)
        skipped = exc.code == "no_script_lines"
        doc = {
            "status": "skipped" if skipped else "failed",
            "reason": exc.code,
            "created": False,
            "reused": False,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "reasons": [error],
            "error": error,
        }
        doc["strict_failure"] = {
            "code": exc.code,
            "status": exc.status if exc.status in (409, 422) else 422,
            "details": dict(exc.details or {}),
        }
        return doc
    except Exception as exc:  # noqa: BLE001
        error = _safe_error(exc)
        return {
            "status": "failed",
            "reason": "subtitles_failed",
            "created": False,
            "reused": False,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "reasons": [{**error, "code": "subtitles_failed"}],
            "error": error,
            "strict_failure": {"code": "subtitles_failed", "status": 422, "details": {}},
        }
    srt = dict(result.get("srt") or {})
    ass = dict(result.get("ass") or {})
    srt_summary = _artifact_summary(
        {
            **srt,
            "kind": "srt",
            "cut_id": result.get("cut_id") or cut_id,
            "cut_version": result.get("cut_version") or cut_version,
        }
    )
    ass_summary = _artifact_summary(
        {
            **ass,
            "kind": "ass",
            "cut_id": result.get("cut_id") or cut_id,
            "cut_version": result.get("cut_version") or cut_version,
        }
    )
    return {
        "status": "succeeded",
        "reason": "generated",
        "created": True,
        "reused": False,
        "cut_id": result.get("cut_id") or cut_id,
        "cut_version": result.get("cut_version") or cut_version,
        "version": result.get("version"),
        "count": result.get("count"),
        "warnings": list(result.get("warnings") or []),
        "alignment": result.get("alignment"),
        "whisper": result.get("whisper"),
        "line_wrap": result.get("line_wrap"),
        "gloss_count": result.get("gloss_count"),
        "language": result.get("language"),
        "retime": result.get("retime"),
        "fps": result.get("fps"),
        "total_duration_sec": result.get("total_duration_sec"),
        "burn_in": result.get("burn_in"),
        "srt": srt_summary,
        "ass": ass_summary,
        "artifacts": [srt_summary, ass_summary],
    }


# --------------------------------------------------------------------------- dialogue_check


def run_dialogue_stage(
    database,
    request,
    user,
    ctx: Mapping[str, Any],
    production_id: str,
    cut_info: Mapping[str, Any],
    *,
    retime: bool = True,
) -> dict[str, Any]:
    """Call delivery dialogue-check; missing transcript becomes ``unsupported``."""

    cut_id = cut_info.get("cut_id")
    cut_version = int((cut_info.get("cut") or {}).get("version") or 1)
    if not cut_id:
        return {
            "status": "skipped",
            "reason": cut_info.get("reason") or "no_cut",
            "created": False,
            "reused": False,
            "cut_id": None,
            "verdict": None,
            "reasons": [],
        }
    ensure_delivery_schema(database)
    episode_id = ctx["episode"]["id"]
    existing = _existing_cut_artifacts(
        database, episode_id, str(cut_id), cut_version, ("dialogue_check",)
    )
    if "dialogue_check" in existing:
        item = existing["dialogue_check"]
        meta = dict(item.get("metadata") or {})
        verdict = meta.get("verdict")
        status = "succeeded" if verdict == "clean" else "flagged"
        return {
            "status": status,
            "reason": "reused_existing_artifact",
            "created": False,
            "reused": True,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "version": item.get("version"),
            "verdict": verdict,
            "passed": bool(meta.get("passed")),
            "flags": list(meta.get("flags") or []),
            "flag_count": len(meta.get("flags") or []),
            "summary": meta.get("summary"),
            "timing": meta.get("timing"),
            "subtitle_alignment": meta.get("subtitle_alignment"),
            "whisper": meta.get("whisper"),
            "auto_reject": False,
            "artifact": _artifact_summary(item),
            "artifacts": [_artifact_summary(item)],
            "reasons": [],
        }
    try:
        from ..delivery.dialogue import run_dialogue_check
        from ..delivery.models import DialogueCheckRequest
        from ..delivery.repo import fetch_cut_row

        body = DialogueCheckRequest(cut_id=str(cut_id), retime=bool(retime), record=True)
        with database.write() as db:
            cut_row = fetch_cut_row(db, str(cut_id), user)
            result = run_dialogue_check(
                db,
                _settings(request),
                _ep_row(ctx),
                cut_row,
                user,
                body,
                request=request,
            )
    except Error as exc:
        error = _error_doc(exc)
        if exc.code == "transcriber_unavailable":
            return {
                "status": "unsupported",
                "reason": exc.code,
                "created": False,
                "reused": False,
                "cut_id": cut_id,
                "cut_version": cut_version,
                "verdict": "unsupported",
                "passed": False,
                "flagged": True,
                "flags": [],
                "flag_count": 0,
                "reasons": [error],
                "note": (
                    "no transcript source configured (inject app.state.transcriber/"
                    "whisper or pass a transcript); human listen-back required"
                ),
            }
        skipped = exc.code == "no_script_lines"
        doc = {
            "status": "skipped" if skipped else "failed",
            "reason": exc.code,
            "created": False,
            "reused": False,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "verdict": None,
            "flags": [],
            "flag_count": 0,
            "reasons": [error],
            "error": error,
        }
        doc["strict_failure"] = {
            "code": exc.code,
            "status": exc.status if exc.status in (409, 422) else 422,
            "details": dict(exc.details or {}),
        }
        return doc
    except Exception as exc:  # noqa: BLE001
        error = _safe_error(exc)
        return {
            "status": "failed",
            "reason": "dialogue_check_failed",
            "created": False,
            "reused": False,
            "cut_id": cut_id,
            "cut_version": cut_version,
            "verdict": None,
            "flags": [],
            "flag_count": 0,
            "reasons": [{**error, "code": "dialogue_check_failed"}],
            "error": error,
            "strict_failure": {"code": "dialogue_check_failed", "status": 422, "details": {}},
        }
    verdict = result.get("verdict")
    flags = list(result.get("flags") or [])
    artifact = dict(result.get("artifact") or {})
    artifact_summary = (
        _artifact_summary(
            {
                **artifact,
                "kind": "dialogue_check",
                "cut_id": result.get("cut_id") or cut_id,
                "cut_version": result.get("cut_version") or cut_version,
            }
        )
        if artifact
        else None
    )
    return {
        "status": "succeeded" if verdict == "clean" else "flagged",
        "reason": "checked",
        "created": True,
        "reused": False,
        "cut_id": result.get("cut_id") or cut_id,
        "cut_version": result.get("cut_version") or cut_version,
        "version": result.get("version"),
        "verdict": verdict,
        "passed": bool(result.get("passed")),
        "flagged": bool(flags),
        "flags": flags,
        "flag_count": len(flags),
        "suggested_clips": list(result.get("suggested_clips") or []),
        "summary": result.get("summary"),
        "timing": result.get("timing"),
        "subtitle_alignment": result.get("subtitle_alignment"),
        "whisper": result.get("whisper"),
        "auto_reject": False,
        "rejection_reason": result.get("rejection_reason"),
        "artifact": artifact_summary,
        "artifacts": [artifact_summary] if artifact_summary else [],
        "reasons": [],
    }


__all__ = [
    "ensure_delivery_schema",
    "run_assemble_stage",
    "run_cut_draft_stage",
    "run_dialogue_stage",
    "run_subtitles_stage",
]
