"""One-click episode production orchestration (MVP).

Stages (recorded in ``production_stage``):

1. ``validate`` – episode/series existence, ``expected_script_version``
   optimistic check, current script presence and rule validation.
2. ``prompt_tasks`` – idempotently ensure one ``video`` prompt work order per
   shot (``source=h3-prompt-writing``, skill version from the rule set, nonce /
   signature stay NULL until core ``POST /prompt-tasks/{id}/claim``).
3. ``renders`` – for shots whose latest submitted prompt for the current script
   version passes Q0, submit a mock ``video`` render through the generation
   service (or reuse an existing non-stale render for the same prompt).  In the
   default mock engine mode queued mock jobs are drained synchronously so the
   MVP flow produces real render rows/sidecars without GPU or network.
4. ``reviews`` – record the Q0 auto review for each submitted prompt and open
   the pending Q2 review for each succeeded render.

Deliberately **not** executed (reported in ``result.not_implemented``):
prompt writing/claiming, Q1/Q1a probes, VLM shadow pre-review, cut editing,
assemble, subtitles, dialogue check, Q3 final review and delivery.

``dry_run=true`` runs the same validation and builds a plan/counts without
writing prompt tasks, render jobs, reviews, a production job or events.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

from ..core import events
from ..core.errors import Error
from ..generation.schemas import ShotRenderRequest
from ..pipeline import repository as pipeline_repo
from ..pipeline.models import Storyboard
from ..pipeline.prompt_tasks import (
    build_work_order,
    find_active_task,
    insert_prompt_task,
)
from ..pipeline.rules import get_ruleset, validate_storyboard
from ..pipeline.service import build_validation_context
from ..reviews import migrations as review_migrations
from ..reviews import q0 as q0_module
from ..reviews import repository as review_repository
from . import migrations

STAGE_NAMES = ("validate", "prompt_tasks", "renders", "reviews")
PROMPT_TYPE = "video"
NOT_IMPLEMENTED = (
    "prompt_writing",
    "q1_video_probe",
    "q1a_audio_probe",
    "vlm_shadow_review",
    "cut_edit",
    "assemble",
    "subtitles",
    "dialogue_check",
    "q3_final_review",
    "deliver",
)
TERMINAL_JOB_STATES = ("succeeded", "failed", "parked", "cancelled")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_production_id() -> str:
    return "prod_" + uuid.uuid4().hex[:12]


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _safe_error(exc: BaseException) -> dict[str, Any]:
    return {"code": type(exc).__name__, "message": str(exc)[:400]}


# --------------------------------------------------------------------------- context


def _load_episode_series(
    db: sqlite3.Connection, user, episode_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    row = db.execute("SELECT * FROM episode WHERE id=?", (episode_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="episode", id=episode_id)
    episode = dict(row)
    series_row = db.execute(
        "SELECT * FROM series WHERE id=?", (episode["series_id"],)
    ).fetchone()
    if series_row is None:
        raise Error("not_found", 404, resource="series", id=episode["series_id"])
    series = dict(series_row)
    user.check(series["id"])
    return episode, series


def _load_and_validate(
    db: sqlite3.Connection, user, episode_id: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    episode, series = _load_episode_series(db, user, episode_id)
    current = int(episode.get("current_script_version") or 0)
    expected = payload.get("expected_script_version")
    if expected is not None and int(expected) != current:
        raise Error("stale_version", 409, current_version=current)
    if current <= 0:
        raise Error("script_missing", 409, episode_id=episode_id)
    version_row = pipeline_repo.fetch_script_version_row(db, episode_id, current)
    if version_row is None:
        raise Error("script_missing", 409, episode_id=episode_id)
    version_dict = dict(version_row)
    script = Storyboard.model_validate_json(version_dict["script_json"])
    ruleset_version = series.get("rule_set_version") or "2026-11"
    ruleset = get_ruleset(ruleset_version)
    if ruleset is None:
        raise Error("unknown_rule_set", 422, rule_set_version=ruleset_version)
    context = build_validation_context(db, series, episode, ruleset)
    problems = validate_storyboard(script, context, ruleset)
    errors = [problem for problem in problems if problem.severity == "error"]
    if errors:
        raise Error(
            "invalid_script",
            422,
            problems=[problem.model_dump(mode="json") for problem in problems],
        )
    shots = [dict(row) for row in pipeline_repo.list_shot_rows(db, episode_id)]
    validation_summary = {
        "valid": True,
        "rule_set_version": ruleset.version,
        "frame_count": context.frame_count,
        "fps": context.fps,
        "duration_seconds": round(context.frame_count / context.fps, 6),
        "problems": [problem.model_dump(mode="json") for problem in problems],
        "warnings": len(problems) - len(errors),
    }
    return {
        "episode": episode,
        "series": series,
        "script": script,
        "script_version": current,
        "script_row": version_dict,
        "ruleset": ruleset,
        "context": context,
        "shots": shots,
        "validation": validation_summary,
    }


# --------------------------------------------------------------------------- prompt tasks


def _payload_script_version(row: Mapping[str, Any]) -> int | None:
    try:
        raw = row["payload_json"]
    except (KeyError, IndexError):
        raw = None
    payload = _loads(raw, None)
    if isinstance(payload, Mapping) and isinstance(payload.get("script_version"), int):
        return payload["script_version"]
    return None


def _submitted_prompt_for_shot(
    db: sqlite3.Connection, shot_id: str, script_version: int
) -> sqlite3.Row | None:
    rows = db.execute(
        "SELECT * FROM prompt_task WHERE shot_id=? AND type=? AND status='submitted' "
        "AND prompt IS NOT NULL AND TRIM(prompt)<>'' ORDER BY rowid DESC",
        (shot_id, PROMPT_TYPE),
    ).fetchall()
    fallback: sqlite3.Row | None = None
    for row in rows:
        version = _payload_script_version(row)
        if version is None:
            fallback = fallback or row
        elif version == script_version:
            return row
    return None


def _existing_task_for_shot(
    db: sqlite3.Connection, shot_id: str, script_version: int
) -> tuple[sqlite3.Row | None, str | None]:
    active = find_active_task(db, shot_id, PROMPT_TYPE)
    if active is not None:
        return active, "active"
    submitted = _submitted_prompt_for_shot(db, shot_id, script_version)
    if submitted is not None:
        return submitted, "submitted"
    return None, None


def _plan_prompt_tasks(
    db: sqlite3.Connection, ctx: Mapping[str, Any]
) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    for shot in ctx["shots"]:
        existing, reason = _existing_task_for_shot(
            db, shot["id"], ctx["script_version"]
        )
        if existing is not None:
            plan.append(
                {
                    "shot_id": shot["id"],
                    "position": shot.get("position"),
                    "action": "existing",
                    "reason": reason,
                    "task_id": existing["id"],
                    "status": existing["status"],
                }
            )
        else:
            plan.append(
                {
                    "shot_id": shot["id"],
                    "position": shot.get("position"),
                    "action": "create",
                    "reason": None,
                    "task_id": None,
                    "status": "open",
                }
            )
    return plan


def _ensure_prompt_tasks(
    db: sqlite3.Connection,
    ctx: Mapping[str, Any],
    user,
    production_id: str,
) -> dict[str, Any]:
    script: Storyboard = ctx["script"]
    ruleset = ctx["ruleset"]
    series = ctx["series"]
    episode = ctx["episode"]
    current = int(ctx["script_version"])
    shots = ctx["shots"]
    shot_by_id = {shot["id"]: shot for shot in shots}
    segments_by_shot = {segment.shot_id: segment for segment in script.segments}
    series_dict = {
        "id": series["id"],
        "frame_count": series.get("frame_count") or ruleset.default_frame_count,
        "fps": series.get("fps") or ruleset.default_fps,
        "audio_policy": series.get("audio_policy") or "native",
    }
    episode_dict = {"id": episode["id"]}

    items: list[dict[str, Any]] = []
    created = 0
    existing = 0
    for shot in shots:
        shot_id = shot["id"]
        existing_row, reason = _existing_task_for_shot(db, shot_id, current)
        if existing_row is not None:
            existing += 1
            items.append(
                {
                    "shot_id": shot_id,
                    "task_id": existing_row["id"],
                    "status": existing_row["status"],
                    "created": False,
                    "reason": reason,
                    "script_version": current,
                }
            )
            continue
        segment = segments_by_shot.get(shot_id)
        if segment is None:
            raise Error(
                "invalid_script",
                422,
                shot_id=shot_id,
                message="missing segment",
            )
        shot_row = shot_by_id[shot_id]
        work_order, validation_spec = build_work_order(
            series=series_dict,
            episode=episode_dict,
            shot={
                "id": shot_row["id"],
                "position": shot_row.get("position"),
                "mode": shot_row.get("mode") or "I2VA",
            },
            segment=segment,
            script_version=current,
            ruleset=ruleset,
            prompt_type=PROMPT_TYPE,
        )
        task_id = pipeline_repo.new_id("pt")
        row = insert_prompt_task(
            db,
            task_id=task_id,
            shot_id=shot_id,
            prompt_type=PROMPT_TYPE,
            payload=work_order,
            validation_spec=validation_spec,
            source=work_order["rules"]["required_source"],
            skill_version=work_order["rules"]["required_skill_version"],
        )
        events.append(
            db,
            "prompt_task.opened",
            task_id,
            {
                "series_id": series["id"],
                "episode_id": episode["id"],
                "shot_id": shot_id,
                "type": PROMPT_TYPE,
                "script_version": current,
                "production_id": production_id,
            },
            series["id"],
        )
        created += 1
        items.append(
            {
                "shot_id": shot_id,
                "task_id": task_id,
                "status": row["status"],
                "created": True,
                "reason": "created",
                "script_version": current,
            }
        )
    return {
        "type": PROMPT_TYPE,
        "script_version": current,
        "count": len(items),
        "created": created,
        "existing": existing,
        "items": items,
    }


# --------------------------------------------------------------------------- production job


def _insert_job(
    db: sqlite3.Connection,
    ctx: Mapping[str, Any],
    payload: Mapping[str, Any],
    user,
    production_id: str,
    prompt_summary: Mapping[str, Any],
) -> str:
    stamp = now_iso()
    series = ctx["series"]
    episode = ctx["episode"]
    db.execute(
        """INSERT INTO production_job(
            id, episode_id, series_id, script_version, status, current_stage,
            priority, until, review, dry_run, requested_by, request_json,
            result_json, error, created_at, started_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            production_id,
            episode["id"],
            series["id"],
            int(ctx["script_version"]),
            "queued",
            "renders",
            int(payload.get("priority") or 0),
            payload.get("until"),
            payload.get("review"),
            0,
            user.agent,
            json.dumps(dict(payload), ensure_ascii=False, sort_keys=True),
            None,
            None,
            stamp,
            stamp,
            stamp,
        ),
    )
    for position, name in enumerate(STAGE_NAMES):
        db.execute(
            """INSERT INTO production_stage(
                production_id, name, position, status, details_json, updated_at
            ) VALUES (?,?,?,?,?,?)""",
            (
                production_id,
                name,
                position,
                "pending",
                json.dumps({}, ensure_ascii=False),
                stamp,
            ),
        )
    events.append(
        db,
        "production.queued",
        production_id,
        {
            "production_id": production_id,
            "episode_id": episode["id"],
            "series_id": series["id"],
            "script_version": int(ctx["script_version"]),
            "until": payload.get("until"),
            "review": payload.get("review"),
            "priority": int(payload.get("priority") or 0),
            "status": "queued",
            "dry_run": False,
            "requested_by": user.agent,
            "actor": user.agent,
            "prompt_tasks": {
                "created": prompt_summary["created"],
                "existing": prompt_summary["existing"],
                "count": prompt_summary["count"],
            },
            "stages": list(STAGE_NAMES),
        },
        series["id"],
    )
    return production_id


