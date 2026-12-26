"""ComfyUI client extensions and status probing for SingularityV3 video.

Builds on ``app.image_api.comfyui.ComfyUIClient`` (loopback URL policy, error
mapping, ``/prompt``, ``/history/{id}``, ``/view``, safe cancel) and adds:

* ``GET /progress`` (best-effort; some ComfyUI builds expose it, others do not)
  plus ``GET /queue`` position parsing;
* multipart ``POST /upload/image`` for the TimelineDirector reference image;
* MiniMaxH3 TimelineDirector / SingularityV3 node and model discovery;
* a status payload with GPU VRAM (from ``/system_stats``) and the submit-only
  GPU lease policy.
"""

from __future__ import annotations

import os
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from ..image_api.comfyui import (
    ComfyUIClient,
    ComfyUIConfig,
    ComfyUIError,
    ComfyUITimeout,
    ComfyUIUnavailable,
    ComfyUIUpstreamError,
    ComfyUIWorkflowError,
)
from .template import BUILTIN_TEMPLATE, DEFAULT_TEMPLATE_ID

REQUIRED_NODES: dict[str, str] = {
    "unet_loader": "UNETLoader",
    "clip_loader": "CLIPLoader",
    "vae_loader": "VAELoader",
    "basic_scheduler": "BasicScheduler",
    "timeline_planner": "MiniMaxH3TimelinePlanner",
    "sampler_select": "KSamplerSelect",
    "finite_segment_sampler": "MiniMaxH3FiniteSegmentVideoSampler",
    "save_video": "SaveVideo",
}
WORKFLOW_NODE_COUNT = 9  # 2 VAELoader nodes + 7 other class types

DEFAULT_POLL_TIMEOUT = 7200.0
DEFAULT_VRAM_MB = 66092
DEFAULT_LEASE_TTL_SEC = 3600
DEFAULT_MIN_FREE_VRAM_MB = 66092


def _env_float(name: str, default: float, *, minimum: float = 0.1) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value != value or value in (float("inf"), float("-inf")) or value < minimum:
        return default
    return value


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


@dataclass(frozen=True)
class VideoRuntimeConfig:
    poll_timeout: float = DEFAULT_POLL_TIMEOUT
    vram_mb: int = DEFAULT_VRAM_MB
    gpu_index: int | None = None
    lease_ttl_sec: int = DEFAULT_LEASE_TTL_SEC
    min_free_vram_mb: int = DEFAULT_MIN_FREE_VRAM_MB


def load_video_config() -> VideoRuntimeConfig:
    """Build video generation tuning from ``TELA_COMFYUI_VIDEO_*`` env vars."""

    poll_timeout = _env_float(
        "TELA_COMFYUI_VIDEO_POLL_TIMEOUT",
        _env_float("TELA_COMFYUI_POLL_TIMEOUT", DEFAULT_POLL_TIMEOUT, minimum=1.0),
        minimum=1.0,
    )
    gpu_index_raw = (os.getenv("TELA_COMFYUI_VIDEO_GPU_INDEX") or "").strip()
    gpu_index: int | None = None
    if gpu_index_raw:
        try:
            parsed = int(gpu_index_raw)
        except ValueError:
            parsed = -1
        if parsed >= 0:
            gpu_index = parsed
    return VideoRuntimeConfig(
        poll_timeout=poll_timeout,
        vram_mb=_env_int("TELA_COMFYUI_VIDEO_VRAM_MB", DEFAULT_VRAM_MB, minimum=1),
        gpu_index=gpu_index,
        lease_ttl_sec=_env_int(
            "TELA_COMFYUI_VIDEO_LEASE_TTL_SEC", DEFAULT_LEASE_TTL_SEC, minimum=1
        ),
        min_free_vram_mb=_env_int(
            "TELA_COMFYUI_VIDEO_MIN_FREE_VRAM_MB", DEFAULT_MIN_FREE_VRAM_MB, minimum=0
        ),
    )


def _iso_now(now: float | None = None) -> str:
    stamp = time.time() if now is None else now
    return datetime.fromtimestamp(stamp, UTC).isoformat()


def _norm_name(value: str | None) -> str:
    return str(value or "").strip().replace("\\", "/").lower()


