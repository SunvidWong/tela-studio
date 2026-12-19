"""One-click episode production orchestration (W4 Produce full draft flow).

Owns:

* ``production_job`` / ``production_stage`` tables (created idempotently by
  :mod:`app.production.migrations`; core ``0001_initial.sql`` stays untouched),
* ``POST /api/v1/episodes/{episode_id}/produce`` and
  ``GET /api/v1/productions/{production_id}``,
* the staged orchestration: validate script -> ensure prompt tasks (optional
  auto prompt writing through the core claim/submit contract) -> submit
  (mock) render jobs for Q0-passing prompts -> automatic Q0/Q1/Q1a/Q2 reviews
  (optional shadow-only VLM suggestion) -> draft episode_cut -> delivery
  assemble/subtitles/dialogue-check draft results.  The run stops at
  awaiting_human_review: Q2/Q3 verdicts, cut approve/freeze, deliver and the
  Resolve Bridge/P1 items remain human/not implemented.

Mount with ``include_production_router(app)`` from ``app.main.create_app``.
"""

from __future__ import annotations

from .migrations import SCHEMA_NAME
from .migrations import apply as apply_production_migrations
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