def _set_stage(
    db: sqlite3.Connection,
    production_id: str,
    name: str,
    status: str,
    details: Mapping[str, Any],
    *,
    started_at: str | None = None,
    finished_at: str | None = None,
) -> None:
    stamp = now_iso()
    db.execute(
        """UPDATE production_stage
           SET status=?, details_json=?, started_at=COALESCE(?, started_at),
               finished_at=?, updated_at=?
           WHERE production_id=? AND name=?""",
        (
            status,
            json.dumps(dict(details), ensure_ascii=False, sort_keys=True),
            started_at,
            finished_at,
            stamp,
            production_id,
            name,
        ),
    )


def _update_stage(
    database,
    production_id: str,
    name: str,
    status: str,
    details: Mapping[str, Any],
    *,
    started_at: str | None = None,
    finished_at: str | None = None,
) -> None:
    with database.write() as db:
        _set_stage(
            db,
            production_id,
            name,
            status,
            details,
            started_at=started_at,
            finished_at=finished_at,
        )
        db.execute(
            "UPDATE production_job SET updated_at=? WHERE id=?",
            (now_iso(), production_id),
        )


# --------------------------------------------------------------------------- render / review helpers


def _q0_problems(report) -> list[str]:
    problems: list[str] = []
    for check in report.checks:
        status = getattr(getattr(check, "status", None), "value", check.status)
        if status == "fail":
            problems.append(f"{check.name}: {check.message or status}")
    return problems


