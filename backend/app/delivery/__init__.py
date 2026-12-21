"""Tela Studio W2/W4 Delivery package.

Provides cuts/tracks, real ffmpeg assemble (``ffmpeg_runner`` + ``media_ops``),
subtitles, dialogue-check (``transcript`` providers), delivery gates +
materialised deliverables/manifest/audit report, the unified
``GET /episodes/{ep}/delivery-audit`` report, Resolve FCPXML/EDL export +
readback verification, the DaVinci Resolve bridge (``resolve_bridge`` /
``POST /episodes/{ep}/resolve-bridge``) and outbound delivery webhooks
(``webhook``).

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
