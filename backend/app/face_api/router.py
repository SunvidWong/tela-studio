"""FastAPI routes for video face swap / face edit (prefix ``/api/v1``)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from ..core.auth import Principal, require
from ..core.errors import Error
from . import service
from .schemas import FaceSwapJobRequest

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


@router.get("/face-swap/status")
def face_swap_status(request: Request, user: Reader):
    """ComfyUI availability + H3 FaceRefine nodes/models + local prerequisites."""

    return service.comfyui_status(request)


@router.post("/face-swap/jobs", status_code=202)
def create_face_swap_job(
    request: Request,
    body: FaceSwapJobRequest,
    user: Producer,
    key: OptionalKey = None,
):
    """Queue a video face refine/swap job (processed serially in the background)."""

    payload, status = service.create_job(request, user, body, key)
    return JSONResponse(payload, status_code=status)


@router.get("/face-swap/jobs/{job_id}")
def face_swap_job(request: Request, job_id: str, user: Reader):
    """Job status, per-shot progress, result artifacts and QA."""

    return service.get_job(request, job_id)


@router.post("/face-swap/jobs/{job_id}/cancel")
def cancel_face_swap_job(request: Request, job_id: str, user: Producer):
    """Cancel a queued/running job; only cancels this job's own ComfyUI prompt."""

    return service.cancel_job(request, job_id, user)


@router.get("/face-swap/history")
def face_swap_history(
    request: Request,
    user: Reader,
    limit: int = Query(default=20, ge=1, le=100),
    status: str | None = Query(default=None),
):
    """Recent face swap jobs (newest first)."""

    return service.list_history(request, limit=limit, status=status)


__all__ = ["router"]