def _peek_q0(database, prompt_row: Mapping[str, Any]) -> Any:
    return q0_module.run_q0_gate(database, prompt_row["id"], record=False)


def _gen_render_row(db: sqlite3.Connection, render_id: str) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM gen_render WHERE id=?", (render_id,)).fetchone()
    return dict(row) if row is not None else None


def _latest_reusable_render(
    db: sqlite3.Connection, shot_id: str, prompt: str
) -> dict[str, Any] | None:
    row = db.execute(
        "SELECT * FROM gen_render WHERE shot_id=? AND type=? AND stale=0 "
        "ORDER BY rowid DESC LIMIT 1",
        (shot_id, PROMPT_TYPE),
    ).fetchone()
    if row is None:
        return None
    render = dict(row)
    if render.get("prompt") != prompt:
        return None
    if render.get("status") not in ("queued", "running", "succeeded"):
        return None
    return render


def _job_state(db: sqlite3.Connection, job_id: str) -> str | None:
    row = db.execute("SELECT state FROM gen_job WHERE id=?", (job_id,)).fetchone()
    return row["state"] if row is not None else None


def _all_terminal(db: sqlite3.Connection, job_ids: set[str]) -> bool:
    if not job_ids:
        return True
    placeholders = ",".join("?" for _ in job_ids)
    rows = db.execute(
        f"SELECT id, state FROM gen_job WHERE id IN ({placeholders})",
        tuple(job_ids),
    ).fetchall()
    states = {row["id"]: row["state"] for row in rows}
    return all(states.get(job_id) in TERMINAL_JOB_STATES for job_id in job_ids)


