"""Aggregated ``/api/v1`` router for the audio / voice / dubbing API."""

from __future__ import annotations

from fastapi import APIRouter

from . import routes_approvals, routes_dubbing, routes_music, routes_voices

router = APIRouter(prefix="/api/v1")
for _sub in (
    routes_voices.router,
    routes_approvals.router,
    routes_music.router,
    routes_dubbing.router,
):
    router.include_router(_sub)

__all__ = ["router"]
