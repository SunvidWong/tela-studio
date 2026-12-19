"""Compatibility shim for the moved one-click produce endpoint.

``POST /api/v1/episodes/{episode_id}/produce`` is now owned by
:mod:`app.production.router` (mounted from ``app.main.create_app`` via
``include_production_router``).  This module keeps the old import surface
(``ProduceRequest`` and an empty ``router``) so existing imports keep working
while avoiding a duplicate route / OpenAPI operationId.
"""

from __future__ import annotations

from fastapi import APIRouter

from ..production.models import ProduceRequest
from ..production.router import router as production_router

# Empty router: the path is registered by ``production_router`` only.
router = APIRouter()

__all__ = ["ProduceRequest", "production_router", "router"]
