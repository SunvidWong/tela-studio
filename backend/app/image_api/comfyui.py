"""Minimal ComfyUI HTTP client and resource discovery for image generation.

The client talks to a local ComfyUI server (default ``http://127.0.0.1:8188``):

* ``GET /system_stats`` — health / device info;
* ``GET /object_info`` — available checkpoints, LoRAs, samplers, schedulers and
  upscale / SeedVR2 models;
* ``POST /prompt`` — submit an API-format workflow;
* ``GET /history/{prompt_id}`` — poll a prompt;
* ``GET /view`` — download a generated image;
* ``POST /queue`` — best-effort cancel of a prompt.

Only loopback ComfyUI URLs are accepted unless ``TELA_COMFYUI_ALLOW_REMOTE=1``
is set (same egress policy as the audio ComfyUI bridge).  Every failure is
mapped to a structured :class:`ComfyUIError` so API routes can return clear
503 / 504 / 502 responses instead of hanging.
"""

from __future__ import annotations

import os
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_BASE_URL = "http://127.0.0.1:8188"
DEFAULT_REQUEST_TIMEOUT = 20.0
# ``/object_info`` can be ~10 MB on installs with 100+ custom nodes and takes
# several seconds on the first request; give discovery a generous budget.
DEFAULT_STATUS_TIMEOUT = 30.0
DEFAULT_DOWNLOAD_TIMEOUT = 120.0
DEFAULT_POLL_TIMEOUT = 1800.0
DEFAULT_CLIENT_ID = "tela-studio"
DEFAULT_MAX_IMAGES = 8
_NODE_TYPES = {
    "layer_color": "LayerColor: Brightness & Contrast",
    "layer_filter": "LayerFilter: AddGrain",
    "seedvr2_dit": "SeedVR2LoadDiTModel",
    "seedvr2_vae": "SeedVR2LoadVAEModel",
    "seedvr2_upscaler": "SeedVR2VideoUpscaler",
    "sage_attention": "PathchSageAttentionKJ",
    "tt_resolution": "TTResolutionSelector",
    "rgthree_seed": "Seed (rgthree)",
}


class ComfyUIError(RuntimeError):
    """Structured ComfyUI failure (transport, timeout or workflow error)."""

    code = "comfyui_error"
    status = 502

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        details: Mapping[str, Any] | None = None,
    ):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        self.details: dict[str, Any] = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class ComfyUIUnavailable(ComfyUIError):
    code = "comfyui_unavailable"
    status = 503


class ComfyUITimeout(ComfyUIError):
    code = "comfyui_timeout"
    status = 504


class ComfyUIWorkflowError(ComfyUIError):
    code = "comfyui_workflow_error"
    status = 502


class ComfyUIUpstreamError(ComfyUIError):
    code = "comfyui_upstream_error"
    status = 502


