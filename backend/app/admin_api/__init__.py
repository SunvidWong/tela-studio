"""Admin / Assets / Audit API for Tela Studio.

Provides the W3 backend gaps:

* ``GET/POST /api/v1/api-keys``, ``POST /api/v1/api-keys/{id}/revoke`` and
  ``DELETE /api/v1/api-keys/{id}`` (admin only, local-only via core auth).
* ``GET /api/v1/agents/connections`` (read or admin; metadata from api_key).
* ``GET /api/v1/assets``, ``GET /api/v1/assets/{id}``,
  ``GET /api/v1/assets/{id}/thumb`` and ``GET /api/v1/assets/{id}/content``.
* ``GET /api/v1/audit/events`` (read or admin; scrubbed core event log).
* ``POST /api/v1/episodes/{ep}/produce`` moved to ``app.production.router``
  (``admin_api.produce`` remains as a compatibility shim).

Mount with ``include_admin_router(app)`` from ``app.main.create_app``.
"""

from __future__ import annotations

from .cors import DEFAULT_CORS_ORIGINS, cors_origins
from .migrations import apply as apply_admin_migrations
from .router import router


def include_admin_router(app):
    """Mount the admin router once; idempotent for repeated calls."""

    state = app.state
    if getattr(state, "admin_router_mounted", False):
        return app
    app.include_router(router)
    state.admin_router_mounted = True
    return app


__all__ = [
    "DEFAULT_CORS_ORIGINS",
    "apply_admin_migrations",
    "cors_origins",
    "include_admin_router",
    "router",
]
