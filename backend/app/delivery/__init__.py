"""Tela Studio W2 Delivery package.

Provides cuts/tracks, assemble planning, subtitles, dialogue-check, delivery
gates/manifest/audit report, and Resolve FCPXML/EDL export + readback.

Mount with ``include_delivery_router(app)`` (preferred; avoids clobbering the
reviews worker's ``GET /episodes/{ep}/audit-report`` when already mounted) or
include the exported ``router`` directly (the audit route is also exported as
``audit_router``).
"""

from .migrations import ensure_schema
from .routes import audit_router, include_delivery_router, router

__all__ = [
    "audit_router",
    "ensure_schema",
    "include_delivery_router",
    "router",
]
