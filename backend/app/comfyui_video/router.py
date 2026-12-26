"""FastAPI routes for ComfyUI video generation (prefix ``/api/v1``)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from ..core.auth import Principal, require
from ..core.errors import Error
from . import service
from .schemas import VideoGenerateRequest

_bearer = HTTPBearer(auto_error=False)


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

OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]
Reader = Annotated[Principal, Depends(require_any("read", "admin"))]
Producer = Annotated[Principal, Depends(require_any("produce", "admin"))]


@router.get("/comfyui-video/status")
def comfyui_video_status(request: Request, user: Reader):
    """ComfyUI availability, SingularityV3 nodes/models, GPU VRAM and lease policy."""

    return service.comfyui_status(request)


@router.get("/comfyui-video/templates")
def comfyui_video_templates(request: Request, user: Reader):
    """List repo video workflow templates and their tunable defaults."""

    return service.templates_payload(request)


@router.post("/comfyui-video/jobs", status_code=202)
def create_comfyui_video_job(
    request: Request,
    body: VideoGenerateRequest,
    user: Producer,
    key: OptionalKey = None,
):
    """Validate params, upload the reference image, acquire the GPU lease and submit."""

    payload, status = service.create_job(request, user, body, key)
    return JSONResponse(payload, status_code=status)


@router.get("/comfyui-video/jobs/{job_id}")
def comfyui_video_job(request: Request, job_id: str, user: Reader):
    """Poll a job: /history + best-effort /progress + /queue; finalizes mp4/thumbnail."""

    return service.get_job(request, job_id)


@router.get("/comfyui-video/jobs/{job_id}/progress")
def comfyui_video_job_progress(request: Request, job_id: str, user: Reader):
    """Alias of GET /comfyui-video/jobs/{job_id} for explicit progress polling."""

    return service.get_job(request, job_id)


@router.post("/comfyui-video/jobs/{job_id}/cancel")
def cancel_comfyui_video_job(
    request: Request,
    job_id: str,
    user: Producer,
    force: bool = Query(default=False),
):
    """Cancel a non-terminal job (force=true is admin-only, skips upstream confirmation)."""

    return service.cancel_job(request, job_id, user, force=force)


@router.get("/comfyui-video/history")
def comfyui_video_history(
    request: Request,
    user: Reader,
    limit: int = Query(default=20, ge=1, le=100),
    status: str | None = Query(default=None),
):
    """Recent video generation jobs (newest first) with mp4 path, thumbnail and params."""

    return service.list_history(request, limit=limit, status=status)


__all__ = ["router"]
