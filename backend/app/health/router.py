"""FastAPI route for the project health report (prefix ``/api/v1``)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from ..core.auth import Principal, require
from .service import build_project_health

router = APIRouter(prefix="/api/v1", tags=["health"])

Reader = Annotated[Principal, Depends(require("read"))]


@router.get("/health/project")
def project_health(
    request: Request,
    user: Reader,
    series_id: str | None = Query(default=None, max_length=64),
    episode_id: str | None = Query(default=None, max_length=64),
    probe_services: bool = Query(default=True),
):
    """Structured project health: ready / blocking / warnings / next_steps.

    Read-only. Optional ``series_id`` / ``episode_id`` narrow the report to one
    project scope (defaults to every series visible to the caller). Service
    reachability probes (providers / ComfyUI) are bounded and can be skipped
    with ``probe_services=false``.
    """

    return build_project_health(
        request,
        user,
        series_id=series_id,
        episode_id=episode_id,
        probe_services=probe_services,
    )


__all__ = ["router"]
