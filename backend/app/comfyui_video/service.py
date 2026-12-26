"""ComfyUI video generation jobs (SingularityV3): submit, progress, cancel, history.

Design notes
------------
* **Submit-only GPU use** — a job reserves a row, uploads its reference image
  (no GPU), checks ComfyUI queue/VRAM and acquires the shared core GPU lease
  immediately before ``POST /prompt``.  The lease is heartbeated by job polls
  and released on completion, failure or cancel.  Tela never starts or stops
  the ComfyUI server, and ``status`` probing never touches the GPU.
* **Non-blocking** — the SQLite write lock is never held across ComfyUI HTTP
  calls or ffprobe/ffmpeg runs; every state update is a short ``db.write()``.
* **Historical model** — like the local image API, ``GET /jobs/{id}`` advances
  the job against ComfyUI ``/history`` + best-effort ``/progress`` + ``/queue``
  and downloads the finished mp4 into ``library/videos/comfyui_video/`` as a
  Tela ``library_asset`` (kind ``video``, source ``comfyui_video``) plus a
  poster thumbnail asset when ffmpeg is available.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Request

from ..core import idempotency
from ..core.auth import Principal
from ..core.errors import Error
from ..face_api.comfyui import extract_output_files, pick_video_output
from ..image_api.comfyui import ComfyUIError, ComfyUIUnavailable, load_comfy_config
from ..library import migrations as library_migrations
from ..library import ops as library_ops
from ..library import paths as library_paths
from . import migrations
from .comfyui import (
    VideoComfyClient,
    VideoRuntimeConfig,
    check_free_vram,
    load_video_config,
    status_payload,
)
from .media import VideoMedia, media_prerequisites
from .schemas import VideoGenerateRequest
from .template import (
    DEFAULT_TEMPLATE_ID,
    VIDEO_MAX_SEED,
    TemplateNotFound,
    build_workflow,
    list_templates,
    load_template,
    split_segments,
    template_summary,
    validate_filename_prefix,
    validate_input_image_name,
)

logger = logging.getLogger("tela.comfyui_video")

TERMINAL_STATUSES = ("completed", "failed", "cancelled")
JOB_STATUSES = ("queued", "submitted", "running", "completed", "failed", "cancelled")
DEFAULT_KEEPER_INTERVAL_SEC = 30.0
_LEASE_LOCK = threading.RLock()
_ADVANCE_LOCK = threading.RLock()


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def loads(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


@contextmanager
def comfy_client_for_state(app_state: Any) -> Iterator[VideoComfyClient]:
    """Yield the injected test client or a fresh ``VideoComfyClient`` from env."""

    override = getattr(app_state, "comfyui_video_comfy_client", None)
    if override is not None:
        yield override
        return
    with VideoComfyClient(load_comfy_config()) as client:
        yield client


def ensure_ready(request: Request) -> None:
    """Lazily apply video + library schema extensions (idempotent)."""

    state = request.app.state
    if getattr(state, "comfyui_video_schema_ready", False):
        return
    with state.db.write() as db:
        migrations.apply(db)
        library_migrations.apply(db)
    state.comfyui_video_schema_ready = True
    state.library_schema_ready = True


def _video_config(state: Any) -> VideoRuntimeConfig:
    override = getattr(state, "comfyui_video_config", None)
    if isinstance(override, VideoRuntimeConfig):
        return override
    return load_video_config()


def _poll_timeout(state: Any, video_config: VideoRuntimeConfig) -> float:
    override = getattr(state, "comfyui_video_poll_timeout", None)
    if override is not None:
        try:
            return max(0.05, float(override))
        except (TypeError, ValueError):
            pass
    return float(video_config.poll_timeout)


def _media_for_state(state: Any) -> Any:
    override = getattr(state, "comfyui_video_media", None)
    if override is not None:
        return override
    media = getattr(state, "comfyui_video_media_default", None)
    if media is None:
        media = VideoMedia()
        state.comfyui_video_media_default = media
    return media


def _raise_comfy(exc: ComfyUIError, **extra: Any) -> Error:
    details: dict[str, Any] = {**exc.details, **extra}
    details.setdefault("upstream_message", exc.message)
    safe: dict[str, Any] = {}
    for key, value in details.items():
        safe[f"upstream_{key}" if key in ("code", "status") else key] = value
    return Error(exc.code, exc.status, **safe)


def _template_for(template_id: str, data_root: Path) -> dict[str, Any]:
    try:
        return load_template(template_id, data_root)
    except TemplateNotFound as exc:
        raise Error(
            "template_not_found",
            404,
            template=exc.template_id,
            available=exc.available,
        ) from exc


def _snap_16(value: int) -> int:
    return max(64, min(4096, round(value / 16.0) * 16))


def _resolution_lookup(template: dict[str, Any], key: str) -> dict[str, Any] | None:
    wanted = key.strip()
    if not wanted:
        return None
    for item in template.get("resolutions") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("id")) == wanted or str(item.get("label")) == wanted:
            return item
    lowered = wanted.lower()
    for item in template.get("resolutions") or []:
        if isinstance(item, dict) and str(item.get("id")).lower() == lowered:
            return item
    return None


def _parse_custom_resolution(key: str) -> tuple[int, int] | None:
    text = key.lower().replace("×", "x").replace("*", "x")
    parts = text.split("x")
    if len(parts) != 2:
        return None
    try:
        width, height = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if 64 <= width <= 4096 and 64 <= height <= 4096:
        return width, height
    return None


def resolve_params(template: dict[str, Any], body: VideoGenerateRequest) -> dict[str, Any]:
    """Resolve request values against template defaults (no side effects)."""

    defaults = template.get("defaults") if isinstance(template.get("defaults"), dict) else {}
    default_segments = [
        {"start_frame": int(item["start_frame"]), "end_frame": int(item["end_frame"])}
        for item in (defaults.get("segments") or [])
        if isinstance(item, dict) and "start_frame" in item and "end_frame" in item
    ]
    total_frames = max((item["end_frame"] for item in default_segments), default=396)
    if total_frames <= 0:
        total_frames = 396
    segment_count = int(
        body.segment_count
        if body.segment_count is not None
        else defaults.get("segment_count", len(default_segments) or 2)
    )
    overlap_frames = int(
        body.overlap_frames
        if body.overlap_frames is not None
        else defaults.get("overlap_frames", 5)
    )
    default_overlap = int(defaults.get("overlap_frames", 5))
    overlap_override = body.overlap_frames is not None and overlap_frames != default_overlap
    if default_segments and segment_count == len(default_segments) and not overlap_override:
        segments = [dict(item) for item in default_segments]
    else:
        segments = split_segments(total_frames, segment_count, overlap_frames)

    if body.segment_prompts is not None:
        if len(body.segment_prompts) != len(segments):
            raise Error(
                "invalid_input",
                422,
                fields=["segment_prompts"],
                reason="segment_prompt_count_mismatch",
                segment_count=len(segments),
                prompt_count=len(body.segment_prompts),
            )
        prompts = [str(item).strip() for item in body.segment_prompts]
        if any(not item for item in prompts):
            raise Error("invalid_input", 422, fields=["segment_prompts"])
    else:
        prompt = str(body.prompt or "").strip()
        if not prompt:
            raise Error("invalid_input", 422, fields=["prompt"])
        prompts = [prompt] * len(segments)

    fps = int(body.fps if body.fps is not None else defaults.get("fps", 24))
    if not 1 <= fps <= 60:
        raise Error("invalid_input", 422, fields=["fps"])

    width = body.width
    height = body.height
    resolution_id: str | None = None
    if width is not None and height is not None:
        resolution_id = "custom"
    else:
        resolution_key = body.resolution or str(defaults.get("resolution") or "")
        item = _resolution_lookup(template, resolution_key) if resolution_key else None
        if item is not None:
            width = int(item.get("width"))
            height = int(item.get("height"))
            resolution_id = str(item.get("id"))
        elif resolution_key and body.resolution:
            custom = _parse_custom_resolution(resolution_key)
            if custom is None:
                raise Error(
                    "invalid_input",
                    422,
                    fields=["resolution"],
                    available=[
                        str(entry.get("id"))
                        for entry in template.get("resolutions") or []
                        if isinstance(entry, dict)
                    ],
                )
            width, height = custom
            resolution_id = "custom"
        else:
            width = int(defaults.get("width") or 1920)
            height = int(defaults.get("height") or 1088)
            resolution_id = str(defaults.get("resolution") or "default")
    assert width is not None and height is not None
    if not 64 <= width <= 4096 or not 64 <= height <= 4096:
        raise Error("invalid_input", 422, fields=["width", "height"])
    requested_width, requested_height = int(width), int(height)
    width, height = _snap_16(requested_width), _snap_16(requested_height)

    def _text(field: str, default_key: str | None = None) -> str:
        raw = getattr(body, field, None)
        if raw is None:
            raw = defaults.get(default_key or field)
        return str(raw or "").strip()

    unet_name = _text("unet_name")
    clip_name = _text("clip_name")
    video_vae = _text("video_vae")
    audio_vae = _text("audio_vae")
    for field, value in (
        ("unet_name", unet_name),
        ("clip_name", clip_name),
        ("video_vae", video_vae),
        ("audio_vae", audio_vae),
    ):
        if not value:
            raise Error("invalid_input", 422, fields=[field])

    steps = int(body.steps if body.steps is not None else defaults.get("steps", 8))
    denoise = float(body.denoise if body.denoise is not None else defaults.get("denoise", 1.0))
    scheduler = str(body.scheduler or defaults.get("scheduler") or "simple").strip()
    sampler = str(body.sampler or defaults.get("sampler") or "euler").strip()
    if not 1 <= steps <= 100:
        raise Error("invalid_input", 422, fields=["steps"])
    if not 0.0 <= denoise <= 1.0:
        raise Error("invalid_input", 422, fields=["denoise"])
    if not scheduler or not sampler:
        raise Error("invalid_input", 422, fields=["scheduler", "sampler"])

    seed = (
        int(body.seed)
        if body.seed is not None
        else random.SystemRandom().randint(0, VIDEO_MAX_SEED)
    )
    second_pass = bool(
        body.second_pass if body.second_pass is not None else defaults.get("second_pass", True)
    )
    second_pass_model = _text("second_pass_model")
    second_pass_high_steps = int(
        body.second_pass_high_steps
        if body.second_pass_high_steps is not None
        else defaults.get("second_pass_high_steps", 2)
    )
    if second_pass and not second_pass_model:
        raise Error("invalid_input", 422, fields=["second_pass_model"])
    if not 1 <= second_pass_high_steps <= 20:
        raise Error("invalid_input", 422, fields=["second_pass_high_steps"])
    video_audio_enabled = bool(
        body.video_audio_enabled
        if body.video_audio_enabled is not None
        else defaults.get("video_audio_enabled", True)
    )
    continue_audio_latent = bool(
        body.continue_audio_latent
        if body.continue_audio_latent is not None
        else defaults.get("continue_audio_latent", True)
    )
    ref_image_size = str(
        body.ref_image_size or defaults.get("ref_image_size") or "match"
    ).strip()

    try:
        filename_prefix = validate_filename_prefix(
            str(
                body.filename_prefix
                if body.filename_prefix is not None
                else defaults.get("filename_prefix") or "video/SingularityV3"
            )
        )
    except ValueError as exc:
        raise Error("invalid_input", 422, fields=["filename_prefix"]) from exc

    last = segments[-1]
    last_len = max(1, int(last["end_frame"]) - int(last["start_frame"]))
    duration_seconds = round(int(last["end_frame"]) / fps, 6)
    generation_seconds = round(last_len / fps, 12)
    return {
        "template": template.get("id") or DEFAULT_TEMPLATE_ID,
        "unet_name": unet_name,
        "clip_name": clip_name,
        "video_vae": video_vae,
        "audio_vae": audio_vae,
        "weight_dtype": str(defaults.get("weight_dtype") or "default"),
        "clip_type": str(defaults.get("clip_type") or "minimax"),
        "steps": steps,
        "denoise": denoise,
        "scheduler": scheduler,
        "sampler": sampler,
        "seed": seed,
        "fps": fps,
        "width": width,
        "height": height,
        "requested_width": requested_width,
        "requested_height": requested_height,
        "resolution": resolution_id,
        "segment_count": len(segments),
        "overlap_frames": overlap_frames,
        "total_frames": total_frames,
        "segments": segments,
        "prompts": prompts,
        "global_prompt": str(body.global_prompt or ""),
        "duration_seconds": duration_seconds,
        "generation_seconds": generation_seconds,
        "second_pass": second_pass,
        "second_pass_model": second_pass_model,
        "second_pass_high_steps": second_pass_high_steps,
        "video_audio_enabled": video_audio_enabled,
        "continue_audio_latent": continue_audio_latent,
        "ref_image_size": ref_image_size,
        "filename_prefix": filename_prefix,
        "input_subfolder": str(defaults.get("input_subfolder") or "minimax_h3_timeline_director"),
    }


def _sniff_image(data: bytes, filename: str) -> tuple[str, str, tuple[int, int] | None]:
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return "image/png", ".png", (width, height)
    if data.startswith(b"\xff\xd8"):
        dims = _jpeg_dimensions(data)
        return "image/jpeg", ".jpg", dims
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp", None
    lower = str(filename or "").lower()
    for suffix, content_type in (
        (".png", "image/png"),
        (".jpg", "image/jpeg"),
        (".jpeg", "image/jpeg"),
        (".webp", "image/webp"),
        (".bmp", "image/bmp"),
    ):
        if lower.endswith(suffix):
            return content_type, suffix, None
    return "application/octet-stream", ".bin", None


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    index = 2
    length = len(data)
    sof_markers = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    while index + 4 <= length:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        index += 2
        if marker in (0xD8, 0xD9, 0xFF):
            continue
        if marker == 0xDA:
            break
        if index + 2 > length:
            break
        segment_len = int.from_bytes(data[index : index + 2], "big")
        if segment_len < 2:
            break
        if marker in sof_markers and index + 7 <= length:
            height = int.from_bytes(data[index + 3 : index + 5], "big")
            width = int.from_bytes(data[index + 5 : index + 7], "big")
            return width, height
        index += segment_len
    return None


def _resolve_input_image(
    state: Any,
    data_root: Path,
    body: VideoGenerateRequest,
) -> dict[str, Any]:
    """Validate the request's reference image (library asset or existing input)."""

    if body.input_image:
        with state.db.connect() as db:
            row = db.execute(
                "SELECT * FROM library_asset WHERE id=? AND deleted_at IS NULL",
                (body.input_image,),
            ).fetchone()
        if row is None:
            raise Error(
                "input_image_not_found",
                404,
                asset_id=body.input_image,
                field="input_image",
            )
        asset = dict(row)
        if asset.get("kind") != "image":
            raise Error(
                "invalid_input",
                422,
                fields=["input_image"],
                reason="asset_kind_mismatch",
                expected_kind="image",
                actual_kind=asset.get("kind"),
            )
        path = library_paths.existing_file(data_root, asset.get("path"), field="path")
        if path is None:
            raise Error(
                "input_image_content_missing",
                404,
                asset_id=body.input_image,
                field="input_image",
            )
        data = path.read_bytes()
        content_type, suffix, dims = _sniff_image(data, asset.get("filename") or path.name)
        metadata = loads(asset.get("metadata_json"), {})
        if not isinstance(metadata, dict):
            metadata = {}
        width = int(metadata.get("width") or (dims[0] if dims else 0) or 0)
        height = int(metadata.get("height") or (dims[1] if dims else 0) or 0)
        if dims:
            width, height = int(dims[0]), int(dims[1])
        filename = str(asset.get("filename") or path.name)
        return {
            "source": "asset",
            "asset_id": body.input_image,
            "filename": filename,
            "content_type": content_type,
            "suffix": suffix,
            "data": data,
            "width": width,
            "height": height,
        }
    if body.input_image_name:
        try:
            name = validate_input_image_name(body.input_image_name)
        except ValueError as exc:
            raise Error("invalid_input", 422, fields=["input_image_name"]) from exc
        return {
            "source": "existing",
            "asset_id": None,
            "filename": name.rsplit("/", 1)[-1],
            "file": name,
            "content_type": "image/png",
            "width": int(body.input_image_width or 0),
            "height": int(body.input_image_height or 0),
        }
    raise Error(
        "invalid_input",
        422,
        fields=["input_image"],
        reason="input_image_required",
    )


