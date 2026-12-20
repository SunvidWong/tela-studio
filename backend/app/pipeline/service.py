"""Business services for series, episodes, storyboards and prompt tasks."""

from __future__ import annotations

import json
import sqlite3

from ..core import events
from ..core.errors import Error
from . import repository as repo
from .diff import diff_scripts
from .generator import StoryboardGenerator, generate_with_retries
from .models import (
    DEFAULT_RULE_SET_VERSION,
    AudioPolicyUpdate,
    EpisodeCreate,
    GenerateScriptRequest,
    GenerationRequest,
    Problem,
    PromptTaskCreate,
    RuleSet,
    ScriptValidate,
    ScriptVersionOut,
    ScriptVersionSummary,
    SeriesCreate,
    SeriesUpdate,
    ShotBrief,
    Storyboard,
    ValidationResult,
)
from .prompt_tasks import (
    build_work_order,
    find_active_task,
    insert_prompt_task,
    list_episode_prompt_task_rows,
    prompt_task_row_to_out,
)
from .rules import (
    RULESETS,
    ShotRef,
    ValidationContext,
    get_ruleset,
    validate_storyboard,
)
from .window_service import plan_prompt_windows, windowing_summary


def resolve_ruleset(version: str | None) -> RuleSet:
    ruleset = get_ruleset(version or DEFAULT_RULE_SET_VERSION)
    if ruleset is None:
        raise Error("unknown_rule_set", 422, rule_set_version=version)
    return ruleset


def _loads(value: str | None, default):
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _series_row(conn: sqlite3.Connection, user, series_id: str) -> sqlite3.Row:
    row = repo.fetch_series_row(conn, series_id)
    if not row:
        raise Error("not_found", 404, series_id=series_id)
    user.check(row["id"])
    return row


def _episode_rows(
    conn: sqlite3.Connection, user, episode_id: str
) -> tuple[sqlite3.Row, sqlite3.Row]:
    episode = repo.fetch_episode_row(conn, episode_id)
    if not episode:
        raise Error("not_found", 404, episode_id=episode_id)
    series = repo.fetch_series_row(conn, episode["series_id"])
    if not series:
        raise Error("not_found", 404, episode_id=episode_id)
    user.check(series["id"])
    return episode, series


# --------------------------------------------------------------------------- series


def list_series(conn: sqlite3.Connection, user) -> list[dict]:
    return [
        repo.series_row_to_out(row)
        for row in repo.list_series_rows(conn, user.series)
    ]


def get_series(conn: sqlite3.Connection, user, series_id: str) -> dict:
    return repo.series_row_to_out(_series_row(conn, user, series_id))


def create_series(conn: sqlite3.Connection, user, payload: SeriesCreate) -> dict:
    series_id = payload.id or repo.new_id("ser")
    repo.check_id(series_id)
    user.check(series_id)
    row = repo.insert_series(conn, payload, series_id, user)
    return repo.series_row_to_out(row)


def update_series(
    conn: sqlite3.Connection, user, series_id: str, payload: SeriesUpdate
) -> dict:
    row = _series_row(conn, user, series_id)
    updated = repo.apply_series_update(conn, row, payload)
    return repo.series_row_to_out(updated)


def update_audio_policy(
    conn: sqlite3.Connection, user, series_id: str, payload: AudioPolicyUpdate
) -> dict:
    row = _series_row(conn, user, series_id)
    updated = repo.set_audio_policy(
        conn, row, payload.expected_version, str(payload.audio_policy)
    )
    return repo.series_row_to_out(updated)


# --------------------------------------------------------------------------- episodes


def list_episodes(conn: sqlite3.Connection, user, series_id: str) -> list[dict]:
    _series_row(conn, user, series_id)
    return [
        repo.episode_row_to_summary(row)
        for row in repo.list_episode_rows(conn, series_id)
    ]