def _render_stage_status(details: dict[str, Any], shot_count: int) -> str:
    shots = details["shots"]
    if details.get("submitted", 0) == 0 and details.get("reused", 0) == 0:
        if shot_count and details.get("q0_blocked", 0) == shot_count:
            return "blocked"
        if shot_count and details.get("awaiting_prompt", 0) == shot_count:
            return "awaiting_prompt"
        if details.get("failed", 0):
            return "failed"
        return "partial"
    if details.get("failed", 0):
        return "failed"
    if details.get("queued", 0):
        return "queued"
    if details.get("completed", 0) == shot_count:
        return "succeeded"
    if details.get("completed", 0) > 0:
        return "partial"
    return "queued" if any(
        item.get("status") in ("queued", "running") for item in shots
    ) else "partial"


def _run_render_stage(
    database,
    request,
    user,
    ctx: Mapping[str, Any],
    production_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    generation = getattr(request.app.state, "generation", None)
    service = getattr(generation, "service", None)
    shots = ctx["shots"]
    details: dict[str, Any] = {
        "status": "pending",
        "engine": getattr(request.app.state, "production_render_engine", "mock") or "mock",
        "auto_executed": False,
        "submitted": 0,
        "reused": 0,
        "completed": 0,
        "failed": 0,
        "queued": 0,
        "awaiting_prompt": 0,
        "q0_blocked": 0,
        "shots": [],
    }
    if service is None:
        details["status"] = "skipped"
        details["reason"] = "generation_runtime_unavailable"
        details["shots"] = [
            {"shot_id": shot["id"], "status": "skipped"} for shot in shots
        ]
        return details
    engine = details["engine"]
    auto = getattr(request.app.state, "production_auto_execute", None)
    if auto is None:
        auto = engine == "mock"
    our_job_ids: set[str] = set()
    for shot in shots:
        shot_id = shot["id"]
        with database.connect() as db:
            prompt_row = _submitted_prompt_for_shot(
                db, shot_id, int(ctx["script_version"])
            )
        if prompt_row is None:
            details["shots"].append(
                {"shot_id": shot_id, "status": "awaiting_prompt"}
            )
            details["awaiting_prompt"] += 1
            continue
        prompt_dict = dict(prompt_row)
        report = _peek_q0(database, prompt_dict)
        if not report.passed:
            details["shots"].append(
                {
                    "shot_id": shot_id,
                    "prompt_task_id": prompt_dict["id"],
                    "status": "q0_blocked",
                    "problems": _q0_problems(report),
                }
            )
            details["q0_blocked"] += 1
            continue
        with database.connect() as db:
            existing = _latest_reusable_render(
                db, shot_id, prompt_dict["prompt"] or ""
            )
        if existing is not None:
            entry = {
                "shot_id": shot_id,
                "prompt_task_id": prompt_dict["id"],
                "job_id": existing.get("job_id"),
                "render_id": existing["id"],
                "render_version": existing.get("version"),
                "status": existing.get("status"),
                "output_path": existing.get("output_path"),
                "reused": True,
            }
            details["shots"].append(entry)
            details["reused"] += 1
            if existing.get("job_id"):
                our_job_ids.add(existing["job_id"])
            if existing.get("status") == "succeeded":
                details["completed"] += 1
            elif existing.get("status") in ("queued", "running"):
                details["queued"] += 1
            continue
        body = ShotRenderRequest(
            type=PROMPT_TYPE,
            prompt=prompt_dict["prompt"],
            engine=engine,
            frames=int(ctx["series"].get("frame_count") or 294),
            fps=float(ctx["series"].get("fps") or 24),
            priority=int(payload.get("priority") or 0),
            provider=prompt_dict.get("provider") or None,
            model=prompt_dict.get("model") or None,
            sampling={},
        )
        key = f"produce:{production_id}:{shot_id}:{prompt_dict['id']}"
        try:
            response, _status = service.submit_shot_render(
                request, user, shot_id, body, key
            )
        except Error as exc:
            details["shots"].append(
                {
                    "shot_id": shot_id,
                    "prompt_task_id": prompt_dict["id"],
                    "status": "failed",
                    "error": {"code": exc.code, "details": exc.details},
                }
            )
            details["failed"] += 1
            continue
        except Exception as exc:  # noqa: BLE001 - per-shot degradation
            details["shots"].append(
                {
                    "shot_id": shot_id,
                    "prompt_task_id": prompt_dict["id"],
                    "status": "failed",
                    "error": {"code": "render_submit_failed", **_safe_error(exc)},
                }
            )
            details["failed"] += 1
            continue
        entry = {
            "shot_id": shot_id,
            "prompt_task_id": prompt_dict["id"],
            "job_id": response.get("job_id"),
            "render_id": response.get("render_id"),
            "render_version": response.get("render_version"),
            "status": response.get("status"),
            "reused": False,
        }
        details["shots"].append(entry)
        details["submitted"] += 1
        if entry["job_id"]:
            our_job_ids.add(entry["job_id"])

    # Mock mode: execute the queued mock render jobs synchronously so the MVP
    # flow has real render rows/sidecars and can open pending reviews.
    if our_job_ids and auto and engine == "mock":
        try:
            with database.connect() as db:
                already_done = _all_terminal(db, our_job_ids)
            if not already_done:
                for _ in range(len(our_job_ids) + 5):
                    outcome = service.run_once()
                    if outcome is None:
                        break
                    with database.connect() as db:
                        if _all_terminal(db, our_job_ids):
                            break
            details["auto_executed"] = True
        except Exception as exc:  # noqa: BLE001 - report, do not fake success
            details["auto_execute_error"] = _safe_error(exc)

    # Refresh per-shot state from the durable generation tables.
    with database.connect() as db:
        for entry in details["shots"]:
            render_id = entry.get("render_id")
            if render_id:
                row = _gen_render_row(db, render_id)
                if row is not None:
                    entry["status"] = row.get("status")
                    entry["output_path"] = row.get("output_path")
                    entry["render_version"] = row.get("version")
                    entry["job_id"] = row.get("job_id") or entry.get("job_id")
            job_id = entry.get("job_id")
            if job_id:
                state = _job_state(db, job_id)
                if state:
                    entry["job_state"] = state

    counts = {"completed": 0, "queued": 0, "failed": 0}
    for entry in details["shots"]:
        status = entry.get("status")
        if status == "succeeded":
            counts["completed"] += 1
        elif status in ("queued", "running"):
            counts["queued"] += 1
        elif status == "failed":
            counts["failed"] += 1
    details.update(counts)
    # "failed" counts shots that never got a render entry too; keep only
    # render-level failures for the stage decision unless nothing else ran.
    details["failed"] = max(
        details.get("failed", 0),
        sum(1 for entry in details["shots"] if entry.get("status") == "failed"),
    )
    details["status"] = _render_stage_status(details, len(shots))
    return details


def _ensure_q0_review(database, prompt_row: Mapping[str, Any]) -> dict[str, Any]:
    prompt_id = prompt_row["id"]
    version = int(prompt_row.get("expected_version") or 1)
    with database.connect() as db:
        existing = db.execute(
            """SELECT * FROM review
               WHERE subject_type='prompt' AND subject_id=? AND gate='Q0'
                 AND expected_version=?
               ORDER BY rowid DESC LIMIT 1""",
            (prompt_id, version),
        ).fetchone()
    if existing is not None:
        return {
            "gate": "Q0",
            "subject_type": "prompt",
            "subject_id": prompt_id,
            "expected_version": version,
            "review_id": existing["id"],
            "status": existing["status"],
            "verdict": existing["verdict"],
            "blocked": existing["verdict"] != "pass",
            "created": False,
        }
    report = q0_module.run_q0_gate(database, prompt_id, record=True)
    return {
        "gate": "Q0",
        "subject_type": "prompt",
        "subject_id": prompt_id,
        "expected_version": version,
        "review_id": report.review_id,
        "status": "decided",
        "verdict": str(report.verdict),
        "blocked": bool(report.blocked),
        "problems": _q0_problems(report),
        "created": True,
    }


def _ensure_q2_pending(
    database, render_row: Mapping[str, Any], production_id: str
) -> dict[str, Any]:
    render_id = render_row["id"]
    version = int(render_row.get("version") or 1)
    with database.connect() as db:
        existing = db.execute(
            """SELECT * FROM review
               WHERE subject_type='render' AND subject_id=? AND gate='Q2'
                 AND status='pending' AND expected_version=?
               ORDER BY rowid DESC LIMIT 1""",
            (render_id, version),
        ).fetchone()
    if existing is not None:
        return {
            "gate": "Q2",
            "subject_type": "render",
            "subject_id": render_id,
            "expected_version": version,
            "review_id": existing["id"],
            "status": existing["status"],
            "created": False,
        }
    with database.write() as db:
        record = review_repository.open_review(
            db,
            "render",
            render_id,
            "Q2",
            expected_version=version,
            evidence={
                "production_id": production_id,
                "render_id": render_id,
                "render_version": version,
                "source": "produce",
            },
            notes="Opened by one-click produce after mock render succeeded.",
        )
    return {
        "gate": "Q2",
        "subject_type": "render",
        "subject_id": render_id,
        "expected_version": version,
        "review_id": record.id,
        "status": "pending",
        "created": True,
    }


def _run_review_stage(
    database,
    ctx: Mapping[str, Any],
    production_id: str,
    render_summary: Mapping[str, Any],
) -> dict[str, Any]:
    review_migrations.ensure_schema(database)
    render_by_shot = {
        item.get("shot_id"): item for item in render_summary.get("shots", [])
    }
    details: dict[str, Any] = {
        "status": "pending",
        "q0": {"created": 0, "existing": 0},
        "q2": {"created": 0, "existing": 0, "pending": 0},
        "shots": [],
    }
    for shot in ctx["shots"]:
        shot_id = shot["id"]
        item: dict[str, Any] = {"shot_id": shot_id}
        with database.connect() as db:
            prompt_row = _submitted_prompt_for_shot(
                db, shot_id, int(ctx["script_version"])
            )
        if prompt_row is not None:
            q0_info = _ensure_q0_review(database, dict(prompt_row))
            item["q0"] = q0_info
            details["q0"]["created" if q0_info["created"] else "existing"] += 1
        render_entry = render_by_shot.get(shot_id) or {}
        render_id = render_entry.get("render_id")
        if render_id:
            with database.connect() as db:
                render_row = _gen_render_row(db, render_id)
            if render_row is not None and render_row.get("status") == "succeeded":
                q2_info = _ensure_q2_pending(database, render_row, production_id)
                item["q2"] = q2_info
                details["q2"]["created" if q2_info["created"] else "existing"] += 1
                details["q2"]["pending"] += 1
            else:
                item["q2"] = {
                    "status": "awaiting_render",
                    "render_id": render_id,
                    "render_status": (render_row or {}).get("status"),
                }
        else:
            item["q2"] = {
                "status": "awaiting_render"
                if prompt_row is not None
                else "awaiting_prompt"
            }
        details["shots"].append(item)

    shot_count = len(ctx["shots"])
    pending = details["q2"]["pending"]
    if shot_count and pending == shot_count:
        details["status"] = "succeeded"
    elif pending:
        details["status"] = "partial"
    elif render_summary.get("status") == "queued":
        details["status"] = "awaiting_render"
    elif render_summary.get("status") == "blocked":
        details["status"] = "blocked"
    elif any(item.get("q2", {}).get("status") == "awaiting_render" for item in details["shots"]):
        details["status"] = "awaiting_render"
    else:
        details["status"] = "awaiting_prompt"
    return details


def _compute_final_status(stage_statuses: Mapping[str, str]) -> str:
    values = [stage_statuses.get(name, "pending") for name in STAGE_NAMES]
    if "failed" in values:
        return "failed"
    if all(status == "succeeded" for status in values):
        return "succeeded"
    return "partial"


# --------------------------------------------------------------------------- serialization / API


def _stage_rows(db: sqlite3.Connection, production_id: str) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT * FROM production_stage WHERE production_id=? ORDER BY position, name",
        (production_id,),
    ).fetchall()
    stages = []
    for row in rows:
        stages.append(
            {
                "name": row["name"],
                "position": row["position"],
                "status": row["status"],
                "details": _loads(row["details_json"], {}),
                "started_at": row["started_at"],
                "finished_at": row["finished_at"],
                "updated_at": row["updated_at"],
            }
        )
    return stages