def _safe_upload_name(job_id: str, filename: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(filename or "ref.png"))
    cleaned = cleaned.strip("._") or "ref.png"
    if len(cleaned) > 100:
        base, _, ext = cleaned.rpartition(".")
        cleaned = (base[:90] if base else cleaned[:90]) + (f".{ext}" if ext and len(ext) <= 8 else "")
    return f"{job_id}_{cleaned}"


def _job_columns() -> str:
    return (
        "id,status,template,comfy_prompt_id,model,prompt,seed,width,height,segments,fps,"
        "duration_seconds,input_image_asset_id,input_image_name,params_json,request_json,"
        "workflow_json,progress_json,output_json,result_json,error_json,gpu_lease_id,"
        "gpu_lease_token,cancel_requested,created_by,created_at,updated_at,submitted_at,"
        "finished_at,duration_ms"
    )


_JOB_SELECT = f"SELECT {_job_columns()} FROM comfyui_video_job"


def _fetch_job(db, job_id: str) -> dict[str, Any] | None:
    row = db.execute(f"{_JOB_SELECT} WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row is not None else None


def _fetch_job_row(db, job_id: str) -> dict[str, Any] | None:
    return _fetch_job(db, job_id)


def _elapsed_ms(row: Mapping[str, Any], now: float | None = None) -> float:
    raw = row.get("submitted_at") or row.get("created_at")
    if not raw:
        return 0.0
    try:
        started = datetime.fromisoformat(str(raw))
    except ValueError:
        return 0.0
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    current = datetime.fromtimestamp(now, UTC) if now is not None else datetime.now(UTC)
    return round(max(0.0, (current - started).total_seconds()) * 1000, 1)


def serialize_job(row: Mapping[str, Any], *, include_workflow: bool = True) -> dict[str, Any]:
    data = dict(row)
    params = loads(data.get("params_json"), {})
    if not isinstance(params, dict):
        params = {}
    request_payload = loads(data.get("request_json"), {})
    if not isinstance(request_payload, dict):
        request_payload = {}
    workflow = loads(data.get("workflow_json"), {})
    if not isinstance(workflow, dict):
        workflow = {}
    progress = loads(data.get("progress_json"), {})
    if not isinstance(progress, dict):
        progress = {}
    output = loads(data.get("output_json"), None)
    if not isinstance(output, dict):
        output = None
    result_payload = loads(data.get("result_json"), {})
    if not isinstance(result_payload, dict):
        result_payload = {}
    error = loads(data.get("error_json"), None)
    payload: dict[str, Any] = {
        "id": data.get("id"),
        "kind": "comfyui_video",
        "status": data.get("status"),
        "template": data.get("template"),
        "comfy_prompt_id": data.get("comfy_prompt_id"),
        "model": data.get("model"),
        "unet_name": data.get("model"),
        "clip_name": params.get("clip_name"),
        "video_vae": params.get("video_vae"),
        "audio_vae": params.get("audio_vae"),
        "seed": data.get("seed"),
        "width": data.get("width"),
        "height": data.get("height"),
        "segments": data.get("segments"),
        "fps": data.get("fps"),
        "duration_seconds": data.get("duration_seconds"),
        "prompt": data.get("prompt"),
        "prompts": params.get("prompts") or [],
        "global_prompt": params.get("global_prompt") or "",
        "segment_ranges": params.get("segments") or [],
        "steps": params.get("steps"),
        "denoise": params.get("denoise"),
        "scheduler": params.get("scheduler"),
        "sampler": params.get("sampler"),
        "second_pass": params.get("second_pass"),
        "second_pass_model": params.get("second_pass_model"),
        "second_pass_high_steps": params.get("second_pass_high_steps"),
        "video_audio_enabled": params.get("video_audio_enabled"),
        "input_image_asset_id": data.get("input_image_asset_id"),
        "input_image_name": data.get("input_image_name"),
        "params": params,
        "request": request_payload,
        "progress": progress,
        "output": output,
        "duration_ms": data.get("duration_ms"),
        "submit_ms": result_payload.get("submit_ms"),
        "elapsed_ms": result_payload.get("elapsed_ms"),
        "gpu_lease_id": data.get("gpu_lease_id"),
        "cancel_requested": bool(data.get("cancel_requested")),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "submitted_at": data.get("submitted_at"),
        "finished_at": data.get("finished_at"),
        "error": error,
        "result": result_payload,
    }
    if include_workflow:
        payload["workflow_api"] = workflow
        payload["workflow_node_count"] = len(workflow)
    return payload


def _reserve_job(
    request: Request,
    user: Principal,
    body: VideoGenerateRequest,
    key: str | None,
    content: list[Any],
    params: dict[str, Any],
    input_info: dict[str, Any],
) -> tuple[str, Any, Any]:
    db_state = request.app.state
    with db_state.db.write() as db:
        digest: str | None = None
        if key is not None:
            if not key.strip():
                raise Error("invalid_key", 422)
            digest = idempotency.request_digest(content)
            existing = db.execute(
                "SELECT * FROM idempotency WHERE scope=? AND key=?", (user.id, key)
            ).fetchone()
            if existing is not None:
                if existing["content_hash"] != digest:
                    raise Error("idempotency_conflict")
                return (
                    "replay",
                    json.loads(existing["response_json"]),
                    existing["status"],
                )
        job_id = "cvid_" + uuid.uuid4().hex
        stamp = now_iso()
        progress = {
            "stage": "queued",
            "percent": 0,
            "message": "排队中",
            "updated_at": stamp,
        }
        result_doc = {
            "params": params,
            "submit_ms": None,
            "comfy_prompt_id": None,
            "comfy_number": None,
            "idempotency_scope": user.id if key is not None else None,
            "idempotency_key": key,
        }
        db.execute(
            f"INSERT INTO comfyui_video_job({_job_columns()}) VALUES({','.join('?' * 30)})",
            (
                job_id,
                "queued",
                str(params["template"]),
                None,
                params["unet_name"],
                " ".join(str(item) for item in params["prompts"]),
                params["seed"],
                params["width"],
                params["height"],
                params["segment_count"],
                params["fps"],
                params["duration_seconds"],
                input_info.get("asset_id"),
                input_info.get("file"),
                dumps(params),
                dumps(body.model_dump(mode="json")),
                "{}",
                dumps(progress),
                None,
                dumps(result_doc),
                None,
                None,
                None,
                0,
                user.agent,
                stamp,
                stamp,
                None,
                None,
                None,
            ),
        )
        row = _fetch_job(db, job_id)
        assert row is not None
        payload = serialize_job(row)
        if key is not None and digest is not None:
            db.execute(
                "INSERT INTO idempotency(scope,key,content_hash,response_json,status) VALUES(?,?,?,?,?)",
                (
                    user.id,
                    key,
                    digest,
                    json.dumps(payload, ensure_ascii=False),
                    202,
                ),
            )
        return ("reserved", job_id, payload)


def _store_workflow(state: Any, job_id: str, workflow: dict[str, Any]) -> None:
    stamp = now_iso()
    with state.db.write() as db:
        db.execute(
            "UPDATE comfyui_video_job SET workflow_json=?, updated_at=? WHERE id=?",
            (dumps(workflow), stamp, job_id),
        )


def _mark_submit_intent(state: Any, job_id: str, client_id: str) -> None:
    """Persist the per-job client_id + in-flight marker before POST /prompt."""

    stamp = now_iso()
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None or current["status"] in TERMINAL_STATUSES:
            return
        result_payload = loads(current.get("result_json"), {})
        if not isinstance(result_payload, dict):
            result_payload = {}
        result_payload.update(
            {
                "submit_pending": True,
                "submit_client_id": client_id,
                "submit_pending_at": time.time(),
                "submit_outcome_unknown": False,
            }
        )
        progress = loads(current.get("progress_json"), {})
        if not isinstance(progress, dict):
            progress = {}
        progress.update(
            {
                "stage": "submitting",
                "percent": 0,
                "message": "提交 ComfyUI 中",
                "elapsed_ms": _elapsed_ms(current),
                "updated_at": stamp,
            }
        )
        db.execute(
            "UPDATE comfyui_video_job SET result_json=?, progress_json=?, updated_at=? "
            "WHERE id=? AND status='queued'",
            (dumps(result_payload), dumps(progress), stamp, job_id),
        )


def _pre_submit_cancel_payload(
    state: Any,
    job_id: str,
    *,
    cancelled_by: str,
) -> dict[str, Any] | None:
    """Handle a cancel (or terminal state) observed before POST /prompt."""

    with state.db.connect() as db:
        row = _fetch_job(db, job_id)
    if row is None:
        return None
    if row["status"] in TERMINAL_STATUSES:
        return serialize_job(row)
    if row.get("cancel_requested"):
        updated = _mark_cancelled(
            state,
            job_id,
            {
                "cancelled": True,
                "method": "before_submit",
                "prompt_id": None,
                "cancelled_by": cancelled_by,
            },
        )
        if updated is not None:
            return serialize_job(updated)
    return None


def _acquire_lease(
    state: Any,
    job_id: str,
    actor: str,
    video_config: VideoRuntimeConfig,
) -> dict[str, Any]:
    with _LEASE_LOCK:
        with state.db.write() as db:
            entry = library_ops.acquire_gpu_lease(
                state,
                db,
                job_type="comfyui_video",
                target=job_id,
                vram_mb=video_config.vram_mb,
                mode="shared",
                preemptible=False,
                ttl_sec=video_config.lease_ttl_sec,
                gpu_index=video_config.gpu_index,
                actor=actor,
            )
            lease_id = entry.get("id")
            token = None
            if lease_id:
                row = db.execute(
                    "SELECT lease_token FROM gpu_lease WHERE id=?", (lease_id,)
                ).fetchone()
                token = row["lease_token"] if row is not None else None
            db.execute(
                "UPDATE comfyui_video_job SET gpu_lease_id=?, gpu_lease_token=?, updated_at=? WHERE id=?",
                (lease_id, token, now_iso(), job_id),
            )
            return entry


def _reacquire_lease(
    state: Any,
    row: Mapping[str, Any],
    video_config: VideoRuntimeConfig,
) -> bool:
    """Replace a lost lease (e.g. after Tela restart) when the GPU is free."""

    with _LEASE_LOCK:
        job_id = str(row["id"])
        with state.db.connect() as db:
            current = _fetch_job(db, job_id)
        if current is None or current["status"] in TERMINAL_STATUSES:
            return False
        if current.get("cancel_requested"):
            return False
        if _elapsed_ms(current) / 1000.0 > _poll_timeout(state, video_config):
            return False
        manager = getattr(getattr(state, "generation", None), "gpu_manager", None)
        token = current.get("gpu_lease_token")
        if manager is not None and token:
            # A concurrent GET/keeper may already have restored the lease; if
            # the current token is alive, keep it instead of replacing it.
            try:
                grant = manager.heartbeat(str(token))
            except Error:
                grant = None
            if grant is not None:
                try:
                    with state.db.write() as db:
                        db.execute(
                            "UPDATE gpu_lease SET state='active', lease_expires_at=?, heartbeat_at=? "
                            "WHERE id=?",
                            (grant.expires_at, time.time(), current.get("gpu_lease_id")),
                        )
                except Exception:  # pragma: no cover - defensive
                    pass
                return True
        actor = str(current.get("created_by") or "comfyui_video")
        try:
            if current.get("gpu_lease_id"):
                _release_lease_for_job(state, job_id, actor=actor)
            _acquire_lease(state, job_id, actor, video_config)
            return True
        except Error:
            return False


def _release_lease_for_job(state: Any, job_id: str, *, actor: str = "comfyui_video") -> None:
    with _LEASE_LOCK:
        with state.db.connect() as db:
            row = _fetch_job(db, job_id)
        if row is None:
            return
        lease_id = row.get("gpu_lease_id")
        if not lease_id:
            return
        try:
            with state.db.write() as db:
                try:
                    library_ops.release_gpu_lease(state, db, str(lease_id), actor=actor, is_admin=True)
                except Error as exc:
                    logger.warning("gpu lease release failed for %s: %s", lease_id, exc.code)
                except Exception as exc:  # pragma: no cover - defensive
                    logger.warning("gpu lease release failed for %s: %s", lease_id, exc)
                db.execute(
                    "UPDATE comfyui_video_job SET gpu_lease_token=NULL, updated_at=? WHERE id=?",
                    (now_iso(), job_id),
                )
        except Exception:  # pragma: no cover - defensive
            logger.exception("could not release GPU lease for job %s", job_id)


def _heartbeat_lease_unlocked(state: Any, row: Mapping[str, Any]) -> bool:
    lease_id = row.get("gpu_lease_id")
    if not lease_id:
        return True
    manager = getattr(getattr(state, "generation", None), "gpu_manager", None)
    if manager is None:
        return True
    token = row.get("gpu_lease_token")
    if not token:
        try:
            with state.db.connect() as db:
                lease_row = db.execute(
                    "SELECT lease_token FROM gpu_lease WHERE id=?", (lease_id,)
                ).fetchone()
            token = lease_row["lease_token"] if lease_row is not None else None
        except Exception:  # pragma: no cover - defensive
            token = None
    if not token:
        return False
    try:
        grant = manager.heartbeat(str(token))
    except Error:
        return False
    try:
        with state.db.write() as db:
            db.execute(
                "UPDATE gpu_lease SET state='active', lease_expires_at=?, heartbeat_at=? WHERE id=?",
                (grant.expires_at, time.time(), lease_id),
            )
    except Exception:  # pragma: no cover - defensive
        logger.warning("failed to persist GPU lease heartbeat for %s", lease_id)
    return True


def _heartbeat_lease(state: Any, row: Mapping[str, Any]) -> bool:
    with _LEASE_LOCK:
        return _heartbeat_lease_unlocked(state, row)


def _retain_lease(
    state: Any,
    row: Mapping[str, Any],
    video_config: VideoRuntimeConfig,
) -> bool:
    """Heartbeat the lease, re-acquiring it after a Tela restart if needed."""

    if _heartbeat_lease(state, row):
        return True
    return _reacquire_lease(state, row, video_config)


def _float_override(state: Any, attr: str, env_name: str, default: float) -> float:
    raw = getattr(state, attr, None)
    if raw is None:
        raw = os.getenv(env_name)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value != value or value < 0:
        return default
    return value


def _lost_grace(state: Any) -> float:
    return _float_override(
        state,
        "comfyui_video_lost_grace",
        "TELA_COMFYUI_VIDEO_LOST_GRACE_SEC",
        10.0,
    )


def _unreachable_grace(state: Any) -> float:
    return _float_override(
        state,
        "comfyui_video_unreachable_grace",
        "TELA_COMFYUI_VIDEO_UNREACHABLE_GRACE_SEC",
        300.0,
    )


def _free_on_release_enabled(state: Any) -> bool:
    raw = getattr(state, "comfyui_video_free_on_release", None)
    if raw is None:
        raw = os.getenv("TELA_COMFYUI_VIDEO_FREE_ON_RELEASE", "1")
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "disabled")


