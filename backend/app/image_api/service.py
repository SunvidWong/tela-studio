"""ComfyUI image generation jobs, artifact storage and history.

Job model
---------
``POST /images/generate`` submits the API workflow to ComfyUI ``/prompt`` and
stores a local ``image_job`` row (``submitted``).  ``GET /images/jobs/{id}``
polls ComfyUI ``/history/{prompt_id}``; when the prompt completes it downloads
each output image through ``/view`` and stores it both as a file under
``<data_root>/library/images/comfyui/`` and as a Tela ``library_asset`` row
(kind ``image``, source ``comfyui``, metadata contains workflow/seed/params/
timing/model).  Polling is bounded by ``TELA_COMFYUI_POLL_TIMEOUT`` so a stuck
ComfyUI job becomes ``failed`` with ``comfyui_timeout`` instead of hanging.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Request

from ..core import idempotency
from ..core.auth import Principal
from ..core.errors import Error
from ..library import migrations as library_migrations
from . import migrations
from .comfyui import (
    ComfyUIClient,
    ComfyUIConfig,
    ComfyUIError,
    load_comfy_config,
    status_payload,
)
from .presets import PresetNotFound, build_workflow, list_presets, load_preset
from .schemas import ImageGenerateRequest

TERMINAL_STATUSES = ("completed", "failed")
JOB_STATUSES = ("submitted", "running", "completed", "failed")
DEFAULT_PRESET_ID = "krea2-white-marble-t2i"
_IMAGE_SUFFIX_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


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
def comfy_client_for(request: Request) -> Iterator[ComfyUIClient]:
    """Yield the injected test client or a fresh client from env config."""

    override = getattr(request.app.state, "image_comfy_client", None)
    if override is not None:
        yield override
        return
    with ComfyUIClient(load_comfy_config()) as client:
        yield client


def ensure_ready(request: Request) -> None:
    """Lazily apply image/library schema extensions (idempotent)."""

    state = request.app.state
    if getattr(state, "image_schema_ready", False):
        return
    with state.db.write() as db:
        migrations.apply(db)
        library_migrations.apply(db)
    state.image_schema_ready = True
    state.library_schema_ready = True


def _raise_comfy(exc: ComfyUIError, **extra: Any) -> Error:
    details: dict[str, Any] = {**exc.details, **extra}
    details.setdefault("upstream_message", exc.message)
    safe: dict[str, Any] = {}
    for key, value in details.items():
        safe[f"upstream_{key}" if key in ("code", "status") else key] = value
    return Error(exc.code, exc.status, **safe)


def _preset_for(preset_id: str, data_root: Path) -> dict[str, Any]:
    try:
        return load_preset(preset_id, data_root)
    except PresetNotFound as exc:
        raise Error(
            "preset_not_found",
            404,
            preset=exc.preset_id,
            available=exc.available,
        ) from exc


def _resolution_lookup(preset: dict[str, Any], key: str) -> dict[str, Any] | None:
    wanted = key.strip()
    if not wanted:
        return None
    for item in preset.get("resolutions") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("id")) == wanted or str(item.get("label")) == wanted:
            return item
    lowered = wanted.lower()
    for item in preset.get("resolutions") or []:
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


def _validate_filename_prefix(value: str) -> str:
    text = value.strip()
    if (
        not text
        or len(text) > 120
        or ".." in text
        or text.startswith(("/", "\\"))
        or "\\" in text
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise Error("invalid_input", 422, fields=["filename_prefix"])
    return text


def _merge_nested(defaults: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    for key, value in override.items():
        if value is not None:
            merged[key] = value
    return merged


def resolve_params(
    preset: dict[str, Any], body: ImageGenerateRequest
) -> dict[str, Any]:
    """Resolve request values against preset defaults (no side effects)."""

    defaults = preset.get("defaults") if isinstance(preset.get("defaults"), dict) else {}
    checkpoint = (
        body.checkpoint
        if body.checkpoint is not None
        else defaults.get("checkpoint")
    )
    checkpoint = str(checkpoint or "").strip()
    if not checkpoint:
        raise Error("invalid_input", 422, fields=["checkpoint"])

    lora_raw = body.lora_name if body.lora_name is not None else defaults.get("lora_name")
    lora_name = str(lora_raw or "").strip()
    if lora_name.lower() in ("", "none", "null", "off", "无", "不使用"):
        lora_name = ""
    lora_weight = (
        body.lora_weight
        if body.lora_weight is not None
        else defaults.get("lora_weight", 1.0)
    )
    lora_weight = float(lora_weight if lora_weight is not None else 1.0)

    prompt = body.prompt.strip()
    if not prompt:
        raise Error("invalid_input", 422, fields=["prompt"])
    if "negative_prompt" in body.model_fields_set:
        negative_prompt = body.negative_prompt
    elif "negative" in body.model_fields_set:
        negative_prompt = body.negative_prompt
    else:
        negative_prompt = str(defaults.get("negative_prompt") or "")
    negative_prompt = str(negative_prompt).strip()

    width = body.width
    height = body.height
    resolution_id: str | None = None
    if width is not None and height is not None:
        resolution_id = "custom"
    else:
        resolution_key = body.resolution or str(defaults.get("resolution") or "")
        item = _resolution_lookup(preset, resolution_key) if resolution_key else None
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
                        for entry in preset.get("resolutions") or []
                        if isinstance(entry, dict)
                    ],
                )
            width, height = custom
            resolution_id = "custom"
        else:
            width = int(defaults.get("width") or 1088)
            height = int(defaults.get("height") or 1920)
            resolution_id = str(defaults.get("resolution") or "default")
    assert width is not None and height is not None
    if not 64 <= width <= 4096 or not 64 <= height <= 4096:
        raise Error("invalid_input", 422, fields=["width", "height"])

    steps = int(body.steps if body.steps is not None else defaults.get("steps", 8))
    cfg = float(body.cfg if body.cfg is not None else defaults.get("cfg", 1.0))
    sampler = str(body.sampler or defaults.get("sampler") or "euler").strip()
    scheduler = str(body.scheduler or defaults.get("scheduler") or "simple").strip()
    denoise = float(
        body.denoise if body.denoise is not None else defaults.get("denoise", 1.0)
    )
    batch_size = int(
        body.batch_size
        if body.batch_size is not None
        else defaults.get("batch_size", 1)
    )
    seed = (
        int(body.seed)
        if body.seed is not None
        else random.SystemRandom().randint(0, 2**63 - 1)
    )
    if not 1 <= steps <= 100:
        raise Error("invalid_input", 422, fields=["steps"])
    if not 0.0 <= cfg <= 30.0:
        raise Error("invalid_input", 422, fields=["cfg"])
    if not 0.0 <= denoise <= 1.0:
        raise Error("invalid_input", 422, fields=["denoise"])
    if not 1 <= batch_size <= 8:
        raise Error("invalid_input", 422, fields=["batch_size"])
    if not sampler or not scheduler:
        raise Error("invalid_input", 422, fields=["sampler", "scheduler"])

    upscale_defaults = (
        defaults.get("upscale") if isinstance(defaults.get("upscale"), dict) else {}
    )
    upscale_override = (
        body.upscale.model_dump(exclude_unset=True) if body.upscale is not None else {}
    )
    upscale = _merge_nested(upscale_defaults, upscale_override)
    upscale_enabled = bool(upscale.get("enabled", False))
    if upscale_enabled:
        scale_override = upscale_override.get("scale")
        resolution_override = upscale_override.get("resolution")
        if scale_override is not None:
            target_resolution = round(max(width, height) * float(scale_override))
        elif resolution_override is not None:
            target_resolution = int(resolution_override)
        elif upscale.get("resolution") is not None:
            if upscale.get("scale") is not None and not upscale_defaults.get("scale"):
                target_resolution = round(max(width, height) * float(upscale["scale"]))
            else:
                target_resolution = int(upscale["resolution"])
        else:
            target_resolution = 2160
        max_resolution = int(upscale.get("max_resolution") or 6000)
        if not 256 <= target_resolution <= 16384:
            raise Error("invalid_input", 422, fields=["upscale"])
        if max_resolution < target_resolution:
            max_resolution = target_resolution
        upscale["resolution"] = target_resolution
        upscale["max_resolution"] = max_resolution
        upscale["effective_scale"] = round(target_resolution / max(width, height), 3)
    else:
        upscale["effective_scale"] = None
    upscale["enabled"] = upscale_enabled

    post_defaults = (
        defaults.get("postprocess")
        if isinstance(defaults.get("postprocess"), dict)
        else {}
    )
    post_override = (
        body.postprocess.model_dump(exclude_unset=True)
        if body.postprocess is not None
        else {}
    )
    postprocess = _merge_nested(post_defaults, post_override)
    postprocess["enabled"] = bool(postprocess.get("enabled", False))

    sage = (
        body.sage_attention
        if body.sage_attention is not None
        else defaults.get("sage_attention", "auto")
    )
    sage_text = str(sage or "").strip()
    sage_attention = (
        None
        if sage_text.lower() in ("", "off", "none", "false", "disabled", "0")
        else sage_text
    )

    filename_prefix = _validate_filename_prefix(
        str(
            body.filename_prefix
            if body.filename_prefix is not None
            else defaults.get("filename_prefix") or "Tela/krea2-white-marble"
        )
    )

    return {
        "preset": preset.get("id"),
        "workflow": preset.get("workflow") or preset.get("id"),
        "checkpoint": checkpoint,
        "lora_name": lora_name or None,
        "lora_weight": lora_weight if lora_name else None,
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "resolution": resolution_id,
        "width": width,
        "height": height,
        "steps": steps,
        "cfg": cfg,
        "sampler": sampler,
        "scheduler": scheduler,
        "denoise": denoise,
        "batch_size": batch_size,
        "seed": seed,
        "upscale": upscale,
        "postprocess": postprocess,
        "sage_attention": sage_attention,
        "filename_prefix": filename_prefix,
    }


def _job_columns() -> str:
    return (
        "id,status,preset,workflow_name,comfy_prompt_id,checkpoint,lora_name,lora_weight,"
        "positive_prompt,negative_prompt,width,height,steps,cfg,sampler,scheduler,seed,"
        "batch_size,upscale_json,postprocess_json,request_json,workflow_json,result_json,"
        "images_json,error_json,submitted_ts,created_by,created_at,updated_at,finished_at,"
        "duration_ms"
    )


def serialize_job(row: Any) -> dict[str, Any]:
    data = dict(row)
    images = loads(data.get("images_json"), [])
    if not isinstance(images, list):
        images = []
    result = loads(data.get("result_json"), {})
    if not isinstance(result, dict):
        result = {}
    request_payload = loads(data.get("request_json"), {})
    if not isinstance(request_payload, dict):
        request_payload = {}
    workflow_api = loads(data.get("workflow_json"), {})
    if not isinstance(workflow_api, dict):
        workflow_api = {}
    error = loads(data.get("error_json"), None)
    upscale = loads(data.get("upscale_json"), {})
    postprocess = loads(data.get("postprocess_json"), {})
    params = result.get("params") if isinstance(result.get("params"), dict) else {}
    return {
        "id": data.get("id"),
        "kind": "image",
        "status": data.get("status"),
        "preset": data.get("preset"),
        "workflow": data.get("workflow_name"),
        "comfy_prompt_id": data.get("comfy_prompt_id"),
        "model": data.get("checkpoint"),
        "checkpoint": data.get("checkpoint"),
        "lora": (
            {"name": data.get("lora_name"), "weight": data.get("lora_weight")}
            if data.get("lora_name")
            else None
        ),
        "lora_name": data.get("lora_name"),
        "lora_weight": data.get("lora_weight"),
        "prompt": data.get("positive_prompt"),
        "positive_prompt": data.get("positive_prompt"),
        "negative_prompt": data.get("negative_prompt"),
        "width": data.get("width"),
        "height": data.get("height"),
        "steps": data.get("steps"),
        "cfg": data.get("cfg"),
        "sampler": data.get("sampler"),
        "scheduler": data.get("scheduler"),
        "seed": data.get("seed"),
        "batch_size": data.get("batch_size"),
        "resolution": params.get("resolution"),
        "upscale": upscale if isinstance(upscale, dict) else {},
        "postprocess": postprocess if isinstance(postprocess, dict) else {},
        "params": params,
        "request": request_payload,
        "workflow_api": workflow_api,
        "workflow_node_count": len(workflow_api),
        "images": images,
        "image_urls": [
            image.get("content_url")
            for image in images
            if isinstance(image, dict) and image.get("content_url")
        ],
        "duration_ms": data.get("duration_ms"),
        "submit_ms": result.get("submit_ms"),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "started_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "finished_at": data.get("finished_at"),
        "error": error,
        "result": result,
    }


def _fetch_job(db, job_id: str) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM image_job WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row is not None else None


def generate_image(
    request: Request,
    user: Principal,
    body: ImageGenerateRequest,
    key: str | None,
) -> tuple[dict[str, Any], int]:
    """Submit a ComfyUI workflow and persist the local job (idempotent)."""

    settings = request.app.state.settings
    data_root = Path(settings.data_root)
    content = ["POST", "/api/v1/images/generate", body.model_dump(mode="json")]
    with comfy_client_for(request) as client:
        with request.app.state.db.write() as db:
            return idempotency.execute(
                db,
                user.id,
                key,
                content,
                lambda: _generate_action(db, data_root, client, user, body),
            )


def _generate_action(
    db,
    data_root: Path,
    client: ComfyUIClient,
    user: Principal,
    body: ImageGenerateRequest,
) -> tuple[dict[str, Any], int]:
    preset = _preset_for(body.preset, data_root)
    params = resolve_params(preset, body)
    try:
        workflow = build_workflow(preset, params)
    except ValueError as exc:
        raise Error("invalid_input", 422, message=str(exc)) from exc
    started = time.perf_counter()
    try:
        submit = client.submit(workflow)
    except ComfyUIError as exc:
        raise _raise_comfy(exc) from exc
    submit_ms = round((time.perf_counter() - started) * 1000, 1)
    prompt_id = str(submit["prompt_id"])
    job_id = "imggen_" + uuid.uuid4().hex
    now = time.time()
    stamp = now_iso()
    result_doc = {
        "params": params,
        "submit_ms": submit_ms,
        "comfy_prompt_id": prompt_id,
        "comfy_number": submit.get("number"),
    }
    db.execute(
        f"INSERT INTO image_job({_job_columns()}) VALUES({','.join('?' * 31)})",
        (
            job_id,
            "submitted",
            str(params["preset"]),
            str(params["workflow"]),
            prompt_id,
            params["checkpoint"],
            params["lora_name"],
            params["lora_weight"],
            params["prompt"],
            params["negative_prompt"],
            params["width"],
            params["height"],
            params["steps"],
            params["cfg"],
            params["sampler"],
            params["scheduler"],
            params["seed"],
            params["batch_size"],
            dumps(params["upscale"]),
            dumps(params["postprocess"]),
            dumps(body.model_dump(mode="json")),
            dumps(workflow),
            dumps(result_doc),
            "[]",
            None,
            now,
            user.agent,
            stamp,
            stamp,
            None,
            None,
        ),
    )
    row = _fetch_job(db, job_id)
    assert row is not None
    return serialize_job(row), 202


def _history_entry(history: dict[str, Any], prompt_id: str) -> dict[str, Any] | None:
    entry = history.get(prompt_id)
    return entry if isinstance(entry, dict) else None


def _extract_output_images(entry: dict[str, Any]) -> list[dict[str, Any]]:
    outputs = entry.get("outputs")
    if not isinstance(outputs, dict):
        return []
    images: list[dict[str, Any]] = []
    for node_id in sorted(outputs):
        node_out = outputs[node_id]
        if not isinstance(node_out, dict):
            continue
        items = node_out.get("images")
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and item.get("filename"):
                images.append(
                    {
                        "filename": str(item["filename"]),
                        "subfolder": str(item.get("subfolder") or ""),
                        "type": str(item.get("type") or "output"),
                        "node_id": str(node_id),
                    }
                )
    return images


def _history_error(entry: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    status = entry.get("status")
    status_info = status if isinstance(status, dict) else {}
    status_str = str(status_info.get("status_str") or "").lower()
    messages = status_info.get("messages") if isinstance(status_info.get("messages"), list) else []
    errors: list[dict[str, Any]] = []
    for item in messages:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        event_name, payload = item[0], item[1]
        if event_name in ("execution_error", "execution_interrupted") and isinstance(payload, dict):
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
        message = (
            errors[0]["message"]
            if errors
            else f"ComfyUI job failed (status={status_str or 'error'})"
        )
        details: dict[str, Any] = {
            "status": status_str or "error",
            "errors": errors[:5],
        }
        if errors:
            details["node_id"] = errors[0].get("node_id")
            details["node_type"] = errors[0].get("node_type")
        return message, details
    return None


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
    if data.startswith(b"BM"):
        return "image/bmp", ".bmp", None
    lower = filename.lower()
    for suffix, content_type in _IMAGE_SUFFIX_TYPES.items():
        if lower.endswith(suffix):
            return content_type, suffix, None
    return "application/octet-stream", ".bin", None


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    index = 2
    length = len(data)
    sof_markers = {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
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


def _store_artifacts(
    db,
    data_root: Path,
    *,
    job: dict[str, Any],
    params: dict[str, Any],
    downloaded: list[dict[str, Any]],
    duration_ms: float,
    user_agent: str | None,
    stamp: str,
) -> list[dict[str, Any]]:
    stored: list[dict[str, Any]] = []
    job_id = str(job["id"])
    for index, item in enumerate(downloaded):
        data: bytes = item["data"]
        original_name = str(item["filename"])
        content_type, suffix, dimensions = _sniff_image(data, original_name)
        asset_id = "img_" + uuid.uuid4().hex
        relative = f"library/images/comfyui/{asset_id}{suffix}"
        _write_under_root(data_root, relative, data)
        sha256 = hashlib.sha256(data).hexdigest()
        requested_width = int(job.get("width") or params.get("width") or 0)
        requested_height = int(job.get("height") or params.get("height") or 0)
        actual_width, actual_height = dimensions if dimensions else (
            requested_width,
            requested_height,
        )
        filename = (
            original_name
            if original_name and "/" not in original_name and "\\" not in original_name
            else f"{asset_id}{suffix}"
        )
        metadata = {
            "source": "comfyui",
            "workflow": job.get("workflow_name"),
            "preset": job.get("preset"),
            "job_id": job_id,
            "comfy_prompt_id": job.get("comfy_prompt_id"),
            "comfy_output": {
                "filename": original_name,
                "subfolder": item.get("subfolder") or "",
                "type": item.get("type") or "output",
                "node_id": item.get("node_id"),
            },
            "model": job.get("checkpoint"),
            "checkpoint": job.get("checkpoint"),
            "lora_name": job.get("lora_name"),
            "lora_weight": job.get("lora_weight"),
            "prompt": job.get("positive_prompt"),
            "negative_prompt": job.get("negative_prompt"),
            "width": requested_width,
            "height": requested_height,
            "steps": job.get("steps"),
            "cfg": job.get("cfg"),
            "sampler": job.get("sampler"),
            "scheduler": job.get("scheduler"),
            "seed": job.get("seed"),
            "batch_size": job.get("batch_size"),
            "upscale": params.get("upscale"),
            "postprocess": params.get("postprocess"),
            "duration_ms": duration_ms,
            "index": index,
        }
        db.execute(
            "INSERT INTO library_asset(id,kind,filename,content_type,size_bytes,sha256,path,"
            "source,license_status,episode_id,series_id,tags_json,metadata_json,notes,status,"
            "version,created_by,updated_by,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                asset_id,
                "image",
                filename,
                content_type,
                len(data),
                sha256,
                relative,
                "comfyui",
                "unverified",
                None,
                None,
                dumps(["comfyui", job.get("preset")]),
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
        content_url = f"/api/v1/library/assets/{asset_id}/content"
        stored.append(
            {
                "index": index,
                "filename": filename,
                "comfy_filename": original_name,
                "subfolder": item.get("subfolder") or "",
                "type": item.get("type") or "output",
                "node_id": item.get("node_id"),
                "asset_id": asset_id,
                "artifact_id": asset_id,
                "content_url": content_url,
                "thumb_url": f"/api/v1/library/assets/{asset_id}/thumb",
                "content_type": content_type,
                "size_bytes": len(data),
                "sha256": sha256,
                "width": actual_width,
                "height": actual_height,
                "path": relative,
            }
        )
    return stored


def get_job(request: Request, job_id: str) -> dict[str, Any]:
    """Return a job, polling ComfyUI when it is not terminal yet."""

    db_state = request.app.state
    with db_state.db.connect() as db:
        row = _fetch_job(db, job_id)
    if row is None:
        raise Error("not_found", 404, resource="image_job", id=job_id)
    if row["status"] in TERMINAL_STATUSES:
        return serialize_job(row)

    data_root = Path(request.app.state.settings.data_root)
    with comfy_client_for(request) as client:
        config: ComfyUIConfig = client.config
        prompt_id = str(row.get("comfy_prompt_id") or "")
        try:
            history = client.history(prompt_id)
        except ComfyUIError as exc:
            raise _raise_comfy(exc, job_id=job_id) from exc
        entry = _history_entry(history, prompt_id)
        now = time.time()
        raw_submitted = row.get("submitted_ts")
        submitted_ts = float(raw_submitted) if raw_submitted is not None else now
        elapsed_ms = round((now - submitted_ts) * 1000, 1)

        if entry is None:
            if now - submitted_ts > config.poll_timeout:
                error = {
                    "code": "comfyui_timeout",
                    "message": (
                        f"ComfyUI job did not finish within {config.poll_timeout:g}s"
                    ),
                    "details": {
                        "job_id": job_id,
                        "comfy_prompt_id": prompt_id,
                        "poll_timeout": config.poll_timeout,
                        "elapsed_ms": elapsed_ms,
                    },
                }
                stamp = now_iso()
                with db_state.db.write() as db:
                    current = _fetch_job(db, job_id)
                    if current is not None and current["status"] not in TERMINAL_STATUSES:
                        db.execute(
                            "UPDATE image_job SET status='failed', error_json=?, finished_at=?, "
                            "updated_at=?, duration_ms=? WHERE id=?",
                            (dumps(error), stamp, stamp, elapsed_ms, job_id),
                        )
                        current = _fetch_job(db, job_id)
                client.cancel(prompt_id)
                assert current is not None
                return serialize_job(current)
            if row["status"] == "submitted":
                stamp = now_iso()
                with db_state.db.write() as db:
                    db.execute(
                        "UPDATE image_job SET status='running', updated_at=? WHERE id=? AND status='submitted'",
                        (stamp, job_id),
                    )
                    current = _fetch_job(db, job_id)
                assert current is not None
                row = current
            payload = serialize_job(row)
            payload["elapsed_ms"] = elapsed_ms
            return payload

        failure = _history_error(entry)
        if failure is not None:
            message, details = failure
            error = {
                "code": "comfyui_workflow_error",
                "message": message,
                "details": details,
            }
            stamp = now_iso()
            with db_state.db.write() as db:
                current = _fetch_job(db, job_id)
                if current is not None and current["status"] not in TERMINAL_STATUSES:
                    db.execute(
                        "UPDATE image_job SET status='failed', error_json=?, finished_at=?, "
                        "updated_at=?, duration_ms=? WHERE id=?",
                        (dumps(error), stamp, stamp, elapsed_ms, job_id),
                    )
                    current = _fetch_job(db, job_id)
            assert current is not None
            return serialize_job(current)

        outputs = _extract_output_images(entry)
        if outputs:
            downloaded: list[dict[str, Any]] = []
            try:
                for item in outputs[: config.max_images]:
                    data = client.view_image(
                        item["filename"],
                        subfolder=item.get("subfolder") or "",
                        folder_type=item.get("type") or "output",
                    )
                    downloaded.append({**item, "data": data})
            except ComfyUIError as exc:
                raise _raise_comfy(exc, job_id=job_id) from exc
            result_payload = loads(row.get("result_json"), {})
            if not isinstance(result_payload, dict):
                result_payload = {}
            params = (
                result_payload.get("params")
                if isinstance(result_payload.get("params"), dict)
                else {}
            )
            stamp = now_iso()
            with db_state.db.write() as db:
                current = _fetch_job(db, job_id)
                if current is not None and current["status"] in TERMINAL_STATUSES:
                    return serialize_job(current)
                assert current is not None
                stored = _store_artifacts(
                    db,
                    data_root,
                    job=current,
                    params=params,
                    downloaded=downloaded,
                    duration_ms=elapsed_ms,
                    user_agent=current.get("created_by"),
                    stamp=stamp,
                )
                result_payload.update(
                    {
                        "params": params,
                        "outputs": [
                            {
                                "filename": item["filename"],
                                "subfolder": item.get("subfolder") or "",
                                "type": item.get("type") or "output",
                                "node_id": item.get("node_id"),
                            }
                            for item in outputs
                        ],
                        "image_count": len(stored),
                        "duration_ms": elapsed_ms,
                    }
                )
                db.execute(
                    "UPDATE image_job SET status='completed', images_json=?, result_json=?, "
                    "finished_at=?, updated_at=?, duration_ms=? WHERE id=?",
                    (
                        dumps(stored),
                        dumps(result_payload),
                        stamp,
                        stamp,
                        elapsed_ms,
                        job_id,
                    ),
                )
                current = _fetch_job(db, job_id)
            assert current is not None
            return serialize_job(current)

        status_info = entry.get("status")
        completed = (
            bool(status_info.get("completed"))
            if isinstance(status_info, dict) and "completed" in status_info
            else True
        )
        if completed:
            error = {
                "code": "comfyui_no_output",
                "message": "ComfyUI prompt completed without image outputs",
                "details": {
                    "job_id": job_id,
                    "comfy_prompt_id": prompt_id,
                    "outputs": entry.get("outputs"),
                },
            }
            stamp = now_iso()
            with db_state.db.write() as db:
                current = _fetch_job(db, job_id)
                if current is not None and current["status"] not in TERMINAL_STATUSES:
                    db.execute(
                        "UPDATE image_job SET status='failed', error_json=?, finished_at=?, "
                        "updated_at=?, duration_ms=? WHERE id=?",
                        (dumps(error), stamp, stamp, elapsed_ms, job_id),
                    )
                    current = _fetch_job(db, job_id)
            assert current is not None
            return serialize_job(current)

        payload = serialize_job(row)
        payload["elapsed_ms"] = elapsed_ms
        return payload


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
    query = "SELECT * FROM image_job"
    params: list[Any] = []
    if status is not None:
        query += " WHERE status=?"
        params.append(status)
    query += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit)
    with request.app.state.db.connect() as db:
        rows = db.execute(query, params).fetchall()
    jobs = [serialize_job(row) for row in rows]
    return {"count": len(jobs), "jobs": jobs}


def comfyui_status(request: Request) -> dict[str, Any]:
    with comfy_client_for(request) as client:
        return status_payload(client, client.config)


def presets_payload(request: Request) -> dict[str, Any]:
    data_root = Path(request.app.state.settings.data_root)
    presets = list_presets(data_root)
    return {"count": len(presets), "presets": presets}


__all__ = [
    "DEFAULT_PRESET_ID",
    "JOB_STATUSES",
    "TERMINAL_STATUSES",
    "comfy_client_for",
    "comfyui_status",
    "ensure_ready",
    "generate_image",
    "get_job",
    "list_history",
    "presets_payload",
    "resolve_params",
    "serialize_job",
]
