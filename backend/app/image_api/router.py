"""FastAPI routes for ComfyUI local image generation (prefix ``/api/v1``)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from ..core.auth import Principal, require
from ..core.errors import Error
from . import service
from .schemas import ImageGenerateRequest

_bearer = HTTPBearer(auto_error=False)
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]


def require_any(*scopes: str):
    """Accept a token holding any one of ``scopes`` (core ``require`` rules)."""

    checks = tuple(require(scope) for scope in scopes)

    def authenticate(request: Request, credentials=Depends(_bearer)):
        if credentials is None:
            raise Error("unauthorized", 401)
        last: Error | None = None
        for check in checks:
            try:
                return check(request, credentials)
            except Error as exc:
                if exc.code not in ("unauthorized", "forbidden"):
                    raise
                last = exc
        raise last or Error("forbidden", 403)

    return authenticate


router = APIRouter(prefix="/api/v1", dependencies=[Depends(service.ensure_ready)])

Reader = Annotated[Principal, Depends(require_any("read", "admin"))]
Producer = Annotated[Principal, Depends(require_any("produce", "admin"))]


@router.get("/images/comfyui/status")
def comfyui_status(request: Request, user: Reader):
    """ComfyUI availability plus discovered checkpoints/LoRAs/samplers/etc."""

    return service.comfyui_status(request)


@router.get("/images/presets")
def image_presets(request: Request, user: Reader):
    """List repo/builtin image workflow presets and their tunable defaults."""

    return service.presets_payload(request)


@router.post("/images/generate", status_code=202)
def generate_image(
    request: Request,
    body: ImageGenerateRequest,
    user: Producer,
    key: OptionalKey = None,
):
    """Submit the configured ComfyUI workflow and return a local job id."""

    payload, status = service.generate_image(request, user, body, key)
    return JSONResponse(payload, status_code=status)


@router.get("/images/jobs/{job_id}")
def image_job(request: Request, job_id: str, user: Reader):
    """Poll a job; downloads finished images into Tela library artifacts."""

    return service.get_job(request, job_id)


@router.post("/images/jobs/{job_id}/cancel")
def cancel_image_job(request: Request, job_id: str, user: Producer):
    """Cancel a non-terminal job without interrupting other ComfyUI prompts."""

    return service.cancel_job(request, job_id, user)


@router.get("/images/history")
def image_history(
    request: Request,
    user: Reader,
    limit: int = Query(default=20, ge=1, le=100),
    status: str | None = Query(default=None),
):
    """Recent local image generation jobs (newest first)."""

    return service.list_history(request, limit=limit, status=status)


__all__ = ["router"]
