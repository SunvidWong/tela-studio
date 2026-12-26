"""Tela Studio local ComfyUI video generation API (SingularityV3).

Mount it on an app created with ``app.main.create_app``::

    from app.comfyui_video import include_comfyui_video_router
    include_comfyui_video_router(app)

The router owns the idempotent ``comfyui_video_job`` schema migration, submits
the SingularityV3 9-node API workflow to a local ComfyUI server, acquires the
shared core GPU lease only at submit time, and stores finished mp4 outputs as
Tela ``library_asset`` rows (kind ``video``, source ``comfyui_video``) plus a
poster thumbnail asset when ffmpeg is available.

Tests can inject ``app.state.comfyui_video_comfy_client`` (HTTP mock),
``app.state.comfyui_video_media`` (ffprobe/ffmpeg double) and
``app.state.comfyui_video_config`` (lease/poll tuning).
"""

from __future__ import annotations

from .comfyui import (
    VideoComfyClient,
    VideoRuntimeConfig,
    check_free_vram,
    load_video_config,
    parse_video_resources,
    status_payload,
)
from .media import VideoMedia, media_prerequisites
from .router import router
from .schemas import VideoGenerateRequest, VideoMaxSeed
from .service import (
    ComfyVideoLeaseKeeper,
    cancel_job,
    comfyui_status,
    create_job,
    get_job,
    list_history,
    recover_interrupted_jobs,
    resolve_params,
    templates_payload,
)
from .template import (
    BUILTIN_TEMPLATE,
    DEFAULT_TEMPLATE_ID,
    VIDEO_MAX_SEED,
    TemplateNotFound,
    build_workflow,
    list_templates,
    load_template,
    split_segments,
    template_summary,
)


def include_comfyui_video_router(app):
    """Mount the ComfyUI video API router once (idempotent)."""

    state = app.state
    if not getattr(state, "comfyui_video_router_mounted", False):
        app.include_router(router)
        state.comfyui_video_router_mounted = True
    return app


__all__ = [
    "BUILTIN_TEMPLATE",
    "DEFAULT_TEMPLATE_ID",
    "VIDEO_MAX_SEED",
    "ComfyVideoLeaseKeeper",
    "TemplateNotFound",
    "VideoComfyClient",
    "VideoGenerateRequest",
    "VideoMaxSeed",
    "VideoMedia",
    "VideoRuntimeConfig",
    "build_workflow",
    "cancel_job",
    "check_free_vram",
    "comfyui_status",
    "create_job",
    "get_job",
    "include_comfyui_video_router",
    "list_history",
    "list_templates",
    "load_template",
    "load_video_config",
    "media_prerequisites",
    "parse_video_resources",
    "recover_interrupted_jobs",
    "resolve_params",
    "router",
    "split_segments",
    "status_payload",
    "template_summary",
    "templates_payload",
]