def get_production(database, user, production_id: str) -> dict[str, Any]:
    with database.connect() as db:
        row = db.execute(
            "SELECT * FROM production_job WHERE id=?", (production_id,)
        ).fetchone()
        if row is None:
            raise Error("not_found", 404, resource="production", id=production_id)
        job = dict(row)
        stages = _stage_rows(db, production_id)
    user.check(job["series_id"])
    result = _loads(job.get("result_json"), None)
    doc: dict[str, Any] = {
        "id": job["id"],
        "production_id": job["id"],
        "episode_id": job["episode_id"],
        "series_id": job["series_id"],
        "script_version": job["script_version"],
        "status": job["status"],
        "current_stage": job["current_stage"],
        "priority": job["priority"],
        "until": job["until"],
        "review": job["review"],
        "dry_run": bool(job["dry_run"]),
        "requested_by": job["requested_by"],
        "request": _loads(job.get("request_json"), {}),
        "created_at": job["created_at"],
        "started_at": job["started_at"],
        "finished_at": job["finished_at"],
        "updated_at": job["updated_at"],
        "error": job["error"],
        "stages": stages,
        "result": result,
        "events": f"/api/v1/events?episode={job['episode_id']}",
    }
    if isinstance(result, Mapping):
        for key in ("prompt_tasks", "renders", "reviews"):
            if key in result:
                doc[key] = result[key]
    return doc


