"""Project health check (``GET /api/v1/health/project``).

Aggregates model/service reachability, library assets, storyboard renders,
review/cut acceptance state, job queue state, last failure and existing
``config_diagnosis`` suspicions into a structured ``ready / blocking /
warnings / next_steps`` report.
"""

from __future__ import annotations

from .router import router
from .service import SCHEMA as HEALTH_SCHEMA
from .service import build_project_health


def include_health_router(app) -> None:
    app.include_router(router)


__all__ = ["HEALTH_SCHEMA", "build_project_health", "include_health_router", "router"]