def _combo_values(object_info: Mapping[str, Any], node_type: str, field: str) -> list[str]:
    node = object_info.get(node_type)
    if not isinstance(node, Mapping):
        return []
    inputs = node.get("input")
    if not isinstance(inputs, Mapping):
        return []
    spec = None
    for section in ("required", "optional"):
        group = inputs.get(section)
        if isinstance(group, Mapping) and field in group:
            spec = group.get(field)
            break
    if spec is None:
        return []
    if isinstance(spec, (list, tuple)) and spec:
        first = spec[0]
        if (
            isinstance(first, str)
            and first == "COMBO"
            and len(spec) > 1
            and isinstance(spec[1], Mapping)
        ):
            options = spec[1].get("options")
            if isinstance(options, (list, tuple)):
                return [str(item) for item in options if isinstance(item, (str, int, float))]
        if isinstance(first, (list, tuple)):
            return [str(item) for item in first if isinstance(item, (str, int, float))]
        if isinstance(first, str):
            return [first]
    if isinstance(spec, str):
        return [spec]
    return []


def _contains_model(values: list[str], wanted: str | None) -> bool:
    if not wanted:
        return False
    target = _norm_name(wanted)
    return any(_norm_name(item) == target for item in values)


def parse_video_resources(
    object_info: Mapping[str, Any] | None,
    defaults: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract node availability + model lists needed by the video workflow."""

    info: Mapping[str, Any] = object_info if isinstance(object_info, Mapping) else {}
    default_values = dict(BUILTIN_TEMPLATE["defaults"])
    if isinstance(defaults, Mapping):
        default_values.update(defaults)
    nodes = {key: (node_type in info) for key, node_type in REQUIRED_NODES.items()}
    unets = sorted(set(_combo_values(info, "UNETLoader", "unet_name")))
    clips = sorted(set(_combo_values(info, "CLIPLoader", "clip_name")))
    vaes = sorted(set(_combo_values(info, "VAELoader", "vae_name")))
    upscalers = sorted(
        set(
            _combo_values(info, "UpscaleModelLoader", "model_name")
            + _combo_values(info, "LatentUpscaleModelLoader", "model_name")
            + _combo_values(info, "LatentUpscaleLoader", "model_name")
        )
    )
    model_lists = {
        "unets": unets,
        "clips": clips,
        "vaes": vaes,
        "upscalers": upscalers,
    }
    model_checks = {
        "unet": {
            "name": default_values.get("unet_name"),
            "available": _contains_model(unets, default_values.get("unet_name")),
        },
        "clip": {
            "name": default_values.get("clip_name"),
            "available": _contains_model(clips, default_values.get("clip_name")),
        },
        "video_vae": {
            "name": default_values.get("video_vae"),
            "available": _contains_model(vaes, default_values.get("video_vae")),
        },
        "audio_vae": {
            "name": default_values.get("audio_vae"),
            "available": _contains_model(vaes, default_values.get("audio_vae")),
        },
        "second_pass_model": {
            "name": default_values.get("second_pass_model"),
            # Latent upscale nodes are optional in discovery: only flag missing
            # when the install exposes a list that does not include the model.
            "available": True
            if not upscalers
            else _contains_model(upscalers, default_values.get("second_pass_model")),
        },
    }
    missing_models = [
        {"key": key, "name": entry["name"]}
        for key, entry in model_checks.items()
        if not entry["available"]
    ]
    missing_nodes = [key for key, present in nodes.items() if not present]
    return {
        "nodes": nodes,
        "node_count": WORKFLOW_NODE_COUNT,
        "models": {**model_lists, "defaults": model_checks, "missing_defaults": missing_models},
        "missing_nodes": missing_nodes,
    }


def _vram_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")) or number < 0:
        return None
    return number


def _device_reports_bytes(raw: Mapping[str, Any]) -> bool:
    """Decide one VRAM unit for the whole device from its total counter.

    Real ComfyUI ``/system_stats`` reports bytes; test fixtures / some builds
    report MiB (totals below ~200k).  Decide from the device total and apply
    the same unit to free memory so a small byte free counter (e.g. 512 KiB)
    is never mistaken for MiB.
    """

    for key in ("vram_total", "torch_vram_total"):
        total = _vram_number(raw.get(key))
        if total is not None and total > 0:
            return total > 1_000_000
    for key in ("vram_free", "torch_vram_free"):
        free = _vram_number(raw.get(key))
        if free is not None and free > 0:
            return free > 1_000_000
    # No usable counter: follow the ComfyUI API contract (bytes).
    return True


def _vram_to_mb(value: Any, *, bytes_unit: bool) -> int | None:
    number = _vram_number(value)
    if number is None:
        return None
    if bytes_unit:
        number = number / (1024 * 1024)
    return round(number)


def _gpu_payload(system: Mapping[str, Any], gpu_index: int | None = None) -> dict[str, Any]:
    devices = system.get("devices") if isinstance(system.get("devices"), list) else []
    normalized: list[dict[str, Any]] = []
    for raw in devices:
        if not isinstance(raw, Mapping):
            continue
        bytes_unit = _device_reports_bytes(raw)
        total = _vram_to_mb(raw.get("vram_total"), bytes_unit=bytes_unit)
        if total is None:
            total = _vram_to_mb(raw.get("torch_vram_total"), bytes_unit=bytes_unit)
        free = _vram_to_mb(raw.get("vram_free"), bytes_unit=bytes_unit)
        if free is None:
            free = _vram_to_mb(raw.get("torch_vram_free"), bytes_unit=bytes_unit)
        normalized.append(
            {
                "name": raw.get("name"),
                "type": raw.get("type"),
                "index": raw.get("index"),
                "vram_total_mb": total,
                "vram_free_mb": free,
            }
        )
    selected: dict[str, Any] = {}
    if normalized:
        if gpu_index is not None:
            for item in normalized:
                if item.get("index") == gpu_index:
                    selected = item
                    break
            if not selected and 0 <= gpu_index < len(normalized):
                selected = normalized[gpu_index]
        if not selected:
            selected = normalized[0]
    return {
        "devices": normalized,
        "device_count": len(normalized),
        "index": selected.get("index"),
        "name": selected.get("name"),
        "total_vram_mb": selected.get("vram_total_mb"),
        "free_vram_mb": selected.get("vram_free_mb"),
    }


def _system_payload(system: Mapping[str, Any]) -> dict[str, Any]:
    system_info = system.get("system") if isinstance(system.get("system"), Mapping) else {}
    return {
        "os": system_info.get("os"),
        "comfyui_version": system_info.get("comfyui_version"),
        "python_version": system_info.get("python_version"),
        "ram_free": system_info.get("ram_free"),
    }


def status_payload(
    client: ComfyUIClient,
    config: ComfyUIConfig,
    *,
    template: Mapping[str, Any] | None = None,
    video_config: VideoRuntimeConfig | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the ``GET /api/v1/comfyui-video/status`` payload without raising."""

    started = time.monotonic()
    checked_at = _iso_now(now)
    runtime = video_config or load_video_config()
    templates_source = template or BUILTIN_TEMPLATE
    defaults = (
        templates_source.get("defaults")
        if isinstance(templates_source.get("defaults"), Mapping)
        else BUILTIN_TEMPLATE["defaults"]
    )
    result: dict[str, Any] = {
        "available": False,
        "ok": False,
        "base_url": config.base_url,
        "checked_at": checked_at,
        "latency_ms": None,
        "server": None,
        "system": None,
        "gpu": {
            "devices": [],
            "device_count": 0,
            "name": None,
            "total_vram_mb": None,
            "free_vram_mb": None,
        },
        "resources": parse_video_resources({}, defaults),
        "template": templates_source.get("id") or DEFAULT_TEMPLATE_ID,
        "defaults": dict(defaults),
        "resolutions": templates_source.get("resolutions") or [],
        "models": templates_source.get("models") or [],
        "lease_policy": {
            "strategy": "submit_only",
            "auto_start_comfyui": False,
            "auto_stop_comfyui": False,
            "job_type": "comfyui_video",
            "vram_mb": runtime.vram_mb,
            "gpu_index": runtime.gpu_index,
            "lease_ttl_sec": runtime.lease_ttl_sec,
            "min_free_vram_mb": runtime.min_free_vram_mb,
            "notes": [
                "GPU lease is acquired only when a job is submitted and released on completion/failure/cancel.",
                "ComfyUI is never started or stopped by Tela; run it on 127.0.0.1:8188 separately and stop it when idle.",
                "Status polling never touches the GPU.",
            ],
        },
        "warnings": [],
        "error": None,
    }
    try:
        system = client.system_stats(timeout=config.status_timeout)
        result["system"] = _system_payload(system)
        result["gpu"] = _gpu_payload(system, runtime.gpu_index)
        result["server"] = {
            "comfyui_version": result["system"]["comfyui_version"],
            "python_version": result["system"]["python_version"],
            "device_count": result["gpu"]["device_count"],
        }
        result["available"] = True
        result["ok"] = True
    except ComfyUIError as exc:
        result["error"] = exc.to_dict()
        result["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        return result

    try:
        info = client.object_info(timeout=config.status_timeout)
        resources = parse_video_resources(info, defaults)
        result["resources"] = resources
        if resources["missing_nodes"]:
            result["warnings"].append(
                {
                    "code": "missing_nodes",
                    "message": "missing ComfyUI nodes: " + ", ".join(resources["missing_nodes"]),
                }
            )
        missing_models = resources["models"]["missing_defaults"]
        if missing_models:
            result["warnings"].append(
                {
                    "code": "missing_models",
                    "message": "missing default models: "
                    + ", ".join(str(item.get("key")) for item in missing_models),
                }
            )
    except ComfyUIError as exc:
        result["warnings"].append(
            {"code": exc.code, "message": f"object_info failed: {exc.message}"}
        )
    result["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    return result


class VideoComfyClient(ComfyUIClient):
    """ComfyUI client with reference-image upload and progress helpers."""

    def free_memory(
        self,
        *,
        unload_models: bool = True,
        free_memory: bool = True,
        timeout: float | None = None,
    ) -> bool:
        """Ask ComfyUI to unload models / free cached VRAM (``POST /free``)."""

        try:
            response = self._request(
                "POST",
                "/free",
                json_body={
                    "unload_models": bool(unload_models),
                    "free_memory": bool(free_memory),
                },
                timeout=timeout if timeout is not None else self.config.request_timeout,
            )
        except ComfyUIError:
            return False
        return 200 <= response.status_code < 300

    def submit_for_job(self, workflow: Mapping[str, Any], *, client_id: str) -> dict[str, Any]:
        """Submit with a per-job ``client_id`` so an ambiguous transport outcome
        (timeout/connection drop after the server accepted ``POST /prompt``) can
        be reconciled against ``/queue`` and ``/history`` later."""

        response = self._request(
            "POST",
            "/prompt",
            json_body={"prompt": workflow, "client_id": client_id},
            timeout=self.config.request_timeout,
        )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            message = (
                str(payload.get("error"))
                if isinstance(payload, Mapping) and payload.get("error")
                else f"ComfyUI /prompt rejected the workflow (HTTP {response.status_code})"
            )
            details: dict[str, Any] = {"path": "/prompt", "status": response.status_code}
            if isinstance(payload, Mapping):
                if payload.get("node_errors"):
                    details["node_errors"] = payload.get("node_errors")
                if payload.get("error"):
                    details["error"] = payload.get("error")
            raise ComfyUIWorkflowError(message, details=details)
        if not isinstance(payload, dict):
            raise ComfyUIUpstreamError(
                "ComfyUI /prompt returned an unexpected response",
                details={"path": "/prompt", "status": response.status_code},
            )
        node_errors = payload.get("node_errors")
        if node_errors:
            error = payload.get("error")
            message = (
                str(error.get("message") or error.get("type"))
                if isinstance(error, Mapping)
                else str(error or "ComfyUI reported workflow node errors")
            )
            raise ComfyUIWorkflowError(message, details={"node_errors": node_errors})
        prompt_id = payload.get("prompt_id")
        if not prompt_id:
            raise ComfyUIWorkflowError(
                "ComfyUI /prompt did not return prompt_id",
                details={"response": payload},
            )
        return payload

    def find_prompt_by_client_id(
        self,
        client_id: str,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        """Find a prompt submitted with *client_id* in ``/queue`` or ``/history``."""

        def _matches(extra: Any, prompt_obj: Any) -> bool:
            if isinstance(extra, Mapping) and str(extra.get("client_id") or "") == client_id:
                return True
            return (
                isinstance(prompt_obj, Mapping)
                and str(prompt_obj.get("client_id") or "") == client_id
            )

        # Strict queue probe: the inherited queue() helper silently maps HTTP
        # errors/invalid JSON to {}, which would make a still-running prompt
        # look absent and wrongly release its lease during reconciliation.
        queue_response = self._request(
            "GET",
            "/queue",
            timeout=timeout if timeout is not None else self.config.request_timeout,
        )
        if queue_response.status_code != 200:
            raise ComfyUIUpstreamError(
                f"ComfyUI /queue returned HTTP {queue_response.status_code}",
                details={"path": "/queue", "status": queue_response.status_code},
            )
        queue = self._json(queue_response, path="/queue")
        for key in ("queue_running", "queue_pending"):
            items = queue.get(key) if isinstance(queue, Mapping) else None
            if not isinstance(items, list):
                continue
            for item in items:
                prompt_id = None
                extra = None
                prompt_obj = None
                if isinstance(item, (list, tuple)) and len(item) > 1:
                    prompt_id = str(item[1])
                    prompt_obj = item[2] if len(item) > 2 else None
                    extra = item[3] if len(item) > 3 else None
                elif isinstance(item, Mapping):
                    prompt_id = item.get("prompt_id") or item.get("id")
                    extra = item.get("extra_data") or item
                    prompt_obj = item.get("prompt")
                if prompt_id and _matches(extra, prompt_obj):
                    return {"prompt_id": str(prompt_id), "location": key}

        response = self._request(
            "GET",
            "/history",
            params={"max_items": 500},
            timeout=timeout if timeout is not None else self.config.request_timeout,
        )
        if response.status_code != 200:
            raise ComfyUIUpstreamError(
                f"ComfyUI /history returned HTTP {response.status_code}",
                details={"path": "/history", "status": response.status_code},
            )
        payload = self._json(response, path="/history")
        if not isinstance(payload, Mapping):
            return None
        for prompt_id, entry in payload.items():
            if not isinstance(entry, Mapping):
                continue
            prompt_info = entry.get("prompt")
            prompt_obj = None
            extra = None
            if isinstance(prompt_info, (list, tuple)):
                prompt_obj = prompt_info[2] if len(prompt_info) > 2 else None
                extra = prompt_info[3] if len(prompt_info) > 3 else None
            elif isinstance(prompt_info, Mapping):
                prompt_obj = prompt_info
            if extra is None:
                extra = entry.get("extra_data") or entry
            if _matches(extra, prompt_obj):
                return {"prompt_id": str(prompt_id), "location": "history"}
        return None

    def upload_image(
        self,
        filename: str,
        data: bytes,
        *,
        subfolder: str = "minimax_h3_timeline_director",
        content_type: str = "application/octet-stream",
        overwrite: bool = True,
    ) -> dict[str, Any]:
        """Upload a file into ComfyUI's input dir and return its relative name."""

        safe_name = urllib.parse.unquote(str(filename).split("/")[-1].split("\\")[-1])
        try:
            response = self._client.post(
                "/upload/image",
                data={
                    "subfolder": subfolder,
                    "overwrite": "true" if overwrite else "false",
                    "type": "input",
                },
                files={"image": (safe_name, data, content_type)},
                timeout=self.config.download_timeout,
            )
        except httpx.TimeoutException as exc:
            raise ComfyUITimeout(f"ComfyUI /upload/image timed out: {exc}") from exc
        except (httpx.HTTPError, OSError) as exc:
            raise ComfyUIUnavailable(
                f"ComfyUI unreachable at {self.config.base_url}: {exc}"
            ) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            raise ComfyUIUpstreamError(
                f"ComfyUI /upload/image failed (HTTP {response.status_code})",
                details={"path": "/upload/image", "status": response.status_code},
            )
        if not isinstance(payload, dict) or not payload.get("name"):
            raise ComfyUIUpstreamError(
                "ComfyUI /upload/image returned an unexpected response",
                details={"path": "/upload/image"},
            )
        name = str(payload["name"])
        sub = str(payload.get("subfolder") or subfolder or "").strip("/\\")
        load_name = f"{sub}/{name}" if sub else name
        return {
            "name": name,
            "subfolder": sub,
            "type": payload.get("type") or "input",
            "load_name": load_name,
        }

    def progress(self, prompt_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        """Best-effort ``GET /progress`` read (returns ``{}`` when unsupported)."""

        try:
            response = self._request(
                "GET",
                "/progress",
                params={"prompt_id": prompt_id},
                timeout=timeout if timeout is not None else 5.0,
            )
        except ComfyUIError:
            return {}
        if response.status_code != 200:
            return {}
        try:
            payload = response.json()
        except ValueError:
            return {}
        if not isinstance(payload, Mapping):
            return {}
        data = payload.get("progress") if isinstance(payload.get("progress"), Mapping) else payload
        if not isinstance(data, Mapping):
            return {}
        reported_prompt = data.get("prompt_id") or payload.get("prompt_id")
        if reported_prompt and str(reported_prompt) != str(prompt_id):
            return {}

        value: float | None = None
        maximum: float | None = None
        for key in ("value", "step", "current"):
            raw = data.get(key)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                value = float(raw)
                break
        for key in ("max", "total", "steps"):
            raw = data.get(key)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                maximum = float(raw)
                break
        percent: float | None = None
        if value is not None and maximum is not None and maximum > 0:
            percent = round(max(0.0, min(100.0, value / maximum * 100.0)), 1)
        else:
            raw_percent = data.get("percent")
            if isinstance(raw_percent, (int, float)) and not isinstance(raw_percent, bool):
                percent = round(max(0.0, min(100.0, float(raw_percent))), 1)
        node = data.get("node") or data.get("node_id")
        return {
            "available": True,
            "prompt_id": prompt_id,
            "value": value,
            "max": maximum,
            "percent": percent,
            "node": str(node) if node not in (None, "") else None,
        }

    def queue_status(
        self,
        prompt_id: str,
        *,
        timeout: float | None = None,
        strict: bool = False,
    ) -> dict[str, Any]:
        """Return whether *prompt_id* is pending/running in ``GET /queue``.

        With ``strict=True`` transport/HTTP/JSON failures raise a structured
        ``ComfyUIError`` instead of degrading to ``state=unknown`` so
        reconciliation can tell "queue probe failed" from "prompt absent".
        """

        if strict:
            response = self._request(
                "GET",
                "/queue",
                timeout=timeout if timeout is not None else self.config.request_timeout,
            )
            if response.status_code != 200:
                raise ComfyUIUpstreamError(
                    f"ComfyUI /queue returned HTTP {response.status_code}",
                    details={"path": "/queue", "status": response.status_code},
                )
            payload = self._json(response, path="/queue")
            if not isinstance(payload, Mapping):
                raise ComfyUIUpstreamError(
                    "ComfyUI /queue returned an unexpected response",
                    details={"path": "/queue"},
                )
        else:
            try:
                if timeout is not None:
                    response = self._request("GET", "/queue", timeout=timeout)
                    if response.status_code != 200:
                        return {}
                    payload = response.json()
                else:
                    payload = self.queue()
            except (ComfyUIError, ValueError):
                return {}
            if not isinstance(payload, Mapping):
                return {}
        running = _queue_ids(payload, "queue_running")
        pending = _queue_ids(payload, "queue_pending")
        if prompt_id in running:
            return {
                "state": "running",
                "position": running.index(prompt_id),
                "queue_length": len(running) + len(pending),
            }
        if prompt_id in pending:
            return {
                "state": "pending",
                "position": len(running) + pending.index(prompt_id),
                "queue_length": len(running) + len(pending),
            }
        return {"state": "unknown", "position": None, "queue_length": len(running) + len(pending)}


def _queue_ids(queue_payload: Mapping[str, Any], key: str) -> list[str]:
    items = queue_payload.get(key) if isinstance(queue_payload, Mapping) else None
    if not isinstance(items, list):
        return []
    ids: list[str] = []
    for item in items:
        if isinstance(item, (list, tuple)) and len(item) > 1:
            ids.append(str(item[1]))
        elif isinstance(item, Mapping):
            prompt_id = item.get("prompt_id") or item.get("id")
            if prompt_id:
                ids.append(str(prompt_id))
    return ids


def check_free_vram(
    system: Mapping[str, Any],
    required_mb: int,
    *,
    gpu_index: int | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Check ``/system_stats`` free VRAM when the server reports it."""

    gpu = _gpu_payload(system, gpu_index)
    if required_mb <= 0:
        return True, gpu
    free_mb = gpu.get("free_vram_mb")
    if free_mb is None:
        # Older builds may omit VRAM counters; do not block submits on that.
        return True, gpu
    return int(free_mb) >= int(required_mb), gpu


__all__ = [
    "DEFAULT_LEASE_TTL_SEC",
    "DEFAULT_MIN_FREE_VRAM_MB",
    "DEFAULT_POLL_TIMEOUT",
    "DEFAULT_VRAM_MB",
    "REQUIRED_NODES",
    "WORKFLOW_NODE_COUNT",
    "VideoComfyClient",
    "VideoRuntimeConfig",
    "check_free_vram",
    "load_video_config",
    "parse_video_resources",
    "status_payload",
]