def _stage_status_map(stages: list[dict[str, Any]]) -> dict[str, str]:
    return {stage["name"]: stage["status"] for stage in stages}


def _message(doc: Mapping[str, Any], created: int, existing: int) -> str:
    result = doc.get("result") or {}
    prompt_info = result.get("prompt_tasks") or {}
    render_info = result.get("renders") or {}
    review_info = result.get("reviews") or {}
    status = doc.get("status")
    if status == "succeeded":
        return (
            f"Production {doc['production_id']} completed MVP stages: "
            f"{prompt_info.get('created', created)} prompt task(s) created, "
            f"{prompt_info.get('existing', existing)} existing; "
            f"{render_info.get('completed', 0)} mock render(s) completed; "
            f"{review_info.get('q2', {}).get('pending', 0)} pending Q2 review(s) opened. "
            "Prompt writing, Q1/Q1a probes, VLM review, cut/assemble/subtitles/"
            "deliver are not implemented in this MVP."
        )
    awaiting = render_info.get("awaiting_prompt", 0)
    queued = render_info.get("queued", 0)
    return (
        f"Production {doc['production_id']} created with status {status}: "
        f"{prompt_info.get('created', created)} prompt task(s) created, "
        f"{prompt_info.get('existing', existing)} existing; "
        f"{render_info.get('submitted', 0)} render job(s) submitted, "
        f"{awaiting} shot(s) awaiting submitted prompts, {queued} render(s) queued. "
        "Remaining stages (Q0/Q2 reviews or downstream cut/assemble/subtitles/"
        "deliver) will complete once prompts/renders exist; downstream stages "
        "are not implemented in this MVP."
    )