@dataclass(frozen=True)
class ComfyUIConfig:
    base_url: str = DEFAULT_BASE_URL
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    status_timeout: float = DEFAULT_STATUS_TIMEOUT
    download_timeout: float = DEFAULT_DOWNLOAD_TIMEOUT
    poll_timeout: float = DEFAULT_POLL_TIMEOUT
    client_id: str = DEFAULT_CLIENT_ID
    max_images: int = DEFAULT_MAX_IMAGES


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


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _env_flag(name: str) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def validate_base_url(raw: str | None) -> str:
    """Validate and normalize the ComfyUI base URL (loopback by default)."""

    text = (raw or "").strip()
    if not text:
        raise ComfyUIUnavailable(
            "ComfyUI base URL is empty; set TELA_COMFYUI_BASE_URL",
            code="comfyui_not_configured",
        )
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise ComfyUIUnavailable(
            f"invalid ComfyUI base URL {text!r}: {exc}",
            code="comfyui_invalid_url",
        ) from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ComfyUIUnavailable(
            f"ComfyUI base URL must be http(s) with a host, got {text!r}",
            code="comfyui_invalid_url",
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ComfyUIUnavailable(
            "ComfyUI base URL must not contain credentials, query or fragment",
            code="comfyui_invalid_url",
        )
    host = parts.hostname.lower()
    if host not in LOOPBACK_HOSTS and not _env_flag("TELA_COMFYUI_ALLOW_REMOTE"):
        raise ComfyUIUnavailable(
            f"ComfyUI host {host!r} is not loopback; set TELA_COMFYUI_ALLOW_REMOTE=1 "
            "to allow remote ComfyUI endpoints",
            code="comfyui_egress_blocked",
            status=403,
        )
    normalized = text.rstrip("/")
    return normalized


def load_comfy_config() -> ComfyUIConfig:
    """Build config from TELA_COMFYUI_* environment variables."""

    base_url = os.getenv("TELA_COMFYUI_BASE_URL") or os.getenv("TELA_COMFYUI_URL")
    resolved_url = validate_base_url(base_url if base_url is not None else DEFAULT_BASE_URL)
    return ComfyUIConfig(
        base_url=resolved_url,
        request_timeout=_env_float("TELA_COMFYUI_TIMEOUT", DEFAULT_REQUEST_TIMEOUT),
        status_timeout=_env_float(
            "TELA_COMFYUI_STATUS_TIMEOUT", DEFAULT_STATUS_TIMEOUT
        ),
        download_timeout=_env_float(
            "TELA_COMFYUI_DOWNLOAD_TIMEOUT", DEFAULT_DOWNLOAD_TIMEOUT
        ),
        poll_timeout=_env_float(
            "TELA_COMFYUI_POLL_TIMEOUT",
            _env_float(
                "TELA_COMFYUI_JOB_TIMEOUT",
                DEFAULT_POLL_TIMEOUT,
                minimum=1.0,
            ),
            minimum=1.0,
        ),
        client_id=(os.getenv("TELA_COMFYUI_CLIENT_ID") or DEFAULT_CLIENT_ID).strip()
        or DEFAULT_CLIENT_ID,
        max_images=_env_int("TELA_COMFYUI_MAX_IMAGES", DEFAULT_MAX_IMAGES),
    )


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
        if isinstance(first, str) and first == "COMBO" and len(spec) > 1 and isinstance(
            spec[1], Mapping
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


def parse_object_info(object_info: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract the resource lists the UI needs from ComfyUI ``/object_info``."""

    info: Mapping[str, Any] = object_info if isinstance(object_info, Mapping) else {}
    nodes = {key: (key in info) for key in _NODE_TYPES.values()}
    node_availability = {
        "layer_color": nodes.get(_NODE_TYPES["layer_color"], False),
        "layer_filter": nodes.get(_NODE_TYPES["layer_filter"], False),
        "seedvr2_dit": nodes.get(_NODE_TYPES["seedvr2_dit"], False),
        "seedvr2_vae": nodes.get(_NODE_TYPES["seedvr2_vae"], False),
        "seedvr2_upscaler": nodes.get(_NODE_TYPES["seedvr2_upscaler"], False),
        "sage_attention": nodes.get(_NODE_TYPES["sage_attention"], False),
        "tt_resolution": nodes.get(_NODE_TYPES["tt_resolution"], False),
        "rgthree_seed": nodes.get(_NODE_TYPES["rgthree_seed"], False),
    }
    upscale_models = sorted(
        set(_combo_values(info, "UpscaleModelLoader", "model_name"))
    )
    seedvr2_dit = sorted(
        set(_combo_values(info, _NODE_TYPES["seedvr2_dit"], "model"))
    )
    seedvr2_vae = sorted(
        set(_combo_values(info, _NODE_TYPES["seedvr2_vae"], "model"))
    )
    return {
        "checkpoints": sorted(
            set(_combo_values(info, "CheckpointLoaderSimple", "ckpt_name"))
        ),
        "loras": sorted(
            set(_combo_values(info, "LoraLoaderModelOnly", "lora_name"))
        ),
        "samplers": _combo_values(info, "KSampler", "sampler_name"),
        "schedulers": _combo_values(info, "KSampler", "scheduler"),
        "upscale_models": upscale_models,
        "seedvr2_dit_models": seedvr2_dit,
        "seedvr2_vae_models": seedvr2_vae,
        "nodes": node_availability,
    }


def _queue_prompt_ids(queue_payload: Mapping[str, Any], key: str) -> list[str]:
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


def _error_message(payload: Any, fallback: str) -> str:
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            message = error.get("message") or error.get("type")
            if message:
                return str(message)
        if isinstance(error, str) and error:
            return error
        if payload.get("message"):
            return str(payload.get("message"))
    if isinstance(payload, str) and payload.strip():
        return payload.strip()[:500]
    return fallback


class ComfyUIClient:
    """Synchronous ComfyUI HTTP client (safe to inject an ``httpx`` transport)."""

    def __init__(
        self,
        config: ComfyUIConfig | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.config = config or load_comfy_config()
        self._client = httpx.Client(
            base_url=self.config.base_url,
            timeout=self.config.request_timeout,
            transport=transport,
            trust_env=False,
        )

    def __enter__(self) -> ComfyUIClient:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # pragma: no cover - defensive close
            pass

    def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: float | None = None,
        json_body: Any | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            return self._client.request(
                method,
                path,
                timeout=timeout if timeout is not None else self.config.request_timeout,
                json=json_body,
                params=params,
            )
        except httpx.TimeoutException as exc:
            raise ComfyUITimeout(
                f"ComfyUI {method} {path} timed out: {exc}",
                details={"method": method, "path": path},
            ) from exc
        except httpx.HTTPError as exc:
            raise ComfyUIUnavailable(
                f"ComfyUI unreachable at {self.config.base_url}: {exc}",
                details={"base_url": self.config.base_url, "method": method, "path": path},
            ) from exc
        except OSError as exc:
            raise ComfyUIUnavailable(
                f"ComfyUI unreachable at {self.config.base_url}: {exc}",
                details={"base_url": self.config.base_url, "method": method, "path": path},
            ) from exc

    @staticmethod
    def _json(response: httpx.Response, *, path: str) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise ComfyUIUpstreamError(
                f"ComfyUI {path} returned invalid JSON (HTTP {response.status_code})",
                details={"path": path, "status": response.status_code},
            ) from exc

    def system_stats(self, *, timeout: float | None = None) -> dict[str, Any]:
        response = self._request(
            "GET", "/system_stats", timeout=timeout or self.config.status_timeout
        )
        if response.status_code != 200:
            raise ComfyUIUpstreamError(
                f"ComfyUI /system_stats returned HTTP {response.status_code}",
                details={"path": "/system_stats", "status": response.status_code},
            )
        payload = self._json(response, path="/system_stats")
        if not isinstance(payload, dict):
            raise ComfyUIUpstreamError("/system_stats did not return an object")
        return payload

    def object_info(self, *, timeout: float | None = None) -> dict[str, Any]:
        response = self._request(
            "GET", "/object_info", timeout=timeout or self.config.status_timeout
        )
        if response.status_code != 200:
            raise ComfyUIUpstreamError(
                f"ComfyUI /object_info returned HTTP {response.status_code}",
                details={"path": "/object_info", "status": response.status_code},
            )
        payload = self._json(response, path="/object_info")
        if not isinstance(payload, dict):
            raise ComfyUIUpstreamError("/object_info did not return an object")
        return payload

    def submit(self, workflow: Mapping[str, Any]) -> dict[str, Any]:
        response = self._request(
            "POST",
            "/prompt",
            json_body={"prompt": workflow, "client_id": self.config.client_id},
            timeout=self.config.request_timeout,
        )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            message = _error_message(
                payload, f"ComfyUI /prompt rejected the workflow (HTTP {response.status_code})"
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
            message = _error_message(payload.get("error"), "ComfyUI reported workflow node errors")
            raise ComfyUIWorkflowError(message, details={"node_errors": node_errors})
        prompt_id = payload.get("prompt_id")
        if not prompt_id:
            raise ComfyUIWorkflowError(
                "ComfyUI /prompt did not return prompt_id",
                details={"response": payload},
            )
        return payload

    def history(self, prompt_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        response = self._request(
            "GET",
            f"/history/{urllib.parse.quote(prompt_id, safe='')}",
            timeout=timeout if timeout is not None else self.config.request_timeout,
        )
        if response.status_code == 404:
            return {}
        if response.status_code != 200:
            raise ComfyUIUpstreamError(
                f"ComfyUI /history returned HTTP {response.status_code}",
                details={"path": "/history", "status": response.status_code},
            )
        payload = self._json(response, path="/history")
        return payload if isinstance(payload, dict) else {}

    def queue(self) -> dict[str, Any]:
        response = self._request("GET", "/queue")
        if response.status_code != 200:
            return {}
        try:
            payload = response.json()
        except ValueError:
            return {}
        return payload if isinstance(payload, dict) else {}

    def view_image(
        self,
        filename: str,
        *,
        subfolder: str = "",
        folder_type: str = "output",
    ) -> bytes:
        response = self._request(
            "GET",
            "/view",
            timeout=self.config.download_timeout,
            params={
                "filename": filename,
                "subfolder": subfolder or "",
                "type": folder_type or "output",
            },
        )
        if response.status_code != 200:
            raise ComfyUIUpstreamError(
                f"ComfyUI /view failed for {filename!r} (HTTP {response.status_code})",
                details={
                    "path": "/view",
                    "status": response.status_code,
                    "filename": filename,
                    "subfolder": subfolder,
                    "type": folder_type,
                },
            )
        content = response.content
        if not content:
            raise ComfyUIUpstreamError(
                f"ComfyUI /view returned an empty image for {filename!r}",
                details={"filename": filename},
            )
        return content

    def cancel_prompt(self, prompt_id: str) -> dict[str, Any]:
        """Cancel *only* the given prompt; never interrupt a different job.

        ``POST /queue {"delete": [...]}`` is prompt-specific and safe.  ``POST
        /interrupt`` interrupts whichever prompt is currently executing, so it
        is only sent when ``GET /queue`` confirms our prompt is the first
        entry in ``queue_running``.
        """

        result: dict[str, Any] = {
            "cancelled": False,
            "method": "not_found",
            "prompt_id": prompt_id,
            "was_running": False,
            "was_pending": False,
        }
        queue = self.queue()
        pending = _queue_prompt_ids(queue, "queue_pending")
        running = _queue_prompt_ids(queue, "queue_running")
        if prompt_id in pending:
            response = self._request(
                "POST", "/queue", json_body={"delete": [prompt_id]}, timeout=5.0
            )
            result["was_pending"] = True
            if response.status_code < 400:
                result.update(cancelled=True, method="queue_delete")
            else:
                result.update(
                    method="queue_delete_failed",
                    status=response.status_code,
                )
            return result
        if prompt_id in running:
            result["was_running"] = True
            if running and running[0] != prompt_id:
                # Another prompt is currently executing; do not blind-interrupt it.
                result["method"] = "running_not_current"
                return result
            response = self._request("POST", "/interrupt", json_body={}, timeout=5.0)
            if response.status_code < 400:
                result.update(cancelled=True, method="interrupt")
            else:
                result.update(method="interrupt_failed", status=response.status_code)
            return result
        try:
            history = self.history(prompt_id, timeout=5.0)
            result["finished"] = bool(history.get(prompt_id))
        except ComfyUIError:
            pass
        return result

    def cancel(self, prompt_id: str) -> bool:
        """Backward-compatible bool wrapper around :meth:`cancel_prompt`."""

        try:
            return bool(self.cancel_prompt(prompt_id).get("cancelled"))
        except ComfyUIError:
            return False


def status_payload(
    client: ComfyUIClient,
    config: ComfyUIConfig,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the ``GET /images/comfyui/status`` payload without raising."""

    started = time.monotonic()
    checked_at = _iso_now(now)
    empty_resources = parse_object_info({})
    result: dict[str, Any] = {
        "available": False,
        "ok": False,
        "base_url": config.base_url,
        "checked_at": checked_at,
        "latency_ms": None,
        "server": None,
        "system": None,
        "resources": empty_resources,
        "warnings": [],
        "error": None,
    }
    try:
        system = client.system_stats(timeout=config.status_timeout)
        system_info = system.get("system") if isinstance(system.get("system"), Mapping) else {}
        result["available"] = True
        result["ok"] = True
        result["system"] = {
            "os": system_info.get("os"),
            "comfyui_version": system_info.get("comfyui_version"),
            "python_version": system_info.get("python_version"),
            "ram_free": system_info.get("ram_free"),
            "devices": system.get("devices") if isinstance(system.get("devices"), list) else [],
        }
        result["server"] = {
            "comfyui_version": result["system"]["comfyui_version"],
            "python_version": result["system"]["python_version"],
            "device_count": len(result["system"]["devices"]),
        }
    except ComfyUIError as exc:
        result["error"] = exc.to_dict()
        result["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        return result

    try:
        info = client.object_info(timeout=config.status_timeout)
        result["resources"] = parse_object_info(info)
    except ComfyUIError as exc:
        result["warnings"].append(
            {
                "code": exc.code,
                "message": f"object_info failed: {exc.message}",
            }
        )
    result["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
    return result


def _iso_now(now: float | None = None) -> str:
    from datetime import UTC, datetime

    stamp = time.time() if now is None else now
    return datetime.fromtimestamp(stamp, UTC).isoformat()


__all__ = [
    "DEFAULT_BASE_URL",
    "LOOPBACK_HOSTS",
    "ComfyUIClient",
    "ComfyUIConfig",
    "ComfyUIError",
    "ComfyUITimeout",
    "ComfyUIUnavailable",
    "ComfyUIUpstreamError",
    "ComfyUIWorkflowError",
    "load_comfy_config",
    "parse_object_info",
    "status_payload",
    "validate_base_url",
]