def _free_upstream_memory(state: Any, client: Any, *, reason: str = "") -> bool:
    """Best-effort ``POST /free`` so ComfyUI releases resident VRAM."""

    if client is None or not _free_on_release_enabled(state):
        return False
    method = getattr(client, "free_memory", None)
    if not callable(method):
        return False
    try:
        ok = bool(method(unload_models=True, free_memory=True))
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("ComfyUI /free failed (%s): %s", reason, exc)
        return False
    if not ok:
        logger.warning("ComfyUI /free returned a non-success response (%s)", reason)
    return ok


def _safe_cancel_prompt(client: Any, prompt_id: str) -> dict[str, Any]:
    try:
        return client.cancel_prompt(str(prompt_id))
    except ComfyUIError as exc:
        return {
            "cancelled": False,
            "method": "error",
            "prompt_id": str(prompt_id),
            "error": exc.to_dict(),
        }


def _cancel_confirmed(
    client: Any,
    prompt_id: str,
    cancel_result: Mapping[str, Any],
) -> tuple[bool, dict[str, Any]]:
    """Confirm upstream termination, including async /interrupt and lost prompts."""

    result = dict(cancel_result or {})
    if result.get("finished"):
        result["confirmation"] = "history_finished"
        return True, result
    if result.get("cancelled"):
        if result.get("method") == "interrupt":
            try:
                queue = client.queue_status(str(prompt_id), timeout=5.0, strict=True)
            except ComfyUIError as exc:
                result["requested_cancel"] = True
                result["cancelled"] = False
                result["method"] = "interrupt_pending"
                result["confirmation"] = "queue_probe_failed"
                result["confirmation_error"] = exc.code
                return False, result
            state = str(queue.get("state") or "unknown")
            result["queue_state_after_interrupt"] = state
            if state in ("running", "pending"):
                # /interrupt is asynchronous: the prompt is still in the queue
                # and may still hold VRAM; keep the lease until it leaves.
                result["requested_cancel"] = True
                result["cancelled"] = False
                result["method"] = "interrupt_pending"
                result["confirmation"] = "still_queued"
                return False, result
            result["confirmation"] = "queue_absent"
            return True, result
        result["confirmation"] = "upstream_accepted"
        return True, result
    if result.get("method") == "not_found":
        try:
            queue = client.queue_status(str(prompt_id), timeout=5.0, strict=True)
        except ComfyUIError as exc:
            result["confirmation"] = "queue_probe_failed"
            result["confirmation_error"] = exc.code
            return False, result
        state = str(queue.get("state") or "unknown")
        result["queue_state_after_cancel"] = state
        if state in ("running", "pending"):
            result["confirmation"] = "still_queued"
            return False, result
        try:
            history = client.history(str(prompt_id), timeout=5.0)
        except ComfyUIError as exc:
            result["confirmation"] = "history_probe_failed"
            result["confirmation_error"] = exc.code
            return False, result
        if isinstance(history, Mapping) and history.get(str(prompt_id)):
            result["finished"] = True
            result["confirmation"] = "history_present"
            return True, result
        # Not queued and not in history: the prompt was lost (ComfyUI restart /
        # crash / cleared history); it is no longer using the GPU.
        result["cancelled"] = True
        result["requested_cancel"] = True
        result["method"] = "prompt_lost"
        result["confirmation"] = "queue_absent_and_history_empty"
        return True, result
    result["confirmation"] = "unconfirmed"
    return False, result


