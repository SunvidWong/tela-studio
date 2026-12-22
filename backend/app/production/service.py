"""One-click episode production orchestration (W4 full draft pipeline).

Stages (recorded in ``production_stage``):

1. ``validate`` – episode/series existence, ``expected_script_version``
   optimistic check, current script presence and rule validation.
2. ``prompt_tasks`` – idempotently ensure one ``video`` prompt work order per
   shot.  With ``auto_prompt=true`` the injectable :class:`PromptWriter`
   (default deterministic local writer) writes an H3 three-section prompt and
   submits it through the normal core claim/heartbeat/submit contract
   (``lease_token``, ``expected_version``, ``Idempotency-Key``,
   ``source=h3-prompt-writing``, skill version, nonce/signature).  Invalid
   drafts are retried a bounded number of times with feedback and recorded;
   with ``auto_prompt=false`` (default) the tasks simply stay open.
3. ``renders`` – for shots whose submitted prompt for the current script
   version passes Q0, submit a mock ``video`` render through the generation
   service (or reuse an existing non-stale render for the same prompt).
4. ``reviews`` – reuse/call ``app.reviews.automation`` to create or reuse the
   automatic Q0/Q1/Q1a reviews and the pending manual Q2 review for each
   succeeded render; optional ``auto_vlm_shadow=true`` attaches a shadow-only
   VLM suggestion (never changes Q2, failures recorded as notes).
5. ``cut_draft`` – create (or reuse) one draft ``episode_cut`` from the
   episode's completed non-stale renders and current tracks/audio_policy.
   Never approves or freezes the cut.
6. ``assemble`` – call delivery's assemble service for the draft/frozen cut
   (plan by default; ``assemble_execute=true`` requests real ffmpeg).  A draft
   cut or unavailable mock media degrades with structured reasons instead of
   pretending success.
7. ``subtitles`` – call delivery's subtitles service to produce draft SRT/ASS
   (retimed when a transcript provider exists; skipped/failed with reasons when
   there is no source dialogue).
8. ``dialogue_check`` – call delivery's dialogue-check; no transcript yields a
   recorded ``unsupported``/flagged result rather than an API error.

The run always stops at ``awaiting_human_review`` when the full flow reaches
the end: Q2/Q3 verdicts, cut approval/freeze and delivery remain human steps.
``until`` early-stops at any stage, ``dry_run=true`` only plans, and
``strict=true`` turns a failed/degraded downstream stage into a 409/422 error.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from ..core import events
from ..core.errors import Error
from ..generation.schemas import ShotRenderRequest
from ..pipeline import repository as pipeline_repo
from ..pipeline.models import PROMPT_FIELDS, PROMPT_TRIGGER, Storyboard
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
from . import delivery_bridge, prompt_writer, reviews_hook

STAGE_NAMES = (
    "validate",
    "prompt_tasks",
    "renders",
    "reviews",
    "cut_draft",
    "assemble",
    "subtitles",
    "dialogue_check",
)
STAGE_INDEX = {name: index for index, name in enumerate(STAGE_NAMES)}
UNTIL_TARGETS: dict[str | None, str] = {
    None: "dialogue_check",
    "validate": "validate",
    "prompt_tasks": "prompt_tasks",
    "prompts": "prompt_tasks",
    "prompt": "prompt_tasks",
    "renders": "renders",
    "reviews": "reviews",
    "cut_draft": "cut_draft",
    "cuts": "cut_draft",
    "cut": "cut_draft",
    "assemble": "assemble",
    "subtitles": "subtitles",
    "dialogue_check": "dialogue_check",
    "full": "dialogue_check",
    "all": "dialogue_check",
    "delivered": "dialogue_check",
    "awaiting_human_review": "dialogue_check",
}
PROMPT_TYPE = "video"
MAX_PROMPT_ATTEMPTS = 3
NOT_IMPLEMENTED = (
    "q2_auto_pass",
    "q3_final_review",
    "cut_approve_freeze",
    "deliver",
    "p1_sound_continuity",
)
TERMINAL_JOB_STATES = ("succeeded", "failed", "parked", "cancelled")


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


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


def _resolve_until(value: Any) -> str:
    if value is None:
        return "dialogue_check"
    key = str(value).strip()
    return UNTIL_TARGETS.get(key, "dialogue_check")


def _request_id(request) -> str | None:
    return getattr(getattr(request, "state", None), "request_id", None)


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


def _empty_prompt_summary(reason: str = "until=validate") -> dict[str, Any]:
    return {
        "type": PROMPT_TYPE,
        "script_version": None,
        "count": 0,
        "created": 0,
        "existing": 0,
        "items": [],
        "status": "skipped",
        "reason": reason,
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
    request_payload: Mapping[str, Any] | None = None,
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
    request = dict(request_payload or {})
    window_requested = bool(
        request.get("windowed")
        or request.get("window_frames") is not None
        or request.get("vram_gb") is not None
    )
    window_frames = request.get("window_frames")
    window_overlap = request.get("window_overlap_frames") or 39
    window_vram = request.get("vram_gb")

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
        window_summary: dict[str, Any] | None = None
        if window_requested and work_order.get("task_type") == PROMPT_TYPE:
            from app.pipeline.window_service import (
                plan_prompt_windows,
                windowing_summary,
            )

            window_plan = plan_prompt_windows(
                int(work_order["frame_count"]),
                beats=segment.beats,
                window_frames=window_frames,
                overlap_frames=int(window_overlap),
                vram_gb=window_vram,
                fps=float(work_order["fps"]),
                schema="h3",
            )
            if window_plan.get("windowed"):
                window_block = windowing_summary(window_plan)
                work_order["windowing"] = window_block
                validation_spec["windowing"] = {
                    "windowed": True,
                    "window_count": window_block["window_count"],
                    "window_frames": window_block["window_frames"],
                }
                window_summary = {
                    "windowed": True,
                    "window_count": window_block["window_count"],
                    "window_frames": window_block["window_frames"],
                    "overlap_frames": window_block["overlap_frames"],
                    "segment_count": len(window_block.get("segments") or []),
                    "contract_ok": (window_block.get("contract") or {}).get("ok"),
                }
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
        item = {
            "shot_id": shot_id,
            "task_id": task_id,
            "status": row["status"],
            "created": True,
            "reason": "created",
            "script_version": current,
        }
        if window_summary is not None:
            item["windowing"] = window_summary
        items.append(item)
    return {
        "type": PROMPT_TYPE,
        "script_version": current,
        "count": len(items),
        "created": created,
        "existing": existing,
        "items": items,
    }


# --------------------------------------------------------------------------- prompt writing


def _fetch_prompt_task_full(db: sqlite3.Connection, task_id: str) -> sqlite3.Row:
    row = db.execute(
        """SELECT p.*, s.episode_id AS episode_id, e.series_id AS series_id
           FROM prompt_task p
           JOIN shot s ON s.id = p.shot_id
           JOIN episode e ON e.id = s.episode_id
           WHERE p.id = ?""",
        (task_id,),
    ).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="prompt_task", id=task_id)
    return row


def _work_order(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        raw = row["payload_json"]
    except (KeyError, IndexError):
        raw = None
    payload = _loads(raw, {})
    return dict(payload) if isinstance(payload, Mapping) else {}


def _prompt_requirements(row: Mapping[str, Any]) -> dict[str, Any]:
    payload = _work_order(row)
    validation = payload.get("validation") if isinstance(payload.get("validation"), Mapping) else {}
    requirements = validation.get("requirements") if isinstance(validation.get("requirements"), Mapping) else {}
    try:
        raw_validation = row["validation_json"]
    except (KeyError, IndexError):
        raw_validation = None
    stored = _loads(raw_validation, {})
    if isinstance(stored, Mapping) and isinstance(stored.get("requirements"), Mapping):
        requirements = stored["requirements"]
    rules = payload.get("rules") if isinstance(payload.get("rules"), Mapping) else {}
    fields = requirements.get("fields") or rules.get("fields") or list(PROMPT_FIELDS)
    end_seconds = requirements.get("timeline_end_seconds") or rules.get("timeline_end_seconds")
    if not isinstance(end_seconds, (int, float)) or isinstance(end_seconds, bool) or end_seconds <= 0:
        fps = float(payload.get("fps") or 24.0)
        frames = float(payload.get("frame_count") or 294)
        end_seconds = round(frames / (fps or 24.0), 6)
    return {
        "fields": list(fields),
        "end_seconds": float(end_seconds),
        "trigger": requirements.get("trigger") or rules.get("trigger") or PROMPT_TRIGGER,
        "source": requirements.get("source") or rules.get("required_source") or "h3-prompt-writing",
        "skill_version": requirements.get("skill_version")
        or rules.get("required_skill_version")
        or row["skill_version"],
        "audio_policy": requirements.get("audio_policy")
        or rules.get("audio_policy")
        or payload.get("audio_policy")
        or "native",
        "music_instruction": requirements.get("music_instruction")
        or rules.get("music_instruction")
        or "",
        "dialogue_lines": list(requirements.get("dialogue_lines") or []),
    }


def _validate_prompt_for_task(prompt: str, row: Mapping[str, Any]) -> list[str]:
    requirements = _prompt_requirements(row)
    problems = q0_module.validate_prompt_structure(
        prompt or "",
        required_fields=tuple(requirements["fields"]),
        end_seconds=float(requirements["end_seconds"]),
    )
    text = prompt or ""
    trigger = str(requirements["trigger"] or PROMPT_TRIGGER)
    if trigger and trigger.casefold() not in text.casefold():
        problems.append(f"missing trigger word: {trigger}")
    if requirements["audio_policy"] == "native_music_off" and "no music" not in text.casefold():
        problems.append("native_music_off prompt must state no music")
    if requirements["audio_policy"] == "external_dub" and "external dub" not in text.casefold():
        problems.append("external_dub prompt must reference the external dub audio path")
    return problems


def _prompt_writer_for(request) -> Any:
    state = request.app.state
    writer = getattr(state, "production_prompt_writer", None)
    if writer is None:
        writer = getattr(state, "prompt_writer", None)
    return writer if writer is not None else prompt_writer.DeterministicPromptWriter()


def _invoke_writer(writer: Any, write_request: Mapping[str, Any]) -> Any:
    method = getattr(writer, "write_prompt", None)
    if not callable(method):
        method = getattr(writer, "write", None)
    if not callable(method) and callable(writer):
        method = writer
    if not callable(method):
        raise TypeError("prompt writer has no callable write_prompt/write method")
    return method(write_request)


def _draft_prompt_attempts(
    writer: Any,
    base_request: Mapping[str, Any],
    row: Mapping[str, Any],
) -> tuple[Any | None, list[dict[str, Any]], list[str]]:
    attempts: list[dict[str, Any]] = []
    feedback: list[str] = []
    chosen = None
    for attempt in range(1, MAX_PROMPT_ATTEMPTS + 1):
        write_request = {
            **base_request,
            "attempt": attempt,
            "feedback": list(feedback),
        }
        draft = None
        problems: list[str] = []
        try:
            raw = _invoke_writer(writer, write_request)
            draft = prompt_writer.coerce_draft(raw)
            problems = _validate_prompt_for_task(draft.prompt, row)
        except Exception as exc:
            problems = [f"writer_error: {type(exc).__name__}: {str(exc)[:200]}"]
        entry: dict[str, Any] = {
            "attempt": attempt,
            "ok": not problems,
            "problems": list(problems),
        }
        if draft is not None:
            entry["provider"] = draft.provider
            entry["model"] = draft.model
        attempts.append(entry)
        if not problems and draft is not None:
            chosen = draft
            break
        feedback = list(problems)
    return chosen, attempts, feedback


def _prompt_claim_and_submit(
    database,
    request,
    user,
    production_id: str,
    task_id: str,
    draft: Any,
) -> dict[str, Any]:
    """Persist one draft via core claim -> heartbeat -> submit (same contract)."""

    from ..api.routes import transition
    from ..core import idempotency
    from ..core.models import Heartbeat, Submission

    request_id = _request_id(request)
    with database.write() as db:
        row = _fetch_prompt_task_full(db, task_id)
        if row["status"] == "submitted":
            return {
                "status": "already_submitted",
                "task_id": task_id,
                "prompt_task_id": task_id,
                "submitted": False,
                "expected_version": int(row["expected_version"]),
            }
        claimed_here = False
        row_dict = dict(row)
        if row_dict["status"] == "claimed":
            lease_live = float(row_dict.get("lease_expires_at") or 0) > time.time()
            if lease_live and row_dict.get("lease_owner") != user.id:
                return {
                    "status": "blocked",
                    "reason": "claimed_by_other",
                    "task_id": task_id,
                    "prompt_task_id": task_id,
                    "submitted": False,
                }
            if lease_live:
                grant = {
                    "lease_token": row_dict["lease_token"],
                    "expected_version": int(row_dict["expected_version"]),
                    "nonce": row_dict["nonce"],
                    "signature": row_dict["signature"],
                    "expires_at": row_dict["lease_expires_at"],
                }
            else:
                row = _fetch_prompt_task_full(db, task_id)
                content = ["POST", f"/api/v1/prompt-tasks/{task_id}/claim", None]
                key = f"produce:{production_id}:prompt-claim:{task_id}"
                grant, _status = idempotency.execute(
                    db,
                    user.id,
                    key,
                    content,
                    lambda: transition(db, row, user, None, request_id),
                )
                claimed_here = True
        elif row_dict["status"] == "open":
            content = ["POST", f"/api/v1/prompt-tasks/{task_id}/claim", None]
            key = f"produce:{production_id}:prompt-claim:{task_id}"
            grant, _status = idempotency.execute(
                db,
                user.id,
                key,
                content,
                lambda: transition(db, row, user, None, request_id),
            )
            claimed_here = True
        else:
            return {
                "status": "blocked",
                "reason": f"unexpected_status:{row_dict['status']}",
                "task_id": task_id,
                "prompt_task_id": task_id,
                "submitted": False,
            }
        try:
            row = _fetch_prompt_task_full(db, task_id)
            hb_body = Heartbeat(lease_token=str(grant["lease_token"]))
            hb_content = [
                "POST",
                f"/api/v1/prompt-tasks/{task_id}/heartbeat",
                hb_body.model_dump(),
            ]
            hb_key = f"produce:{production_id}:prompt-heartbeat:{task_id}"
            idempotency.execute(
                db,
                user.id,
                hb_key,
                hb_content,
                lambda: transition(db, row, user, hb_body, request_id),
            )
        except Error as exc:
            return {
                "status": "failed",
                "reason": "heartbeat_failed",
                "task_id": task_id,
                "prompt_task_id": task_id,
                "submitted": False,
                "claimed_here": claimed_here,
                "error": {"code": exc.code, "status": exc.status, "details": dict(exc.details or {})},
            }
        except Exception as exc:
            return {
                "status": "failed",
                "reason": "heartbeat_failed",
                "task_id": task_id,
                "prompt_task_id": task_id,
                "submitted": False,
                "claimed_here": claimed_here,
                "error": {**_safe_error(exc), "code": "heartbeat_failed"},
            }
        try:
            row = _fetch_prompt_task_full(db, task_id)
            requirements = _prompt_requirements(row)
            skill_version = str(requirements["skill_version"] or "2026-11")
            provider = getattr(draft, "provider", None)
            model = getattr(draft, "model", None)
            sub_body = Submission(
                lease_token=str(grant["lease_token"]),
                expected_version=int(grant["expected_version"]),
                source="h3-prompt-writing",
                skill_version=skill_version,
                nonce=str(grant["nonce"]),
                signature=str(grant["signature"]),
                prompt=draft.prompt,
                provider=provider,
                model=model,
            )
            submit_content = [
                "PUT",
                f"/api/v1/prompt-tasks/{task_id}",
                sub_body.model_dump(),
            ]
            submit_key = f"produce:{production_id}:prompt-submit:{task_id}"
            submitted, _status = idempotency.execute(
                db,
                user.id,
                submit_key,
                submit_content,
                lambda: transition(db, row, user, sub_body, request_id),
            )
        except Error as exc:
            return {
                "status": "failed",
                "reason": "submit_failed",
                "task_id": task_id,
                "prompt_task_id": task_id,
                "submitted": False,
                "claimed_here": claimed_here,
                "error": {"code": exc.code, "status": exc.status, "details": dict(exc.details or {})},
            }
        except Exception as exc:
            return {
                "status": "failed",
                "reason": "submit_failed",
                "task_id": task_id,
                "prompt_task_id": task_id,
                "submitted": False,
                "claimed_here": claimed_here,
                "error": {**_safe_error(exc), "code": "submit_failed"},
            }
        updated = _fetch_prompt_task_full(db, task_id)
        events.append(
            db,
            "production.prompt_written",
            task_id,
            {
                "production_id": production_id,
                "episode_id": updated["episode_id"],
                "series_id": updated["series_id"],
                "shot_id": updated["shot_id"],
                "prompt_task_id": task_id,
                "provider": getattr(draft, "provider", None),
                "model": getattr(draft, "model", None),
                "source": "h3-prompt-writing",
                "skill_version": skill_version,
                "expected_version": int(updated["expected_version"]),
                "by": user.agent,
            },
            updated["series_id"],
        )
        return {
            "status": "submitted",
            "task_id": task_id,
            "prompt_task_id": task_id,
            "submitted": True,
            "claimed_here": claimed_here,
            "expected_version": int(updated["expected_version"]),
            "prompt_version": int(updated["expected_version"]),
            "source": updated["source"],
            "skill_version": updated["skill_version"],
            "provider": updated["provider"],
            "model": updated["model"],
            "author_agent": updated["author_agent"],
            "submitted_result_status": submitted.get("status") if isinstance(submitted, Mapping) else None,
        }


def _auto_write_prompt_for_shot(
    database,
    request,
    user,
    ctx: Mapping[str, Any],
    production_id: str,
    shot: Mapping[str, Any],
    task_summary: Mapping[str, Any],
) -> dict[str, Any]:
    shot_id = shot["id"]
    task_id = task_summary.get("task_id")
    with database.connect() as db:
        row = _fetch_prompt_task_full(db, task_id)
    row_dict = dict(row)
    if row_dict["status"] == "submitted":
        return {
            "shot_id": shot_id,
            "task_id": task_id,
            "status": "already_submitted",
            "submitted": False,
            "reason": "submitted_prompt_exists",
            "attempts": [],
        }
    payload = _work_order(row_dict)
    requirements = _prompt_requirements(row_dict)
    windowing_block = payload.get("windowing") if isinstance(payload, Mapping) else None
    audio_policy = requirements["audio_policy"]
    series = ctx["series"]
    writer = _prompt_writer_for(request)
    base_request = {
        "task": {
            "id": row_dict["id"],
            "shot_id": row_dict["shot_id"],
            "type": row_dict["type"],
            "status": row_dict["status"],
            "expected_version": row_dict.get("expected_version"),
            "source": row_dict.get("source"),
            "skill_version": row_dict.get("skill_version"),
        },
        "payload": payload,
        "shot": {
            "id": shot_id,
            "position": shot.get("position"),
            "mode": shot.get("mode") or payload.get("mode") or "I2VA",
        },
        "beats": list(payload.get("beats") or []),
        "characters": list(payload.get("characters") or []),
        "audio_policy": audio_policy,
        "timeline": dict(payload.get("timeline") or {}),
        "requirements": requirements,
        "trigger": requirements["trigger"],
        "seconds": requirements["end_seconds"],
        "frame_count": payload.get("frame_count"),
        "fps": payload.get("fps"),
        "script_version": ctx["script_version"],
        "series": {"id": series["id"], "audio_policy": series.get("audio_policy") or "native"},
        "episode": {"id": ctx["episode"]["id"]},
        "production_id": production_id,
    }
    if isinstance(windowing_block, Mapping):
        base_request["windowing"] = dict(windowing_block)
    draft, attempts, feedback = _draft_prompt_attempts(writer, base_request, row_dict)
    writer_info = prompt_writer.writer_identity(writer)
    if draft is None:
        with database.write() as db:
            events.append(
                db,
                "production.prompt_writing_failed",
                task_id,
                {
                    "production_id": production_id,
                    "episode_id": ctx["episode"]["id"],
                    "series_id": series["id"],
                    "shot_id": shot_id,
                    "prompt_task_id": task_id,
                    "attempts": len(attempts),
                    "problems": list(feedback),
                    "writer": writer_info,
                    "by": user.agent,
                },
                series["id"],
            )
        return {
            "shot_id": shot_id,
            "task_id": task_id,
            "status": "failed",
            "reason": "q0_validation_failed",
            "submitted": False,
            "attempts": attempts,
            "retries": max(0, len(attempts) - 1),
            "problems": list(feedback),
            "writer": writer_info,
            "audio_policy": audio_policy,
        }
    try:
        result = _prompt_claim_and_submit(database, request, user, production_id, task_id, draft)
    except Exception as exc:
        result = {
            "status": "failed",
            "reason": "submit_failed",
            "task_id": task_id,
            "prompt_task_id": task_id,
            "submitted": False,
            "error": {**_safe_error(exc), "code": "submit_failed"},
        }
    result.update(
        {
            "shot_id": shot_id,
            "attempts": attempts,
            "retries": max(0, len(attempts) - 1),
            "writer": writer_info,
            "audio_policy": audio_policy,
        }
    )
    if isinstance(windowing_block, Mapping):
        result["windowing"] = {
            "windowed": bool(windowing_block.get("windowed")),
            "window_count": windowing_block.get("window_count"),
            "window_frames": windowing_block.get("window_frames"),
            "overlap_frames": windowing_block.get("overlap_frames"),
            "segment_count": len(windowing_block.get("segments") or []),
            "contract_ok": (windowing_block.get("contract") or {}).get("ok"),
        }
    if result.get("status") == "submitted":
        with database.connect() as db:
            updated = _fetch_prompt_task_full(db, task_id)
        try:
            report = _peek_q0(database, dict(updated))
            result["q0"] = {
                "passed": bool(report.passed),
                "verdict": str(getattr(report.verdict, "value", report.verdict)),
                "problems": _q0_problems(report),
            }
            result["status"] = "submitted" if report.passed else "submitted_q0_blocked"
        except Exception as exc:
            result["q0"] = {"passed": False, "error": type(exc).__name__}
    return result


def _run_prompt_writing(
    database,
    request,
    user,
    ctx: Mapping[str, Any],
    production_id: str,
    prompt_summary: Mapping[str, Any],
) -> dict[str, Any]:
    by_shot = {
        item.get("shot_id"): item for item in prompt_summary.get("items", [])
    }
    items: list[dict[str, Any]] = []
    submitted = 0
    failed = 0
    skipped = 0
    already = 0
    for shot in ctx["shots"]:
        task_item = by_shot.get(shot["id"])
        if not task_item or not task_item.get("task_id"):
            items.append(
                {"shot_id": shot["id"], "status": "failed", "reason": "prompt_task_missing"}
            )
            failed += 1
            continue
        if task_item.get("status") == "submitted" or task_item.get("reason") == "submitted":
            items.append(
                {
                    "shot_id": shot["id"],
                    "task_id": task_item["task_id"],
                    "status": "already_submitted",
                    "submitted": False,
                    "reason": "submitted_prompt_exists",
                    "attempts": [],
                }
            )
            already += 1
            continue
        item = _auto_write_prompt_for_shot(
            database, request, user, ctx, production_id, shot, task_item
        )
        items.append(item)
        if item.get("status") in ("submitted", "submitted_q0_blocked"):
            submitted += 1
        elif item.get("status") == "already_submitted":
            already += 1
        elif item.get("status") in ("blocked",):
            skipped += 1
        else:
            failed += 1
    total = len(ctx["shots"])
    if failed and submitted == 0 and already == 0:
        status = "failed"
    elif failed or skipped:
        status = "partial"
    else:
        status = "succeeded"
    return {
        "status": status,
        "auto_prompt": True,
        "writer": prompt_writer.writer_identity(_prompt_writer_for(request)),
        "max_attempts": MAX_PROMPT_ATTEMPTS,
        "count": total,
        "submitted": submitted,
        "already_submitted": already,
        "failed": failed,
        "skipped": skipped,
        "items": items,
    }


def _skipped_prompt_writing(auto_prompt: bool, reason: str, shot_count: int) -> dict[str, Any]:
    return {
        "status": "skipped",
        "auto_prompt": bool(auto_prompt),
        "reason": reason,
        "count": shot_count,
        "submitted": 0,
        "already_submitted": 0,
        "failed": 0,
        "skipped": shot_count,
        "items": [],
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
            "validate",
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
            "auto_prompt": bool(payload.get("auto_prompt")),
            "auto_vlm_shadow": bool(payload.get("auto_vlm_shadow")),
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


def _record_stage_event(
    database,
    production_id: str,
    episode_id: str,
    series_id: str,
    stage: str,
    status: str,
    actor: str,
    extra: Mapping[str, Any] | None = None,
) -> None:
    payload = {
        "production_id": production_id,
        "episode_id": episode_id,
        "series_id": series_id,
        "stage": stage,
        "status": status,
        "actor": actor,
    }
    if extra:
        payload.update(dict(extra))
    with database.write() as db:
        events.append(
            db, "production.stage_changed", production_id, payload, series_id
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
    row = db.execute(
        "SELECT * FROM gen_render WHERE id=? AND deleted_at IS NULL",
        (render_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def _latest_reusable_render(
    db: sqlite3.Connection, shot_id: str, prompt: str
) -> dict[str, Any] | None:
    row = db.execute(
        "SELECT * FROM gen_render WHERE shot_id=? AND type=? AND stale=0 "
        "AND deleted_at IS NULL "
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
        except Exception as exc:
            details["shots"].append(
                {
                    "shot_id": shot_id,
                    "prompt_task_id": prompt_dict["id"],
                    "status": "failed",
                    "error": {**_safe_error(exc), "code": "render_submit_failed"},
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
        except Exception as exc:
            details["auto_execute_error"] = _safe_error(exc)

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
    details["failed"] = max(
        details.get("failed", 0),
        sum(1 for entry in details["shots"] if entry.get("status") == "failed"),
    )
    details["status"] = _render_stage_status(details, len(shots))
    return details


def _ensure_q0_review(database, prompt_row: Mapping[str, Any]) -> dict[str, Any]:
    return reviews_hook.ensure_prompt_q0(database, prompt_row["id"])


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


def _count_gate(details: dict[str, Any], key: str, info: Any) -> None:
    if not isinstance(info, Mapping):
        return
    status = info.get("status")
    if status in ("error", "failed") or info.get("error"):
        details.setdefault("errors", []).append({key: info.get("error") or status})
        return
    if info.get("skipped"):
        details.setdefault("skipped", []).append(key)
        return
    if info.get("created"):
        details[key]["created"] += 1
    else:
        details[key]["existing"] += 1


def _run_review_stage(
    database,
    request,
    ctx: Mapping[str, Any],
    production_id: str,
    render_summary: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    review_migrations.ensure_schema(database)
    auto_vlm = bool(payload.get("auto_vlm_shadow"))
    _runner, vlm_note = reviews_hook.resolve_vlm_shadow(request, auto_vlm)
    render_by_shot = {
        item.get("shot_id"): item for item in render_summary.get("shots", [])
    }
    details: dict[str, Any] = {
        "status": "pending",
        "q0": {"created": 0, "existing": 0},
        "q1": {"created": 0, "existing": 0},
        "q1a": {"created": 0, "existing": 0},
        "q2": {"created": 0, "existing": 0, "pending": 0},
        "vlm_shadow": {
            "requested": auto_vlm,
            "status": vlm_note.get("status"),
            "reason": vlm_note.get("reason"),
            "records": 0,
            "notes": [],
        },
        "pending_review_ids": [],
        "pending_reviews": [],
        "shots": [],
    }
    if vlm_note.get("status") == "skipped":
        details["vlm_shadow"]["notes"].append(dict(vlm_note))
    for shot in ctx["shots"]:
        shot_id = shot["id"]
        item: dict[str, Any] = {"shot_id": shot_id}
        with database.connect() as db:
            prompt_row = _submitted_prompt_for_shot(
                db, shot_id, int(ctx["script_version"])
            )
        render_entry = render_by_shot.get(shot_id) or {}
        render_id = render_entry.get("render_id")
        render_row = None
        if render_id:
            with database.connect() as db:
                render_row = _gen_render_row(db, render_id)
        if render_row is not None and render_row.get("status") == "succeeded":
            summary = reviews_hook.create_render_reviews(
                database,
                render_id,
                request=request,
                production_id=production_id,
                auto_vlm_shadow=auto_vlm,
            )
            item["automation"] = summary
            _count_gate(details, "q0", summary.get("q0"))
            _count_gate(details, "q1", summary.get("q1"))
            _count_gate(details, "q1a", summary.get("q1a"))
            q2_info = summary.get("q2")
            _count_gate(details, "q2", q2_info)
            item["q0"] = summary.get("q0")
            item["q1"] = summary.get("q1")
            item["q1a"] = summary.get("q1a")
            item["q2"] = q2_info
            item["vlm_shadow"] = summary.get("vlm_shadow")
            if summary.get("status") == "failed":
                details.setdefault("errors", []).append(
                    {
                        "render_id": render_id,
                        "error": summary.get("error"),
                    }
                )
            if isinstance(q2_info, Mapping):
                status_value = q2_info.get("status")
                review_id = reviews_hook.review_id_of(q2_info)
                if status_value == "pending" and review_id:
                    details["q2"]["pending"] += 1
                    if review_id not in details["pending_review_ids"]:
                        details["pending_review_ids"].append(review_id)
                        details["pending_reviews"].append(
                            {
                                "gate": "Q2",
                                "subject_type": "render",
                                "subject_id": render_id,
                                "expected_version": int(render_row.get("version") or 1),
                                "review_id": review_id,
                                "status": "pending",
                            }
                        )
            shadow = summary.get("vlm_shadow")
            if isinstance(shadow, Mapping):
                shadow_status = shadow.get("status")
                if shadow_status in ("recorded", "existing"):
                    details["vlm_shadow"]["records"] += 1
                    if shadow_status == "existing":
                        details["vlm_shadow"]["status"] = "existing"
                    elif details["vlm_shadow"]["status"] in (None, "requested"):
                        details["vlm_shadow"]["status"] = "recorded"
                elif shadow_status in ("unavailable", "error", "skipped"):
                    details["vlm_shadow"]["notes"].append(dict(shadow))
                    if shadow_status == "error":
                        details["vlm_shadow"]["status"] = "error"
                    elif shadow_status == "unavailable":
                        details["vlm_shadow"]["status"] = "unavailable"
            details["shots"].append(item)
            continue
        if prompt_row is not None:
            q0_info = _ensure_q0_review(database, dict(prompt_row))
            item["q0"] = q0_info
            _count_gate(details, "q0", q0_info)
        if render_id:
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
        continue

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
    if details.get("errors") and details["status"] in ("succeeded", "partial"):
        details["status"] = "partial"
    return details


# --------------------------------------------------------------------------- final status / handoff


def _collect_artifacts(*docs: Mapping[str, Any]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    artifacts: list[dict[str, Any]] = []
    for doc in docs:
        if not isinstance(doc, Mapping):
            continue
        for item in doc.get("artifacts") or []:
            if not isinstance(item, Mapping):
                continue
            key = str(item.get("artifact_id") or item.get("url") or item.get("path"))
            if key in seen:
                continue
            seen.add(key)
            artifacts.append(dict(item))
    return artifacts


def _compute_final_status(
    stage_statuses: Mapping[str, str],
    *,
    target: str,
    reviews_summary: Mapping[str, Any],
    cut_summary: Mapping[str, Any],
    prompt_writing: Mapping[str, Any],
) -> str:
    values = [stage_statuses.get(name, "pending") for name in STAGE_NAMES]
    if "failed" in values:
        return "failed"
    if target != "dialogue_check":
        return "partial"
    if stage_statuses.get("renders") != "succeeded":
        return "partial"
    if reviews_summary.get("status") != "succeeded":
        return "partial"
    if not reviews_summary.get("q2", {}).get("pending"):
        return "partial"
    if not cut_summary.get("cut_id"):
        return "partial"
    if stage_statuses.get("subtitles") in ("failed", "skipped"):
        return "partial"
    if stage_statuses.get("dialogue_check") == "skipped":
        return "partial"
    if prompt_writing.get("status") == "failed":
        return "partial"
    return "awaiting_human_review"


def _strict_failure(
    stages: Mapping[str, Mapping[str, Any]]
) -> tuple[str, Mapping[str, Any]] | None:
    for name in STAGE_NAMES:
        doc = stages.get(name)
        if not isinstance(doc, Mapping):
            continue
        failure = doc.get("strict_failure")
        if isinstance(failure, Mapping) and failure.get("code"):
            return name, failure
        if doc.get("status") == "failed":
            return name, {"code": "produce_stage_failed", "status": 422, "details": {}}
    return None


def _build_handoff(
    *,
    production_id: str,
    episode_id: str,
    reviews_summary: Mapping[str, Any],
    cut_summary: Mapping[str, Any],
    assemble_summary: Mapping[str, Any],
    subtitles_summary: Mapping[str, Any],
    dialogue_summary: Mapping[str, Any],
) -> dict[str, Any]:
    cut = cut_summary.get("cut") or {}
    cut_id = cut_summary.get("cut_id")
    cut_version = cut.get("version")
    cut_status = cut.get("status")
    pending_ids = list(reviews_summary.get("pending_review_ids") or [])
    pending_reviews = list(reviews_summary.get("pending_reviews") or [])
    artifacts = _collect_artifacts(assemble_summary, subtitles_summary, dialogue_summary)
    links = {
        "production": f"/api/v1/productions/{production_id}",
        "review_queue": "/api/v1/reviews/queue?gate=Q2",
        "cuts": f"/api/v1/episodes/{episode_id}/cuts",
        "tracks": f"/api/v1/episodes/{episode_id}/tracks",
        "artifacts": f"/api/v1/episodes/{episode_id}/artifacts",
        "delivery_audit": f"/api/v1/episodes/{episode_id}/delivery-audit",
        "audit_report": f"/api/v1/episodes/{episode_id}/audit-report",
        "resolve_export": f"/api/v1/episodes/{episode_id}/resolve-export",
        "resolve_bridge": f"/api/v1/episodes/{episode_id}/resolve-bridge",
        "resolve_bridge_auto": f"/api/v1/episodes/{episode_id}/resolve-bridge/auto",
        "deliver": f"/api/v1/episodes/{episode_id}/deliver",
        "events": f"/api/v1/events?episode={episode_id}",
    }
    next_actions: list[dict[str, Any]] = []
    if pending_ids:
        next_actions.append(
            {
                "action": "review_q2",
                "description": "Human Q2 content review for each succeeded render (VLM shadow is advisory only).",
                "review_ids": pending_ids,
                "endpoint": links["review_queue"],
            }
        )
    if cut_id and cut_status != "frozen":
        next_actions.append(
            {
                "action": "approve_cut",
                "description": "Review the draft cut timeline/tracks and approve it to freeze the selected renders.",
                "cut_id": cut_id,
                "expected_version": cut_version,
                "endpoint": f"/api/v1/cuts/{cut_id}/approve",
            }
        )
    if cut_id:
        next_actions.append(
            {
                "action": "assemble_after_freeze",
                "description": (
                    "Re-run produce (or POST /episodes/{ep}/assemble) after freezing the cut; "
                    "produce currently reports assemble as degraded when the cut is still a draft."
                ),
                "endpoint": f"/api/v1/episodes/{episode_id}/assemble",
                "current_status": assemble_summary.get("status"),
                "reasons": list(assemble_summary.get("reasons") or []),
            }
        )
        next_actions.append(
            {
                "action": "q3_final_review",
                "description": "Q3 final review of the assembled/frozen cut version (human gate).",
                "cut_id": cut_id,
                "gate": "Q3",
                "endpoint": "/api/v1/reviews",
            }
        )
        next_actions.append(
            {
                "action": "deliver",
                "description": "Delivery remains blocked until Q2/Q3 and cut freeze are complete.",
                "endpoint": links["deliver"],
            }
        )
    return {
        "status": "awaiting_human_review",
        "pending_review_ids": pending_ids,
        "pending_reviews": pending_reviews,
        "cut_id": cut_id,
        "cut_version": cut_version,
        "cut_status": cut_status,
        "artifacts": artifacts,
        "links": links,
        "next_actions": next_actions,
        "not_delivered": True,
        "auto_passed_q2": False,
        "auto_frozen_cut": False,
        "resolve_bridge_auto": {
            "enabled_setting": "TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER",
            "delivery_field": "auto_resolve_bridge",
            "note": (
                "When enabled (server setting or DeliverRequest.auto_resolve_bridge), "
                "a successful non-replay deliver schedules an asynchronous Resolve "
                "Bridge push; failures are recorded on GET "
                "/episodes/{ep}/resolve-bridge/auto and never block delivery."
            ),
        },
    }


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
        for key in (
            "prompt_tasks",
            "prompt_writing",
            "renders",
            "reviews",
            "cut_draft",
            "assemble",
            "subtitles",
            "dialogue_check",
            "pending_review_ids",
            "cut_id",
            "artifacts",
            "handoff",
            "links",
            "not_implemented",
        ):
            if key in result:
                doc[key] = result[key]
    return doc


def _stage_status_map(stages: list[dict[str, Any]]) -> dict[str, str]:
    return {stage["name"]: stage["status"] for stage in stages}


def _message(doc: Mapping[str, Any], created: int, existing: int) -> str:
    result = doc.get("result") or {}
    prompt_info = result.get("prompt_tasks") or {}
    prompt_writing = result.get("prompt_writing") or {}
    render_info = result.get("renders") or {}
    review_info = result.get("reviews") or {}
    cut_info = result.get("cut_draft") or {}
    assemble_info = result.get("assemble") or {}
    status = doc.get("status")
    pending = review_info.get("q2", {}).get("pending", 0)
    if status == "awaiting_human_review":
        return (
            f"Production {doc['production_id']} reached awaiting_human_review: "
            f"{prompt_info.get('created', created)} prompt task(s) created, "
            f"{prompt_info.get('existing', existing)} existing "
            f"({prompt_writing.get('submitted', 0)} auto-written prompt(s)); "
            f"{render_info.get('completed', 0)} render(s) completed; "
            f"{pending} pending Q2 review(s); "
            f"cut draft {cut_info.get('cut_id')} ({cut_info.get('status')}); "
            f"assemble {assemble_info.get('status')} (executed={bool(assemble_info.get('executed'))}). "
            "Human steps remain: Q2 verdicts, cut approve/freeze, Q3 final review and "
            "deliver; deliver can auto-trigger Resolve Bridge when enabled, and P1 "
            "sound continuity remains not implemented."
        )
    return (
        f"Production {doc['production_id']} created with status {status}: "
        f"{prompt_info.get('created', created)} prompt task(s) created, "
        f"{prompt_info.get('existing', existing)} existing "
        f"({prompt_writing.get('submitted', 0)} auto-written prompt(s)); "
        f"{render_info.get('submitted', 0)} render job(s) submitted, "
        f"{render_info.get('awaiting_prompt', 0)} shot(s) awaiting submitted prompts, "
        f"{render_info.get('queued', 0)} render(s) queued; "
        f"{pending} pending Q2 review(s); cut draft {cut_info.get('cut_id')}. "
        "Remaining stages will complete once prompts/renders exist; human Q2/Q3, "
        "cut freeze and deliver are not implemented as automatic actions "
        "(deliver may auto-trigger Resolve Bridge when enabled)."
    )


def _dry_run(
    database, request, user, episode_id: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    review_migrations.ensure_schema(database)
    delivery_bridge.ensure_delivery_schema(database)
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
    auto_prompt = bool(payload.get("auto_prompt"))
    dry_writer = prompt_writer.writer_identity(_prompt_writer_for(request))
    would_write_prompt = (
        sum(
            1
            for item in prompt_plan
            if item["action"] == "create" or item.get("reason") == "active"
        )
        if auto_prompt
        else 0
    )
    until_target = _resolve_until(payload.get("until"))
    rendered_ready = all(
        item["render"]["status"] in ("reuse", "would_submit") for item in shots_plan
    ) and bool(shots_plan)
    return {
        "status": "planned",
        "dry_run": True,
        "executed": False,
        "implemented": True,
        "episode_id": episode_id,
        "series_id": ctx["series"]["id"],
        "script_version": int(ctx["script_version"]),
        "until": payload.get("until"),
        "until_stage": until_target,
        "review": payload.get("review"),
        "priority": int(payload.get("priority") or 0),
        "auto_prompt": auto_prompt,
        "auto_vlm_shadow": bool(payload.get("auto_vlm_shadow")),
        "strict": bool(payload.get("strict")),
        "assemble_execute": bool(payload.get("assemble_execute")),
        "job": None,
        "job_id": None,
        "production_id": None,
        "events": f"/api/v1/events?episode={episode_id}",
        "plan": {
            "validation": ctx["validation"],
            "stages": list(STAGE_NAMES),
            "until_stage": until_target,
            "prompt_tasks": {
                "type": PROMPT_TYPE,
                "script_version": int(ctx["script_version"]),
                "created": create_count,
                "existing": existing_count,
                "items": prompt_plan,
            },
            "prompt_writing": {
                "auto_prompt": auto_prompt,
                "would_write": would_write_prompt,
                "writer": dry_writer,
                "max_attempts": MAX_PROMPT_ATTEMPTS,
                "status": "planned" if auto_prompt else "disabled",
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
                "q1": "automatic Q1 technical review after render succeeds",
                "q1a": "automatic Q1a audio technical review after render succeeds",
                "q2": "would open pending Q2 reviews after renders succeed (human verdict)",
                "vlm_shadow": (
                    "would request shadow-only VLM suggestion"
                    if payload.get("auto_vlm_shadow")
                    else "not_requested"
                ),
            },
            "cut_draft": {
                "would_create": 1 if rendered_ready else 0,
                "note": "draft episode_cut only; never approves/freezes",
            },
            "assemble": {
                "execute": bool(payload.get("assemble_execute")),
                "note": "delivery assemble plan/degraded; real execute only when cut frozen and media/ffmpeg available",
            },
            "subtitles": {
                "retime": bool(payload.get("subtitles_retime", True)),
                "note": "draft SRT/ASS via delivery; skips with reasons when no source dialogue",
            },
            "dialogue_check": {
                "note": "delivery dialogue-check; missing transcript returns unsupported/flagged",
            },
            "handoff": {
                "status": "awaiting_human_review",
                "note": "Q2/Q3 verdicts, cut freeze and deliver always remain human",
            },
            "resolve_bridge_auto": {
                "enabled_setting": "TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER",
                "delivery_field": "auto_resolve_bridge",
                "note": "deliver can asynchronously auto-push FCPXML to DaVinci Resolve",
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
# --------------------------------------------------------------------------- orchestration


def _skip_stage(
    database,
    production_id: str,
    stage: str,
    reason: str,
    started_at: str,
    episode_id: str,
    series_id: str,
    actor: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "status": "skipped",
        "reason": reason,
        "created": False,
        "reused": False,
        "shots": [],
    }
    if stage == "reviews":
        doc.update(
            {
                "q0": {"created": 0, "existing": 0},
                "q1": {"created": 0, "existing": 0},
                "q1a": {"created": 0, "existing": 0},
                "q2": {"created": 0, "existing": 0, "pending": 0},
                "pending_review_ids": [],
                "pending_reviews": [],
            }
        )
    if extra:
        doc.update(dict(extra))
    _update_stage(
        database,
        production_id,
        stage,
        "skipped",
        doc,
        started_at=started_at,
        finished_at=now_iso(),
    )
    _record_stage_event(
        database,
        production_id,
        episode_id,
        series_id,
        stage,
        "skipped",
        actor,
        {"reason": reason},
    )
    return doc


def produce(
    database,
    request,
    user,
    episode_id: str,
    payload: Mapping[str, Any],
) -> tuple[dict[str, Any], int]:
    """Run the one-click production request; returns (response_doc, status)."""
    if payload.get("dry_run"):
        return _dry_run(database, request, user, episode_id, payload), 200

    started_stamp = now_iso()
    target = _resolve_until(payload.get("until"))
    auto_prompt = bool(payload.get("auto_prompt"))
    strict = bool(payload.get("strict"))
    review_migrations.ensure_schema(database)
    delivery_bridge.ensure_delivery_schema(database)

    # Phase 1: validate + (unless until=validate) prompt tasks + production job.
    with database.write() as db:
        ctx = _load_and_validate(db, user, episode_id, payload)
        production_id = new_production_id()
        if target == "validate":
            prompt_summary = _empty_prompt_summary()
        else:
            prompt_summary = _ensure_prompt_tasks(
                db, ctx, user, production_id, payload
            )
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
        if target == "validate":
            _set_stage(
                db,
                production_id,
                "prompt_tasks",
                "skipped",
                prompt_summary,
                started_at=started_stamp,
                finished_at=now_iso(),
            )
        else:
            _set_stage(
                db,
                production_id,
                "prompt_tasks",
                "succeeded",
                prompt_summary,
                started_at=started_stamp,
                finished_at=now_iso(),
            )

    episode_id_ctx = ctx["episode"]["id"]
    series_id = ctx["series"]["id"]
    stage_statuses: dict[str, str] = {
        "validate": "succeeded",
        "prompt_tasks": "skipped" if target == "validate" else "succeeded",
    }
    stage_docs: dict[str, dict[str, Any]] = {}
    stage_docs["validate"] = {
        "status": "succeeded",
        **ctx["validation"],
        "script_version": int(ctx["script_version"]),
    }
    stage_docs["prompt_tasks"] = dict(prompt_summary)

    def stage_enabled(name: str) -> bool:
        return STAGE_INDEX[name] <= STAGE_INDEX[target]

    def skip_reason(name: str) -> str:
        return f"until={payload.get('until') or target}"

    # Phase 1b: optional automatic prompt writing (same stage row details).
    if target == "validate":
        prompt_writing = _skipped_prompt_writing(
            auto_prompt, "until=validate", len(ctx["shots"])
        )
        prompt_details = {
            **prompt_summary,
            "prompt_writing": prompt_writing,
            "auto_prompt": auto_prompt,
        }
        _update_stage(
            database,
            production_id,
            "prompt_tasks",
            "skipped",
            prompt_details,
            started_at=started_stamp,
            finished_at=now_iso(),
        )
        stage_docs["prompt_tasks"] = prompt_details
        prompt_stage_status = "skipped"
    elif auto_prompt:
        try:
            prompt_writing = _run_prompt_writing(
                database,
                request,
                user,
                ctx,
                production_id,
                prompt_summary,
            )
        except Exception as exc:
            prompt_writing = {
                "status": "failed",
                "auto_prompt": True,
                "error": _safe_error(exc),
                "count": len(ctx["shots"]),
                "submitted": 0,
                "already_submitted": 0,
                "failed": len(ctx["shots"]),
                "skipped": 0,
                "items": [],
            }
        prompt_details = {
            **prompt_summary,
            "prompt_writing": prompt_writing,
            "auto_prompt": True,
        }
        _update_stage(
            database,
            production_id,
            "prompt_tasks",
            "succeeded",
            prompt_details,
            started_at=started_stamp,
            finished_at=now_iso(),
        )
        stage_docs["prompt_tasks"] = prompt_details
        prompt_stage_status = "succeeded"
    else:
        prompt_writing = _skipped_prompt_writing(
            False, "auto_prompt_disabled", len(ctx["shots"])
        )
        prompt_details = {
            **prompt_summary,
            "prompt_writing": prompt_writing,
            "auto_prompt": False,
        }
        _update_stage(
            database,
            production_id,
            "prompt_tasks",
            "succeeded",
            prompt_details,
            started_at=started_stamp,
            finished_at=now_iso(),
        )
        stage_docs["prompt_tasks"] = prompt_details
        prompt_stage_status = "succeeded"
    stage_statuses["prompt_tasks"] = prompt_stage_status
    _record_stage_event(
        database,
        production_id,
        episode_id_ctx,
        series_id,
        "prompt_tasks",
        prompt_stage_status,
        user.agent,
        {
            "created": prompt_summary.get("created", 0),
            "prompt_writing": prompt_writing.get("status"),
            "submitted": prompt_writing.get("submitted", 0),
        },
    )

    # Phase 2: renders.
    if not stage_enabled("renders"):
        render_summary = _skip_stage(
            database,
            production_id,
            "renders",
            skip_reason("renders"),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
            {
                "engine": getattr(request.app.state, "production_render_engine", "mock")
                or "mock",
                "auto_executed": False,
                "submitted": 0,
                "reused": 0,
                "completed": 0,
                "failed": 0,
                "queued": 0,
                "awaiting_prompt": 0,
                "q0_blocked": 0,
            },
        )
    else:
        render_started = now_iso()
        try:
            render_summary = _run_render_stage(
                database, request, user, ctx, production_id, payload
            )
        except Exception as exc:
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
        _record_stage_event(
            database,
            production_id,
            episode_id_ctx,
            series_id,
            "renders",
            render_summary["status"],
            user.agent,
            {"completed": render_summary.get("completed", 0)},
        )
    stage_statuses["renders"] = render_summary["status"]
    stage_docs["renders"] = render_summary

    # Phase 3: reviews (Q0/Q1/Q1a/Q2 automation + optional VLM shadow).
    if not stage_enabled("reviews"):
        review_summary = _skip_stage(
            database,
            production_id,
            "reviews",
            skip_reason("reviews")
            if target != "validate" and render_summary.get("status") != "skipped"
            else (
                "until=validate"
                if target == "validate"
                else render_summary.get("reason") or skip_reason("reviews")
            ),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
        )
    elif render_summary.get("status") == "skipped":
        review_summary = _skip_stage(
            database,
            production_id,
            "reviews",
            render_summary.get("reason", "renders skipped"),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
        )
    else:
        review_started = now_iso()
        try:
            review_summary = _run_review_stage(
                database, request, ctx, production_id, render_summary, payload
            )
        except Exception as exc:
            review_summary = {
                "status": "failed",
                "error": _safe_error(exc),
                "shots": [],
                "q0": {"created": 0, "existing": 0},
                "q1": {"created": 0, "existing": 0},
                "q1a": {"created": 0, "existing": 0},
                "q2": {"created": 0, "existing": 0, "pending": 0},
                "pending_review_ids": [],
                "pending_reviews": [],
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
        _record_stage_event(
            database,
            production_id,
            episode_id_ctx,
            series_id,
            "reviews",
            review_summary["status"],
            user.agent,
            {
                "pending_q2": review_summary.get("q2", {}).get("pending", 0),
                "pending_review_ids": review_summary.get("pending_review_ids", []),
            },
        )
    stage_statuses["reviews"] = review_summary["status"]
    stage_docs["reviews"] = review_summary

    # Phase 4: cut_draft.
    if not stage_enabled("cut_draft"):
        cut_summary = _skip_stage(
            database,
            production_id,
            "cut_draft",
            skip_reason("cut_draft"),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
            {
                "cut_id": None,
                "cut": None,
                "render_ids": [],
                "missing_shot_ids": [],
                "frozen": False,
            },
        )
    elif render_summary.get("status") == "skipped":
        cut_summary = _skip_stage(
            database,
            production_id,
            "cut_draft",
            render_summary.get("reason", "renders skipped"),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
            {
                "cut_id": None,
                "cut": None,
                "render_ids": [],
                "missing_shot_ids": [],
                "frozen": False,
            },
        )
    else:
        cut_started = now_iso()
        try:
            cut_summary = delivery_bridge.run_cut_draft_stage(
                database,
                request,
                user,
                ctx,
                production_id,
                render_summary=render_summary,
            )
        except Exception as exc:
            cut_summary = {
                "status": "failed",
                "reason": "cut_draft_failed",
                "created": False,
                "reused": False,
                "cut_id": None,
                "cut": None,
                "render_ids": [],
                "missing_shot_ids": [],
                "frozen": False,
                "error": _safe_error(exc),
                "reasons": [{**_safe_error(exc), "code": "cut_draft_failed"}],
                "strict_failure": {"code": "cut_draft_failed", "status": 422, "details": {}},
            }
        _update_stage(
            database,
            production_id,
            "cut_draft",
            cut_summary["status"],
            cut_summary,
            started_at=cut_started,
            finished_at=now_iso(),
        )
        _record_stage_event(
            database,
            production_id,
            episode_id_ctx,
            series_id,
            "cut_draft",
            cut_summary["status"],
            user.agent,
            {
                "cut_id": cut_summary.get("cut_id"),
                "created": cut_summary.get("created"),
                "reason": cut_summary.get("reason"),
            },
        )
    stage_statuses["cut_draft"] = cut_summary["status"]
    stage_docs["cut_draft"] = cut_summary

    # Phase 5: assemble.
    if not stage_enabled("assemble"):
        assemble_summary = _skip_stage(
            database,
            production_id,
            "assemble",
            skip_reason("assemble"),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
            {
                "cut_id": cut_summary.get("cut_id"),
                "executed": False,
                "degraded": False,
                "reasons": [],
            },
        )
    else:
        assemble_started = now_iso()
        try:
            execute_assemble = bool(payload.get("assemble_execute"))
            assemble_summary = delivery_bridge.run_assemble_stage(
                database,
                request,
                user,
                ctx,
                production_id,
                cut_summary,
                execute=execute_assemble,
                priority=int(payload.get("priority") or 0),
            )
        except Exception as exc:
            error = _safe_error(exc)
            assemble_summary = {
                "status": "failed",
                "reason": "assemble_failed",
                "cut_id": cut_summary.get("cut_id"),
                "created": False,
                "reused": False,
                "executed": False,
                "degraded": False,
                "reasons": [{**error, "code": "assemble_failed"}],
                "error": error,
                "strict_failure": {"code": "assemble_failed", "status": 422, "details": {}},
            }
        _update_stage(
            database,
            production_id,
            "assemble",
            assemble_summary["status"],
            assemble_summary,
            started_at=assemble_started,
            finished_at=now_iso(),
        )
        _record_stage_event(
            database,
            production_id,
            episode_id_ctx,
            series_id,
            "assemble",
            assemble_summary["status"],
            user.agent,
            {
                "cut_id": assemble_summary.get("cut_id"),
                "executed": bool(assemble_summary.get("executed")),
                "degraded": bool(assemble_summary.get("degraded")),
                "reasons": [
                    reason.get("code")
                    for reason in assemble_summary.get("reasons") or []
                    if isinstance(reason, Mapping)
                ],
            },
        )
    stage_statuses["assemble"] = assemble_summary["status"]
    stage_docs["assemble"] = assemble_summary

    # Phase 6: subtitles.
    retime = bool(payload.get("subtitles_retime", True))
    if not stage_enabled("subtitles"):
        subtitles_summary = _skip_stage(
            database,
            production_id,
            "subtitles",
            skip_reason("subtitles"),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
            {
                "cut_id": cut_summary.get("cut_id"),
                "artifacts": [],
                "reasons": [],
            },
        )
    else:
        subtitles_started = now_iso()
        try:
            subtitles_summary = delivery_bridge.run_subtitles_stage(
                database,
                request,
                user,
                ctx,
                production_id,
                cut_summary,
                retime=retime,
            )
        except Exception as exc:
            error = _safe_error(exc)
            subtitles_summary = {
                "status": "failed",
                "reason": "subtitles_failed",
                "cut_id": cut_summary.get("cut_id"),
                "created": False,
                "reused": False,
                "reasons": [{**error, "code": "subtitles_failed"}],
                "error": error,
                "artifacts": [],
                "strict_failure": {"code": "subtitles_failed", "status": 422, "details": {}},
            }
        _update_stage(
            database,
            production_id,
            "subtitles",
            subtitles_summary["status"],
            subtitles_summary,
            started_at=subtitles_started,
            finished_at=now_iso(),
        )
        _record_stage_event(
            database,
            production_id,
            episode_id_ctx,
            series_id,
            "subtitles",
            subtitles_summary["status"],
            user.agent,
            {
                "cut_id": subtitles_summary.get("cut_id"),
                "version": subtitles_summary.get("version"),
                "reason": subtitles_summary.get("reason"),
            },
        )
    stage_statuses["subtitles"] = subtitles_summary["status"]
    stage_docs["subtitles"] = subtitles_summary

    # Phase 7: dialogue_check.
    if not stage_enabled("dialogue_check"):
        dialogue_summary = _skip_stage(
            database,
            production_id,
            "dialogue_check",
            skip_reason("dialogue_check"),
            started_stamp,
            episode_id_ctx,
            series_id,
            user.agent,
            {
                "cut_id": cut_summary.get("cut_id"),
                "verdict": None,
                "flags": [],
                "reasons": [],
            },
        )
    else:
        dialogue_started = now_iso()
        try:
            dialogue_summary = delivery_bridge.run_dialogue_stage(
                database,
                request,
                user,
                ctx,
                production_id,
                cut_summary,
                retime=retime,
            )
        except Exception as exc:
            error = _safe_error(exc)
            dialogue_summary = {
                "status": "failed",
                "reason": "dialogue_check_failed",
                "cut_id": cut_summary.get("cut_id"),
                "created": False,
                "reused": False,
                "verdict": None,
                "flags": [],
                "reasons": [{**error, "code": "dialogue_check_failed"}],
                "error": error,
                "artifacts": [],
                "strict_failure": {
                    "code": "dialogue_check_failed",
                    "status": 422,
                    "details": {},
                },
            }
        _update_stage(
            database,
            production_id,
            "dialogue_check",
            dialogue_summary["status"],
            dialogue_summary,
            started_at=dialogue_started,
            finished_at=now_iso(),
        )
        _record_stage_event(
            database,
            production_id,
            episode_id_ctx,
            series_id,
            "dialogue_check",
            dialogue_summary["status"],
            user.agent,
            {
                "cut_id": dialogue_summary.get("cut_id"),
                "verdict": dialogue_summary.get("verdict"),
                "flags": dialogue_summary.get("flag_count", len(dialogue_summary.get("flags") or [])),
                "reason": dialogue_summary.get("reason"),
            },
        )
    stage_statuses["dialogue_check"] = dialogue_summary["status"]
    stage_docs["dialogue_check"] = dialogue_summary

    handoff = _build_handoff(
        production_id=production_id,
        episode_id=episode_id_ctx,
        reviews_summary=review_summary,
        cut_summary=cut_summary,
        assemble_summary=assemble_summary,
        subtitles_summary=subtitles_summary,
        dialogue_summary=dialogue_summary,
    )
    final_status = _compute_final_status(
        stage_statuses,
        target=target,
        reviews_summary=review_summary,
        cut_summary=cut_summary,
        prompt_writing=prompt_writing,
    )
    artifacts = handoff.get("artifacts") or []
    result_doc = {
        "prompt_tasks": prompt_summary,
        "prompt_writing": prompt_writing,
        "renders": render_summary,
        "reviews": review_summary,
        "cut_draft": cut_summary,
        "assemble": assemble_summary,
        "subtitles": subtitles_summary,
        "dialogue_check": dialogue_summary,
        "stages": stage_statuses,
        "pending_review_ids": handoff.get("pending_review_ids") or [],
        "cut_id": handoff.get("cut_id"),
        "artifacts": artifacts,
        "handoff": handoff,
        "links": handoff.get("links") or {},
        "not_implemented": list(NOT_IMPLEMENTED),
    }
    strict_error = _strict_failure(stage_docs) if strict else None
    job_status = final_status
    job_error = None
    if strict_error is not None:
        stage_name, failure = strict_error
        job_status = "failed"
        job_error = json.dumps(
            {
                "code": failure.get("code"),
                "stage": stage_name,
                "details": failure.get("details") or {},
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    finished_stamp = now_iso()
    with database.write() as db:
        db.execute(
            """UPDATE production_job
               SET status=?, current_stage=?, result_json=?, error=?, finished_at=?, updated_at=?
               WHERE id=?""",
            (
                job_status,
                target,
                json.dumps(result_doc, ensure_ascii=False, sort_keys=True),
                job_error,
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
                "episode_id": episode_id_ctx,
                "series_id": series_id,
                "status": job_status,
                "current_stage": target,
                "stages": stage_statuses,
                "pending_review_ids": result_doc["pending_review_ids"],
                "cut_id": result_doc["cut_id"],
                "actor": user.agent,
            },
            series_id,
        )
    if strict_error is not None:
        stage_name, failure = strict_error
        details = dict(failure.get("details") or {})
        details.update(
            {
                "production_id": production_id,
                "stage": stage_name,
                "stages": stage_statuses,
            }
        )
        status_code = int(failure.get("status") or 422)
        if status_code not in (409, 422):
            status_code = 422
        raise Error(str(failure.get("code") or "produce_stage_failed"), status_code, **details)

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
    "UNTIL_TARGETS",
    "get_production",
    "produce",
]