def get_episode(conn: sqlite3.Connection, user, episode_id: str) -> dict:
    episode, _ = _episode_rows(conn, user, episode_id)
    return repo.episode_row_to_out(conn, episode)


def create_episode(
    conn: sqlite3.Connection, user, series_id: str, payload: EpisodeCreate
) -> dict:
    series = _series_row(conn, user, series_id)
    existing = repo.list_episode_rows(conn, series_id)
    if payload.number is not None:
        number = payload.number
    else:
        number = max(
            ((row["number"] or 0) for row in existing), default=0
        ) + 1
    episode_id = payload.id or f"{series_id}-EP{number:02d}"
    repo.check_id(episode_id)
    row = repo.insert_episode(conn, series, payload, episode_id, number)
    return repo.episode_row_to_out(conn, row)


# --------------------------------------------------------------------------- validation


def build_validation_context(
    conn: sqlite3.Connection,
    series_row: sqlite3.Row,
    episode_row: sqlite3.Row,
    ruleset: RuleSet,
) -> ValidationContext:
    shots = repo.list_shot_rows(conn, episode_row["id"])
    refs = [
        ShotRef(id=row["id"], position=row["position"] or index + 1)
        for index, row in enumerate(shots)
    ]
    frame_count = series_row["frame_count"] or ruleset.default_frame_count
    fps = series_row["fps"] or ruleset.default_fps
    return ValidationContext(
        series_id=series_row["id"],
        episode_id=episode_row["id"],
        frame_count=frame_count,
        fps=fps,
        shots=refs,
        characters=_loads(series_row["characters_json"], []),
        other_episode_targets=repo.other_episode_targets(
            conn, series_row["id"], episode_row["id"]
        ),
        episode_target_sentences=_loads(
            episode_row["target_sentences_json"], []
        ),
    )


def make_validation_result(
    problems: list[Problem],
    ruleset: RuleSet,
    frame_count: int,
    fps: float,
) -> dict:
    errors = [problem for problem in problems if problem.severity == "error"]
    return ValidationResult(
        valid=not errors,
        problems=problems,
        rule_set_version=ruleset.version,
        frame_count=frame_count,
        fps=fps,
        duration_seconds=round(frame_count / fps, 6),
        error_count=len(errors),
        warning_count=len(problems) - len(errors),
    ).model_dump(mode="json")


def _run_validation(
    conn: sqlite3.Connection,
    series_row: sqlite3.Row,
    episode_row: sqlite3.Row,
    script: Storyboard,
    ruleset: RuleSet,
) -> tuple[list[Problem], ValidationContext]:
    context = build_validation_context(conn, series_row, episode_row, ruleset)
    problems = validate_storyboard(script, context, ruleset)
    return problems, context


def validate_script(
    conn: sqlite3.Connection, user, episode_id: str, payload: ScriptValidate
) -> dict:
    episode, series = _episode_rows(conn, user, episode_id)
    version = payload.rule_set_version or series["rule_set_version"]
    ruleset = resolve_ruleset(version)
    problems, context = _run_validation(
        conn, series, episode, payload.script, ruleset
    )
    return make_validation_result(
        problems, ruleset, context.frame_count, context.fps
    )


def _persist_script_version(
    conn: sqlite3.Connection,
    series_row: sqlite3.Row,
    episode_row: sqlite3.Row,
    script: Storyboard,
    *,
    current_version: int,
    problems: list[Problem],
    ruleset: RuleSet,
    context: ValidationContext,
    source: str,
    generator: str | None = None,
    model: str | None = None,
    author_agent: str | None = None,
) -> dict:
    new_version = current_version + 1
    validation = make_validation_result(
        problems, ruleset, context.frame_count, context.fps
    )
    row = repo.insert_script_version(
        conn,
        series_row,
        episode_row,
        script,
        version=new_version,
        validation=validation,
        source=source,
        generator=generator,
        model=model,
        author_agent=author_agent,
    )
    return repo.script_version_row_to_out(row)


