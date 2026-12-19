"""Tela Studio Library / Cards / Uploads / License / Operations API (W4).

Mount it on an app created by ``app.main.create_app``::

    from app.library import include_library_router
    include_library_router(app)

The module owns its own idempotent schema additions
(``library.migrations.apply``) and never touches the core migration.
"""

from __future__ import annotations

from .migrations import SCHEMA_VERSION, ensure_schema
from .migrations import apply as apply_library_migrations
from .router import router


def include_library_router(app):
    """Mount the library router once; idempotent for repeated calls."""

    state = app.state
    if not getattr(state, "library_router_mounted", False):
        app.include_router(router)
        state.library_router_mounted = True
    return app


__all__ = [
    "SCHEMA_VERSION",
    "apply_library_migrations",
    "ensure_schema",
    "include_library_router",
    "router",
]
