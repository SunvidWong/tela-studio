"""Tela Studio local ComfyUI image generation API.

Mount it on an app created with ``app.main.create_app``::

    from app.image_api import include_image_router
    include_image_router(app)

The router carries its own idempotent ``image_job`` schema migration, stores
generated images as Tela ``library_asset`` rows, and talks to ComfyUI through
``app.image_api.comfyui.ComfyUIClient`` (override in tests with
``app.state.image_comfy_client``).
"""

from __future__ import annotations

from .comfyui import (
    ComfyUIClient,
    ComfyUIConfig,
    ComfyUIError,
    ComfyUITimeout,
    ComfyUIUnavailable,
    ComfyUIUpstreamError,
    ComfyUIWorkflowError,
    load_comfy_config,
    parse_object_info,
    status_payload,
    validate_base_url,
)
from .presets import (
    BUILTIN_PRESET,
    PresetNotFound,
    build_workflow,
    list_presets,
    load_preset,
)
from .router import router
from .schemas import ImageGenerateRequest, ImagePostprocessOptions, ImageUpscaleOptions


def include_image_router(app):
    """Mount the image API router once (idempotent)."""

    state = app.state
    if not getattr(state, "image_router_mounted", False):
        app.include_router(router)
        state.image_router_mounted = True
    return app


__all__ = [
    "BUILTIN_PRESET",
    "ComfyUIClient",
    "ComfyUIConfig",
    "ComfyUIError",
    "ComfyUITimeout",
    "ComfyUIUnavailable",
    "ComfyUIUpstreamError",
    "ComfyUIWorkflowError",
    "ImageGenerateRequest",
    "ImagePostprocessOptions",
    "ImageUpscaleOptions",
    "PresetNotFound",
    "build_workflow",
    "include_image_router",
    "list_presets",
    "load_comfy_config",
    "load_preset",
    "parse_object_info",
    "router",
    "status_payload",
    "validate_base_url",
]