def write_script(
    conn: sqlite3.Connection, user, episode_id: str, payload
) -> dict:
    episode, series = _episode_rows(conn, user, episode_id)
    current = episode["current_script_version"] or 0
    if payload.expected_version != current:
        raise Error("stale_version", 409, current_version=current)
    ruleset = resolve_ruleset(series["rule_set_version"])
    problems, context = _run_validation(
        conn, series, episode, payload.script, ruleset
    )
    errors = [problem for problem in problems if problem.severity == "error"]
    if errors:
        raise Error(
            "invalid_script",
            422,
            problems=[problem.model_dump(mode="json") for problem in problems],
        )
    out = _persist_script_version(
        conn,
        series,
        episode,
        payload.script,
        current_version=current,
        problems=problems,
        ruleset=ruleset,
        context=context,
        source=payload.source,
        author_agent=user.agent,
    )
    return ScriptVersionOut(**out).model_dump(mode="json")


def generate_script(
    conn: sqlite3.Connection,
    user,
    episode_id: str,
    payload: GenerateScriptRequest,
    generator: StoryboardGenerator,
) -> dict:
    episode, series = _episode_rows(conn, user, episode_id)
    current = episode["current_script_version"] or 0
    if payload.expected_version != current:
        raise Error("stale_version", 409, current_version=current)
    ruleset = resolve_ruleset(series["rule_set_version"])
    context = build_validation_context(conn, series, episode, ruleset)
    shots = repo.list_shot_rows(conn, episode_id)
    shot_briefs = [
        ShotBrief(shot_id=row["id"], position=row["position"] or index + 1)
        for index, row in enumerate(shots)
    ]
    characters = (
        payload.characters
        if payload.characters
        else _loads(series["characters_json"], [])
    )
    request = GenerationRequest(
        series_id=series["id"],
        episode_id=episode_id,
        outline=payload.outline,
        target_sentences=payload.target_sentences,
        characters=characters or ["ollie"],
        scenes=payload.scenes,
        shots=shot_briefs,
        frame_count=context.frame_count,
        fps=context.fps,
        beats_per_segment=ruleset.beats_per_segment,
        min_target_occurrences=ruleset.min_target_occurrences,
    )
    result = generate_with_retries(
        generator, request, context=context, ruleset=ruleset, max_retries=2
    )
    attempts = [attempt.model_dump(mode="json") for attempt in result.attempts]
    if result.status != "accepted" or result.script is None:
        error = Error(
            "generation_rejected",
            422,
            attempts=attempts,
            generator=result.generator,
            problems=[problem.model_dump(mode="json") for problem in result.problems],
        )
        # ``status`` is reserved by core Error's signature, so set it explicitly.
        error.details["status"] = "rejected"
        raise error
    # Accepted script already passed validation inside the retry loop; re-run so
    # the stored validation result includes any warnings too.
    problems, context = _run_validation(
        conn, series, episode, result.script, ruleset
    )
    out = _persist_script_version(
        conn,
        series,
        episode,
        result.script,
        current_version=current,
        problems=problems,
        ruleset=ruleset,
        context=context,
        source="generated",
        generator=result.generator,
        model=getattr(generator, "model", None),
        author_agent=user.agent,
    )
    out.update({"status": "accepted", "attempts": attempts})
    return out


# --------------------------------------------------------------------------- storyboard / versions


def get_current_storyboard(
    conn: sqlite3.Connection, user, episode_id: str
) -> dict:
    episode, _series = _episode_rows(conn, user, episode_id)
    row = repo.fetch_current_script_row(conn, episode)
    if row:
        return repo.script_version_row_to_out(row)
    # Version 0 skeleton assembled from the initial shot storyboards.
    segments = []
    for shot in repo.list_shot_rows(conn, episode_id):
        if shot["storyboard_json"]:
            try:
                segments.append(
                    json.loads(shot["storyboard_json"])
                )
            except ValueError:
                continue
    script = Storyboard(
        target_sentences=_loads(episode["target_sentences_json"], []),
        segments=segments,
    )
    return {
        "episode_id": episode_id,
        "version": 0,
        "source": "skeleton",
        "script": script.model_dump(mode="json"),
        "validation": None,
        "generator": None,
        "model": None,
        "author_agent": None,
        "created_at": episode["created_at"],
    }


