"""FastAPI routes for series, episodes, storyboards and prompt tasks."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse

from ..core import idempotency
from ..core.auth import Principal, require
from ..core.errors import Error
from ..core.models import ApiError, Conflict
from . import service, window_service
from .generator import DeterministicStoryboardGenerator, StoryboardGenerator
from .migrations import ensure_schema
from .models import (
    AudioPolicyUpdate,
    DiffResponse,
    EpisodeCreate,
    EpisodeOut,
    EpisodeSummary,
    GenerateAccepted,
    GenerateScriptRequest,
    PromptTaskCreate,
    PromptTaskCreateResponse,
    PromptTaskListResponse,
    RuleSet,
    ScriptValidate,
    ScriptVersionOut,
    ScriptVersionSummary,
    ScriptWrite,
    SeriesCreate,
    SeriesOut,
    SeriesUpdate,
    ValidationResult,
    WindowPlanRequest,
)
from .provider_generator import build_provider_generator
from .rules import RULESETS


def ensure_ready(request: Request) -> None:
    """Run the pipeline schema extensions once per app instance."""
    if getattr(request.app.state, "pipeline_schema_ready", False):
        return
    with request.app.state.db.write() as db:
        ensure_schema(db)
    request.app.state.pipeline_schema_ready = True


def get_generator(request: Request) -> StoryboardGenerator:
    generator = getattr(request.app.state, "storyboard_generator", None)
    if generator is not None:
        return generator
    provider_generator = build_provider_generator(request)
    if provider_generator is not None:
        return provider_generator
    return DeterministicStoryboardGenerator()


def flush_provider_usage(request: Request, generator: StoryboardGenerator) -> None:
    """Persist provider usage recorded during a transaction-bound generation."""

    pop_usage = getattr(generator, "pop_usage", None)
    if not callable(pop_usage):
        return
    records = pop_usage()
    if not records:
        return
    generation = getattr(request.app.state, "generation", None)
    providers = getattr(generation, "providers", None)
    if providers is None:
        return
    for record in records:
        try:
            providers.record_call(
                task=record["task"],
                provider=record["provider"],
                model=record["model"],
                episode=record["episode"],
                usage=record.get("usage"),
                cost_microcredits=int(record.get("cost_microcredits") or 0),
                data_types=("text",),
                content_hash="",
                request_id=record.get("request_id"),
                model_snapshot=record.get("model_snapshot"),
                latency_ms=int(record.get("latency_ms") or 0),
                status=record.get("status", "ok"),
                series_id=record.get("series_id"),
            )
        except Exception:
            continue


router = APIRouter(
    prefix="/api/v1",
    tags=["pipeline"],
    dependencies=[Depends(ensure_ready)],
    responses={409: {"model": Conflict}, 422: {"model": ApiError}},
)
Producer = Annotated[Principal, Depends(require("produce"))]
Reader = Annotated[Principal, Depends(require("read"))]
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]
Generator = Annotated[StoryboardGenerator, Depends(get_generator)]


def _mutate(request, user, key, body, action):
    with request.app.state.db.write() as db:
        if key is None:
            data, status = action(db)
        else:
            content = [
                request.method,
                request.url.path,
                body.model_dump(mode="json") if body is not None else None,
            ]
            data, status = idempotency.execute(
                db,
                f"pipeline:{user.id}",
                key,
                content,
                lambda: action(db),
            )
    return JSONResponse(data, status)


# --------------------------------------------------------------------------- series


@router.get("/series", response_model=list[SeriesOut])
def list_series(request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.list_series(db, user)


@router.post("/series", response_model=SeriesOut, status_code=201)
def create_series(
    request: Request,
    user: Producer,
    body: SeriesCreate,
    key: OptionalKey = None,
):
    return _mutate(
        request,
        user,
        key,
        body,
        lambda db: (service.create_series(db, user, body), 201),
    )


@router.get("/series/{series_id}", response_model=SeriesOut)
def get_series(series_id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_series(db, user, series_id)


@router.patch("/series/{series_id}", response_model=SeriesOut)
def update_series(
    series_id: str,
    request: Request,
    user: Producer,
    body: SeriesUpdate,
    key: OptionalKey = None,
):
    return _mutate(
        request,
        user,
        key,
        body,
        lambda db: (service.update_series(db, user, series_id, body), 200),
    )


@router.put("/series/{series_id}/audio-policy", response_model=SeriesOut)
def update_audio_policy(
    series_id: str,
    request: Request,
    user: Producer,
    body: AudioPolicyUpdate,
    key: OptionalKey = None,
):
    return _mutate(
        request,
        user,
        key,
        body,
        lambda db: (service.update_audio_policy(db, user, series_id, body), 200),
    )


@router.get("/rule-sets", response_model=list[RuleSet])
def list_rule_sets(request: Request, user: Reader):
    del request, user
    return [ruleset.model_dump(mode="json") for ruleset in RULESETS.values()]


@router.get("/rule-sets/{version}", response_model=RuleSet)
def get_rule_set(version: str, request: Request, user: Reader):
    del request, user
    ruleset = RULESETS.get(version)
    if ruleset is None:
        raise Error("not_found", 404, rule_set_version=version)
    return ruleset.model_dump(mode="json")


# --------------------------------------------------------------------------- episodes


@router.get("/series/{series_id}/episodes", response_model=list[EpisodeSummary])
def list_episodes(series_id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.list_episodes(db, user, series_id)


@router.post(
    "/series/{series_id}/episodes", response_model=EpisodeOut, status_code=201
)
def create_episode(
    series_id: str,
    request: Request,
    user: Producer,
    body: EpisodeCreate,
    key: OptionalKey = None,
):
    return _mutate(
        request,
        user,
        key,
        body,
        lambda db: (service.create_episode(db, user, series_id, body), 201),
    )


@router.get("/episodes/{episode_id}", response_model=EpisodeOut)
def get_episode(episode_id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_episode(db, user, episode_id)


# --------------------------------------------------------------------------- script / storyboard


@router.get("/episodes/{episode_id}/script", response_model=ScriptVersionOut)
def get_script(episode_id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_current_storyboard(db, user, episode_id)


@router.get("/episodes/{episode_id}/storyboard", response_model=ScriptVersionOut)
def get_storyboard(episode_id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_current_storyboard(db, user, episode_id)


@router.put("/episodes/{episode_id}/script", response_model=ScriptVersionOut)
def put_script(
    episode_id: str,
    request: Request,
    user: Producer,
    body: ScriptWrite,
    key: OptionalKey = None,
):
    return _mutate(
        request,
        user,
        key,
        body,
        lambda db: (service.write_script(db, user, episode_id, body), 200),
    )


@router.post(
    "/episodes/{episode_id}/storyboard",
    response_model=ScriptVersionOut,
    status_code=201,
)
def post_storyboard(
    episode_id: str,
    request: Request,
    user: Producer,
    body: ScriptWrite,
    key: OptionalKey = None,
):
    return _mutate(
        request,
        user,
        key,
        body,
        lambda db: (service.write_script(db, user, episode_id, body), 201),
    )


@router.post(
    "/episodes/{episode_id}/script:validate", response_model=ValidationResult
)
def validate_script(
    episode_id: str,
    request: Request,
    user: Reader,
    body: ScriptValidate,
):
    with request.app.state.db.connect() as db:
        return service.validate_script(db, user, episode_id, body)


@router.post(
    "/episodes/{episode_id}/script:generate", response_model=GenerateAccepted
)
def generate_script(
    episode_id: str,
    request: Request,
    user: Producer,
    body: GenerateScriptRequest,
    generator: Generator,
    key: OptionalKey = None,
):
    try:
        return _mutate(
            request,
            user,
            key,
            body,
            lambda db: (
                service.generate_script(db, user, episode_id, body, generator),
                200,
            ),
        )
    finally:
        flush_provider_usage(request, generator)


@router.get(
    "/episodes/{episode_id}/script/versions",
    response_model=list[ScriptVersionSummary],
)
def list_versions(episode_id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.list_versions(db, user, episode_id)


@router.get(
    "/episodes/{episode_id}/script/versions/{version}",
    response_model=ScriptVersionOut,
)
def get_version(episode_id: str, version: int, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.get_version(db, user, episode_id, version)


@router.get("/episodes/{episode_id}/script/diff", response_model=DiffResponse)
def diff_versions(
    episode_id: str,
    request: Request,
    user: Reader,
    from_version: int = Query(..., ge=1),
    to_version: int = Query(..., ge=1),
):
    with request.app.state.db.connect() as db:
        return service.diff_versions(
            db, user, episode_id, from_version, to_version
        )


# --------------------------------------------------------------------------- prompt tasks


@router.post("/pipeline/window-plan")
def pipeline_window_plan(user: Reader, body: WindowPlanRequest):
    """Plan tela generation windows and split/validate per-window prompts."""

    del user
    return window_service.plan_prompt_windows(
        body.total_frames,
        prompt=body.prompt,
        beats=body.beats,
        segments=body.segments,
        source_prompt=body.source_prompt,
        window_frames=body.window_frames,
        overlap_frames=body.overlap_frames,
        vram_gb=body.vram_gb,
        fps=body.fps,
        schema=body.prompt_schema,
        continuation_style=body.continuation_style,
        windowed=body.windowed,
        include_template=body.include_template,
    )


@router.post(
    "/episodes/{episode_id}/prompt-tasks",
    response_model=PromptTaskCreateResponse,
    status_code=201,
)
def create_prompt_tasks(
    episode_id: str,
    request: Request,
    user: Producer,
    body: PromptTaskCreate,
    key: OptionalKey = None,
):
    return _mutate(
        request,
        user,
        key,
        body,
        lambda db: (
            service.create_prompt_tasks(db, user, episode_id, body),
            201,
        ),
    )


@router.get(
    "/episodes/{episode_id}/prompt-tasks",
    response_model=PromptTaskListResponse,
)
def list_prompt_tasks(episode_id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return service.list_episode_prompt_tasks(db, user, episode_id)
