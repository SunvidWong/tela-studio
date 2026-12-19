"""Aggregated ``/api/v1`` router for the Admin / Assets / Audit API."""

from __future__ import annotations

from fastapi import APIRouter

from . import assets, audit, keys, produce

router = APIRouter(prefix="/api/v1")
for _sub in (keys.router, assets.router, audit.router, produce.router):
    router.include_router(_sub)

__all__ = ["router"]