def list_versions(
    conn: sqlite3.Connection, user, episode_id: str
) -> list[dict]:
    _episode_rows(conn, user, episode_id)
    summaries: list[dict] = []
    for row in repo.list_script_version_rows(conn, episode_id):
        validation = _loads(row["validation_json"], {}) or {}
        script = Storyboard.model_validate_json(row["script_json"])
        summaries.append(
            ScriptVersionSummary(
                episode_id=row["episode_id"],
                version=row["version"],
                source=row["source"],
                valid=bool(validation.get("valid", True)),
                target_sentences=_loads(row["target_sentences_json"], []),
                segment_count=len(script.segments),
                generator=row["generator"],
                model=row["model"],
                author_agent=row["author_agent"],
                created_at=row["created_at"],
            ).model_dump(mode="json")
        )
    return summaries


def get_version(
    conn: sqlite3.Connection, user, episode_id: str, version: int
) -> dict:
    _episode_rows(conn, user, episode_id)
    row = repo.fetch_script_version_row(conn, episode_id, version)
    if not row:
        raise Error("not_found", 404, version=version)
    return repo.script_version_row_to_out(row)


def diff_versions(
    conn: sqlite3.Connection,
    user,
    episode_id: str,
    from_version: int,
    to_version: int,
) -> dict:
    _episode_rows(conn, user, episode_id)
    before_row = repo.fetch_script_version_row(conn, episode_id, from_version)
    after_row = repo.fetch_script_version_row(conn, episode_id, to_version)
    if not before_row or not after_row:
        raise Error(
            "not_found",
            404,
            from_version=from_version if not before_row else None,
            to_version=to_version if not after_row else None,
        )
    before_script = Storyboard.model_validate_json(before_row["script_json"])
    after_script = Storyboard.model_validate_json(after_row["script_json"])
    changes = diff_scripts(
        before_script.model_dump(mode="json"),
        after_script.model_dump(mode="json"),
    )
    return {
        "episode_id": episode_id,
        "from_version": from_version,
        "to_version": to_version,
        "identical": not changes,
        "changes": changes,
    }


# --------------------------------------------------------------------------- prompt tasks