def _mark_prompt_lost(
    state: Any,
    row: Mapping[str, Any],
    *,
    queue_state: str,
    client: Any = None,
) -> dict[str, Any]:
    job_id = str(row["id"])
    elapsed_ms = _elapsed_ms(row)
    details = {
        "job_id": job_id,
        "comfy_prompt_id": row.get("comfy_prompt_id"),
        "queue_state": queue_state,
        "elapsed_ms": elapsed_ms,
    }
    if row.get("cancel_requested") or row.get("status") == "cancelled":
        updated = _mark_cancelled(
            state,
            job_id,
            {
                "cancelled": True,
                "method": "prompt_lost",
                "prompt_id": row.get("comfy_prompt_id"),
                "queue_state": queue_state,
                "cancelled_by": row.get("created_by") or "system",
            },
            client=client,
        )
    else:
        error = _error_dict(
            "comfyui_prompt_lost",
            "ComfyUI prompt is no longer queued or present in history "
            "(ComfyUI may have restarted, crashed or cleared history)",
            details,
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
    assert updated is not None
    return updated


def _mark_unreachable_timeout(
    state: Any,
    row: Mapping[str, Any],
    *,
    reason: str,
    upstream: ComfyUIError | None,
    timeout: float,
    grace: float,
    extra: Mapping[str, Any] | None = None,
    client: Any = None,
    error_code: str = "comfyui_unreachable",
) -> dict[str, Any]:
    job_id = str(row["id"])
    elapsed_ms = _elapsed_ms(row)
    details: dict[str, Any] = {
        "job_id": job_id,
        "comfy_prompt_id": row.get("comfy_prompt_id"),
        "reason": reason,
        "poll_timeout": timeout,
        "grace_sec": grace,
        "elapsed_ms": elapsed_ms,
    }
    if upstream is not None:
        details["upstream_error"] = {"code": upstream.code, "message": upstream.message}
    if extra:
        details.update(extra)
    if row.get("cancel_requested") or row.get("status") == "cancelled":
        updated = _mark_cancelled(
            state,
            job_id,
            {
                "cancelled": True,
                "method": "upstream_unreachable_past_grace",
                "prompt_id": row.get("comfy_prompt_id"),
                "reason": reason,
                "cancelled_by": row.get("created_by") or "system",
                **({k: v for k, v in details.items() if k not in ("job_id", "comfy_prompt_id")}),
            },
            client=client,
        )
    else:
        error = _error_dict(
            error_code,
            "ComfyUI video job exceeded poll timeout and upstream stayed unreachable",
            details,
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
    assert updated is not None
    return updated


def _fail_submit(
    state: Any,
    user: Principal,
    job_id: str,
    key: str | None,
    *,
    error: dict[str, Any],
    elapsed_ms: float,
) -> None:
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        stamp = now_iso()
        if current is not None and current["status"] not in TERMINAL_STATUSES:
            result_payload = loads(current.get("result_json"), {})
            if not isinstance(result_payload, dict):
                result_payload = {}
            result_payload.pop("submit_pending", None)
            result_payload.pop("submit_client_id", None)
            result_payload.pop("submit_error", None)
            progress = loads(current.get("progress_json"), {})
            if not isinstance(progress, dict):
                progress = {}
            progress.update(
                {
                    "stage": "failed",
                    "percent": progress.get("percent") or 0,
                    "message": str(error.get("message") or error.get("code") or "failed"),
                    "updated_at": stamp,
                }
            )
            db.execute(
                "UPDATE comfyui_video_job SET status='failed', error_json=?, result_json=?, "
                "progress_json=?, finished_at=?, updated_at=?, duration_ms=? "
                "WHERE id=? AND status='queued'",
                (
                    dumps(error),
                    dumps(result_payload),
                    dumps(progress),
                    stamp,
                    stamp,
                    elapsed_ms,
                    job_id,
                ),
            )
        if key is not None:
            db.execute(
                "DELETE FROM idempotency WHERE scope=? AND key=?", (user.id, key)
            )


def _complete_submit(
    state: Any,
    user: Principal,
    job_id: str,
    key: str | None,
    *,
    submit: dict[str, Any],
    prompt_id: str,
    submit_ms: float,
) -> tuple[dict[str, Any], int]:
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
        if current["status"] in TERMINAL_STATUSES:
            # Persist the prompt id even for the rare case where the job
            # terminalized while POST /prompt was in flight, so follow-up
            # requests can still target this prompt.
            if not current.get("comfy_prompt_id"):
                result_payload = loads(current.get("result_json"), {})
                if not isinstance(result_payload, dict):
                    result_payload = {}
                result_payload.update(
                    {
                        "params": loads(current.get("params_json"), {}),
                        "submit_ms": submit_ms,
                        "comfy_prompt_id": prompt_id,
                        "comfy_number": submit.get("number"),
                    }
                )
                db.execute(
                    "UPDATE comfyui_video_job SET comfy_prompt_id=?, result_json=?, updated_at=? "
                    "WHERE id=?",
                    (prompt_id, dumps(result_payload), now_iso(), job_id),
                )
                current = _fetch_job(db, job_id)
                assert current is not None
            return serialize_job(current), 202
        result_payload = loads(current.get("result_json"), {})
        if not isinstance(result_payload, dict):
            result_payload = {}
        result_payload.update(
            {
                "params": loads(current.get("params_json"), {}),
                "submit_ms": submit_ms,
                "comfy_prompt_id": prompt_id,
                "comfy_number": submit.get("number"),
            }
        )
        result_payload.pop("submit_pending", None)
        result_payload.pop("submit_error", None)
        stamp = now_iso()
        progress = {
            "stage": "submitted",
            "percent": 0,
            "message": "已提交 ComfyUI，等待执行",
            "updated_at": stamp,
        }
        db.execute(
            "UPDATE comfyui_video_job SET status='submitted', comfy_prompt_id=?, result_json=?, "
            "progress_json=?, submitted_at=?, updated_at=? WHERE id=? AND status='queued'",
            (prompt_id, dumps(result_payload), dumps(progress), stamp, stamp, job_id),
        )
        row = _fetch_job(db, job_id)
        assert row is not None
        payload = serialize_job(row)
        if key is not None:
            db.execute(
                "UPDATE idempotency SET response_json=?, status=? WHERE scope=? AND key=?",
                (json.dumps(payload, ensure_ascii=False), 202, user.id, key),
            )
        return payload, 202


def _queue_busy(queue_payload: Mapping[str, Any]) -> bool:
    for key in ("queue_running", "queue_pending"):
        items = queue_payload.get(key) if isinstance(queue_payload, Mapping) else None
        if isinstance(items, list) and items:
            return True
    return False


def create_job(
    request: Request,
    user: Principal,
    body: VideoGenerateRequest,
    key: str | None = None,
) -> tuple[dict[str, Any], int]:
    state = request.app.state
    data_root = Path(state.settings.data_root).resolve()
    template = _template_for(body.template, data_root)
    params = resolve_params(template, body)
    input_info = _resolve_input_image(state, data_root, body)
    content = ["POST", "/api/v1/comfyui-video/jobs", body.model_dump(mode="json")]
    reservation = _reserve_job(request, user, body, key, content, params, input_info)
    if reservation[0] == "replay":
        return reservation[1], reservation[2]
    job_id = str(reservation[1])
    video_config = _video_config(state)
    started = time.perf_counter()
    try:
        with comfy_client_for_state(state) as client:
            if input_info["source"] == "asset":
                subfolder = str(params["input_subfolder"])
                upload = client.upload_image(
                    _safe_upload_name(job_id, input_info["filename"]),
                    input_info["data"],
                    subfolder=subfolder,
                    content_type=str(input_info["content_type"]),
                )
                image_ref = {
                    "id": "img_ref_1",
                    "file": upload["load_name"],
                    "name": input_info["filename"],
                    "width": input_info["width"],
                    "height": input_info["height"],
                }
            else:
                image_ref = {
                    "id": "img_ref_1",
                    "file": input_info["file"],
                    "name": input_info["filename"],
                    "width": input_info["width"],
                    "height": input_info["height"],
                }
            try:
                workflow = build_workflow(template, params, input_image=image_ref)
            except ValueError as exc:
                raise Error("invalid_input", 422, message=str(exc)) from None
            _store_workflow(state, job_id, workflow)
            if (
                cancelled_before_submit := _pre_submit_cancel_payload(
                    state, job_id, cancelled_by=user.agent
                )
            ) is not None:
                return cancelled_before_submit, 202

            # The shared GPU lease is the primary admission gate: if a Tela
            # engine render / training / another video job owns the GPU, fail
            # early with gpu_busy before touching ComfyUI's queue.
            _acquire_lease(state, job_id, user.agent, video_config)

            system = client.system_stats()
            allowed, gpu = check_free_vram(
                system,
                video_config.min_free_vram_mb,
                gpu_index=video_config.gpu_index,
            )
            if not allowed and _free_on_release_enabled(state):
                # ComfyUI often keeps models resident after a previous job;
                # unload/cache-free once and re-measure before rejecting.
                if _free_upstream_memory(state, client, reason="pre_submit_low_vram"):
                    system = client.system_stats()
                    allowed, gpu = check_free_vram(
                        system,
                        video_config.min_free_vram_mb,
                        gpu_index=video_config.gpu_index,
                    )
            if not allowed:
                raise Error(
                    "gpu_busy",
                    409,
                    reason="insufficient_free_vram",
                    free_vram_mb=gpu.get("free_vram_mb"),
                    required_free_vram_mb=video_config.min_free_vram_mb,
                )
            queue_payload = client.queue()
            if _queue_busy(queue_payload):
                raise Error("comfyui_busy", 409, reason="comfyui_queue_not_empty")
            if (
                cancelled_before_submit := _pre_submit_cancel_payload(
                    state, job_id, cancelled_by=user.agent
                )
            ) is not None:
                _release_lease_for_job(state, job_id)
                return cancelled_before_submit, 202

            submit_started = time.perf_counter()
            submit_client_id = f"tela-video-{job_id}"
            _mark_submit_intent(state, job_id, submit_client_id)
            try:
                submit_for_job = getattr(client, "submit_for_job", None)
                if callable(submit_for_job):
                    submit = submit_for_job(workflow, client_id=submit_client_id)
                else:
                    submit = client.submit(workflow)
            except ComfyUIError as exc:
                if _unknown_submit_error(exc):
                    # The server may have accepted POST /prompt even though the
                    # response was lost.  Keep the job non-terminal and retain
                    # the GPU lease until /queue + /history reconciliation.
                    unknown = _record_submit_unknown(
                        state, job_id, submit_client_id, exc
                    )
                    if unknown is not None:
                        return serialize_job(unknown), 202
                raise
            submit_ms = round((time.perf_counter() - submit_started) * 1000, 1)
            prompt_id = str(submit["prompt_id"])
            payload, status = _complete_submit(
                state,
                user,
                job_id,
                key,
                submit=submit,
                prompt_id=prompt_id,
                submit_ms=submit_ms,
            )
            if payload.get("cancel_requested") or payload.get("status") in TERMINAL_STATUSES:
                # The user cancelled while POST /prompt was in flight: the
                # prompt id is now persisted by _complete_submit; try to stop
                # this prompt immediately.  If ComfyUI does not confirm, the
                # job stays submitted/cancel_requested and the next GET
                # retries while retaining the GPU lease.
                post_submit_raw = _safe_cancel_prompt(client, prompt_id)
                _, post_submit_cancel = _cancel_confirmed(
                    client, prompt_id, post_submit_raw
                )
                updated = _apply_cancel_attempt(
                    state,
                    job_id,
                    post_submit_cancel,
                    cancelled_by=user.agent,
                    client=client,
                )
                if updated is not None:
                    return serialize_job(updated), 202
            return payload, status
    except ComfyUIError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        error = {
            "code": exc.code,
            "message": exc.message,
            "details": dict(exc.details),
        }
        _fail_submit(state, user, job_id, key, error=error, elapsed_ms=elapsed_ms)
        _release_lease_for_job(state, job_id)
        raise _raise_comfy(exc, job_id=job_id) from exc
    except Error as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        error = {
            "code": exc.code,
            "message": str(exc.code).replace("_", " "),
            "details": dict(exc.details),
        }
        _fail_submit(state, user, job_id, key, error=error, elapsed_ms=elapsed_ms)
        _release_lease_for_job(state, job_id)
        raise
    except Exception:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        error = {
            "code": "comfyui_video_submit_failed",
            "message": "video job submission failed",
            "details": {},
        }
        _fail_submit(state, user, job_id, key, error=error, elapsed_ms=elapsed_ms)
        _release_lease_for_job(state, job_id)
        raise


def _history_error(entry: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    status = entry.get("status")
    status_info = status if isinstance(status, Mapping) else {}
    status_str = str(status_info.get("status_str") or "").lower()
    messages = status_info.get("messages") if isinstance(status_info.get("messages"), list) else []
    errors: list[dict[str, Any]] = []
    for item in messages:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        event_name, payload = item[0], item[1]
        if event_name in ("execution_error", "execution_interrupted") and isinstance(payload, Mapping):
            message = (
                payload.get("exception_message")
                or payload.get("message")
                or payload.get("exception_type")
            )
            if message:
                traceback_lines = payload.get("traceback")
                tail: list[str] = []
                if isinstance(traceback_lines, list):
                    tail = [str(line)[:400] for line in traceback_lines[-3:]]
                errors.append(
                    {
                        "node_id": payload.get("node_id"),
                        "node_type": payload.get("node_type"),
                        "exception_type": payload.get("exception_type"),
                        "message": str(message)[:500],
                        "traceback_tail": tail,
                    }
                )
    if status_str in ("error", "failed") or errors:
        message = errors[0]["message"] if errors else f"ComfyUI job failed (status={status_str or 'error'})"
        details: dict[str, Any] = {"status": status_str or "error", "errors": errors[:5]}
        if errors:
            details["node_id"] = errors[0].get("node_id")
            details["node_type"] = errors[0].get("node_type")
        return message, details
    return None


def _error_dict(code: str, message: str, details: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"code": code, "message": message, "details": dict(details or {})}


def _mark_failed(
    state: Any,
    job_id: str,
    error: dict[str, Any],
    *,
    elapsed_ms: float | None = None,
    release_lease: bool = True,
    client: Any = None,
) -> dict[str, Any] | None:
    stamp = now_iso()
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            return None
        if current["status"] in TERMINAL_STATUSES:
            return current
        duration_ms = _elapsed_ms(current) if elapsed_ms is None else elapsed_ms
        progress = loads(current.get("progress_json"), {})
        if not isinstance(progress, dict):
            progress = {}
        progress.update(
            {
                "stage": "failed",
                "percent": progress.get("percent") or 0,
                "message": str(error.get("message") or error.get("code") or "failed"),
                "updated_at": stamp,
            }
        )
        db.execute(
            "UPDATE comfyui_video_job SET status='failed', error_json=?, progress_json=?, "
            "finished_at=?, updated_at=?, duration_ms=? WHERE id=?",
            (dumps(error), dumps(progress), stamp, stamp, duration_ms, job_id),
        )
        updated = _fetch_job(db, job_id)
    if release_lease:
        if client is not None:
            _free_upstream_memory(state, client, reason=str(error.get("code") or "failed"))
        _release_lease_for_job(state, job_id)
    return updated


def _mark_cancelled(
    state: Any,
    job_id: str,
    details: Mapping[str, Any],
    *,
    release_lease: bool = True,
    client: Any = None,
) -> dict[str, Any] | None:
    stamp = now_iso()
    error = {
        "code": "cancelled",
        "message": "Cancelled by user",
        "details": dict(details),
    }
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            return None
        if current["status"] in TERMINAL_STATUSES:
            return current
        duration_ms = _elapsed_ms(current)
        progress = loads(current.get("progress_json"), {})
        if not isinstance(progress, dict):
            progress = {}
        progress.update(
            {
                "stage": "cancelled",
                "message": "已取消",
                "elapsed_ms": duration_ms,
                "updated_at": stamp,
            }
        )
        db.execute(
            "UPDATE comfyui_video_job SET status='cancelled', cancel_requested=1, error_json=?, "
            "progress_json=?, finished_at=?, updated_at=?, duration_ms=? WHERE id=? AND status NOT "
            "IN ('completed','failed','cancelled')",
            (dumps(error), dumps(progress), stamp, stamp, duration_ms, job_id),
        )
        updated = _fetch_job(db, job_id)
    if release_lease:
        if client is not None:
            _free_upstream_memory(state, client, reason="cancelled")
        _release_lease_for_job(state, job_id)
    return updated


def _record_cancel_pending(
    state: Any,
    job_id: str,
    cancel_result: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Keep a non-terminal job pending cancellation and retain its GPU lease."""

    stamp = now_iso()
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            return None
        if current["status"] == "cancelled":
            return current
        if current["status"] in TERMINAL_STATUSES:
            return current
        duration_ms = _elapsed_ms(current)
        progress = loads(current.get("progress_json"), {})
        if not isinstance(progress, dict):
            progress = {}
        progress.update(
            {
                "stage": "cancelling",
                "message": "取消等待 ComfyUI 確認（保留 GPU lease）",
                "cancel": dict(cancel_result),
                "elapsed_ms": duration_ms,
                "updated_at": stamp,
            }
        )
        db.execute(
            "UPDATE comfyui_video_job SET cancel_requested=1, progress_json=?, updated_at=? "
            "WHERE id=? AND status NOT IN ('completed','failed','cancelled')",
            (dumps(progress), stamp, job_id),
        )
        return _fetch_job(db, job_id)


def _apply_cancel_attempt(
    state: Any,
    job_id: str,
    cancel_result: Mapping[str, Any],
    *,
    cancelled_by: str,
    client: Any = None,
) -> dict[str, Any] | None:
    confirmed = bool(cancel_result.get("cancelled")) or bool(cancel_result.get("finished"))
    if confirmed:
        return _mark_cancelled(
            state,
            job_id,
            {**cancel_result, "cancelled_by": cancelled_by},
            client=client,
        )
    return _record_cancel_pending(state, job_id, cancel_result)


def _unknown_submit_error(exc: ComfyUIError) -> bool:
    if exc.code in ("comfyui_timeout", "comfyui_unavailable", "comfyui_upstream_error"):
        return True
    message = str(exc.message or "").lower()
    return "did not return prompt_id" in message or "unexpected response" in message


def _record_submit_unknown(
    state: Any,
    job_id: str,
    client_id: str,
    exc: ComfyUIError,
) -> dict[str, Any] | None:
    """Record an ambiguous submit outcome without failing or freeing the lease."""

    stamp = now_iso()
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            return None
        if current["status"] in TERMINAL_STATUSES:
            return current
        result_payload = loads(current.get("result_json"), {})
        if not isinstance(result_payload, dict):
            result_payload = {}
        result_payload.update(
            {
                "submit_pending": True,
                "submit_client_id": client_id,
                "submit_outcome_unknown": True,
                "submit_error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": dict(exc.details),
                },
            }
        )
        progress = loads(current.get("progress_json"), {})
        if not isinstance(progress, dict):
            progress = {}
        progress.update(
            {
                "stage": "submit_unknown",
                "percent": 0,
                "message": "提交結果未知，等待向 ComfyUI 核對（保留 GPU lease）",
                "elapsed_ms": _elapsed_ms(current),
                "updated_at": stamp,
            }
        )
        db.execute(
            "UPDATE comfyui_video_job SET result_json=?, progress_json=?, updated_at=? "
            "WHERE id=? AND status NOT IN ('completed','failed','cancelled')",
            (dumps(result_payload), dumps(progress), stamp, job_id),
        )
        return _fetch_job(db, job_id)


def _idempotency_from_result(state: Any, job_id: str) -> tuple[str, str] | None:
    with state.db.connect() as db:
        row = _fetch_job(db, job_id)
    if row is None:
        return None
    result_payload = loads(row.get("result_json"), {})
    if not isinstance(result_payload, dict):
        return None
    scope = result_payload.get("idempotency_scope")
    key = result_payload.get("idempotency_key")
    if isinstance(scope, str) and scope and isinstance(key, str) and key:
        return scope, key
    return None


def _clear_idempotency_for_result(state: Any, job_id: str) -> None:
    scope_key = _idempotency_from_result(state, job_id)
    if scope_key is None:
        return
    with state.db.write() as db:
        db.execute(
            "DELETE FROM idempotency WHERE scope=? AND key=?", scope_key
        )


def _update_idempotency_for_result(state: Any, job_id: str, payload: dict[str, Any]) -> None:
    scope_key = _idempotency_from_result(state, job_id)
    if scope_key is None:
        return
    with state.db.write() as db:
        db.execute(
            "UPDATE idempotency SET response_json=?, status=? WHERE scope=? AND key=?",
            (json.dumps(payload, ensure_ascii=False), 202, *scope_key),
        )


def _write_under_root(data_root: Path, relative: str, data: bytes) -> Path:
    root = data_root.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise Error("invalid_path", 422, path=relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_bytes(data)
    os.replace(temp, target)
    return target


def _store_library_asset(
    db,
    *,
    asset_id: str,
    kind: str,
    filename: str,
    content_type: str,
    size_bytes: int,
    sha256: str,
    relative: str,
    source: str,
    tags: list[str],
    metadata: dict[str, Any],
    user_agent: str | None,
    stamp: str,
) -> dict[str, Any]:
    db.execute(
        "INSERT INTO library_asset(id,kind,filename,content_type,size_bytes,sha256,path,source,"
        "license_status,episode_id,series_id,tags_json,metadata_json,notes,status,version,"
        "created_by,updated_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            asset_id,
            kind,
            filename,
            content_type,
            size_bytes,
            sha256,
            relative,
            source,
            "unverified",
            None,
            None,
            dumps(tags),
            dumps(metadata),
            None,
            "active",
            1,
            user_agent,
            user_agent,
            stamp,
            stamp,
        ),
    )
    return {
        "asset_id": asset_id,
        "artifact_id": asset_id,
        "filename": filename,
        "content_type": content_type,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "path": relative,
        "content_url": f"/api/v1/library/assets/{asset_id}/content",
        "thumb_url": f"/api/v1/library/assets/{asset_id}/thumb",
    }


def _fallback_probe(row: Mapping[str, Any], params: Mapping[str, Any], elapsed_ms: float) -> dict[str, Any]:
    fps = float(row.get("fps") or params.get("fps") or 24)
    total_frames = int(params.get("segments", [{}])[-1].get("end_frame", 0)) if params.get("segments") else 0
    if not total_frames:
        total_frames = round(float(row.get("duration_seconds") or 0) * fps)
    duration_ms = round(total_frames / fps * 1000, 1) if fps > 0 else None
    return {
        "width": int(row.get("width") or params.get("width") or 0),
        "height": int(row.get("height") or params.get("height") or 0),
        "fps": fps,
        "frame_count": total_frames,
        "duration_ms": duration_ms,
        "has_audio": bool(params.get("video_audio_enabled", True)),
        "video_codec": "h264",
        "audio_codec": "aac" if params.get("video_audio_enabled", True) else None,
        "source": "params_fallback",
        "probe_error": None,
    }


def _finalize_completed(
    state: Any,
    row: Mapping[str, Any],
    *,
    downloaded: bytes,
    video_item: dict[str, Any],
    elapsed_ms: float,
    warn: list[str],
    client: Any = None,
) -> dict[str, Any]:
    data_root = Path(state.settings.data_root).resolve()
    job_id = str(row["id"])
    params = loads(row.get("params_json"), {})
    if not isinstance(params, dict):
        params = {}
    media = _media_for_state(state)
    asset_id = "vid_" + uuid.uuid4().hex
    relative = f"library/videos/comfyui_video/{asset_id}.mp4"
    stamp = now_iso()
    written_paths: list[Path] = []
    try:
        video_path = _write_under_root(data_root, relative, downloaded)
        written_paths.append(video_path)
        probe: dict[str, Any]
        try:
            probe = dict(media.probe(video_path))
        except Exception as exc:
            probe = _fallback_probe(row, params, elapsed_ms)
            probe["probe_error"] = str(exc)[:300]
            warn.append("ffprobe_failed")
        if not probe.get("width") or not probe.get("height"):
            fallback = _fallback_probe(row, params, elapsed_ms)
            for key, value in fallback.items():
                if not probe.get(key):
                    probe[key] = value

        thumbnail: dict[str, Any] | None = None
        thumb_id = "vthumb_" + uuid.uuid4().hex
        thumb_relative = f"library/images/comfyui_video/{thumb_id}.png"
        thumb_path = (data_root / thumb_relative).resolve()
        thumb_time = 0.5
        try:
            duration_ms = float(probe.get("duration_ms") or 0)
            if duration_ms > 0:
                thumb_time = min(0.5, max(0.0, duration_ms / 1000.0 / 2.0))
            result_path = media.thumbnail(video_path, thumb_path, t_seconds=thumb_time)
            target = Path(result_path) if result_path else thumb_path
            target = target.resolve()
            if (
                target.is_relative_to(data_root)
                and target.is_file()
                and target.stat().st_size > 0
            ):
                written_paths.append(target)
                thumb_bytes = target.read_bytes()
                thumbnail = {
                    "thumbnail_asset_id": thumb_id,
                    "thumbnail_relative": thumb_relative,
                    "thumbnail_bytes": thumb_bytes,
                    "thumbnail_sha256": hashlib.sha256(thumb_bytes).hexdigest(),
                    "thumbnail_time_seconds": round(thumb_time, 3),
                }
            else:
                warn.append("thumbnail_empty")
        except Exception as exc:
            warn.append(f"thumbnail_failed:{type(exc).__name__}")
            if thumb_path.exists():
                try:
                    thumb_path.unlink(missing_ok=True)
                except OSError:
                    pass

        original_name = str(video_item.get("filename") or f"{asset_id}.mp4")
        filename = (
            original_name
            if original_name and "/" not in original_name and "\\" not in original_name
            else f"{asset_id}.mp4"
        )
        sha256 = hashlib.sha256(downloaded).hexdigest()
        metadata = {
            "source": "comfyui_video",
            "template": row.get("template"),
            "job_id": job_id,
            "comfy_prompt_id": row.get("comfy_prompt_id"),
            "comfy_output": {
                "filename": original_name,
                "subfolder": video_item.get("subfolder") or "",
                "type": video_item.get("type") or "output",
                "node_id": video_item.get("node_id"),
            },
            "model": row.get("model"),
            "unet_name": params.get("unet_name"),
            "clip_name": params.get("clip_name"),
            "video_vae": params.get("video_vae"),
            "audio_vae": params.get("audio_vae"),
            "prompt": row.get("prompt"),
            "prompts": params.get("prompts") or [],
            "seed": row.get("seed"),
            "width": int(probe.get("width") or row.get("width") or 0),
            "height": int(probe.get("height") or row.get("height") or 0),
            "fps": probe.get("fps"),
            "frame_count": probe.get("frame_count"),
            "duration_ms": probe.get("duration_ms"),
            "has_audio": probe.get("has_audio"),
            "segments": params.get("segments") or [],
            "second_pass": params.get("second_pass"),
            "second_pass_model": params.get("second_pass_model"),
            "second_pass_high_steps": params.get("second_pass_high_steps"),
            "steps": params.get("steps"),
            "denoise": params.get("denoise"),
            "scheduler": params.get("scheduler"),
            "sampler": params.get("sampler"),
            "params": params,
            "probe": probe,
            "job_duration_ms": elapsed_ms,
            "warnings": list(warn),
        }
        output_doc: dict[str, Any]
        with state.db.write() as db:
            current = _fetch_job(db, job_id)
            if current is None or current["status"] in TERMINAL_STATUSES:
                for path in written_paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                if current is None:
                    raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
                return serialize_job(current)
            stored_video = _store_library_asset(
                db,
                asset_id=asset_id,
                kind="video",
                filename=filename,
                content_type="video/mp4",
                size_bytes=len(downloaded),
                sha256=sha256,
                relative=relative,
                source="comfyui_video",
                tags=["comfyui_video", str(row.get("template") or DEFAULT_TEMPLATE_ID)],
                metadata=metadata,
                user_agent=current.get("created_by"),
                stamp=stamp,
            )
            stored_thumb = None
            if thumbnail is not None:
                stored_thumb = _store_library_asset(
                    db,
                    asset_id=thumb_id,
                    kind="image",
                    filename=f"{asset_id}_thumb.png",
                    content_type="image/png",
                    size_bytes=len(thumbnail["thumbnail_bytes"]),
                    sha256=thumbnail["thumbnail_sha256"],
                    relative=thumbnail["thumbnail_relative"],
                    source="comfyui_video_thumb",
                    tags=["comfyui_video", "thumbnail"],
                    metadata={
                        "source": "comfyui_video_thumb",
                        "role": "thumbnail",
                        "job_id": job_id,
                        "video_asset_id": asset_id,
                        "time_seconds": thumbnail["thumbnail_time_seconds"],
                    },
                    user_agent=current.get("created_by"),
                    stamp=stamp,
                )
            output_doc = {
                **stored_video,
                "mp4_path": relative,
                "video_url": stored_video["content_url"],
                "width": int(probe.get("width") or row.get("width") or 0),
                "height": int(probe.get("height") or row.get("height") or 0),
                "fps": probe.get("fps"),
                "frame_count": probe.get("frame_count"),
                "duration_ms": probe.get("duration_ms"),
                "has_audio": probe.get("has_audio"),
                "video_codec": probe.get("video_codec"),
                "audio_codec": probe.get("audio_codec"),
                "thumbnail_asset_id": thumbnail["thumbnail_asset_id"] if thumbnail else None,
                "thumbnail_url": stored_thumb["content_url"] if stored_thumb else None,
                "thumbnail_path": thumbnail["thumbnail_relative"] if thumbnail else None,
                "comfy_filename": original_name,
                "subfolder": video_item.get("subfolder") or "",
                "type": video_item.get("type") or "output",
                "node_id": video_item.get("node_id"),
            }
            result_payload = loads(current.get("result_json"), {})
            if not isinstance(result_payload, dict):
                result_payload = {}
            result_payload.update(
                {
                    "params": params,
                    "outputs": [
                        {
                            "filename": original_name,
                            "subfolder": video_item.get("subfolder") or "",
                            "type": video_item.get("type") or "output",
                            "node_id": video_item.get("node_id"),
                        }
                    ],
                    "video_count": 1,
                    "duration_ms": elapsed_ms,
                    "warnings": list(warn),
                }
            )
            progress = {
                "stage": "completed",
                "percent": 100,
                "message": "完成",
                "elapsed_ms": elapsed_ms,
                "updated_at": stamp,
            }
            db.execute(
                "UPDATE comfyui_video_job SET status='completed', output_json=?, result_json=?, "
                "progress_json=?, finished_at=?, updated_at=?, duration_ms=? WHERE id=?",
                (
                    dumps(output_doc),
                    dumps(result_payload),
                    dumps(progress),
                    stamp,
                    stamp,
                    elapsed_ms,
                    job_id,
                ),
            )
            updated = _fetch_job(db, job_id)
        if client is not None:
            _free_upstream_memory(state, client, reason="completed")
        _release_lease_for_job(state, job_id)
        assert updated is not None
        return serialize_job(updated)
    except Exception:
        for path in written_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _update_progress(
    state: Any,
    job_id: str,
    *,
    status: str | None,
    progress: dict[str, Any],
    elapsed_ms: float,
) -> dict[str, Any] | None:
    stamp = now_iso()
    progress = {**progress, "elapsed_ms": elapsed_ms, "updated_at": stamp}
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            return None
        if current["status"] in TERMINAL_STATUSES:
            return current
        new_status = status or current["status"]
        if current["status"] == "running":
            new_status = "running"
        db.execute(
            "UPDATE comfyui_video_job SET status=?, progress_json=?, updated_at=? WHERE id=? "
            "AND status NOT IN ('completed','failed','cancelled')",
            (new_status, dumps(progress), stamp, job_id),
        )
        return _fetch_job(db, job_id)


def _hold_submit_unknown(
    state: Any,
    row: Mapping[str, Any],
    *,
    message: str,
    video_config: VideoRuntimeConfig,
    client: Any = None,
) -> dict[str, Any]:
    job_id = str(row["id"])
    elapsed_ms = _elapsed_ms(row)
    result_payload = loads(row.get("result_json"), {})
    client_id = str(result_payload.get("submit_client_id") or "") if isinstance(result_payload, dict) else ""
    elapsed_sec = elapsed_ms / 1000.0
    timeout = _poll_timeout(state, video_config)
    unreachable_grace = _unreachable_grace(state)
    if elapsed_sec > timeout + unreachable_grace:
        updated = _mark_unreachable_timeout(
            state,
            row,
            reason="submit_unknown_unreachable_past_grace",
            upstream=None,
            timeout=timeout,
            grace=unreachable_grace,
            extra={"client_id": client_id},
            client=client,
        )
        return serialize_job(updated)
    if not _retain_lease(state, row, video_config):
        error = _error_dict(
            "gpu_lease_lost",
            "GPU lease expired while reconciling the submission outcome",
            {"job_id": job_id, "client_id": client_id},
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
        assert updated is not None
        return serialize_job(updated)
    stamp = now_iso()
    progress = loads(row.get("progress_json"), {})
    if not isinstance(progress, dict):
        progress = {}
    progress.update(
        {
            "stage": "submit_unknown",
            "message": message,
            "elapsed_ms": elapsed_ms,
            "updated_at": stamp,
        }
    )
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
        if current["status"] in TERMINAL_STATUSES:
            return serialize_job(current)
        db.execute(
            "UPDATE comfyui_video_job SET progress_json=?, updated_at=? WHERE id=? "
            "AND status NOT IN ('completed','failed','cancelled')",
            (dumps(progress), stamp, job_id),
        )
        current = _fetch_job(db, job_id)
    assert current is not None
    payload = serialize_job(current)
    payload["elapsed_ms"] = elapsed_ms
    return payload


def _reconcile_submit_unknown(
    state: Any,
    row: Mapping[str, Any],
    client: VideoComfyClient,
    video_config: VideoRuntimeConfig,
) -> dict[str, Any]:
    """Reconcile a POST /prompt whose transport outcome was unknown."""

    job_id = str(row["id"])
    elapsed_ms = _elapsed_ms(row)
    result_payload = loads(row.get("result_json"), {})
    if not isinstance(result_payload, dict):
        result_payload = {}
    client_id = str(result_payload.get("submit_client_id") or "")
    if not client_id:
        error = _error_dict(
            "comfyui_submit_unknown",
            "ComfyUI POST /prompt outcome was unknown and no client id was recorded",
            {"job_id": job_id, "reconciled": "missing_client_id"},
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
        assert updated is not None
        return serialize_job(updated)

    finder = getattr(client, "find_prompt_by_client_id", None)
    found: dict[str, Any] | None = None
    lookup_error: ComfyUIError | None = None
    try:
        if callable(finder):
            found = finder(client_id)
    except ComfyUIError as exc:
        lookup_error = exc

    if lookup_error is not None:
        return _hold_submit_unknown(
            state,
            row,
            message="ComfyUI 暫不可達，繼續核對提交結果（保留 GPU lease）",
            video_config=video_config,
            client=client,
        )

    if found is None:
        pending_at = result_payload.get("submit_pending_at")
        try:
            pending_age = (
                time.time() - float(pending_at) if pending_at is not None else None
            )
        except (TypeError, ValueError):
            pending_age = None
        config_timeout = getattr(getattr(client, "config", None), "request_timeout", 20.0)
        try:
            grace = max(30.0, float(config_timeout) * 2.0)
        except (TypeError, ValueError):
            grace = 30.0
        if (
            not result_payload.get("submit_outcome_unknown")
            and pending_age is not None
            and pending_age < grace
        ):
            # POST /prompt may still be in flight (e.g. a concurrent GET or a
            # crash right after persisting intent): wait before declaring the
            # prompt absent and freeing the GPU lease.
            return _hold_submit_unknown(
                state,
                row,
                message="提交進行中，等待 ComfyUI 回應（保留 GPU lease）",
                video_config=video_config,
                client=client,
            )
        # ComfyUI is reachable and the prompt is neither queued nor in history:
        # the submission was not accepted, so fail/cancel and free the lease.
        _clear_idempotency_for_result(state, job_id)
        if row.get("cancel_requested"):
            updated = _mark_cancelled(
                state,
                job_id,
                {
                    "cancelled": True,
                    "method": "submit_unknown_not_found",
                    "prompt_id": None,
                    "cancelled_by": row.get("created_by") or "system",
                },
                client=client,
            )
        else:
            error = _error_dict(
                "comfyui_submit_unknown",
                "ComfyUI POST /prompt outcome was unknown and the prompt was not found upstream",
                {"job_id": job_id, "client_id": client_id, "reconciled": "not_found"},
            )
            updated = _mark_failed(
                state, job_id, error, elapsed_ms=elapsed_ms, client=client
            )
        assert updated is not None
        return serialize_job(updated)

    prompt_id = str(found.get("prompt_id") or "")
    if not prompt_id:
        error = _error_dict(
            "comfyui_submit_unknown",
            "ComfyUI reconciliation returned an empty prompt id",
            {"job_id": job_id, "client_id": client_id},
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
        assert updated is not None
        return serialize_job(updated)
    if not _retain_lease(state, row, video_config):
        try:
            client.cancel_prompt(prompt_id)
        except ComfyUIError:
            pass
        error = _error_dict(
            "gpu_lease_lost",
            "GPU lease expired while reconciling the submission outcome",
            {"job_id": job_id, "comfy_prompt_id": prompt_id, "client_id": client_id},
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
        assert updated is not None
        return serialize_job(updated)

    stamp = now_iso()
    with state.db.write() as db:
        current = _fetch_job(db, job_id)
        if current is None:
            raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
        if current["status"] in TERMINAL_STATUSES:
            return serialize_job(current)
        current_result = loads(current.get("result_json"), {})
        if not isinstance(current_result, dict):
            current_result = {}
        current_result.update(
            {
                "params": loads(current.get("params_json"), {}),
                "submit_pending": False,
                "submit_recovered": True,
                "submit_client_id": client_id,
                "prompt_location": found.get("location"),
                "comfy_prompt_id": prompt_id,
            }
        )
        current_result.pop("submit_error", None)
        progress = {
            "stage": "submitted",
            "percent": 0,
            "message": "已核對提交結果，等待执行",
            "elapsed_ms": elapsed_ms,
            "updated_at": stamp,
        }
        db.execute(
            "UPDATE comfyui_video_job SET status='submitted', comfy_prompt_id=?, result_json=?, "
            "progress_json=?, submitted_at=COALESCE(submitted_at, ?), updated_at=? "
            "WHERE id=? AND status='queued'",
            (prompt_id, dumps(current_result), dumps(progress), stamp, stamp, job_id),
        )
        current = _fetch_job(db, job_id)
    assert current is not None
    if current.get("cancel_requested"):
        cancel_raw = _safe_cancel_prompt(client, prompt_id)
        _, cancel_result = _cancel_confirmed(client, prompt_id, cancel_raw)
        updated = _apply_cancel_attempt(
            state,
            job_id,
            cancel_result,
            cancelled_by=current.get("created_by") or "system",
            client=client,
        )
        assert updated is not None
        payload = serialize_job(updated)
        _update_idempotency_for_result(state, job_id, payload)
        return payload
    payload = serialize_job(current)
    _update_idempotency_for_result(state, job_id, payload)
    return payload


def _advance_job(
    state: Any,
    row: Mapping[str, Any],
    client: VideoComfyClient,
    video_config: VideoRuntimeConfig,
) -> dict[str, Any]:
    job_id = str(row["id"])
    if row["status"] in TERMINAL_STATUSES:
        return serialize_job(row)
    timeout = _poll_timeout(state, video_config)
    elapsed_ms = _elapsed_ms(row)
    prompt_id = str(row.get("comfy_prompt_id") or "")

    if not prompt_id:
        result_payload = loads(row.get("result_json"), {})
        if isinstance(result_payload, dict) and result_payload.get("submit_pending"):
            return _reconcile_submit_unknown(state, row, client, video_config)
        if elapsed_ms / 1000.0 > timeout:
            error = _error_dict(
                "comfyui_timeout",
                f"ComfyUI video job was not submitted within {timeout:g}s",
                {"job_id": job_id, "poll_timeout": timeout, "elapsed_ms": elapsed_ms},
            )
            updated = _mark_failed(
                state, job_id, error, elapsed_ms=elapsed_ms, client=client
            )
            assert updated is not None
            return serialize_job(updated)
        payload = serialize_job(row)
        payload["elapsed_ms"] = elapsed_ms
        return payload

    elapsed_sec = elapsed_ms / 1000.0
    lost_grace = _lost_grace(state)
    unreachable_grace = _unreachable_grace(state)
    queue_info: dict[str, Any] = {}
    queue_state: str | None = None
    queue_error: ComfyUIError | None = None
    try:
        queue_info = client.queue_status(prompt_id, timeout=5.0, strict=True)
        queue_state = str(queue_info.get("state") or "unknown")
    except ComfyUIError as exc:
        queue_error = exc

    try:
        history = client.history(prompt_id)
    except ComfyUIError as exc:
        if elapsed_sec > timeout + unreachable_grace:
            updated = _mark_unreachable_timeout(
                state,
                row,
                reason="history_unreachable_past_grace",
                upstream=exc,
                timeout=timeout,
                grace=unreachable_grace,
                client=client,
            )
            return serialize_job(updated)
        if not _retain_lease(state, row, video_config):
            _safe_cancel_prompt(client, prompt_id)
            error = _error_dict(
                "gpu_lease_lost",
                "GPU lease expired before the video job finished",
                {"job_id": job_id, "comfy_prompt_id": prompt_id},
            )
            updated = _mark_failed(
                state, job_id, error, elapsed_ms=elapsed_ms, client=client
            )
            assert updated is not None
            return serialize_job(updated)
        raise _raise_comfy(exc, job_id=job_id) from exc
    entry = history.get(prompt_id) if isinstance(history, dict) else None

    if not isinstance(entry, dict):
        # Strict queue probe succeeded, prompt is not queued and history is
        # empty: ComfyUI restarted / crashed / cleared history, so the prompt
        # cannot still be holding the GPU.  Terminalize after a short grace.
        if (
            queue_error is None
            and queue_state not in ("running", "pending")
            and elapsed_sec >= lost_grace
        ):
            updated = _mark_prompt_lost(
                state,
                row,
                queue_state=queue_state or "unknown",
                client=client,
            )
            return serialize_job(updated)
        cancel_attempted = False
        cancel_confirmed = False
        cancel_result: dict[str, Any] | None = None
        if row.get("cancel_requested"):
            # A previous cancel could not be confirmed upstream: retry it
            # before anything else, and keep the GPU lease while pending.
            cancel_raw = _safe_cancel_prompt(client, prompt_id)
            cancel_confirmed, cancel_result = _cancel_confirmed(
                client, prompt_id, cancel_raw
            )
            cancel_attempted = True
            if cancel_confirmed:
                updated = _mark_cancelled(
                    state,
                    job_id,
                    {**cancel_result, "cancelled_by": row.get("created_by") or "system"},
                    client=client,
                )
                assert updated is not None
                return serialize_job(updated)
        if elapsed_sec > timeout:
            if cancel_attempted and cancel_result is not None:
                # Reuse this poll's already-attempted cancel result instead of
                # firing a duplicate /interrupt or /queue delete immediately.
                confirmed = cancel_confirmed
                timeout_cancel = cancel_result
            else:
                timeout_cancel_raw = _safe_cancel_prompt(client, prompt_id)
                confirmed, timeout_cancel = _cancel_confirmed(
                    client, prompt_id, timeout_cancel_raw
                )
            if confirmed:
                error = _error_dict(
                    "comfyui_timeout",
                    f"ComfyUI video job did not finish within {timeout:g}s",
                    {
                        "job_id": job_id,
                        "comfy_prompt_id": prompt_id,
                        "poll_timeout": timeout,
                        "elapsed_ms": elapsed_ms,
                        "cancel": timeout_cancel,
                    },
                )
                updated = _mark_failed(
                    state, job_id, error, elapsed_ms=elapsed_ms, client=client
                )
                assert updated is not None
                return serialize_job(updated)
            if elapsed_sec > timeout + unreachable_grace:
                probe_failed = queue_error is not None or timeout_cancel.get(
                    "confirmation"
                ) in ("queue_probe_failed", "history_probe_failed")
                updated = _mark_unreachable_timeout(
                    state,
                    row,
                    reason=(
                        "timeout_cancel_unreachable_past_grace"
                        if probe_failed
                        else "timeout_cancel_unconfirmed_past_grace"
                    ),
                    upstream=queue_error,
                    timeout=timeout,
                    grace=unreachable_grace,
                    extra={"cancel": timeout_cancel},
                    client=client,
                    error_code="comfyui_unreachable" if probe_failed else "comfyui_timeout",
                )
                return serialize_job(updated)
            # Timeout reached but upstream termination is NOT confirmed:
            # keep the job non-terminal, retain the lease and retry cancel.
            if not _retain_lease(state, row, video_config):
                error = _error_dict(
                    "gpu_lease_lost",
                    "GPU lease expired before the video job finished",
                    {
                        "job_id": job_id,
                        "comfy_prompt_id": prompt_id,
                        "timeout_cancel": timeout_cancel,
                    },
                )
                updated = _mark_failed(
                    state, job_id, error, elapsed_ms=elapsed_ms, client=client
                )
                assert updated is not None
                return serialize_job(updated)
            stamp = now_iso()
            timeout_progress = loads(row.get("progress_json"), {})
            if not isinstance(timeout_progress, dict):
                timeout_progress = {}
            timeout_progress.update(
                {
                    "stage": "timeout_pending_cancel",
                    "message": "已逾時，等待 ComfyUI 確認終止（保留 GPU lease）",
                    "cancel": timeout_cancel,
                    "elapsed_ms": elapsed_ms,
                    "updated_at": stamp,
                }
            )
            with state.db.write() as db:
                current = _fetch_job(db, job_id)
                if current is None:
                    raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
                if current["status"] in TERMINAL_STATUSES:
                    return serialize_job(current)
                db.execute(
                    "UPDATE comfyui_video_job SET progress_json=?, updated_at=? WHERE id=? "
                    "AND status NOT IN ('completed','failed','cancelled')",
                    (dumps(timeout_progress), stamp, job_id),
                )
                current = _fetch_job(db, job_id)
            assert current is not None
            payload = serialize_job(current)
            payload["elapsed_ms"] = elapsed_ms
            return payload
        if queue_error is not None and elapsed_sec > timeout + unreachable_grace:
            updated = _mark_unreachable_timeout(
                state,
                row,
                reason="queue_unreachable_past_grace",
                upstream=queue_error,
                timeout=timeout,
                grace=unreachable_grace,
                client=client,
            )
            return serialize_job(updated)
        # History has no completion yet: only now is an expired lease a
        # failure.  A job that finished while Tela was closed is finalized
        # above even if the lease TTL elapsed in the meantime.
        if not _retain_lease(state, row, video_config):
            _safe_cancel_prompt(client, prompt_id)
            error = _error_dict(
                "gpu_lease_lost",
                "GPU lease expired before the video job finished",
                {"job_id": job_id, "comfy_prompt_id": prompt_id},
            )
            updated = _mark_failed(
                state, job_id, error, elapsed_ms=elapsed_ms, client=client
            )
            assert updated is not None
            return serialize_job(updated)
        progress_info = client.progress(prompt_id)
        if queue_state is None:
            queue_state = "unknown"
        percent = progress_info.get("percent") if isinstance(progress_info, dict) else None
        if percent is None and queue_state == "pending":
            percent = 0
        stage = "running" if queue_state != "pending" or percent not in (None, 0) else "pending"
        if queue_state == "pending" and not progress_info.get("available"):
            stage = "pending"
        if queue_error is not None:
            message = "取消等待 ComfyUI 確認" if row.get("cancel_requested") else "等待確認 ComfyUI 狀態"
        elif row.get("cancel_requested"):
            message = "取消等待 ComfyUI 確認"
        else:
            message = "ComfyUI 运行中" if stage == "running" else "ComfyUI 排队中"
        progress = {
            "stage": stage,
            "percent": percent,
            "value": progress_info.get("value"),
            "max": progress_info.get("max"),
            "node": progress_info.get("node"),
            "queue_state": queue_state,
            "position": queue_info.get("position"),
            "queue_length": queue_info.get("queue_length"),
            "message": message,
        }
        new_status = "running" if stage == "running" else "submitted"
        updated = _update_progress(
            state,
            job_id,
            status=new_status,
            progress=progress,
            elapsed_ms=elapsed_ms,
        )
        assert updated is not None
        payload = serialize_job(updated)
        payload["elapsed_ms"] = elapsed_ms
        return payload

    failure = _history_error(entry)
    if failure is not None:
        message, details = failure
        if row.get("cancel_requested"):
            updated = _mark_cancelled(
                state,
                job_id,
                {
                    "cancelled": True,
                    "method": "upstream_history_error",
                    "prompt_id": prompt_id,
                    "cancelled_by": row.get("created_by") or "system",
                    "upstream_error": {"message": message, **details},
                },
                client=client,
            )
            assert updated is not None
            return serialize_job(updated)
        code = "comfyui_workflow_error"
        lower = (message + " " + json.dumps(details, ensure_ascii=False, default=str)).lower()
        if "out of memory" in lower or "outofmemory" in lower or "cuda oom" in lower:
            code = "comfyui_out_of_memory"
        error = _error_dict(
            code,
            message,
            {
                "job_id": job_id,
                "comfy_prompt_id": prompt_id,
                "prompt_id": prompt_id,
                **details,
            },
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
        assert updated is not None
        return serialize_job(updated)

    files = extract_output_files(entry)
    video_item = pick_video_output(files)
    if video_item is not None:
        try:
            downloaded = client.view_image(
                str(video_item["filename"]),
                subfolder=str(video_item.get("subfolder") or ""),
                folder_type=str(video_item.get("type") or "output"),
            )
        except ComfyUIError as exc:
            raise _raise_comfy(exc, job_id=job_id, prompt_id=prompt_id) from exc
        warnings: list[str] = []
        return _finalize_completed(
            state,
            row,
            downloaded=downloaded,
            video_item=video_item,
            elapsed_ms=elapsed_ms,
            warn=warnings,
            client=client,
        )

    status_info = entry.get("status")
    completed = (
        bool(status_info.get("completed"))
        if isinstance(status_info, Mapping) and "completed" in status_info
        else True
    )
    if completed:
        outputs_summary = entry.get("outputs")
        error = _error_dict(
            "comfyui_no_output",
            "ComfyUI video prompt completed without a video output",
            {
                "job_id": job_id,
                "comfy_prompt_id": prompt_id,
                "outputs": outputs_summary,
            },
        )
        updated = _mark_failed(
            state, job_id, error, elapsed_ms=elapsed_ms, client=client
        )
        assert updated is not None
        return serialize_job(updated)
    payload = serialize_job(row)
    payload["elapsed_ms"] = elapsed_ms
    return payload


def get_job(request: Request, job_id: str) -> dict[str, Any]:
    """Return a job, advancing it against ComfyUI when it is not terminal yet."""

    state = request.app.state
    with state.db.connect() as db:
        row = _fetch_job(db, job_id)
    if row is None:
        raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
    if row["status"] in TERMINAL_STATUSES:
        return serialize_job(row)
    video_config = _video_config(state)
    with comfy_client_for_state(state) as client:
        with _ADVANCE_LOCK:
            with state.db.connect() as db:
                row = _fetch_job(db, job_id)
            if row is None:
                raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
            if row["status"] in TERMINAL_STATUSES:
                return serialize_job(row)
            return _advance_job(state, row, client, video_config)


def cancel_job(
    request: Request,
    job_id: str,
    user: Principal,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Cancel a non-terminal job; only targets this job's own ComfyUI prompt.

    ``force=True`` (admin only) skips waiting for upstream confirmation: it
    best-effort requests cancellation, then terminalizes the job and releases
    the GPU lease so an operator can recover from a dead/hung ComfyUI.
    """

    state = request.app.state
    if force and not user.has_scope("admin"):
        raise Error("forbidden", 403, reason="force_requires_admin")
    with _ADVANCE_LOCK:
        with state.db.connect() as db:
            row = _fetch_job(db, job_id)
        if row is None:
            raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
        if row["status"] == "cancelled":
            return serialize_job(row)
        if row["status"] in TERMINAL_STATUSES:
            raise Error(
                "job_not_cancellable",
                409,
                job_id=job_id,
                job_status=row["status"],
            )
        prompt_id = row.get("comfy_prompt_id")
        if force:
            with comfy_client_for_state(state) as client:
                if prompt_id:
                    _safe_cancel_prompt(client, str(prompt_id))
                updated = _mark_cancelled(
                    state,
                    job_id,
                    {
                        "cancelled": True,
                        "method": "admin_force",
                        "prompt_id": prompt_id,
                        "forced": True,
                        "cancelled_by": user.agent,
                    },
                    client=client,
                )
            if updated is None:
                raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
            if updated["status"] in TERMINAL_STATUSES and updated["status"] != "cancelled":
                raise Error(
                    "job_not_cancellable",
                    409,
                    job_id=job_id,
                    job_status=updated["status"],
                )
            return serialize_job(updated)
        if not prompt_id:
            # Submission is still in flight (or never started): record the
            # cancellation intent without releasing the lease.
            updated = _record_cancel_pending(
                state,
                job_id,
                {"cancelled": False, "method": "awaiting_submit", "prompt_id": None},
            )
            if updated is None:
                raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
            if updated["status"] in TERMINAL_STATUSES and updated["status"] != "cancelled":
                raise Error(
                    "job_not_cancellable",
                    409,
                    job_id=job_id,
                    job_status=updated["status"],
                )
            return serialize_job(updated)
        with comfy_client_for_state(state) as client:
            cancel_raw = _safe_cancel_prompt(client, str(prompt_id))
            _, cancel_result = _cancel_confirmed(client, str(prompt_id), cancel_raw)
            updated = _apply_cancel_attempt(
                state,
                job_id,
                cancel_result,
                cancelled_by=user.agent,
                client=client,
            )
        if updated is None:
            raise Error("not_found", 404, resource="comfyui_video_job", id=job_id)
        if updated["status"] in TERMINAL_STATUSES and updated["status"] != "cancelled":
            raise Error(
                "job_not_cancellable",
                409,
                job_id=job_id,
                job_status=updated["status"],
            )
        return serialize_job(updated)


def list_history(
    request: Request,
    *,
    limit: int = 20,
    status: str | None = None,
) -> dict[str, Any]:
    if status is not None and status not in JOB_STATUSES:
        raise Error(
            "invalid_input",
            422,
            fields=["status"],
            allowed=list(JOB_STATUSES),
        )
    query = f"{_JOB_SELECT}"
    params: list[Any] = []
    if status is not None:
        query += " WHERE status=?"
        params.append(status)
    query += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit)
    with request.app.state.db.connect() as db:
        rows = [dict(row) for row in db.execute(query, params).fetchall()]
    jobs = [serialize_job(row, include_workflow=False) for row in rows]
    return {"count": len(jobs), "jobs": jobs}


def comfyui_status(request: Request) -> dict[str, Any]:
    state = request.app.state
    data_root = Path(state.settings.data_root).resolve()
    template = load_template(DEFAULT_TEMPLATE_ID, data_root)
    video_config = _video_config(state)
    with comfy_client_for_state(state) as client:
        config = getattr(client, "config", None) or load_comfy_config()
        payload = status_payload(
            client,
            config,
            template=template,
            video_config=video_config,
        )
    payload["prerequisites"] = media_prerequisites()
    payload["templates"] = [
        {"id": item["id"], "name": item.get("name")}
        for item in list_templates(data_root)
    ]
    return payload


def templates_payload(request: Request) -> dict[str, Any]:
    data_root = Path(request.app.state.settings.data_root).resolve()
    items = [template_summary(item) for item in list_templates(data_root)]
    return {"count": len(items), "templates": items}


def _keeper_interval(state: Any) -> float:
    override = getattr(state, "comfyui_video_keeper_interval", None)
    raw = override if override is not None else os.getenv("TELA_COMFYUI_VIDEO_KEEPER_INTERVAL_SEC")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_KEEPER_INTERVAL_SEC
    if value != value or value < 1.0:
        return DEFAULT_KEEPER_INTERVAL_SEC
    return value


class ComfyVideoLeaseKeeper:
    """Background server-side lease renewal for active ComfyUI video jobs.

    Frontend polling is not guaranteed (the user may close the page while
    ComfyUI keeps generating for up to ``TELA_COMFYUI_VIDEO_POLL_TIMEOUT``), so
    this daemon thread heartbeats/re-acquires active video leases every
    ``TELA_COMFYUI_VIDEO_KEEPER_INTERVAL_SEC`` seconds (default 30).  When
    ``/history`` confirms the upstream prompt finished/failed, the GPU
    reservation is released immediately so Tela engines are not blocked while
    the output waits for the next GET to download it.
    """

    def __init__(self, state: Any, *, interval: float | None = None):
        self.state = state
        self.interval = max(1.0, float(interval if interval is not None else _keeper_interval(state)))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="tela-comfyui-video-lease", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.renew_once()
            except Exception:  # pragma: no cover - defensive daemon loop
                logger.exception("ComfyUI video lease keeper sweep failed")

    def renew_once(self) -> dict[str, int]:
        state = self.state
        counts = {
            "checked": 0,
            "heartbeat": 0,
            "reacquired": 0,
            "finished": 0,
            "lost": 0,
            "missed": 0,
        }
        try:
            with state.db.connect() as db:
                exists = db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='comfyui_video_job'"
                ).fetchone()
                if exists is None:
                    return counts
                rows = [
                    dict(row)
                    for row in db.execute(
                        f"{_JOB_SELECT} WHERE status NOT IN ('completed','failed','cancelled') "
                        "AND gpu_lease_id IS NOT NULL"
                    ).fetchall()
                ]
        except Exception:
            logger.exception("ComfyUI video lease keeper could not query jobs")
            return counts
        video_config = _video_config(state)
        client = None
        client_cm = comfy_client_for_state(state)
        try:
            client = client_cm.__enter__()
        except Exception as exc:
            logger.warning("ComfyUI video lease keeper has no ComfyUI client: %s", exc)
            client = None
        try:
            lost_grace = _lost_grace(state)
            unreachable_grace = _unreachable_grace(state)
            poll_timeout = _poll_timeout(state, video_config)
            for row in rows:
                counts["checked"] += 1
                job_id = str(row["id"])
                prompt_id = str(row.get("comfy_prompt_id") or "")
                elapsed_sec = _elapsed_ms(row) / 1000.0
                if not prompt_id and client is not None:
                    result_payload = loads(row.get("result_json"), {})
                    if isinstance(result_payload, dict) and result_payload.get("submit_pending"):
                        try:
                            _reconcile_submit_unknown(state, row, client, video_config)
                            with state.db.connect() as db:
                                current = _fetch_job(db, job_id)
                            if current is not None:
                                row = current
                                if row["status"] in TERMINAL_STATUSES:
                                    counts["finished"] += 1
                                    continue
                                prompt_id = str(row.get("comfy_prompt_id") or "")
                        except Exception as exc:  # pragma: no cover - defensive
                            logger.warning(
                                "ComfyUI video lease keeper reconcile failed for %s: %s",
                                job_id,
                                exc,
                            )
                if prompt_id:
                    queue_error: ComfyUIError | None = None
                    queue_state: str | None = None
                    if client is not None:
                        try:
                            queue = client.queue_status(
                                prompt_id, timeout=5.0, strict=True
                            )
                            queue_state = str(queue.get("state") or "unknown")
                        except ComfyUIError as exc:
                            queue_error = exc
                    history_error: ComfyUIError | None = None
                    history_entry = None
                    if client is not None:
                        try:
                            history = client.history(prompt_id, timeout=5.0)
                        except ComfyUIError as exc:
                            history_error = exc
                        else:
                            if isinstance(history, dict):
                                entry = history.get(prompt_id)
                                if isinstance(entry, Mapping):
                                    history_entry = entry
                    else:
                        no_client_error = ComfyUIUnavailable(
                            "ComfyUI video lease keeper has no client"
                        )
                        queue_error = queue_error or no_client_error
                        history_error = history_error or no_client_error
                    if history_entry is not None:
                        # Upstream finished/failed: finalize/download now so the
                        # job does not sit in "running" until a browser polls.
                        try:
                            with _ADVANCE_LOCK:
                                _advance_job(state, row, client, video_config)
                        except Exception as exc:
                            logger.warning(
                                "ComfyUI video lease keeper finalize failed for %s: %s",
                                job_id,
                                exc,
                            )
                            _free_upstream_memory(
                                state, client, reason="keeper_finished"
                            )
                            _release_lease_for_job(
                                state,
                                job_id,
                                actor=str(row.get("created_by") or "comfyui_video"),
                            )
                        counts["finished"] += 1
                        continue
                    if (
                        queue_error is None
                        and history_error is None
                        and queue_state not in ("running", "pending")
                        and elapsed_sec >= lost_grace
                    ):
                        _mark_prompt_lost(
                            state,
                            row,
                            queue_state=queue_state or "unknown",
                            client=client,
                        )
                        counts["lost"] += 1
                        continue
                    if elapsed_sec > poll_timeout + unreachable_grace:
                        if client is not None:
                            cancel_raw = _safe_cancel_prompt(client, prompt_id)
                            confirmed, cancel_info = _cancel_confirmed(
                                client, prompt_id, cancel_raw
                            )
                        else:
                            confirmed = False
                            cancel_info = {
                                "cancelled": False,
                                "method": "error",
                                "prompt_id": prompt_id,
                            }
                        if confirmed:
                            row_elapsed = _elapsed_ms(row)
                            if row.get("cancel_requested"):
                                _mark_cancelled(
                                    state,
                                    job_id,
                                    {
                                        **cancel_info,
                                        "cancelled_by": row.get("created_by")
                                        or "system",
                                    },
                                    client=client,
                                )
                            else:
                                error = _error_dict(
                                    "comfyui_timeout",
                                    f"ComfyUI video job did not finish within {poll_timeout:g}s",
                                    {
                                        "job_id": job_id,
                                        "comfy_prompt_id": prompt_id,
                                        "poll_timeout": poll_timeout,
                                        "grace_sec": unreachable_grace,
                                        "elapsed_ms": row_elapsed,
                                        "cancel": cancel_info,
                                    },
                                )
                                _mark_failed(
                                    state,
                                    job_id,
                                    error,
                                    elapsed_ms=row_elapsed,
                                    client=client,
                                )
                            counts["lost"] += 1
                            continue
                        probe_failed = (
                            queue_error is not None
                            or history_error is not None
                            or cancel_info.get("confirmation")
                            in ("queue_probe_failed", "history_probe_failed")
                        )
                        _mark_unreachable_timeout(
                            state,
                            row,
                            reason=(
                                "timeout_cancel_unreachable_past_grace"
                                if probe_failed
                                else "timeout_cancel_unconfirmed_past_grace"
                            ),
                            upstream=history_error or queue_error,
                            timeout=poll_timeout,
                            grace=unreachable_grace,
                            extra={"cancel": cancel_info},
                            client=client,
                            error_code=(
                                "comfyui_unreachable"
                                if probe_failed
                                else "comfyui_timeout"
                            ),
                        )
                        counts["lost"] += 1
                        continue
                if _heartbeat_lease(state, row):
                    counts["heartbeat"] += 1
                elif (
                    not row.get("cancel_requested")
                    and elapsed_sec <= poll_timeout
                    and _reacquire_lease(state, row, video_config)
                ):
                    counts["reacquired"] += 1
                else:
                    if row.get("cancel_requested") or elapsed_sec > poll_timeout:
                        _release_lease_for_job(
                            state,
                            job_id,
                            actor=str(row.get("created_by") or "comfyui_video"),
                        )
                    counts["missed"] += 1
        finally:
            if client is not None:
                try:
                    client_cm.__exit__(None, None, None)
                except Exception:  # pragma: no cover - defensive
                    pass
        return counts


def recover_interrupted_jobs(
    db,
    *,
    data_root: Path | str | None = None,
    state: Any | None = None,
) -> int:
    """Recover non-terminal video jobs left by a previous Tela process.

    ComfyUI runs independently of Tela, so a job with an upstream prompt id
    (or an in-flight submit client id) may still be running or may have
    finished while Tela was down.  Those rows are preserved (progress stage
    ``recovering``) so the next poll can reach ``/history``/``/queue`` and
    finalize or re-acquire a GPU lease; only jobs that never reached upstream
    submission are marked ``failed: interrupted_by_restart`` (and their lease
    rows released).
    """

    row = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='comfyui_video_job'"
    ).fetchone()
    if row is None:
        return 0
    rows = [
        dict(item)
        for item in db.execute(
            "SELECT * FROM comfyui_video_job WHERE status NOT IN ('completed','failed','cancelled')"
        ).fetchall()
    ]
    if not rows:
        return 0
    stamp = now_iso()
    failed = 0
    preserved = 0
    lease_table_exists = (
        db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='gpu_lease'"
        ).fetchone()
        is not None
    )
    manager = getattr(getattr(state, "generation", None), "gpu_manager", None)
    video_config = _video_config(state) if state is not None else None
    for item in rows:
        result_payload = loads(item.get("result_json"), {})
        has_external = bool(item.get("comfy_prompt_id")) or (
            isinstance(result_payload, dict) and bool(result_payload.get("submit_pending"))
        )
        progress = loads(item.get("progress_json"), {})
        if not isinstance(progress, dict):
            progress = {}
        if has_external:
            progress.update(
                {
                    "stage": "recovering",
                    "message": "Tela 重啟，等待向 ComfyUI 核對結果（保留 GPU lease）",
                    "updated_at": stamp,
                }
            )
            db.execute(
                "UPDATE comfyui_video_job SET progress_json=?, updated_at=? WHERE id=? AND "
                "status NOT IN ('completed','failed','cancelled')",
                (dumps(progress), stamp, item.get("id")),
            )
            # The in-memory GpuLeaseManager is empty after a restart.  Reserve
            # the GPU again right now (before the first poll) so an engine
            # render / training job cannot start while ComfyUI may still be
            # generating this recovered job.
            if manager is not None and lease_table_exists and video_config is not None:
                old_lease_id = item.get("gpu_lease_id")
                if old_lease_id:
                    db.execute(
                        "UPDATE gpu_lease SET state='released', heartbeat_at=? "
                        "WHERE id=? AND state='active'",
                        (stamp, old_lease_id),
                    )
                actor = str(item.get("created_by") or "comfyui_video")
                try:
                    entry = library_ops.acquire_gpu_lease(
                        state,
                        db,
                        job_type="comfyui_video",
                        target=str(item.get("id")),
                        vram_mb=video_config.vram_mb,
                        mode="shared",
                        preemptible=False,
                        ttl_sec=video_config.lease_ttl_sec,
                        gpu_index=video_config.gpu_index,
                        actor=actor,
                    )
                    new_lease_id = entry.get("id")
                    token_row = (
                        db.execute(
                            "SELECT lease_token FROM gpu_lease WHERE id=?",
                            (new_lease_id,),
                        ).fetchone()
                        if new_lease_id
                        else None
                    )
                    db.execute(
                        "UPDATE comfyui_video_job SET gpu_lease_id=?, gpu_lease_token=? WHERE id=?",
                        (
                            new_lease_id,
                            token_row["lease_token"] if token_row is not None else None,
                            item.get("id"),
                        ),
                    )
                except Error as exc:
                    logger.warning(
                        "could not reserve GPU lease for recovered video job %s: %s",
                        item.get("id"),
                        exc.code,
                    )
            preserved += 1
            continue
        progress.update(
            {
                "stage": "failed",
                "message": f"interrupted_by_restart: previous status {item.get('status')}",
                "updated_at": stamp,
            }
        )
        error = {
            "code": "interrupted_by_restart",
            "message": "ComfyUI video job was interrupted by a backend restart; submit a new job to retry",
            "details": {
                "job_id": item.get("id"),
                "previous_status": item.get("status"),
                "recoverable": True,
            },
        }
        db.execute(
            "UPDATE comfyui_video_job SET status='failed', error_json=?, progress_json=?, "
            "gpu_lease_token=NULL, finished_at=?, updated_at=? WHERE id=? AND status NOT IN "
            "('completed','failed','cancelled')",
            (dumps(error), dumps(progress), stamp, stamp, item.get("id")),
        )
        lease_id = item.get("gpu_lease_id")
        if lease_id and lease_table_exists:
            db.execute(
                "UPDATE gpu_lease SET state='released', heartbeat_at=? WHERE id=? AND state='active'",
                (stamp, lease_id),
            )
        failed += 1
    if preserved:
        logger.info(
            "preserved %s ComfyUI video job(s) for upstream reconciliation after restart",
            preserved,
        )
    return failed


__all__ = [
    "JOB_STATUSES",
    "TERMINAL_STATUSES",
    "ComfyVideoLeaseKeeper",
    "cancel_job",
    "comfyui_status",
    "create_job",
    "ensure_ready",
    "get_job",
    "list_history",
    "recover_interrupted_jobs",
    "resolve_params",
    "serialize_job",
    "templates_payload",
]