def _dry_run(database, user, episode_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    review_migrations.ensure_schema(database)
    with database.connect() as db:
        ctx = _load_and_validate(db, user, episode_id, payload)
        prompt_plan = _plan_prompt_tasks(db, ctx)
        shots_plan: list[dict[str, Any]] = []
        for shot in ctx["shots"]:
            shot_id = shot["id"]
            prompt_row = _submitted_prompt_for_shot(
                db, shot_id, int(ctx["script_version"])
            )
            item: dict[str, Any] = {"shot_id": shot_id}
            if prompt_row is None:
                item["prompt"] = {"status": "not_submitted"}
                item["q0"] = {"status": "not_submitted"}
                item["render"] = {"status": "awaiting_prompt"}
                item["review"] = {"q2": "awaiting_prompt"}
                shots_plan.append(item)
                continue
            prompt_dict = dict(prompt_row)
            report = q0_module.run_q0_gate(database, prompt_dict["id"], record=False)
            item["prompt"] = {
                "status": "submitted",
                "task_id": prompt_dict["id"],
                "expected_version": prompt_dict.get("expected_version"),
            }
            item["q0"] = {
                "status": "pass" if report.passed else "blocked",
                "problems": _q0_problems(report),
            }
            existing = _latest_reusable_render(
                db, shot_id, prompt_dict["prompt"] or ""
            )
            if not report.passed:
                item["render"] = {"status": "q0_blocked"}
                item["review"] = {"q0": "would_record_failed", "q2": "blocked"}
            elif existing is not None:
                item["render"] = {
                    "status": "reuse",
                    "render_id": existing["id"],
                    "render_status": existing.get("status"),
                }
                item["review"] = {"q0": "existing_or_record", "q2": "after_render"}
            else:
                item["render"] = {"status": "would_submit", "engine": "mock"}
                item["review"] = {"q0": "existing_or_record", "q2": "after_render"}
            shots_plan.append(item)
    create_count = sum(1 for item in prompt_plan if item["action"] == "create")
    existing_count = len(prompt_plan) - create_count
    return {
        "status": "planned",
        "dry_run": True,
        "executed": False,
        "implemented": True,
        "episode_id": episode_id,
        "series_id": ctx["series"]["id"],
        "script_version": int(ctx["script_version"]),
        "until": payload.get("until"),
        "review": payload.get("review"),
        "priority": int(payload.get("priority") or 0),
        "job": None,
        "job_id": None,
        "production_id": None,
        "events": f"/api/v1/events?episode={episode_id}",
        "plan": {
            "validation": ctx["validation"],
            "stages": list(STAGE_NAMES),
            "prompt_tasks": {
                "type": PROMPT_TYPE,
                "script_version": int(ctx["script_version"]),
                "created": create_count,
                "existing": existing_count,
                "items": prompt_plan,
            },
            "shots": shots_plan,
            "renders": {
                "would_submit": sum(
                    1 for item in shots_plan if item["render"]["status"] == "would_submit"
                ),
                "reuse": sum(
                    1 for item in shots_plan if item["render"]["status"] == "reuse"
                ),
                "awaiting_prompt": sum(
                    1 for item in shots_plan if item["render"]["status"] == "awaiting_prompt"
                ),
                "q0_blocked": sum(
                    1 for item in shots_plan if item["render"]["status"] == "q0_blocked"
                ),
            },
            "reviews": {
                "q0": "would record one auto Q0 review per submitted prompt",
                "q2": "would open pending Q2 reviews after renders succeed",
            },
            "not_implemented": list(NOT_IMPLEMENTED),
        },
        "message": (
            f"Dry run: validation passed; {create_count} prompt task(s) would be "
            f"created, {existing_count} already exist; "
            f"{sum(1 for item in shots_plan if item['render']['status'] == 'would_submit')} "
            "render job(s) would be submitted. No prompt tasks, production jobs, "
            "render jobs, reviews or events were written."
        ),
    }


def produce(
    database,
    request,
    user,
    episode_id: str,
    payload: Mapping[str, Any],
) -> tuple[dict[str, Any], int]:
    """Run the one-click production request; returns (response_doc, status)."""
    if payload.get("dry_run"):
        return _dry_run(database, user, episode_id, payload), 200

    started_stamp = now_iso()
    # Phase 1: validate + prompt tasks + production job in one write tx.
    with database.write() as db:
        ctx = _load_and_validate(db, user, episode_id, payload)
        production_id = new_production_id()
        prompt_summary = _ensure_prompt_tasks(db, ctx, user, production_id)
        _insert_job(db, ctx, payload, user, production_id, prompt_summary)
        validate_details = {
            **ctx["validation"],
            "script_version": int(ctx["script_version"]),
        }
        _set_stage(
            db,
            production_id,
            "validate",
            "succeeded",
            validate_details,
            started_at=started_stamp,
            finished_at=now_iso(),
        )
        _set_stage(
            db,
            production_id,
            "prompt_tasks",
            "succeeded",
            prompt_summary,
            started_at=started_stamp,
            finished_at=now_iso(),
        )

    until = payload.get("until")
    stage_statuses: dict[str, str] = {
        "validate": "succeeded",
        "prompt_tasks": "succeeded",
    }
    # Phase 2: renders.
    if until in ("validate", "prompts", "prompt_tasks"):
        render_summary: dict[str, Any] = {
            "status": "skipped",
            "reason": f"until={until}",
            "shots": [
                {"shot_id": shot["id"], "status": "skipped"}
                for shot in ctx["shots"]
            ],
        }
        _update_stage(
            database,
            production_id,
            "renders",
            "skipped",
            render_summary,
            started_at=started_stamp,
            finished_at=now_iso(),
        )
    else:
        render_started = now_iso()
        try:
            render_summary = _run_render_stage(
                database, request, user, ctx, production_id, payload
            )
        except Exception as exc:  # noqa: BLE001 - never leave a fake success
            render_summary = {
                "status": "failed",
                "error": _safe_error(exc),
                "shots": [
                    {"shot_id": shot["id"], "status": "failed"}
                    for shot in ctx["shots"]
                ],
            }
        _update_stage(
            database,
            production_id,
            "renders",
            render_summary["status"],
            render_summary,
            started_at=render_started,
            finished_at=now_iso(),
        )
    stage_statuses["renders"] = render_summary["status"]

    # Phase 3: reviews.
    if until == "renders":
        review_summary: dict[str, Any] = {
            "status": "skipped",
            "reason": "until=renders",
            "shots": [],
        }
        _update_stage(
            database,
            production_id,
            "reviews",
            "skipped",
            review_summary,
            started_at=started_stamp,
            finished_at=now_iso(),
        )
    elif render_summary.get("status") == "skipped":
        review_summary = {
            "status": "skipped",
            "reason": render_summary.get("reason", "renders skipped"),
            "shots": [],
        }
        _update_stage(
            database,
            production_id,
            "reviews",
            "skipped",
            review_summary,
            started_at=started_stamp,
            finished_at=now_iso(),
        )
    else:
        review_started = now_iso()
        try:
            review_summary = _run_review_stage(
                database, ctx, production_id, render_summary
            )
        except Exception as exc:  # noqa: BLE001
            review_summary = {
                "status": "failed",
                "error": _safe_error(exc),
                "shots": [],
            }
        _update_stage(
            database,
            production_id,
            "reviews",
            review_summary["status"],
            review_summary,
            started_at=review_started,
            finished_at=now_iso(),
        )
    stage_statuses["reviews"] = review_summary["status"]

    final_status = _compute_final_status(stage_statuses)
    result_doc = {
        "prompt_tasks": prompt_summary,
        "renders": render_summary,
        "reviews": review_summary,
        "stages": stage_statuses,
        "not_implemented": list(NOT_IMPLEMENTED),
    }
    finished_stamp = now_iso()
    with database.write() as db:
        db.execute(
            """UPDATE production_job
               SET status=?, current_stage=?, result_json=?, finished_at=?, updated_at=?
               WHERE id=?""",
            (
                final_status,
                "reviews" if stage_statuses.get("reviews") != "skipped" else "renders",
                json.dumps(result_doc, ensure_ascii=False, sort_keys=True),
                finished_stamp,
                finished_stamp,
                production_id,
            ),
        )
        events.append(
            db,
            "production.stage_changed",
            production_id,
            {
                "production_id": production_id,
                "episode_id": ctx["episode"]["id"],
                "series_id": ctx["series"]["id"],
                "status": final_status,
                "stages": stage_statuses,
                "actor": user.agent,
            },
            ctx["series"]["id"],
        )

    doc = get_production(database, user, production_id)
    doc.update(
        {
            "executed": True,
            "implemented": True,
            "dry_run": False,
            "job": production_id,
            "job_id": production_id,
            "production_id": production_id,
            "message": _message(
                doc, prompt_summary["created"], prompt_summary["existing"]
            ),
        }
    )
    return doc, 202


__all__ = [
    "NOT_IMPLEMENTED",
    "STAGE_NAMES",
    "get_production",
    "produce",
]
