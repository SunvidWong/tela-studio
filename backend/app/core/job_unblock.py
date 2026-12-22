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
"""

from __future__ import annotations

import json
from typing import Any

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
                "SELECT status, current_stage FROM production_job WHERE id=?",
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
                assignments.append("error=COALESCE(error, ?)")
                params.append(error_text)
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
    if (core_job_ids or gen_job_ids) and "status" in job_columns:
        mirror_ids = sorted(core_job_ids | gen_job_ids)
        for job_id in mirror_ids:
            row = db.execute(
                "SELECT status FROM job WHERE id=?", (job_id,)
            ).fetchone()
            if row is None:
                continue
            previous = str(row["status"] or "")
            if previous in JOB_TERMINAL_STATES:
                continue
            assignments = ["status='cancelled'"]
            params: list[Any] = []
            if "finished_at" in job_columns:
                assignments.append("finished_at=COALESCE(finished_at, ?)")
                params.append(stamp)
            if "error" in job_columns:
                assignments.append("error=COALESCE(error, ?)")
                params.append(error_text)
            params.append(job_id)
            db.execute(
                f"UPDATE job SET {', '.join(assignments)} WHERE id=?", params
            )
            if job_id in core_job_ids:
                results.append(
                    {
                        "type": "job",
                        "id": job_id,
                        "previous_status": previous,
                        "status": "cancelled",
                    }
                )

    gen_columns = _table_columns(db, "gen_job")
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
            document["state"] = "cancelled"
            document["cancel_requested"] = True
            document["last_error"] = error_text
            document["updated_at"] = stamp
            version = int(row["version"] or 0) + 1 if "version" in gen_columns else 1
            if "version" in gen_columns:
                db.execute(
                    "UPDATE gen_job SET state='cancelled', version=?, data_json=? WHERE id=?",
                    (version, json.dumps(document, ensure_ascii=False), job_id),
                )
            else:
                db.execute(
                    "UPDATE gen_job SET state='cancelled', data_json=? WHERE id=?",
                    (json.dumps(document, ensure_ascii=False), job_id),
                )
            results.append(
                {
                    "type": "gen_job",
                    "id": job_id,
                    "previous_status": previous,
                    "status": "cancelled",
                }
            )

    results.sort(key=lambda item: (str(item["type"]), str(item["id"])))
    return results
