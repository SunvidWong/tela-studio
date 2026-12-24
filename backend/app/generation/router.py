"""FastAPI router for W2 generation / engine / provider API (prefix ``/api/v1``)."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from app.core.auth import Principal, require
from app.core.errors import Error
from app.engine.tela_messages import CATEGORIES, catalog, error_detail
from app.engine.tela_serve import TelaServeError, TelaServeProfile
from app.providers import setup as provider_setup
from app.providers.setup_schemas import (
    SetupConnectionTestRequest,
    SetupDraftRequest,
    SetupSaveRequest,
)

from .prompt_gate import enforce_render_prompt_gate
from .schemas import (
    ErrorExplainRequest,
    FreeRenderRequest,
    JobCancelRequest,
    JobPatchRequest,
    JobStatus,
    ModelRoutePatch,
    RetakeRequest,
    RouteBody,
    ServeCancelRequest,
    ServeStartRequest,
    ServeStopRequest,
    ShotRenderRequest,
)

router = APIRouter(prefix="/api/v1")


def require_any(*scopes: str):
    """Accept a token holding any one of ``scopes`` (core ``require`` semantics)."""
    checks = [require(scope) for scope in scopes]
    bearer = HTTPBearer(auto_error=False)

    def authenticate(request: Request, credentials=Depends(bearer)):
        if credentials is None:
            raise Error("unauthorized", 401)
        denied: Error | None = None
        for check in checks:
            try:
                return check(request, credentials)
            except Error as exc:
                if exc.code not in ("unauthorized", "forbidden"):
                    raise
                denied = denied or exc
        raise denied or Error("forbidden", 403)

    return authenticate


Producer = Annotated[Principal, Depends(require("produce"))]
Reader = Annotated[Principal, Depends(require("read"))]
ProduceOrAdmin = Annotated[Principal, Depends(require_any("produce", "admin"))]
ModelsOrAdmin = Annotated[Principal, Depends(require_any("models", "admin"))]
AdminOnly = Annotated[Principal, Depends(require("admin"))]
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]
TaskName = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]


def _rt(request: Request):
    return request.app.state.generation


def _serve_error(exc: TelaServeError) -> Error:
    return Error(exc.code, exc.status, **exc.to_error_detail())


# -- engines -------------------------------------------------------------
@router.get("/engines")
def list_engines(request: Request, user: Reader):
    return _rt(request).service.list_engines()


@router.post("/engines/{engine_id}/probe")
def probe_engine(engine_id: str, request: Request, user: ProduceOrAdmin):
    return _rt(request).service.probe_engine(engine_id)


@router.post("/engines/{engine_id}/free")
def free_engine(engine_id: str, request: Request, user: ProduceOrAdmin):
    return _rt(request).service.free_engine(engine_id)


# -- tela serve process lifecycle ---------------------------------------
@router.get("/engines/tela/serve")
def tela_serve_status(request: Request, user: Reader):
    return _rt(request).service.tela_serve_status()


@router.get("/engines/tela/serve/logs")
def tela_serve_logs(request: Request, user: Reader, tail: int = Query(default=100, ge=0, le=600)):
    return _rt(request).service.tela_serve_logs(tail)


@router.post("/engines/tela/serve/start", status_code=202)
async def tela_serve_start(
    request: Request,
    user: AdminOnly,
    body: ServeStartRequest | None = None,
):
    service = _rt(request).service
    try:
        profile = None if body is None else TelaServeProfile.from_mapping(body.model_dump())
        return service.tela_serve_start(profile)
    except TelaServeError as exc:
        raise _serve_error(exc) from exc
    except ValueError as exc:
        raise Error("invalid_profile", 422, message=str(exc)) from exc


@router.post("/engines/tela/serve/stop")
async def tela_serve_stop(
    request: Request,
    user: AdminOnly,
    body: ServeStopRequest | None = None,
):
    reason = body.reason if body is not None else "api"
    try:
        return await _rt(request).service.tela_serve_stop(reason)
    except TelaServeError as exc:
        raise _serve_error(exc) from exc


@router.post("/engines/tela/serve/cancel")
async def tela_serve_cancel(
    request: Request,
    body: ServeCancelRequest,
    user: ProduceOrAdmin,
):
    try:
        return await _rt(request).service.tela_cancel_render(
            user, body.job_id, force_restart=body.force_restart
        )
    except TelaServeError as exc:
        raise _serve_error(exc) from exc


# -- engine error catalog ------------------------------------------------
@router.get("/engine/errors")
def list_engine_errors(user: Reader):
    items = catalog()
    return {"count": len(items), "categories": CATEGORIES, "errors": items}


@router.post("/engine/errors/explain")
def explain_engine_error(body: ErrorExplainRequest, user: Reader):
    return error_detail(body.text, tail=body.tail, lines=body.lines)


# -- generation submissions ---------------------------------------------
@router.post("/shots/{shot_id}/render", status_code=202)
def render_shot(
    shot_id: str,
    body: ShotRenderRequest,
    request: Request,
    user: Producer,
    key: OptionalKey = None,
):
    enforce_render_prompt_gate(request, user, shot_id, body)
    payload, status = _rt(request).service.submit_shot_render(
        request, user, shot_id, body, key
    )
    return JSONResponse(payload, status)


@router.post("/shots/{shot_id}/retake", status_code=202)
def retake_shot(
    shot_id: str,
    body: RetakeRequest,
    request: Request,
    user: Producer,
    key: OptionalKey = None,
):
    payload, status = _rt(request).service.submit_retake(
        request, user, shot_id, body, key
    )
    return JSONResponse(payload, status)


@router.post("/renders", status_code=202)
def free_render(
    body: FreeRenderRequest,
    request: Request,
    user: Producer,
    key: OptionalKey = None,
):
    payload, status = _rt(request).service.submit_free_render(
        request, user, body, key
    )
    return JSONResponse(payload, status)


@router.get("/renders/{render_id}")
def get_render(render_id: str, request: Request, user: Reader):
    return _rt(request).service.get_render(user, render_id)


@router.delete("/renders/{id}")
def delete_render(
    id: str,
    request: Request,
    user: ProduceOrAdmin,
    force: bool = Query(default=False),
    cascade: bool = Query(default=False),
    force_unblock: bool = Query(default=False),
    unblock_reason: str | None = Query(default=None, min_length=3, max_length=240),
):
    return _rt(request).service.delete_render(
        user,
        id,
        force=force,
        cascade=cascade,
        force_unblock=force_unblock,
        unblock_reason=unblock_reason,
    )


@router.get("/shots/{shot_id}/renders")
def list_shot_renders(shot_id: str, request: Request, user: Reader):
    return _rt(request).service.list_shot_renders(user, shot_id)


# -- jobs ----------------------------------------------------------------
@router.get("/jobs")
def list_jobs(
    request: Request,
    user: Reader,
    status: JobStatus | None = Query(default=None),
):
    return _rt(request).service.list_jobs(user, status)


@router.get("/jobs/{job_id}")
def get_job(job_id: str, request: Request, user: Reader):
    return _rt(request).service.get_job(user, job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: str,
    request: Request,
    user: Producer,
    body: JobCancelRequest | None = None,
):
    expected = body.expected_version if body is not None else None
    return _rt(request).service.cancel_job(user, job_id, expected)


@router.patch("/jobs/{job_id}")
def patch_job(job_id: str, body: JobPatchRequest, request: Request, user: Producer):
    return _rt(request).service.patch_job(user, job_id, body)


# -- providers / routes / usage -----------------------------------------
@router.get("/providers")
def list_providers(request: Request, user: Reader):
    runtime = _rt(request)
    runtime.init()
    return {
        "providers": runtime.providers.list_providers(),
        "registration": runtime.providers.registration_status(),
    }


@router.get("/providers/setup")
def list_provider_setups(request: Request, user: Reader):
    """Saved non-secret provider setup drafts (never includes API keys)."""

    setups = provider_setup.list_setups(request.app.state.db)
    return {"setups": setups, "count": len(setups)}


@router.post("/providers/setup:draft")
def provider_setup_draft(body: SetupDraftRequest, request: Request, user: ModelsOrAdmin):
    """Parse pasted API docs into a provider/adapter draft (does not save)."""

    runtime = _rt(request)
    runtime.init()
    return provider_setup.build_draft(
        runtime.providers,
        docs=body.docs,
        kind=body.kind,
        provider_id=body.provider_id,
        name=body.name,
        task=body.task,
        prefer_llm=body.prefer_llm,
        provider=body.provider,
        model=body.model,
    )


@router.post("/providers/setup:test")
def provider_setup_test(body: SetupConnectionTestRequest, request: Request, user: ModelsOrAdmin):
    """One-shot connectivity/models probe for a draft; the key is never saved."""

    if body.allow_private and not user.has_scope("admin"):
        raise Error("forbidden", 403, reason="allow_private_requires_admin")
    transport = getattr(request.app.state, "provider_setup_transport", None)
    resolver = getattr(request.app.state, "provider_setup_resolver", None)
    return provider_setup.test_connection(
        body, transport=transport, resolver=resolver
    )


@router.post("/providers/setup:save")
def provider_setup_save(body: SetupSaveRequest, request: Request, user: ModelsOrAdmin):
    """Persist a non-secret provider setup draft (API keys are never accepted)."""

    return provider_setup.save_setup(
        request.app.state.db,
        body,
        actor=user.agent,
    )


@router.get("/providers/{provider_id}/models")
def provider_models(provider_id: str, request: Request, user: Reader):
    runtime = _rt(request)
    runtime.init()
    return runtime.providers.list_models(provider_id)


@router.post("/providers/{provider_id}/test")
def test_provider(provider_id: str, request: Request, user: ModelsOrAdmin):
    runtime = _rt(request)
    runtime.init()
    return runtime.providers.test_provider(provider_id)


@router.get("/model-routes")
def list_routes(request: Request, user: Reader):
    runtime = _rt(request)
    runtime.init()
    routes = runtime.providers.list_routes()
    return {"routes": routes, "count": len(routes)}


@router.get("/model-routes/{task}")
def get_route(task: TaskName, request: Request, user: Reader):
    runtime = _rt(request)
    runtime.init()
    return runtime.providers.get_route(task)


@router.post("/model-routes/{task}")
def save_route(
    task: TaskName, body: RouteBody, request: Request, user: AdminOnly
):
    runtime = _rt(request)
    runtime.init()
    return runtime.providers.save_route(
        task, body, agent=user.agent, create=True, allow_create=True
    )


@router.patch("/model-routes")
def patch_route(body: ModelRoutePatch, request: Request, user: AdminOnly):
    runtime = _rt(request)
    runtime.init()
    return runtime.providers.save_route(
        body.task, body, agent=user.agent, create=False, allow_create=False
    )


@router.get("/usage")
def usage(
    request: Request,
    user: Reader,
    provider: str | None = Query(default=None),
    task: str | None = Query(default=None),
    episode: str | None = Query(default=None),
    status: str | None = Query(default=None),
):
    runtime = _rt(request)
    runtime.init()
    return runtime.providers.usage(
        provider=provider, task=task, episode=episode, status=status
    )
