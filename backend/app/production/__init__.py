"""One-click episode production orchestration (W3 Produce MVP).

Owns:

* ``production_job`` / ``production_stage`` tables (created idempotently by
  :mod:`app.production.migrations`; core ``0001_initial.sql`` stays untouched),
* ``POST /api/v1/episodes/{episode_id}/produce`` and
  ``GET /api/v1/productions/{production_id}``,
* the staged MVP orchestration: validate script -> ensure prompt tasks ->
  submit (mock) render jobs for shots with Q0-passing submitted prompts ->
  open pending Q2 reviews for succeeded renders.  Downstream stages
  (cut/assemble/subtitles/Q3/deliver) are reported as not implemented.

Mount with ``include_production_router(app)`` from ``app.main.create_app``.
"""

from __future__ import annotations

from .migrations import SCHEMA_NAME, apply as apply_production_migrations
from .router import router


def include_production_router(app):
    """Mount the production router once; idempotent for repeated calls."""

    state = app.state
    if getattr(state, "production_router_mounted", False):
        return app
    app.include_router(router)
    state.production_router_mounted = True
    return app


__all__ = [
    "SCHEMA_NAME",
    "apply_production_migrations",
    "include_production_router",
    "router",
]
