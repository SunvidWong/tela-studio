"""Tela Studio local ComfyUI video face swap / face edit API.

Mount it on an app created with ``app.main.create_app``::

    from app.face_api import include_face_router
    include_face_router(app)

The router carries its own idempotent ``face_swap_job`` schema migration and runs
jobs through a single background worker (serial ComfyUI submissions).  Tests can
inject ``app.state.face_swap_comfy_client`` (HTTP mock), ``app.state.face_swap_media``
and ``app.state.face_swap_runtime``.
"""

from __future__ import annotations

from .character_swap import (
    DEFAULT_MODELS as CHARACTER_SWAP_MODELS,
)
from .character_swap import (
    align_frame_count_17n5,
    build_body_swap_prompt,
    build_character_swap_workflow,
)
from .comfyui import (
    FaceComfyClient,
    extract_output_files,
    extract_report_text,
    parse_face_resources,
    pick_video_output,
    status_payload,
)
from .cuts import detect_cuts, normalize_cuts, shots_from_cuts
from .media import MediaTools, local_prerequisites, parse_probe, parse_psnr
from .pipeline import run_job, serialize_job
from .router import router
from .schemas import FaceSwapJobRequest, FaceSwapShotOption
from .service import FaceSwapRuntime, resolve_params
from .workflow import (
    DEFAULT_MODELS,
    build_face_refine_workflow,
    parse_face_report,
    resolve_shot_params,
)


def include_face_router(app):
    """Mount the face swap API router once (idempotent)."""

    state = app.state
    if not getattr(state, "face_router_mounted", False):
        app.include_router(router)
        state.face_router_mounted = True
    return app


__all__ = [
    "CHARACTER_SWAP_MODELS",
    "DEFAULT_MODELS",
    "FaceComfyClient",
    "FaceSwapJobRequest",
    "FaceSwapRuntime",
    "FaceSwapShotOption",
    "MediaTools",
    "align_frame_count_17n5",
    "build_body_swap_prompt",
    "build_character_swap_workflow",
    "build_face_refine_workflow",
    "detect_cuts",
    "extract_output_files",
    "extract_report_text",
    "include_face_router",
    "local_prerequisites",
    "normalize_cuts",
    "parse_face_report",
    "parse_face_resources",
    "parse_probe",
    "parse_psnr",
    "pick_video_output",
    "resolve_params",
    "resolve_shot_params",
    "router",
    "run_job",
    "serialize_job",
    "shots_from_cuts",
    "status_payload",
]