def create_prompt_tasks(
    conn: sqlite3.Connection, user, episode_id: str, payload: PromptTaskCreate
) -> dict:
    episode, series = _episode_rows(conn, user, episode_id)
    current = episode["current_script_version"] or 0
    if (
        payload.expected_script_version is not None
        and payload.expected_script_version != current
    ):
        raise Error("stale_version", 409, current_version=current)
    if current <= 0:
        raise Error("script_missing", 409, episode_id=episode_id)
    version_row = repo.fetch_script_version_row(conn, episode_id, current)
    if not version_row:
        raise Error("script_missing", 409, episode_id=episode_id)
    script = Storyboard.model_validate_json(version_row["script_json"])
    ruleset = resolve_ruleset(series["rule_set_version"])
    problems, _ = _run_validation(conn, series, episode, script, ruleset)
    errors = [problem for problem in problems if problem.severity == "error"]
    if errors:
        raise Error(
            "invalid_script",
            422,
            problems=[problem.model_dump(mode="json") for problem in problems],
        )
    shots = repo.list_shot_rows(conn, episode_id)
    shot_by_id = {row["id"]: row for row in shots}
    ordered_ids = [row["id"] for row in shots]
    if payload.shot_ids is None:
        selected_ids = ordered_ids
    else:
        if len(set(payload.shot_ids)) != len(payload.shot_ids):
            raise Error("invalid_input", 422, fields=["shot_ids"], message="duplicate shot_ids")
        for shot_id in payload.shot_ids:
            if shot_id not in shot_by_id:
                raise Error("not_found", 404, shot_id=shot_id)
        selected_ids = payload.shot_ids
    segments_by_shot = {segment.shot_id: segment for segment in script.segments}
    series_dict = {
        "id": series["id"],
        "frame_count": series["frame_count"] or ruleset.default_frame_count,
        "fps": series["fps"] or ruleset.default_fps,
        "audio_policy": series["audio_policy"],
    }
    episode_dict = {"id": episode["id"]}
    created: list[dict] = []
    windowed_tasks: list[dict] = []
    window_requested = bool(
        payload.windowed
        or payload.window_frames is not None
        or payload.vram_gb is not None
    )
    for shot_id in selected_ids:
        segment = segments_by_shot.get(shot_id)
        if segment is None:
            raise Error("invalid_script", 422, shot_id=shot_id, message="missing segment")
        existing = find_active_task(conn, shot_id, payload.type)
        if existing:
            raise Error(
                "task_exists",
                409,
                task_id=existing["id"],
                shot_id=shot_id,
                type=payload.type,
            )
        shot_row = shot_by_id[shot_id]
        shot_dict = {
            "id": shot_row["id"],
            "position": shot_row["position"],
            "mode": shot_row["mode"],
        }
        work_order, validation_spec = build_work_order(
            series=series_dict,
            episode=episode_dict,
            shot=shot_dict,
            segment=segment,
            script_version=current,
            ruleset=ruleset,
            prompt_type=payload.type,
        )
        if window_requested and payload.type == "video":
            window_plan = plan_prompt_windows(
                work_order["frame_count"],
                beats=segment.beats,
                window_frames=payload.window_frames,
                overlap_frames=payload.window_overlap_frames,
                vram_gb=payload.vram_gb,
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
                windowed_tasks.append(
                    {
                        "shot_id": shot_id,
                        "window_count": window_block["window_count"],
                        "window_frames": window_block["window_frames"],
                        "overlap_frames": window_block["overlap_frames"],
                        "segment_count": len(window_block["segments"]),
                    }
                )
        task_id = repo.new_id("pt")
        row = insert_prompt_task(
            conn,
            task_id=task_id,
            shot_id=shot_id,
            prompt_type=payload.type,
            payload=work_order,
            validation_spec=validation_spec,
            source=work_order["rules"]["required_source"],
            skill_version=work_order["rules"]["required_skill_version"],
        )
        events.append(
            conn,
            "prompt_task.opened",
            task_id,
            {
                "series_id": series["id"],
                "episode_id": episode_id,
                "shot_id": shot_id,
                "type": payload.type,
                "script_version": current,
            },
            series["id"],
        )
        created.append(prompt_task_row_to_out(row, episode_id=episode_id))
    response = {
        "episode_id": episode_id,
        "script_version": current,
        "type": payload.type,
        "count": len(created),
        "tasks": created,
    }
    if windowed_tasks:
        response["windowing"] = {
            "enabled": True,
            "tasks": windowed_tasks,
        }
    return response


def list_episode_prompt_tasks(
    conn: sqlite3.Connection, user, episode_id: str
) -> dict:
    _episode_rows(conn, user, episode_id)
    rows = list_episode_prompt_task_rows(conn, episode_id)
    tasks = [prompt_task_row_to_out(row) for row in rows]
    return {"episode_id": episode_id, "count": len(tasks), "tasks": tasks}


__all__ = [
    "RULESETS",
    "create_episode",
    "create_prompt_tasks",
    "create_series",
    "get_current_storyboard",
    "get_episode",
    "get_series",
    "get_version",
    "list_episodes",
    "list_series",
    "list_versions",
    "update_audio_policy",
    "update_series",
    "validate_script",
    "write_script",
]
