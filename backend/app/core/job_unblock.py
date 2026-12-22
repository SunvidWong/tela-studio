"""Admin-only force-unblock of stale jobs that block resource deletion.

Artifact and render deletion always refuse while an active production job,
generation job or core job references the resource.  A job that is stuck in
``queued``/``running`` (production) or ``parked``/``queued``/``running``
(gen_job) could therefore make the resource undeletable even for an admin.

This helper is only invoked by the explicit admin ``force_unblock=true``
deletion path (with a recorded reason).  It cancels the *specific* active jobs
that were reported as references, plus pending stages of a cancelled
production job, and writes the reason into the job row so the intervention is
auditable.  It never touches jobs that do not reference the resource.

``gen_job`` documents are rewritten through the real ``jobs.models.Job``
dataclass (``Job.from_dict`` / ``Job.evolve`` / ``Job.to_dict``) so only fields
defined by the job model are written, ``data_json.version`` stays in sync with
the ``gen_job.version`` column, and ``finished_at`` remains an epoch float.
The core ``job`` mirror row, render status and event log are updated alongside.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from ..jobs.models import InvalidTransition, Job, JobState
from . import events as core_events

JOB_TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled"})
PRODUCTION_TERMINAL_STATES = frozenset(
    {
        "succeeded",
        "partial",
        "failed",
        "awaiting_human_review",
        "completed",
        "cancelled",
        "parked",
    }
)
STAGE_TERMINAL_STATES = frozenset(
    {"succeeded", "failed", "skipped", "completed", "cancelled"}
)
MAX_REASON_CHARS = 240
MAX_ERROR_CHARS = 500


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


def _clean_reason(reason: str | None) -> str:
    text = " ".join(str(reason or "").split())
    return text[:MAX_REASON_CHARS]


def _combine_error(previous: Any, reason: str) -> str:
    previous_text = str(previous).strip() if previous is not None else ""
    if not previous_text:
        return reason[:MAX_ERROR_CHARS]
    if reason in previous_text:
        return previous_text[:MAX_ERROR_CHARS]
    return f"{previous_text} | {reason}"[:MAX_ERROR_CHARS]


def _iso_ts(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M:%S")


def _payload_of(job: Job) -> Mapping[str, Any]:
    payload = job.payload
    return payload if isinstance(payload, Mapping) else {}


def _job_target(job: Job) -> str:
    payload = _payload_of(job)
    return str(
        payload.get("target")
        or payload.get("shot_id")
        or payload.get("render_id")
        or ""
    )


def _job_series(job: Job) -> str | None:
    value = _payload_of(job).get("series_id")
    return str(value) if isinstance(value, str) and value else None


def _job_render_id(job: Job) -> str | None:
    value = _payload_of(job).get("render_id")
    return str(value) if isinstance(value, str) and value else None


def _mirror_core_job(
    db,
    job: Job,
    job_columns: set[str],
    *,
    source: str | None = None,
) -> dict[str, Any] | None:
    """Update an existing core ``job`` mirror row; return an audit entry."""

    if not job_columns or "status" not in job_columns:
        return None
    row = db.execute(
        "SELECT status FROM job WHERE id=?", (job.id,)
    ).fetchone()
    if row is None:
        return None
    previous = str(row["status"] or "")
    if previous in JOB_TERMINAL_STATES:
        return None
    values = {
        "series_id": _job_series(job),
        "type": job.kind,
        "target": _job_target(job),
        "priority": job.priority,
        "status": job.state.value,
        "lease_token": job.lease_token,
        "lease_expires_at": job.lease_expires_at,
        "heartbeat_at": job.heartbeat_at,
        "retry_count": job.consecutive_failures,
        "idempotency_key": job.idempotency_key,
        "error": (job.last_error or "")[:MAX_ERROR_CHARS] or None,
        "started_at": _iso_ts(job.started_at),
        "finished_at": _iso_ts(job.finished_at),
    }
    assignments: list[str] = []
    params: list[Any] = []
    for column, value in values.items():
        if column in job_columns:
            assignments.append(f"{column}=?")
            params.append(value)
    if not assignments:
        return None
    params.append(job.id)
    db.execute(
        f"UPDATE job SET {', '.join(assignments)} WHERE id=?", params
    )
    entry: dict[str, Any] = {
        "type": "job",
        "id": job.id,
        "previous_status": previous,
        "status": "cancelled",
    }
    if source:
        entry["source"] = source
    return entry


def _sync_render_cancelled(
    db, job: Job, *, finished_iso: str | None, error: str
) -> None:
    render_id = _job_render_id(job)
    if not render_id:
        return
    gen_columns = _table_columns(db, "gen_render")
    if gen_columns and "status" in gen_columns:
        row = db.execute(
            "SELECT status"
            + (", deleted_at" if "deleted_at" in gen_columns else "")
            + " FROM gen_render WHERE id=?",
            (render_id,),
        ).fetchone()
        deleted = bool(
            row is not None
            and "deleted_at" in gen_columns
            and row["deleted_at"] is not None
        )
        if row is not None and not deleted:
            assignments = ["status='cancelled'"]
            params: list[Any] = []
            if "error" in gen_columns:
                assignments.append("error=?")
                params.append(error[:MAX_ERROR_CHARS])
            if "updated_at" in gen_columns:
                assignments.append("updated_at=?")
                params.append(finished_iso)
            if "finished_at" in gen_columns:
                assignments.append("finished_at=?")
                params.append(finished_iso)
            params.append(render_id)
            db.execute(
                f"UPDATE gen_render SET {', '.join(assignments)} WHERE id=?",
                params,
            )
    core_columns = _table_columns(db, "render")
    if core_columns and "status" in core_columns:
        row = db.execute(
            "SELECT status"
            + (", deleted_at" if "deleted_at" in core_columns else "")
            + " FROM render WHERE id=?",
            (render_id,),
        ).fetchone()
        deleted = bool(
            row is not None
            and (
                ("deleted_at" in core_columns and row["deleted_at"] is not None)
                or str(row["status"] or "") == "deleted"
            )
        )
        if row is not None and not deleted:
            db.execute(
                "UPDATE render SET status='cancelled' WHERE id=?",
                (render_id,),
            )


def _emit_cancelled_event(db, job: Job, previous: str, error: str) -> None:
    core_events.append(
        db,
        "job.failed",
        job.id,
        {
            "kind": job.kind,
            "render_id": _job_render_id(job),
            "shot_id": _payload_of(job).get("shot_id"),
            "engine": _payload_of(job).get("engine"),
            "render_type": _payload_of(job).get("type"),
            "is_redo": job.is_redo,
            "state": job.state.value,
            "previous_state": previous,
            "attempts": job.attempts,
            "error": error[:MAX_ERROR_CHARS],
            "cancelled": True,
        },
        _job_series(job),
    )


def unblock_active_jobs(
    db,
    active_jobs: list[dict[str, Any]],
    *,
    reason: str | None,
    actor: str,
    stamp: str,
) -> list[dict[str, Any]]:
    """Cancel the given active job references; return an audit list."""

    clean_reason = _clean_reason(reason)
    error_text = f"force_unblocked_by_{actor}: {clean_reason}"[:MAX_ERROR_CHARS]
    finished_ts = time.time()
    finished_iso = _iso_ts(finished_ts)
    results: list[dict[str, Any]] = []

    production_ids = {
        str(ref.get("id"))
        for ref in active_jobs
        if ref.get("type") == "production_job" and ref.get("id")
    }
    stage_targets: set[tuple[str, str]] = set()
    for ref in active_jobs:
        if ref.get("type") != "production_stage":
            continue
        production_id = str(ref.get("production_id") or "")
        name = str(ref.get("name") or "")
        if production_id and name:
            stage_targets.add((production_id, name))
    if production_ids and _table_exists(db, "production_stage"):
        columns = _table_columns(db, "production_stage")
        status_col = "status" if "status" in columns else None
        for production_id in sorted(production_ids):
            if status_col is None:
                break
            rows = db.execute(
                "SELECT name, status FROM production_stage WHERE production_id=?",
                (production_id,),
            ).fetchall()
            for row in rows:
                if str(row["status"] or "") not in STAGE_TERMINAL_STATES:
                    stage_targets.add((production_id, str(row["name"])))

    stage_columns = _table_columns(db, "production_stage")
    if stage_targets and "status" in stage_columns:
        for production_id, name in sorted(stage_targets):
            row = db.execute(
                "SELECT status FROM production_stage WHERE production_id=? AND name=?",
                (production_id, name),
            ).fetchone()
            if row is None:
                continue
            previous = str(row["status"] or "")
            if previous in STAGE_TERMINAL_STATES:
                continue
            assignments = ["status='cancelled'", "updated_at=?"]
            params: list[Any] = [stamp]
            if "finished_at" in stage_columns:
                assignments.append("finished_at=COALESCE(finished_at, ?)")
                params.append(stamp)
            params.extend([production_id, name])
            db.execute(
                f"UPDATE production_stage SET {', '.join(assignments)} "
                "WHERE production_id=? AND name=?",
                params,
            )
            results.append(
                {
                    "type": "production_stage",
                    "id": f"{production_id}:{name}",
                    "production_id": production_id,
                    "name": name,
                    "previous_status": previous,
                    "status": "cancelled",
                }
            )

    production_columns = _table_columns(db, "production_job")
    if production_ids and "status" in production_columns:
        for production_id in sorted(production_ids):
            row = db.execute(
                "SELECT status, current_stage"
                + (", error" if "error" in production_columns else "")
                + " FROM production_job WHERE id=?",
                (production_id,),
            ).fetchone()
            if row is None:
                continue
            previous = str(row["status"] or "")
            if previous in PRODUCTION_TERMINAL_STATES:
                continue
            assignments = ["status='cancelled'", "updated_at=?"]
            params: list[Any] = [stamp]
            if "finished_at" in production_columns:
                assignments.append("finished_at=COALESCE(finished_at, ?)")
                params.append(stamp)
            if "error" in production_columns:
                previous_error = row["error"] if "error" in row.keys() else None
                assignments.append("error=?")
                params.append(_combine_error(previous_error, error_text))
            params.append(production_id)
            db.execute(
                f"UPDATE production_job SET {', '.join(assignments)} WHERE id=?",
                params,
            )
            results.append(
                {
                    "type": "production_job",
                    "id": production_id,
                    "previous_status": previous,
                    "status": "cancelled",
                    "current_stage": row["current_stage"],
                }
            )

    core_job_ids = {
        str(ref.get("id"))
        for ref in active_jobs
        if ref.get("type") == "job" and ref.get("id")
    }
    gen_job_ids = {
        str(ref.get("id"))
        for ref in active_jobs
        if ref.get("type") == "gen_job" and ref.get("id")
    }
    job_columns = _table_columns(db, "job")
    gen_columns = _table_columns(db, "gen_job")
    handled_job_ids: set[str] = set()

    if gen_job_ids and "state" in gen_columns:
        for job_id in sorted(gen_job_ids):
            row = db.execute(
                "SELECT state, version, data_json FROM gen_job WHERE id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                continue
            previous = str(row["state"] or "")
            if previous in JOB_TERMINAL_STATES:
                continue
            try:
                document = json.loads(row["data_json"] or "{}")
            except (TypeError, ValueError):
                document = {}
            if not isinstance(document, dict):
                document = {}
            document.setdefault("id", job_id)
            try:
                job = Job.from_dict(document)
            except (TypeError, ValueError) as exc:
                results.append(
                    {
                        "type": "gen_job",
                        "id": job_id,
                        "previous_status": previous,
                        "status": "skipped",
                        "reason": f"invalid_job_document:{type(exc).__name__}",
                    }
                )
                continue
            if job.state.value in JOB_TERMINAL_STATES:
                continue
            new_error = _combine_error(job.last_error, error_text)
            try:
                evolved = job.evolve(
                    state=JobState.CANCELLED,
                    cancel_requested=True,
                    last_error=new_error,
                    finished_at=finished_ts,
                    lease_token=None,
                    lease_expires_at=None,
                    worker_id=None,
                )
            except InvalidTransition:
                continue
            column_version = int(row["version"] or 0)
            if column_version >= evolved.version:
                evolved = replace(evolved, version=column_version + 1)
            db.execute(
                "UPDATE gen_job SET state=?, version=?, data_json=? WHERE id=?",
                (
                    evolved.state.value,
                    evolved.version,
                    json.dumps(evolved.to_dict(), ensure_ascii=False),
                    job_id,
                ),
            )
            handled_job_ids.add(job_id)
            results.append(
                {
                    "type": "gen_job",
                    "id": job_id,
                    "previous_status": previous,
                    "status": evolved.state.value,
                    "version": evolved.version,
                    "cancel_requested": True,
                }
            )
            mirror = _mirror_core_job(
                db, evolved, job_columns, source="gen_job_mirror"
            )
            if mirror is not None:
                results.append(mirror)
            _sync_render_cancelled(
                db, evolved, finished_iso=finished_iso, error=new_error
            )
            _emit_cancelled_event(db, evolved, previous, new_error)

    if (core_job_ids - handled_job_ids) and "status" in job_columns:
        for job_id in sorted(core_job_ids - handled_job_ids):
            row = db.execute(
                "SELECT status"
                + (", error" if "error" in job_columns else "")
                + " FROM job WHERE id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                continue
            previous = str(row["status"] or "")
            if previous in JOB_TERMINAL_STATES:
                continue
            previous_error = row["error"] if "error" in row.keys() else None
            assignments = ["status='cancelled'"]
            params: list[Any] = []
            if "finished_at" in job_columns:
                assignments.append("finished_at=?")
                params.append(finished_iso)
            if "error" in job_columns:
                assignments.append("error=?")
                params.append(_combine_error(previous_error, error_text))
            params.append(job_id)
            db.execute(
                f"UPDATE job SET {', '.join(assignments)} WHERE id=?", params
            )
            results.append(
                {
                    "type": "job",
                    "id": job_id,
                    "previous_status": previous,
                    "status": "cancelled",
                }
            )

    results.sort(key=lambda item: (str(item["type"]), str(item["id"])))
    return results
