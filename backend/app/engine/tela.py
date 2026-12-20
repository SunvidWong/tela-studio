"""Tela adapters: HTTP (``tela serve`` 0.5.20) and CLI (``tela render``).

Aligned with the M0 probe of tela ``v0.5.20 (abi v5)`` (see
``scripts/windows/TELA-0.5.20-PROBE.md``):

* ``serve`` defaults to ``127.0.0.1:8765``. ``POST /render`` is disabled unless
  ``--allow-legacy-render`` is passed, so the HTTP adapter never calls it by
  default (explicit ``allow_legacy_render=True`` opt-in only).
* Health is usable only when ``GET /health`` says ``ready is True`` and
  ``ok is not False`` (``ok=true, ready=false, status=loading`` is *not* usable).
* Async surface: ``/v1/videos`` (create/list/get/events SSE/content/delete),
  images: ``/v1/images/generations`` + ``/v1/images/{id}/content``,
  metadata: ``/v1/models``, ``/v1/models/tela``, ``/metrics``, ``POST /free``.
* ``doctor --json`` writes complete JSON on stdout even when it exits 1 (models
  missing); callers must parse stdout before looking at the exit code.
* ``DELETE /v1/videos/{id}`` is the cancellation route (verified on the
  gpu-host: accepted for queued / in-progress / completed jobs, returns
  ``{"deleted": true, ...}``; a 409 conflict while in progress is surfaced).
* Known unknowns (kept explicit, never faked): success schemas of
  ``/v1/videos`` and ``/v1/images/*``, SSE event names/sequence beyond
  ``video_job_failed``, and the success body of ``/free``.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.core.paths import (
    PathOps,
    codepage_diagnostics,
    is_codepage_error,
    prepare_tela_paths,
    to_ascii_path_info,
)

from . import tela_frames
from .base import (
    AudioMode,
    CancelToken,
    CapabilityReport,
    EngineError,
    EngineRejected,
    EngineTimeout,
    EngineUnavailable,
    FreeResult,
    HealthReport,
    ProgressCallback,
    RenderResult,
    RenderSpec,
    Tri,
)
from .refs import REF_STORE_PREFIX
from .tela_messages import TelaExplanation, error_detail, explain
from .tela_rules import (
    RuleContext,
    is_absolute_path,
    plan_chained_extras,
    validate_option_conflicts,
)

DEFAULT_URL = "http://127.0.0.1:8765"
DEFAULT_MODEL = "tela"
DEFAULT_RENDER_TIMEOUT = 1800.0
DEFAULT_CONTROL_TIMEOUT = 10.0
DEFAULT_POLL_INTERVAL = 1.0
DEFAULT_FREE_TIMEOUT = 120.0

API_KEY_HEADER_BEARER = "bearer"
API_KEY_HEADER_X = "x-api-key"

TERMINAL_FAILED = frozenset({"failed", "error"})
TERMINAL_COMPLETED = frozenset({"completed", "succeeded", "success", "done"})
TERMINAL_CANCELLED = frozenset({"cancelled", "canceled"})
TERMINAL_STATUSES = TERMINAL_FAILED | TERMINAL_COMPLETED | TERMINAL_CANCELLED
_IN_PROGRESS_STATUSES = frozenset({"queued", "pending", "starting", "in_progress", "processing", "running"})

# runner(["tela","doctor","--json"], timeout) -> parsed dict (or raises)
DoctorRunner = Callable[[float], Any]
# runner(args, env, timeout) -> (returncode, stdout, stderr)
CliRunner = Callable[[Sequence[str], Mapping[str, str], float], "tuple[int, str, str]"]

_INTERNAL_EXTRA_KEYS = frozenset({"render_id", "render_type", "download", "download_content"})
_LORA_SAMPLING_KEYS = frozenset({"lora", "lora_modes", "lora_mode"})
# Payload keys that belong to RenderSpec.sampling (sampler scalars plus the
# reference/media options tela flattens to top-level HTTP fields).  They must
# stay in ``sampling`` across prepare -> spec round-trips so the scheduler can
# rehydrate persisted ``refstore://`` tokens (issue #9: first_frame was moved
# to ``extra`` and leaked a raw token to the engine).
_SAMPLING_PAYLOAD_KEYS = frozenset(
    {
        "sampler",
        "steps",
        "cfg",
        "shift",
        "knots",
        "denoise",
        "size",
        "width",
        "height",
        "first_frame",
        "last_frame",
        "mask",
        "image",
        "input",
        "input_reference",
        "refs",
        "ref",
        "controlnet",
        "upscaler",
        "text_encoder",
        "image_vae",
    }
)


def _iter_unresolved_ref_tokens(value: Any, path: str = "") -> list[str]:
    """Return dotted paths of any ``refstore://`` token left in a payload."""
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            found.extend(_iter_unresolved_ref_tokens(item, child))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found.extend(_iter_unresolved_ref_tokens(item, f"{path}[{index}]"))
    elif isinstance(value, str) and value.startswith(REF_STORE_PREFIX):
        found.append(path or "payload")
    return found


class TelaError(EngineError):
    """Tela API error carrying the OpenAI-style error envelope fields."""

    code = "tela_error"

    def __init__(
        self,
        message: str,
        *,
        code: str = "tela_error",
        retryable: bool | None = None,
        error_type: str | None = None,
        param: str | None = None,
        http_status: int | None = None,
        explanation: TelaExplanation | None = None,
    ) -> None:
        super().__init__(message, code=code, retryable=retryable)
        self.code = code
        self.type = error_type
        self.param = param
        self.http_status = http_status
        # Catalog diagnosis (code + Chinese explanation + fix hints), when known.
        self.explanation = explanation


def _scrub(text: str, secret: str | None) -> str:
    if secret:
        text = text.replace(secret, "[redacted]")
    return text


def _scrub_mapping(value: Any, secret: str | None) -> Any:
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, Mapping):
        return {k: _scrub_mapping(v, secret) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_mapping(v, secret) for v in value]
    if isinstance(value, tuple):
        return tuple(_scrub_mapping(v, secret) for v in value)
    return value


def parse_error_envelope(data: Any) -> dict[str, Any]:
    """Extract ``{error:{code,message,param,type}}`` tolerantly from JSON."""
    if not isinstance(data, Mapping):
        return {}
    err = data.get("error")
    if isinstance(err, Mapping):
        return {
            "code": err.get("code") if isinstance(err.get("code"), str) else None,
            "message": err.get("message") if isinstance(err.get("message"), str) else None,
            "param": err.get("param") if isinstance(err.get("param"), str) else None,
            "type": err.get("type") if isinstance(err.get("type"), str) else None,
        }
    if isinstance(err, str):
        return {"code": None, "message": err, "param": None, "type": None}
    if isinstance(data.get("code"), str) and isinstance(data.get("message"), str):
        return {"code": data.get("code"), "message": data.get("message"), "param": None, "type": None}
    return {}


def _retryable_for_status(status: int, envelope: Mapping[str, Any]) -> bool:
    etype = (envelope.get("type") or "").lower()
    if etype in ("rate_limit_error", "service_unavailable_error", "server_error"):
        return True
    if etype in ("invalid_request_error", "authentication_error", "permission_error"):
        return False
    if status in (401, 403, 400, 404, 405, 409, 413, 422):
        return False
    if status == 429 or status == 408 or status == 507:
        return True
    if status >= 500:
        return True
    return False


def _map_http_error(resp: Any, *, secret: str | None = None) -> TelaError:
    status = int(getattr(resp, "status_code", 0) or 0)
    raw_text = ""
    try:
        raw_text = resp.text
    except Exception:
        raw_text = ""
    data: Any = None
    try:
        data = resp.json()
    except Exception:
        data = None
    envelope = parse_error_envelope(data)
    body_msg = envelope.get("message") or raw_text[:500]
    code = envelope.get("code") or (f"http_{status}" if status else "http_error")
    lower = (body_msg or "").lower()
    if status == 507 or "out of memory" in lower or re.search(r"\boom\b", lower):
        code = "oom"
    message = f"tela {code} ({status}): {body_msg}" if body_msg else f"tela error ({status})"
    retryable = _retryable_for_status(status, envelope)
    if code == "oom":
        retryable = True
    if envelope.get("type") is None and status in (401, 403):
        message = f"tela auth error ({status})"
    diagnosis_text = body_msg or raw_text
    explanation = explain(_scrub(diagnosis_text, secret)) if diagnosis_text else None
    return TelaError(
        _scrub(message, secret),
        code=str(code),
        retryable=retryable,
        error_type=envelope.get("type"),
        param=envelope.get("param"),
        http_status=status,
        explanation=explanation,
    )


def _map_exception(exc: Exception, *, secret: str | None = None) -> EngineError:
    if isinstance(exc, EngineError):
        return exc
    if isinstance(exc, httpx.TimeoutException):
        return EngineTimeout(_scrub(f"tela request timed out: {exc}", secret))
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError)):
        return EngineUnavailable(_scrub(f"tela unreachable: {exc}", secret))
    if isinstance(exc, httpx.HTTPError):
        return TelaError(_scrub(f"tela http error: {exc}", secret), code="http_error", retryable=True)
    return TelaError(_scrub(f"{type(exc).__name__}: {exc}", secret), code="unexpected", retryable=True)


def _json_or_empty(resp: Any, *, secret: str | None = None) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception:
        return {}
    data = _scrub_mapping(data, secret)
    return data if isinstance(data, dict) else {"value": data}


def _tri(value: Any) -> Tri:
    return Tri.YES if value is True else Tri.NO if value is False else Tri.UNKNOWN


def _format_number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _atomic_write_bytes(dest: str | Path, data: bytes) -> Path:
    target = Path(dest)
    if target.parent and str(target.parent) not in ("", "."):
        target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return target


# ---------------------------------------------------------------------------
# Prometheus text parsing
# ---------------------------------------------------------------------------
_METRIC_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+(\S+)(?:\s+\S+)?$")


def parse_prometheus(text: str) -> dict[str, float]:
    """Parse Prometheus exposition text into ``{metric_key: value}``.

    Label sets are kept verbatim in the key (``name{labels}``); comments and
    malformed lines are ignored. Values are floats (NaN/Inf are preserved as
    such by ``float``).
    """
    metrics: dict[str, float] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _METRIC_RE.match(line)
        if not match:
            continue
        name, labels, value = match.group(1), match.group(2) or "", match.group(3)
        try:
            number = float(value)
        except ValueError:
            continue
        metrics[f"{name}{labels}"] = number
    return metrics


# ---------------------------------------------------------------------------
# SSE parsing
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SseEvent:
    event: str
    data: str
    json: Any = None
    kind: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {"event": self.event, "data": self.data, "kind": self.kind, "json": self.json}


def classify_sse_event(event: str, data: str, parsed: Any = None) -> str:
    """Best-effort event classification (only ``video_job_failed`` is probed)."""
    name = (event or "").strip().lower()
    status = ""
    payload_event = ""
    if isinstance(parsed, Mapping):
        status = str(parsed.get("status") or "").strip().lower()
        payload_event = str(parsed.get("event") or parsed.get("type") or "").strip().lower()
    label = " ".join(x for x in (name, payload_event) if x)
    if "heartbeat" in label or "ping" in label or "keepalive" in label:
        return "heartbeat"
    if "fail" in label or "error" in label or status in TERMINAL_FAILED:
        return "failed"
    if "cancel" in label or status in TERMINAL_CANCELLED:
        return "cancelled"
    if "complete" in label or "done" in label or "succeed" in label or status in TERMINAL_COMPLETED:
        return "completed"
    if "progress" in label or "delta" in label or status in _IN_PROGRESS_STATUSES:
        return "progress"
    if isinstance(parsed, Mapping) and isinstance(parsed.get("progress"), (int, float)):
        return "progress"
    if data.strip().lower() in ("", "ok", "done", "completed"):
        return "heartbeat" if data.strip().lower() in ("", "ok") else "completed"
    return "unknown"


class SSEParser:
    """Incremental SSE parser: feed lines, get events on blank-line boundaries."""

    def __init__(self) -> None:
        self._event = ""
        self._data: list[str] = []
        self._has_fields = False

    def feed(self, line: str | bytes) -> list[SseEvent]:
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="replace")
        line = line.rstrip("\r\n")
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return []  # comment / keep-alive
        if ":" in line:
            field_name, value = line.split(":", 1)
            if value.startswith(" "):
                value = value[1:]
        else:
            field_name, value = line, ""
        self._has_fields = True
        if field_name == "event":
            self._event = value
        elif field_name == "data":
            self._data.append(value)
        # id/retry/unknown fields are ignored
        return []

    def flush(self) -> list[SseEvent]:
        return self._dispatch()

    def _dispatch(self) -> list[SseEvent]:
        if not self._has_fields and not self._data and not self._event:
            return []
        event_name = self._event or "message"
        data = "\n".join(self._data)
        parsed: Any = None
        if data.strip():
            try:
                parsed = json.loads(data)
            except ValueError:
                parsed = None
        self._event = ""
        self._data = []
        self._has_fields = False
        if data == "" and event_name == "message":
            return []
        return [SseEvent(event=event_name, data=data, json=parsed, kind=classify_sse_event(event_name, data, parsed))]


def parse_events_sse(lines: Iterable[str | bytes] | str) -> list[SseEvent]:
    """Pure SSE parser for ``event:`` / multi-line ``data:`` blocks."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    parser = SSEParser()
    events: list[SseEvent] = []
    for line in lines:
        events.extend(parser.feed(line))
    events.extend(parser.flush())
    return events


# ---------------------------------------------------------------------------
# Result/request models
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ImageResult:
    ok: bool
    image_id: str | None = None
    status: str | None = None
    output_path: str | None = None
    b64_json: str | None = None
    url: str | None = None
    elapsed: float = 0.0
    raw: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None
    error_code: str | None = None
    retryable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def metadata(self) -> dict[str, Any]:
        """Safe metadata (drops the potentially huge b64 payload)."""
        raw = dict(self.raw)
        data = raw.get("data")
        if isinstance(data, list):
            cleaned = []
            for item in data:
                if isinstance(item, Mapping) and isinstance(item.get("b64_json"), str):
                    item = {**item, "b64_json": f"<omitted {len(item['b64_json'])} chars>"}
                cleaned.append(item)
            raw["data"] = cleaned
        if isinstance(raw.get("b64_json"), str):
            raw["b64_json"] = f"<omitted {len(raw['b64_json'])} chars>"
        return {
            "image_id": self.image_id,
            "status": self.status,
            "output_path": self.output_path,
            "url": self.url,
            "has_b64_json": bool(self.b64_json),
            "raw": raw,
        }


@dataclass(frozen=True)
class VideoJob:
    job_id: str | None
    status: str
    progress: float | None = None
    created_at: Any = None
    completed_at: Any = None
    expires_at: Any = None
    error: str | None = None
    error_code: str | None = None
    elapsed_s: float | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)

    @property
    def normalized_status(self) -> str:
        return (self.status or "").strip().lower()

    @property
    def is_terminal(self) -> bool:
        return self.normalized_status in TERMINAL_STATUSES

    @property
    def succeeded(self) -> bool:
        return self.normalized_status in TERMINAL_COMPLETED

    @property
    def failed(self) -> bool:
        return self.normalized_status in TERMINAL_FAILED

    @property
    def cancelled(self) -> bool:
        return self.normalized_status in TERMINAL_CANCELLED or bool(
            isinstance(self.raw, Mapping) and self.raw.get("_local_cancelled")
        )

    @property
    def local_cancelled(self) -> bool:
        return bool(isinstance(self.raw, Mapping) and self.raw.get("_local_cancelled"))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CancelResult:
    ok: bool
    deleted: bool = False
    supported: bool | None = None
    status: str | None = None
    error: str | None = None
    error_code: str | None = None
    retryable: bool = False
    raw: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _spec_kind(spec: RenderSpec) -> str:
    """``"image"`` for still/first-frame specs, otherwise ``"video"``."""
    extra = spec.extra or {}
    for key in ("render_type", "kind", "type", "modality"):
        value = extra.get(key)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("image", "still", "first_frame", "first-frame", "frame"):
                return "image"
            if lowered in ("video", "clip", "movie"):
                return "video"
    return "image" if spec.frames == 1 else "video"


def _output_destination(spec: RenderSpec, default_suffix: str) -> Path:
    stem = spec.output_name or "render"
    if Path(stem).suffix.lower() in (".mp4", ".png", ".jpg", ".jpeg", ".webp", ".json"):
        name = stem
    else:
        name = f"{stem}{default_suffix}"
    out_dir = spec.output_dir or "."
    return Path(out_dir) / name


def format_audio_arg(spec: RenderSpec) -> str:
    """CLI ``--audio forced|generate|none|<path>[:<start>-<end>]``."""
    if spec.audio is AudioMode.FORCED:
        return "forced"
    if spec.audio is AudioMode.GENERATE:
        return "generate"
    if spec.audio is AudioMode.NONE:
        return "none"
    path = spec.audio_path or ""
    extra = spec.extra or {}
    window = extra.get("audio_window") or extra.get("audio_range")
    start = extra.get("audio_start")
    end = extra.get("audio_end")
    if isinstance(window, (list, tuple)) and len(window) == 2:
        start, end = window
    if start is not None and end is not None:
        return f"{path}:{_format_number(start)}-{_format_number(end)}"
    return path


def format_lora_arg(name: str, weight: float, mode: str | None = None) -> str:
    """CLI ``--lora file[:strength[:fold|branch|ref]]``."""
    base = f"{name}:{_format_number(weight)}"
    if mode:
        if mode not in ("fold", "branch", "ref"):
            raise TelaError(
                f"unsupported lora mode {mode!r} (expected fold|branch|ref)",
                code="invalid_request",
                retryable=False,
                param="lora",
            )
        return f"{base}:{mode}"
    return base


def build_image_payload(spec: RenderSpec) -> dict[str, Any]:
    """``POST /v1/images/generations`` body (OpenAI-style, n=1 only)."""
    extra = dict(spec.extra or {})
    n = extra.pop("n", 1)
    if n != 1:
        raise TelaError("tela images API only supports n=1", code="invalid_request", retryable=False, param="n")
    if extra.pop("stream", None) is True:
        raise TelaError(
            "tela images API does not support stream=true",
            code="invalid_request",
            retryable=False,
            param="stream",
        )
    payload: dict[str, Any] = {
        "prompt": spec.prompt,
        "model": spec.model or DEFAULT_MODEL,
        "n": 1,
    }
    input_reference = extra.pop("input_reference", None)
    if input_reference is None and spec.refs:
        input_reference = spec.refs[0] if len(spec.refs) == 1 else list(spec.refs)
    if input_reference is not None:
        payload["input_reference"] = input_reference
    for key in ("size", "response_format", "output_format", "output_compression", "options"):
        if key in extra and extra[key] is not None:
            payload[key] = extra.pop(key)
    if spec.seed is not None:
        payload["seed"] = spec.seed
    for key, value in extra.items():
        if key in _INTERNAL_EXTRA_KEYS or key == "preset" or value is None:
            continue
        payload[key] = value
    return payload


def build_video_payload(spec: RenderSpec) -> dict[str, Any]:
    """Provisional ``POST /v1/videos`` body.

    The 0.5.20 success schema for ``/v1/videos`` is unverified until models are
    present (only 503/404 were observable); fields mirror RenderSpec and
    ``spec.extra`` overrides them. Callers should treat this as provisional.

    ``lora`` is never included: real tela 0.5.20 rejects it in the HTTP body
    with ``400 invalid_value: option 'lora' is not allowed over HTTP``.  LoRA
    can only be loaded from the serve startup profile/preset, so HTTP
    submissions with ``spec.lora`` are rejected by
    :func:`prepare_video_submission` with ``lora_not_allowed_over_http``.
    """
    payload: dict[str, Any] = {
        "prompt": spec.prompt,
        "model": spec.model or DEFAULT_MODEL,
    }
    if spec.refs:
        payload["refs"] = list(spec.refs)
    if spec.frames:
        payload["frames"] = spec.frames
    if spec.seed is not None:
        payload["seed"] = spec.seed
    audio = spec.audio_path if spec.audio is AudioMode.PATH else spec.audio.value
    if audio is not None:
        payload["audio"] = audio
    if spec.sampling:
        # tela 0.5.20 has no nested ``sampling`` field ("'sampling' must be a
        # scalar value"); sampling keys are top-level CLI-style options.
        for key, value in dict(spec.sampling).items():
            if key in ("lora", "lora_modes", "lora_mode"):
                continue
            if value is not None and key not in payload:
                payload[key] = value
    if spec.checkpoint:
        payload["checkpoint"] = spec.checkpoint
    for key, value in (spec.extra or {}).items():
        if key in _INTERNAL_EXTRA_KEYS or key in (
            "lora_modes",
            "lora_mode",
            "lora",
            "audio_window",
            "audio_range",
            "preset",
            "vram_gb",
            "windowed",
        ):
            continue
        if value is not None:
            payload[key] = value
    unresolved = _iter_unresolved_ref_tokens(payload)
    if unresolved:
        first = unresolved[0]
        raise TelaError(
            "unresolved refstore:// token in tela video payload "
            f"({', '.join(unresolved)}); resolve refs/sampling to data URIs "
            "before building the engine payload",
            code="unresolved_ref_token",
            retryable=False,
            param=first.split("[", 1)[0].split(".", 1)[0],
        )
    return payload


def build_render_payload(spec: RenderSpec) -> dict[str, Any]:
    """Provisional legacy ``POST /render`` body (opt-in only)."""
    payload: dict[str, Any] = {
        "prompt": spec.prompt,
        "frames": spec.frames,
        "fps": spec.fps,
        "audio": spec.audio.value if spec.audio is not AudioMode.PATH else spec.audio_path,
    }
    if spec.refs:
        payload["ref"] = list(spec.refs)
    if spec.seed is not None:
        payload["seed"] = spec.seed
    if spec.lora:
        payload["lora"] = [{"name": n, "weight": w} for n, w in spec.lora]
    if spec.sampling:
        payload["sampling"] = dict(spec.sampling)
    if spec.checkpoint:
        payload["checkpoint"] = spec.checkpoint
    if spec.model:
        payload["model"] = spec.model
    if spec.output_dir:
        payload["output_dir"] = spec.output_dir
    if spec.output_name:
        payload["output_name"] = spec.output_name
    payload.update(dict(spec.extra))
    return payload


_FALSE_ENV_VALUES = frozenset({"0", "false", "no", "off", "disable", "disabled"})
_TRUE_ENV_VALUES = frozenset({"1", "true", "yes", "on", "enable", "enabled"})
_STRUCTURAL_PAYLOAD_KEYS = frozenset(
    {
        "prompt",
        "model",
        "refs",
        "frames",
        "seed",
        "audio",
        "lora",
        "checkpoint",
        "fps",
    }
)


def _env_bool(env: Mapping[str, str] | None, name: str, default: bool) -> bool:
    source = os.environ if env is None else env
    raw = source.get(name)
    if raw is None:
        return default
    value = str(raw).strip().lower()
    if value in _FALSE_ENV_VALUES:
        return False
    if value in _TRUE_ENV_VALUES:
        return True
    return default


def frame_snap_enabled(env: Mapping[str, str] | None = None) -> bool:
    """``TELA_FRAME_SNAP`` (default on for the real tela engine)."""
    return _env_bool(env, "TELA_FRAME_SNAP", True)


def auto_window_enabled(env: Mapping[str, str] | None = None) -> bool:
    """``TELA_AUTO_WINDOW`` (default off: only warn + recommend a window)."""
    return _env_bool(env, "TELA_AUTO_WINDOW", False)


def _env_vram_gb(env: Mapping[str, str] | None) -> float | None:
    source = os.environ if env is None else env
    raw = source.get("TELA_VRAM_GB")
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip().lower()
    for suffix in ("gb", "g"):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
            break
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value > 0 else None


def _split_lora_value(value: str) -> tuple[str, str]:
    """Split ``path[:strength[:mode]]`` without breaking a Windows drive colon."""
    colon_start = 2 if len(value) > 1 and value[1] == ":" else 0
    marker = value.find(":", colon_start)
    if marker == -1:
        return value, ""
    path, rest = value[:marker], value[marker + 1 :]
    if not path or not rest:
        return value, ""
    parts = rest.split(":")
    if len(parts) > 2:
        return value, ""
    if parts[0] and not re.fullmatch(r"-?\d+(?:\.\d+)?", parts[0]):
        return value, ""
    if len(parts) == 2 and parts[1] not in ("fold", "branch", "ref"):
        return value, ""
    return path, value[marker:]


def _split_path_suffix(value: str) -> tuple[str, str]:
    start = 2 if len(value) > 1 and value[1] == ":" else 0
    marker = value.find(":", start)
    if marker == -1:
        return value, ""
    return value[:marker], value[marker:]


def build_video_frame_plan(
    *,
    frames: int,
    fps: float,
    static: bool = False,
    vram_gb: float | None = None,
    window_frames: int | None = None,
    window_overlap: int = tela_frames.WINDOW_OVERLAP,
    env: Mapping[str, str] | None = None,
    snap_frames: bool | None = None,
) -> dict[str, Any]:
    """Snap/validate tela video frames and compute the windowing plan (P1-1).

    Returns a JSON-friendly dict with ``requested_frames``, ``effective_frames``,
    ``trim_extra_frames``, structured ``warnings``/``errors`` and a
    ``window_plan``. Static images (``frames=1``) are never snapped.
    """
    snap_on = frame_snap_enabled(env) if snap_frames is None else bool(snap_frames)
    plan: dict[str, Any] = {
        "requested_frames": int(frames),
        "effective_frames": int(frames),
        "fps": float(fps),
        "static_image": bool(static),
        "snap_enabled": snap_on,
        "snapped": False,
        "trim_extra_frames": 0,
        "problems": [],
        "warnings": [],
        "errors": [],
        "window_plan": None,
    }
    warnings: list[dict[str, Any]] = plan["warnings"]
    errors: list[dict[str, Any]] = plan["errors"]
    if static:
        return plan
    effective = int(frames)
    if not tela_frames.is_valid_frames(frames):
        if not snap_on:
            plan["problems"].append("frames_not_17k_plus_5")
            warnings.append(
                {
                    "code": "frames_not_17k_plus_5",
                    "message": (
                        f"frames={frames} is not a tela 17k+5 frame count and "
                        "TELA_FRAME_SNAP is disabled; the engine may reject it"
                    ),
                }
            )
        else:
            try:
                snapped = tela_frames.snap_frames(frames)
            except ValueError:
                code = (
                    "frames_exceed_max"
                    if frames > tela_frames.MAX_FRAMES
                    else "invalid_frames"
                )
                plan["problems"].append(code)
                errors.append(
                    {
                        "code": code,
                        "message": (
                            f"frames={frames} is not a valid tela video frame count "
                            f"(17k+5, max {tela_frames.MAX_FRAMES})"
                        ),
                        "option": "frames",
                    }
                )
            else:
                effective = int(snapped)
                plan["problems"].append("frames_not_17k_plus_5")
                plan["snapped"] = True
                try:
                    plan["trim_extra_frames"] = tela_frames.trim_extra_frames(
                        effective, frames
                    )
                except ValueError:
                    plan["trim_extra_frames"] = 0
                warnings.append(
                    {
                        "code": "frames_snapped",
                        "message": (
                            f"frames requested={frames} snapped up to {effective} "
                            "(tela 17k+5); trim_extra_frames="
                            f"{plan['trim_extra_frames']}"
                        ),
                        "requested_frames": int(frames),
                        "effective_frames": effective,
                        "trim_extra_frames": plan["trim_extra_frames"],
                    }
                )
    plan["effective_frames"] = effective
    if abs(float(fps) - float(tela_frames.FPS)) > 1e-6:
        warnings.append(
            {
                "code": "fps_not_24",
                "message": (
                    f"tela renders at fixed {tela_frames.FPS} fps; requested fps={fps} "
                    "is not changed automatically"
                ),
                "requested_fps": float(fps),
            }
        )

    resolved_vram = vram_gb if vram_gb is not None else _env_vram_gb(env)
    limit = (
        tela_frames.single_max_frames(resolved_vram)
        if resolved_vram is not None
        else tela_frames.DEFAULT_WINDOW_FRAMES
    )
    if window_frames is not None:
        window_plan: dict[str, Any] = {
            "mode": "windowed",
            "windowed": True,
            "window_frames": window_frames,
            "overlap_frames": window_overlap,
            "vram_gb": resolved_vram,
            "single_max_frames": limit,
            "window_count": 0,
            "windows": [],
        }
        try:
            if not tela_frames.is_valid_frames(window_frames):
                raise ValueError("window_frames must be 17n+5")
            if not tela_frames.is_valid_frames(window_overlap):
                raise ValueError("window_overlap must be 17n+5")
            plans = tela_frames.plan_windows(
                effective,
                vram_gb=resolved_vram,
                window_frames=int(window_frames),
                overlap_frames=int(window_overlap),
            )
        except (ValueError, TypeError) as exc:
            errors.append(
                {
                    "code": "invalid_window_plan",
                    "message": f"invalid tela window plan: {exc}",
                    "option": "window_frames",
                }
            )
            window_plan["error"] = str(exc)
        else:
            window_plan["window_count"] = len(plans)
            window_plan["windows"] = [item.to_dict() for item in plans]
        plan["window_plan"] = window_plan
    elif effective > limit:
        try:
            preview = tela_frames.plan_windows(
                effective,
                window_frames=limit,
                overlap_frames=tela_frames.WINDOW_OVERLAP,
            )
            windows = [item.to_dict() for item in preview]
            window_count = len(preview)
        except ValueError:
            windows = []
            window_count = 0
        plan["window_plan"] = {
            "mode": "needs_windowed",
            "windowed": False,
            "needs_windowed": True,
            "window_frames": limit,
            "recommended_window_frames": limit,
            "overlap_frames": tela_frames.WINDOW_OVERLAP,
            "vram_gb": resolved_vram,
            "single_max_frames": limit,
            "window_count": window_count,
            "windows": windows,
        }
        warnings.append(
            {
                "code": "needs_windowed",
                "message": (
                    f"effective frames={effective} exceed the single-run limit {limit}; "
                    f"use window_frames={limit} / window_overlap="
                    f"{tela_frames.WINDOW_OVERLAP} (plan has {window_count} windows)"
                ),
                "single_max_frames": limit,
                "recommended_window_frames": limit,
                "overlap_frames": tela_frames.WINDOW_OVERLAP,
                "window_count": window_count,
            }
        )
    else:
        plan["window_plan"] = {
            "mode": "single",
            "windowed": False,
            "needs_windowed": False,
            "vram_gb": resolved_vram,
            "single_max_frames": limit,
            "window_count": 1,
            "windows": [],
        }
    return plan


def _dimension_plan(payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Snap width/height/size to tela 32-multiples and report changes."""
    items: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for key in ("width", "height"):
        raw = payload.get(key)
        if raw is None or isinstance(raw, bool):
            continue
        try:
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        snapped = tela_frames.snap_dim(value)
        if snapped != value:
            payload[key] = snapped
            items.append({"field": key, "requested": value, "effective": snapped})
            warnings.append(
                {
                    "code": "dimension_snapped",
                    "field": key,
                    "requested": value,
                    "effective": snapped,
                    "message": f"{key}={value} is not a 32-multiple; snapped to {snapped}",
                }
            )
    raw_size = payload.get("size")
    if isinstance(raw_size, str):
        match = re.fullmatch(r"\s*(\d+)\s*[xX*]\s*(\d+)\s*", raw_size)
        if match:
            width, height = int(match.group(1)), int(match.group(2))
            new_w, new_h = tela_frames.snap_size(width, height)
            if (new_w, new_h) != (width, height):
                payload["size"] = f"{new_w}x{new_h}"
                items.append(
                    {
                        "field": "size",
                        "requested": f"{width}x{height}",
                        "effective": f"{new_w}x{new_h}",
                    }
                )
                warnings.append(
                    {
                        "code": "dimension_snapped",
                        "field": "size",
                        "requested": f"{width}x{height}",
                        "effective": f"{new_w}x{new_h}",
                        "message": (
                            f"size {width}x{height} is not 32-multiple; snapped to "
                            f"{new_w}x{new_h}"
                        ),
                    }
                )
    return (
        {
            "snapped": bool(items),
            "items": items,
        },
        warnings,
    )


def _alias_payload_paths(
    payload: dict[str, Any],
    *,
    ops: PathOps,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Alias absolute non-ASCII payload media paths on Windows (POSIX no-op)."""
    if not ops.is_windows():
        return payload, [], []
    working = dict(payload)
    results: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def convert(field_name: str, value: str) -> str:
        if not value.strip() or value.isascii() or not is_absolute_path(value):
            return value
        try:
            result = to_ascii_path_info(
                value,
                is_dir=False,
                alias_root=alias_root,
                data_root=data_root,
                anchor_root=anchor_root,
                ops=ops,
            )
        except Exception as exc:  # pragma: no cover - defensive
            warnings.append(
                {
                    "code": "path_alias_fallback",
                    "field": field_name,
                    "reason": type(exc).__name__,
                }
            )
            return value
        results.append({"field": field_name, **result.to_dict()})
        if result.kind == "fallback":
            warnings.append(
                {
                    "code": "path_alias_fallback",
                    "field": field_name,
                    "reason": result.reason,
                }
            )
        return result.path

    lora = working.get("lora")
    if isinstance(lora, str):
        path, suffix = _split_lora_value(lora)
        if is_absolute_path(path):
            working["lora"] = convert("lora", path) + suffix
    elif isinstance(lora, list):
        converted_entries: list[Any] = []
        changed = False
        for index, entry in enumerate(lora):
            if isinstance(entry, str):
                path, suffix = _split_lora_value(entry)
                if is_absolute_path(path):
                    converted_entries.append(convert(f"lora[{index}]", path) + suffix)
                    changed = True
                    continue
            converted_entries.append(entry)
        if changed:
            working["lora"] = converted_entries
    for key in ("refs", "ref"):
        value = working.get(key)
        if isinstance(value, str):
            path, suffix = _split_path_suffix(value)
            if is_absolute_path(path):
                working[key] = convert(key, path) + suffix
        elif isinstance(value, list):
            converted_refs: list[Any] = []
            changed = False
            for index, entry in enumerate(value):
                if isinstance(entry, str):
                    path, suffix = _split_path_suffix(entry)
                    if is_absolute_path(path):
                        converted_refs.append(convert(f"{key}[{index}]", path) + suffix)
                        changed = True
                        continue
                converted_refs.append(entry)
            if changed:
                working[key] = converted_refs
    for key in (
        "first_frame",
        "last_frame",
        "controlnet",
        "mask",
        "audio",
        "upscaler",
        "text_encoder",
    ):
        value = working.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        if key == "audio" and value.strip().lower() in (
            "none",
            "generate",
            "forced",
            "off",
            "auto",
            "path",
        ):
            continue
        path, suffix = _split_path_suffix(value)
        if is_absolute_path(path):
            working[key] = convert(key, path) + suffix
    return working, results, warnings


@dataclass(frozen=True)
class PreparedVideoSubmission:
    """Validated tela video submission (payload + structured diagnostics)."""

    payload: dict[str, Any]
    spec: RenderSpec
    frame_plan: dict[str, Any] | None = None
    dimension_plan: dict[str, Any] | None = None
    window_plan: dict[str, Any] | None = None
    option_validation: dict[str, Any] | None = None
    follow_up: dict[str, Any] | None = None
    path_aliasing: dict[str, Any] | None = None
    errors: tuple[dict[str, Any], ...] = ()
    warnings: tuple[dict[str, Any], ...] = ()
    corrections: tuple[dict[str, Any], ...] = ()

    @property
    def ok(self) -> bool:
        return not self.errors

    def metadata(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if self.frame_plan is not None:
            meta["frame_plan"] = self.frame_plan
        if self.dimension_plan is not None and self.dimension_plan.get("snapped"):
            meta["dimension_plan"] = self.dimension_plan
        if self.window_plan is not None:
            meta["window_plan"] = self.window_plan
        if self.option_validation is not None:
            meta["option_validation"] = self.option_validation
        if self.follow_up is not None:
            meta["follow_up"] = self.follow_up
        if self.path_aliasing is not None:
            meta["path_aliasing"] = self.path_aliasing
        return meta


def prepare_video_submission(
    spec: RenderSpec,
    *,
    context: RuleContext | None = None,
    env: Mapping[str, str] | None = None,
    snap_frames: bool | None = None,
    capabilities: Mapping[str, Any] | None = None,
    transport: str = "http",
    ops: PathOps | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
) -> PreparedVideoSubmission:
    """Build a tela ``/v1/videos`` payload with P1-1/P1-3 rules applied.

    * video frames snap to ``17k+5`` (``TELA_FRAME_SNAP`` default on) and the
      requested→effective mapping / trim tail is recorded;
    * width/height/size snap to 32-multiples and are recorded;
    * ``tela_rules.validate_option_conflicts`` runs before submission;
      blocking conflicts stay structured errors (never silently dropped);
    * windowed plans are computed and over-limit runs warn or auto-window
      (``TELA_AUTO_WINDOW=1``);
    * on the HTTP transport (``transport="http"``, the default) ``spec.lora``
      is excluded from the payload and blocks submission with a structured
      ``lora_not_allowed_over_http`` error: tela 0.5.20 rejects ``lora`` in
      ``POST /v1/videos`` and only loads LoRA from the serve startup profile
      or preset;
    * on Windows absolute non-ASCII payload paths go through the ASCII alias
      layer (POSIX no-op).
    """
    ops = ops or PathOps()
    transport_name = str(transport or "http").strip().lower()
    errs: list[dict[str, Any]] = []
    warns: list[dict[str, Any]] = []
    frame_plan = build_video_frame_plan(
        frames=spec.frames,
        fps=spec.fps,
        static=spec.frames == 1 or _spec_kind(spec) == "image",
        window_frames=None,
        window_overlap=tela_frames.WINDOW_OVERLAP,
        env=env,
        snap_frames=snap_frames,
    )
    effective_frames = int(frame_plan["effective_frames"])
    effective_spec = (
        spec if effective_frames == spec.frames else replace(spec, frames=effective_frames)
    )
    try:
        payload = build_video_payload(effective_spec)
    except TelaError as exc:
        errs.append(
            {
                "code": exc.code,
                "message": str(exc),
                "option": exc.param,
                "severity": "error",
                "rule": "refs.unresolved_token",
            }
        )
        payload = {}
    errs.extend(frame_plan["errors"])
    warns.extend(frame_plan["warnings"])
    dimension_plan, dim_warnings = _dimension_plan(payload)
    warns.extend(dim_warnings)

    cfg_raw = payload.get("cfg")
    try:
        cfg = float(cfg_raw) if cfg_raw is not None else None
    except (TypeError, ValueError):
        cfg = None
    steps_raw = payload.get("steps")
    try:
        steps_value = int(steps_raw) if steps_raw is not None else None
    except (TypeError, ValueError):
        steps_value = None
    window_frames_raw = payload.get("window_frames")
    try:
        window_frames = int(window_frames_raw) if window_frames_raw is not None else None
    except (TypeError, ValueError):
        window_frames = None
    window_overlap_raw = payload.get("window_overlap")
    try:
        window_overlap = (
            int(window_overlap_raw)
            if window_overlap_raw is not None
            else tela_frames.WINDOW_OVERLAP
        )
    except (TypeError, ValueError):
        window_overlap = tela_frames.WINDOW_OVERLAP
    if window_frames_raw is not None and window_frames is None:
        errs.append(
            {
                "code": "invalid_window_plan",
                "message": f"window_frames={window_frames_raw!r} is not an integer",
                "option": "window_frames",
            }
        )
    if context is None:
        features: dict[str, Any] = {}
        for key in (
            "extend",
            "dub",
            "remake",
            "guidance",
            "slg",
            "facefix",
            "local_redraw",
            "controlnet",
            "latent_second_pass",
            "windowed",
            "chain",
        ):
            value = payload.get(key, (spec.extra or {}).get(key))
            if value not in (None, False, "", "off", "none", "disabled"):
                features[key] = True
        if window_frames is not None:
            features["windowed"] = True
        context = RuleContext(
            mode="video" if not frame_plan["static_image"] else "image",
            features=features,
            capabilities=dict(capabilities or {}),
            windowed=window_frames is not None,
            cfg=cfg,
            sampler=payload.get("sampler"),
            steps=steps_value,
            window_cfg={
                key: payload[key]
                for key in ("window_frames", "window_overlap")
                if key in payload
            },
            chain=bool((spec.extra or {}).get("chain") or payload.get("chain")),
            task_kind=str((spec.extra or {}).get("task_kind") or "render"),
        )
    validation = validate_option_conflicts(payload, context)
    corrected = dict(validation.payload)
    errs.extend(issue.to_dict() for issue in validation.errors)
    warns.extend(issue.to_dict() for issue in validation.warnings)
    corrections = [entry.to_dict() for entry in validation.corrections]
    notes = list(validation.notes)
    if transport_name != "cli" and (
        spec.lora
        or "lora" in (spec.sampling or {})
        or "lora" in (spec.extra or {})
        or "lora" in corrected
    ):
        # Never send lora over HTTP: real 0.5.20 returns 400 invalid_value
        # ("option 'lora' is not allowed over HTTP") even with
        # --allow-local-paths.  Fail fast with a structured pre-submit error
        # that points at the serve profile/preset instead.
        corrected.pop("lora", None)
        errs.append(
            {
                "code": "lora_not_allowed_over_http",
                "message": (
                    "tela 0.5.20 rejects 'lora' in POST /v1/videos "
                    "(400 invalid_value: option 'lora' is not allowed over HTTP); "
                    "load LoRA via the tela serve startup profile (loras) or serve preset"
                ),
                "option": "lora",
                "severity": "error",
                "rule": "lora.http_not_allowed",
                "hint": (
                    "start tela serve with the LoRA in its profile/preset and omit "
                    "request-level lora, or use the CLI adapter which accepts --lora"
                ),
            }
        )
        notes.append("lora excluded from HTTP payload; use the serve profile/preset")
    chain_plan = plan_chained_extras(corrected)
    follow_up = (
        chain_plan.follow_up.to_dict() if chain_plan.follow_up is not None else None
    )
    if chain_plan.follow_up is not None or chain_plan.corrections:
        corrected = dict(chain_plan.payload)
        corrections.extend(entry.to_dict() for entry in chain_plan.corrections)
        notes.extend(chain_plan.notes)

    # Window plan is computed on the corrected payload (rules may have dropped
    # options but never window_frames).
    window_plan = frame_plan.get("window_plan") or {}
    if not frame_plan["static_image"] and window_frames is None:
        recomputed = build_video_frame_plan(
            frames=effective_frames,
            fps=spec.fps,
            static=False,
            vram_gb=(spec.extra or {}).get("vram_gb"),
            window_frames=None,
            window_overlap=window_overlap,
            env=env,
            snap_frames=False,
        )
        window_plan = recomputed.get("window_plan") or window_plan
        if auto_window_enabled(env) and window_plan.get("mode") == "needs_windowed":
            recommended = int(window_plan.get("recommended_window_frames") or 481)
            corrected["window_frames"] = recommended
            corrected["window_overlap"] = int(
                window_plan.get("overlap_frames") or tela_frames.WINDOW_OVERLAP
            )
            applied = build_video_frame_plan(
                frames=effective_frames,
                fps=spec.fps,
                static=False,
                vram_gb=(spec.extra or {}).get("vram_gb"),
                window_frames=recommended,
                window_overlap=corrected["window_overlap"],
                env=env,
                snap_frames=False,
            )
            window_plan = applied.get("window_plan") or window_plan
            if window_plan.get("windowed"):
                window_plan["auto_windowed"] = True
                warns = [
                    item
                    for item in warns
                    if item.get("code") != "needs_windowed"
                ]
                warns.append(
                    {
                        "code": "auto_windowed",
                        "message": (
                            f"TELA_AUTO_WINDOW=enabled: added window_frames={recommended} "
                            f"window_overlap={corrected['window_overlap']}"
                        ),
                        "window_frames": recommended,
                        "window_count": window_plan.get("window_count"),
                    }
                )
    else:
        # Explicit window_frames: rebuild the plan from the corrected payload
        # (an earlier pass used the pre-rule payload).
        explicit = build_video_frame_plan(
            frames=effective_frames,
            fps=spec.fps,
            static=frame_plan["static_image"],
            vram_gb=(spec.extra or {}).get("vram_gb"),
            window_frames=window_frames,
            window_overlap=window_overlap,
            env=env,
            snap_frames=False,
        )
        errs.extend(
            issue
            for issue in explicit["errors"]
            if issue.get("code") not in {item.get("code") for item in errs}
        )
        window_plan = explicit.get("window_plan") or window_plan
    frame_plan = dict(frame_plan)
    frame_plan["window_plan"] = window_plan

    aliased_payload, alias_results, alias_warnings = _alias_payload_paths(
        corrected,
        ops=ops,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
    )
    path_aliasing: dict[str, Any] | None = None
    if alias_results or alias_warnings:
        path_aliasing = {
            "aliased": any(item.get("aliased") for item in alias_results),
            "results": alias_results,
            "warnings": alias_warnings,
        }
        for item in alias_warnings:
            warns.append({**item, "code": item.get("code", "path_alias_warning")})

    option_validation = {
        "ok": not errs,
        "errors": list(errs),
        "warnings": list(warns),
        "corrections": corrections,
        "notes": notes,
    }
    return PreparedVideoSubmission(
        payload=aliased_payload,
        spec=effective_spec,
        frame_plan=frame_plan,
        dimension_plan=dimension_plan if dimension_plan.get("items") else None,
        window_plan=window_plan,
        option_validation=option_validation,
        follow_up=follow_up,
        path_aliasing=path_aliasing,
        errors=tuple(errs),
        warnings=tuple(warns),
        corrections=tuple(corrections),
    )


def spec_from_video_payload(spec: RenderSpec, payload: Mapping[str, Any]) -> RenderSpec:
    """Rebuild a RenderSpec from a corrected tela video payload (CLI/generation).

    Sampling/reference keys (``first_frame``/``last_frame``/``mask``/``refs``
    and the sampler scalars) stay in ``RenderSpec.sampling`` so the scheduler
    can rehydrate persisted ``refstore://`` tokens before the engine call.
    Previously only six sampler keys were restored and everything else
    (including a ``first_frame`` token) fell into ``extra``, which the worker
    never resolved and sent raw to tela (issue #9).
    """
    frames = payload.get("frames")
    try:
        new_frames = int(frames) if frames is not None else spec.frames
    except (TypeError, ValueError):
        new_frames = spec.frames
    original_sampling = dict(spec.sampling or {})
    sampling_keys = set(_SAMPLING_PAYLOAD_KEYS)
    for key in original_sampling:
        if key not in _LORA_SAMPLING_KEYS:
            sampling_keys.add(key)
    sampling: dict[str, Any] = {}
    for key, value in payload.items():
        if key in _INTERNAL_EXTRA_KEYS or key in _LORA_SAMPLING_KEYS:
            continue
        if key not in sampling_keys:
            continue
        if key in _STRUCTURAL_PAYLOAD_KEYS and key not in original_sampling:
            # Do not duplicate structural fields (e.g. refs) into sampling
            # unless the submitted spec actually kept them there.
            continue
        sampling[key] = value
    extra: dict[str, Any] = {}
    for key, value in payload.items():
        if key in _STRUCTURAL_PAYLOAD_KEYS or key in _INTERNAL_EXTRA_KEYS:
            continue
        if key in sampling or key in sampling_keys:
            continue
        if key in ("lora_modes", "lora_mode", "audio_window", "audio_range", "preset"):
            continue
        extra[key] = value
    preserved_keys = (
        "lora_modes",
        "lora_mode",
        "audio_window",
        "audio_range",
        "preset",
        "cli_args",
        "vram_gb",
        *_INTERNAL_EXTRA_KEYS,
    )
    for key in preserved_keys:
        if key in (spec.extra or {}):
            extra[key] = (spec.extra or {})[key]
    lora = spec.lora
    payload_lora = payload.get("lora")
    if isinstance(payload_lora, list) and len(payload_lora) == len(spec.lora):
        converted: list[tuple[str, float]] = []
        for (name, weight), entry in zip(spec.lora, payload_lora, strict=False):
            if isinstance(entry, str):
                path, _suffix = _split_lora_value(entry)
                if path:
                    converted.append((path, weight))
                    continue
            converted.append((name, weight))
        lora = tuple(converted)
    audio_path = spec.audio_path
    if spec.audio is AudioMode.PATH and isinstance(payload.get("audio"), str):
        audio_path = str(payload["audio"])
    refs = spec.refs
    payload_refs = payload.get("refs")
    if isinstance(payload_refs, list):
        refs = tuple(str(item) for item in payload_refs if isinstance(item, str))
    return replace(
        spec,
        frames=new_frames,
        refs=refs,
        sampling=sampling,
        extra=extra,
        lora=lora,
        audio_path=audio_path,
    )


def codepage_advice_for(
    text: str | None,
    *,
    args: Sequence[Any] | None = None,
    ops: PathOps | None = None,
) -> dict[str, Any] | None:
    """Return ``codepage_diagnostics`` when text looks like tela error 1113."""
    if not is_codepage_error(text):
        return None
    try:
        return codepage_diagnostics(text, args=list(args) if args else None, ops=ops)
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "platform": (ops.platform if ops is not None else sys.platform),
            "error_1113_detected": True,
            "messages": [],
            "error": f"{type(exc).__name__}: {exc}",
        }


def append_codepage_message(text: str, diagnostics: Mapping[str, Any] | None) -> str:
    if not diagnostics:
        return text
    messages = [str(item) for item in diagnostics.get("messages") or () if item]
    if not messages:
        return text
    return f"{text}（{messages[0]}）"


def _payload_path_args(payload: Mapping[str, Any]) -> list[str]:
    args: list[str] = []
    for key in (
        "refs",
        "lora",
        "first_frame",
        "last_frame",
        "controlnet",
        "mask",
        "audio",
        "text_encoder",
        "checkpoint",
    ):
        value = payload.get(key)
        if isinstance(value, str):
            args.append(value)
        elif isinstance(value, (list, tuple)):
            args.extend(str(item) for item in value if isinstance(item, str))
    return args


def resolve_capability_cache(
    cache: Any | None = None, *, env: Mapping[str, str] | None = None
) -> Any | None:
    """Resolve the binary capability cache (never defaults to the C: drive)."""
    if cache is not None:
        return cache
    source = os.environ if env is None else env
    raw = source.get("TELA_CAPS_CACHE")
    if raw and str(raw).strip():
        return str(raw).strip()
    data_root = source.get("TELA_DATA_ROOT")
    if data_root and str(data_root).strip():
        from . import tela_caps

        return tela_caps.default_cache_file(str(data_root).strip())
    return None


def probe_binary_capability_hints(
    executable: str | None,
    *,
    cache: Any | None = None,
    reader: Any | None = None,
    max_bytes: int | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Scan the tela binary for capability hints (P1-4); never raises.

    Returns ``None`` when no executable is configured or the file is absent,
    so existing doctor/HTTP probes keep working unchanged.
    """
    if not executable or not str(executable).strip():
        return None
    path = Path(str(executable).strip())
    try:
        if not path.is_file():
            return None
    except OSError:
        return None
    from . import tela_caps

    kwargs: dict[str, Any] = {
        "cache": resolve_capability_cache(cache, env=env),
        "reader": reader,
    }
    if max_bytes is not None:
        kwargs["max_bytes"] = max_bytes
    try:
        evidence = tela_caps.probe_tela_capabilities(path, **kwargs)
        return tela_caps.to_capability_hints(evidence)
    except Exception as exc:  # pragma: no cover - defensive
        return {
            "engine": "tela",
            "source": "binary_probe",
            "features": {},
            "notes": [f"binary capability probe failed: {type(exc).__name__}"],
            "error": f"{type(exc).__name__}: {exc}",
            "error_code": "probe_failed",
        }


def _result_from_json(spec: RenderSpec, data: Mapping[str, Any], elapsed: float) -> RenderResult:
    path = data.get("output_path") or data.get("output") or data.get("path")
    if not path:
        return RenderResult(
            success=False,
            elapsed=elapsed,
            metadata=dict(data),
            error="tela response has no output path",
            error_code="bad_response",
        )
    frames = data.get("frames", spec.frames)
    duration = data.get("duration")
    if duration is None and isinstance(frames, int):
        duration = frames / spec.fps
    audio = data.get("audio_present", data.get("has_audio"))
    return RenderResult(
        success=True,
        output_path=str(path),
        frames=frames,
        duration=duration,
        audio_present=audio,
        elapsed=elapsed,
        metadata=dict(data),
        sidecar_path=data.get("sidecar_path"),
    )


# ---------------------------------------------------------------------------
# Doctor parsing helpers
# ---------------------------------------------------------------------------
def parse_doctor_output(code: int, stdout: str, stderr: str = "") -> tuple[dict[str, Any] | None, str | None]:
    """Parse ``doctor --json`` stdout even when the process exited non-zero.

    Returns ``(doctor_dict_or_None, error_or_None)``.
    """
    text = (stdout or "").strip()
    if text:
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            return None, f"doctor --json stdout is not JSON (exit {code}): {exc}"
        if isinstance(parsed, dict):
            return parsed, None
        return None, f"doctor --json stdout is not a JSON object (exit {code})"
    detail = (stderr or "").strip()[:200]
    return None, f"doctor --json produced no JSON (exit {code})" + (f": {detail}" if detail else "")


def doctor_missing_components(doctor: Mapping[str, Any] | None) -> tuple[list[str], bool]:
    """Return ``(missing_components, models_field_present)`` from doctor JSON."""
    if not isinstance(doctor, Mapping):
        return [], False
    models = doctor.get("models")
    if not isinstance(models, Mapping):
        return [], False
    missing: list[str] = []
    raw_missing = models.get("missing_components")
    if isinstance(raw_missing, (list, tuple)):
        for item in raw_missing:
            label = str(item)
            if label and label not in missing:
                missing.append(label)
    checkpoints = models.get("checkpoints")
    if isinstance(checkpoints, list) and not checkpoints and "checkpoint" not in missing:
        missing.append("checkpoint")
    for key, label in (("text_encoders", "text_encoders"), ("vaes", "vae")):
        value = models.get(key)
        if isinstance(value, list) and not value and label not in missing:
            missing.append(label)
    # Normalise "vaes" -> "vae" if both present.
    if "vae" in missing and "vaes" in missing:
        missing.remove("vaes")
    return missing, True


# ---------------------------------------------------------------------------
# HTTP adapter
# ---------------------------------------------------------------------------
class TelaAdapter:
    """HTTP adapter for ``tela serve`` 0.5.20. Inject ``client`` in tests."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        name: str = "tela",
        client: httpx.Client | None = None,
        render_timeout: float = DEFAULT_RENDER_TIMEOUT,
        control_timeout: float = DEFAULT_CONTROL_TIMEOUT,
        doctor_runner: DoctorRunner | None = None,
        doctor_executable: str | None = None,
        cli_runner: CliRunner | None = None,
        env: Mapping[str, str] | None = None,
        api_key: str | None = None,
        api_key_header: str = API_KEY_HEADER_BEARER,
        allow_legacy_render: bool = False,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        path_ops: PathOps | None = None,
        alias_root: str | os.PathLike[str] | None = None,
        data_root: str | os.PathLike[str] | None = None,
        capability_reader: Any | None = None,
        capability_cache: Any | None = None,
        capability_probe: bool | None = None,
    ) -> None:
        resolved = base_url
        if resolved is None:
            resolved = os.getenv("TELA_ENGINE_URL") or DEFAULT_URL
        self.name = name
        self._base_url = resolved.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.Client(trust_env=False)
        self._render_timeout = render_timeout
        self._control_timeout = control_timeout
        self._doctor_runner = doctor_runner
        self._doctor_executable = doctor_executable
        self._cli_runner = cli_runner or default_cli_runner
        self._env = {"COMFYUI_MODELS": "off", **dict(env or {})}
        self._api_key = api_key or None
        mode = (api_key_header or "").strip().lower()
        if mode in ("x-api-key", "x_api_key", "x"):  # normalise
            self._api_key_header = API_KEY_HEADER_X
        elif mode in ("bearer", "authorization", "auth"):
            self._api_key_header = API_KEY_HEADER_BEARER
        else:
            raise ValueError("api_key_header must be 'bearer' or 'x-api-key'")
        self._allow_legacy_render = bool(allow_legacy_render)
        self._poll_interval = poll_interval
        self._path_ops = path_ops or PathOps()
        self._alias_root = alias_root
        self._data_root = data_root
        self._capability_reader = capability_reader
        self._capability_cache = capability_cache
        self._capability_probe_enabled = (
            _env_bool(None, "TELA_CAPS_PROBE", True)
            if capability_probe is None
            else bool(capability_probe)
        )
        self._last_capabilities: dict[str, Any] = {}

    def __repr__(self) -> str:  # never include the API key
        return (
            f"TelaAdapter(base_url={self._base_url!r}, allow_legacy_render={self._allow_legacy_render!r}, "
            f"api_key={'***' if self._api_key else None})"
        )

    __str__ = __repr__

    @property
    def base_url(self) -> str:
        return self._base_url

    def set_base_url(self, base_url: str) -> None:
        """Rebind this adapter to a different engine origin (e.g. port fallback)."""
        value = str(base_url).strip()
        if not value:
            raise ValueError("base_url must not be empty")
        self._base_url = value.rstrip("/")

    @property
    def allow_legacy_render(self) -> bool:
        return self._allow_legacy_render

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self._base_url}{path}"

    def _headers(self, *, for_url: str | None = None) -> dict[str, str]:
        if not self._api_key:
            return {}
        # Never leak the API key to an absolute URL outside the engine base URL.
        if for_url and (for_url.startswith("http://") or for_url.startswith("https://")):
            if not for_url.startswith(self._base_url):
                return {}
        if self._api_key_header == API_KEY_HEADER_X:
            return {"X-API-Key": self._api_key}
        return {"Authorization": f"Bearer {self._api_key}"}

    # -- health / free ---------------------------------------------------
    def health(self) -> HealthReport:
        started = time.monotonic()
        try:
            resp = self._client.get(self._url("/health"), headers=self._headers(), timeout=self._control_timeout)
        except Exception as exc:
            err = _map_exception(exc, secret=self._api_key)
            return HealthReport(ok=False, status=err.code, error=str(err))
        latency = time.monotonic() - started
        if resp.status_code >= 400:
            err = _map_http_error(resp, secret=self._api_key)
            return HealthReport(ok=False, status=err.code, error=str(err), latency=latency)
        data = _json_or_empty(resp, secret=self._api_key)
        if not data:
            return HealthReport(
                ok=False,
                status="bad_response",
                error="tela /health returned no JSON object",
                latency=latency,
            )
        raw_status = data.get("status")
        status = str(raw_status) if raw_status is not None else "unknown"
        ready = data.get("ready")
        ok_flag = data.get("ok")
        # Only ready is True and ok is not False counts as usable.
        usable = ready is True and ok_flag is not False
        detail = dict(data)
        detail.setdefault("ready", ready)
        error = None
        if not usable:
            if ready is False:
                error = f"tela not ready (status={status}, ready=false)"
            elif ok_flag is False:
                error = f"tela reports ok=false (status={status})"
            else:
                error = f"tela health missing ready=true (status={status})"
        return HealthReport(ok=usable, status=status, detail=detail, error=error, latency=latency)

    def free(self) -> FreeResult:
        try:
            # Unloading weights takes >10s on the RTX 6000D (~21 GB); the
            # 10s control timeout fires while the server is still freeing.
            resp = self._client.post(
                self._url("/free"),
                headers=self._headers(),
                timeout=max(self._control_timeout, DEFAULT_FREE_TIMEOUT),
            )
        except Exception as exc:
            err = _map_exception(exc, secret=self._api_key)
            return FreeResult(ok=False, error=str(err), code=err.code, retryable=err.retryable)
        if resp.status_code >= 400:
            err = _map_http_error(resp, secret=self._api_key)
            return FreeResult(ok=False, error=str(err), code=err.code, retryable=err.retryable)
        data = _json_or_empty(resp, secret=self._api_key)
        freed = None
        for key in ("freed_mb", "freed_vram_mb", "free_mb"):
            if isinstance(data.get(key), (int, float)):
                freed = int(data[key])
                break
        if freed is None and isinstance(data.get("freed_bytes"), (int, float)):
            freed = int(int(data["freed_bytes"]) / (1024 * 1024))
        return FreeResult(ok=True, freed_mb=freed)

    # -- metrics / models -------------------------------------------------
    def metrics(self) -> dict[str, float]:
        resp = self._request("GET", "/metrics", timeout=self._control_timeout)
        return parse_prometheus(resp.text)

    def list_models(self) -> list[dict[str, Any]]:
        data = self._request_json("GET", "/v1/models", timeout=self._control_timeout)
        items = data.get("data")
        if not isinstance(items, list):
            raise TelaError(
                "tela /v1/models response has no data list",
                code="bad_response",
                retryable=False,
            )
        return [dict(item) for item in items if isinstance(item, Mapping)]

    def get_model(self, model_id: str = DEFAULT_MODEL) -> dict[str, Any]:
        data = self._request_json("GET", f"/v1/models/{quote(str(model_id), safe='')}", timeout=self._control_timeout)
        if isinstance(data.get("data"), Mapping):
            data = dict(data["data"])
        return dict(data)

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = self._url(path)
        headers = {**self._headers(for_url=url), **dict(kwargs.pop("headers", {}) or {})}
        try:
            resp = self._client.request(method, url, headers=headers or None, **kwargs)
        except Exception as exc:
            raise _map_exception(exc, secret=self._api_key) from exc
        if resp.status_code >= 400:
            raise _map_http_error(resp, secret=self._api_key)
        return resp

    def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        resp = self._request(method, path, **kwargs)
        data = _json_or_empty(resp, secret=self._api_key)
        if not data:
            raise TelaError(
                f"tela {method} {path} returned no JSON object",
                code="bad_response",
                retryable=False,
            )
        return data

    def _prepared_doctor_executable(self) -> str | None:
        executable = self._doctor_executable
        # Keep the original executable path on Windows: tela 0.5.20 resolves
        # its bundled assets/tokenizer relative to the executable, and an
        # isolated hardlink alias has no assets/ sibling.
        return executable

    def _runner_env(self) -> dict[str, str]:
        if not self._path_ops.is_windows():
            return dict(self._env)
        try:
            prepared = prepare_tela_paths(
                env=self._env,
                alias_root=self._alias_root,
                data_root=self._data_root,
                create_missing=True,
                ops=self._path_ops,
            )
        except Exception:  # pragma: no cover - defensive
            return dict(self._env)
        return dict(prepared.env)

    # -- probe -----------------------------------------------------------
    def _run_doctor(self, notes: list[str]) -> tuple[dict[str, Any], str | None]:
        if self._doctor_runner is not None:
            try:
                result = self._doctor_runner(self._control_timeout * 3)
            except Exception as exc:
                notes.append(f"doctor --json failed: {_scrub(str(exc), self._api_key)}")
                return {}, None
            return self._normalize_doctor_result(result, notes)
        if self._doctor_executable:
            executable = self._prepared_doctor_executable() or self._doctor_executable
            args = [executable, "doctor", "--json"]
            try:
                code, out, err = self._cli_runner(
                    args, self._runner_env(), self._control_timeout * 3
                )
            except Exception as exc:
                notes.append(f"doctor --json failed: {_scrub(str(exc), self._api_key)}")
                return {}, None
            return self._normalize_doctor_result((code, out, err), notes)
        notes.append("doctor --json not configured")
        return {}, None

    def _normalize_doctor_result(self, result: Any, notes: list[str]) -> tuple[dict[str, Any], str | None]:
        if isinstance(result, Mapping):
            return dict(result), None
        if isinstance(result, str):
            doctor, error = parse_doctor_output(0, result, "")
        elif isinstance(result, (tuple, list)) and len(result) >= 2:
            code = int(result[0] or 0)
            stdout = result[1] or ""
            stderr = result[2] if len(result) > 2 else ""
            doctor, error = parse_doctor_output(code, str(stdout), str(stderr))
            if doctor is not None and code != 0:
                notes.append(f"doctor exited {code}; parsed stdout JSON anyway")
                if isinstance(doctor.get("ok"), bool) and doctor.get("ok") is False:
                    notes.append("doctor ok=false")
            elif doctor is None and code != 0:
                notes.append(f"doctor exited {code}: {_scrub(str(stderr)[:200], self._api_key)}")
        else:
            return {}, None
        if error:
            notes.append(f"doctor --json failed: {error}")
            return {}, error
        return doctor or {}, None

    def _fetch_model_caps(self, notes: list[str]) -> tuple[dict[str, Any], bool]:
        try:
            model = self.get_model(DEFAULT_MODEL)
        except EngineError as exc:
            # With checkpoints loaded, tela 0.5.x lists them by filename and
            # GET /v1/models/tela returns 404 model_not_found; fall back to the
            # first entry of GET /v1/models so capabilities are still probed.
            try:
                models = self.list_models()
            except EngineError:
                notes.append(f"models capabilities unavailable: {_scrub(str(exc), self._api_key)}")
                return {}, False
            if not models:
                notes.append(f"models capabilities unavailable: {_scrub(str(exc), self._api_key)}")
                return {}, False
            model = models[0]
            notes.append(
                f"/v1/models/{DEFAULT_MODEL} unavailable ({_scrub(str(exc), self._api_key)}); "
                f"using /v1/models[0] id={model.get('id')!r}"
            )
        caps = model.get("capabilities")
        return (dict(caps) if isinstance(caps, Mapping) else {}), isinstance(caps, Mapping)

    def probe(self) -> CapabilityReport:
        notes: list[str] = []
        health = self.health()
        notes.append(f"health status={health.status} ok={health.ok}")
        doctor, doctor_error = self._run_doctor(notes)

        version = doctor.get("version") or health.detail.get("version")
        abi = doctor.get("abi_version")
        if abi is None:
            abi = health.detail.get("abi_version")
        missing, models_known = doctor_missing_components(doctor)
        doctor_ok: bool | None = doctor.get("ok") if isinstance(doctor.get("ok"), bool) else None
        if doctor:
            if doctor_ok is False:
                notes.append("doctor ok=false")
            if not models_known:
                notes.append("doctor JSON missing models field")
            if missing:
                notes.append("models missing: " + ", ".join(missing))
            if "version" not in doctor:
                notes.append("doctor JSON missing version field")
        elif doctor_error is None and self._doctor_runner is None and not self._doctor_executable:
            notes.append("doctor --json not configured; probe is unverified")

        caps, caps_known = self._fetch_model_caps(notes)
        features: dict[str, Tri] = {
            "http_health": Tri.YES,
            "http_free": Tri.YES,
            "v1_videos": Tri.YES,
            "v1_images": Tri.YES,
            "metrics": Tri.YES,
            "legacy_render": Tri.YES if self._allow_legacy_render else Tri.NO,
            "audio_path": _tri(caps.get("audio")) if caps_known else Tri.UNKNOWN,
            "image": _tri(caps.get("image")) if caps_known else Tri.UNKNOWN,
            "video": _tri(caps.get("video")) if caps_known else Tri.UNKNOWN,
            "controlnet": _tri(caps.get("controlnet")) if caps_known else Tri.UNKNOWN,
            "dials": _tri(caps.get("dials")) if caps_known else Tri.UNKNOWN,
            "sidecar": Tri.UNKNOWN,
        }
        notes.append(
            "async_render=yes via /v1/videos; progress=yes (job.progress integer percent + SSE "
            "progress/completed events); cancel=yes via DELETE /v1/videos/{id} for queued, "
            "in_progress and completed jobs (409 conflict surfaced as non-retryable)"
        )
        if caps_known and caps.get("video") is False:
            notes.append("/v1/models/tela advertises video=false (no video checkpoint loaded)")

        verified = bool(
            health.ok and doctor_ok is True and models_known and not missing
        )
        error: str | None = None
        if health.error:
            error = health.error
        elif not health.ok:
            error = f"tela not ready (status={health.status})"
        elif doctor_error:
            error = doctor_error
        elif doctor_ok is False:
            suffix = f": missing {', '.join(missing)}" if missing else ""
            error = f"doctor ok=false{suffix}"
        elif missing:
            error = "doctor reports missing models: " + ", ".join(missing)
        elif doctor and not models_known:
            error = "doctor JSON missing models field"

        report = CapabilityReport(
            engine=self.name,
            version=str(version) if version is not None else None,
            abi_version=str(abi) if abi is not None else None,
            features=features,
            sync_render=Tri.YES if self._allow_legacy_render else Tri.NO,
            async_render=Tri.YES,
            progress=Tri.YES,
            cancel=Tri.YES,
            doctor=doctor,
            missing=tuple(missing),
            verified=verified,
            notes=tuple(notes),
            error=error,
        )
        if self._capability_probe_enabled:
            binary = (
                self._doctor_executable
                or os.getenv("TELA_SERVE_EXECUTABLE")
                or os.getenv("TELA_DOCTOR_EXECUTABLE")
            )
            hints = probe_binary_capability_hints(
                binary,
                cache=self._capability_cache,
                reader=self._capability_reader,
            )
            if hints is not None:
                report = report.merge_capability_hints(hints)
        self._last_capabilities = {
            key: value.value for key, value in report.features.items()
        }
        return report

    # -- images -----------------------------------------------------------
    def generate_image(self, spec: RenderSpec) -> ImageResult:
        started = time.monotonic()
        try:
            payload = build_image_payload(spec)
        except TelaError as exc:
            return ImageResult(
                ok=False,
                elapsed=time.monotonic() - started,
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
            )
        try:
            resp = self._client.post(
                self._url("/v1/images/generations"),
                json=payload,
                headers=self._headers() or None,
                timeout=self._render_timeout,
            )
        except Exception as exc:
            err = _map_exception(exc, secret=self._api_key)
            return ImageResult(
                ok=False,
                elapsed=time.monotonic() - started,
                error=str(err),
                error_code=err.code,
                retryable=err.retryable,
            )
        elapsed = time.monotonic() - started
        if resp.status_code >= 400:
            err = _map_http_error(resp, secret=self._api_key)
            raw = _json_or_empty(resp, secret=self._api_key)
            return ImageResult(
                ok=False,
                elapsed=elapsed,
                raw=raw,
                error=str(err),
                error_code=err.code,
                retryable=err.retryable,
            )
        data = _json_or_empty(resp, secret=self._api_key)
        return self._parse_image_response(data, elapsed)

    @staticmethod
    def _parse_image_response(data: Mapping[str, Any], elapsed: float) -> ImageResult:
        first: Mapping[str, Any] = {}
        items = data.get("data")
        if isinstance(items, list) and items and isinstance(items[0], Mapping):
            first = items[0]
        b64 = first.get("b64_json") if isinstance(first.get("b64_json"), str) else None
        b64 = b64 or (data.get("b64_json") if isinstance(data.get("b64_json"), str) else None)
        url = first.get("url") if isinstance(first.get("url"), str) else None
        url = url or (data.get("url") if isinstance(data.get("url"), str) else None)
        output_path = data.get("output_path") or data.get("path") or data.get("output")
        image_id = (
            first.get("id")
            or data.get("id")
            or data.get("image_id")
            or data.get("asset_id")
            or data.get("job_id")
        )
        status = (
            first.get("status")
            or data.get("status")
            or data.get("job_status")
        )
        if status is None and (b64 or url or output_path):
            status = "completed"
        if not any([image_id, b64, url, output_path, status]):
            return ImageResult(
                ok=False,
                elapsed=elapsed,
                raw=dict(data),
                error="tela images response has no recognized fields",
                error_code="bad_response",
                retryable=True,
            )
        return ImageResult(
            ok=True,
            image_id=str(image_id) if image_id is not None else None,
            status=str(status) if status is not None else None,
            output_path=str(output_path) if output_path else None,
            b64_json=b64,
            url=url,
            elapsed=elapsed,
            raw=dict(data),
        )

    def image_content_url(self, image_id: str) -> str:
        return self._url(f"/v1/images/{quote(str(image_id), safe='')}/content")

    def download_image_content(self, image_id: str, dest: str | Path | None = None) -> Path | bytes:
        return self._download_artifact(self.image_content_url(image_id), dest)

    # -- videos -----------------------------------------------------------
    def _prepare_video(
        self, spec: RenderSpec, *, context: RuleContext | None = None
    ) -> PreparedVideoSubmission:
        return prepare_video_submission(
            spec,
            context=context,
            env={**self._env},
            capabilities=self._last_capabilities or None,
            ops=self._path_ops,
            alias_root=self._alias_root,
            data_root=self._data_root,
        )

    def _submit_video_prepared(self, prepared: PreparedVideoSubmission) -> VideoJob:
        data = self._request_json(
            "POST", "/v1/videos", json=prepared.payload, timeout=self._render_timeout
        )
        return self._parse_video_job(data, None)

    def submit_video(self, spec: RenderSpec) -> VideoJob:
        prepared = self._prepare_video(spec)
        if not prepared.ok:
            first = prepared.errors[0]
            raise TelaError(
                str(first.get("message") or "invalid tela video options"),
                code=str(first.get("code") or "invalid_request"),
                retryable=False,
                param=str(first["option"]) if first.get("option") else None,
            )
        return self._submit_video_prepared(prepared)

    def get_video(self, job_id: str) -> VideoJob:
        data = self._request_json(
            "GET", f"/v1/videos/{quote(str(job_id), safe='')}", timeout=self._control_timeout
        )
        return self._parse_video_job(data, str(job_id))

    @staticmethod
    def _parse_video_job(data: Mapping[str, Any], fallback_id: str | None) -> VideoJob:
        body: Mapping[str, Any] = data
        if "status" not in body and isinstance(data.get("data"), Mapping):
            body = data["data"]  # type: ignore[assignment]
        if "status" not in body and isinstance(data.get("video"), Mapping):
            body = data["video"]  # type: ignore[assignment]
        status = body.get("status")
        if not isinstance(status, str) or not status.strip():
            raise TelaError(
                "tela video job response has no status field",
                code="bad_response",
                retryable=False,
            )
        job_id = body.get("id") or body.get("job_id") or body.get("video_id") or fallback_id
        progress = body.get("progress")
        progress = float(progress) if isinstance(progress, (int, float)) and not isinstance(progress, bool) else None
        error = body.get("error")
        error_code = body.get("error_code") or body.get("code")
        if isinstance(error, Mapping):
            envelope = parse_error_envelope({"error": error})
            error_code = error_code or envelope.get("code") or error.get("code")
            error = envelope.get("message") or error.get("message") or json.dumps(dict(error))
        error = str(error) if error not in (None, "") else None
        if error_code is not None:
            error_code = str(error_code)
        elapsed = body.get("elapsed_s")
        elapsed = float(elapsed) if isinstance(elapsed, (int, float)) else None
        return VideoJob(
            job_id=str(job_id) if job_id is not None else None,
            status=status.strip(),
            progress=progress,
            created_at=body.get("created_at"),
            completed_at=body.get("completed_at"),
            expires_at=body.get("expires_at"),
            error=error,
            error_code=error_code,
            elapsed_s=elapsed,
            raw=dict(body),
        )

    def content_url(self, job_id: str) -> str:
        return self._url(f"/v1/videos/{quote(str(job_id), safe='')}/content")

    def download_content(self, job_id: str, dest: str | Path | None = None) -> Path | bytes:
        return self._download_artifact(self.content_url(job_id), dest)

    def _download_artifact(self, url: str, dest: str | Path | None) -> Path | bytes:
        headers = self._headers(for_url=url)
        try:
            with self._client.stream(
                "GET", url, headers=headers or None, timeout=self._render_timeout
            ) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    raise _map_http_error(resp, secret=self._api_key)
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_bytes():
                    if chunk:
                        chunks.append(chunk)
                        size += len(chunk)
        except EngineError:
            raise
        except Exception as exc:
            raise _map_exception(exc, secret=self._api_key) from exc
        if size == 0:
            raise TelaError("tela artifact content is empty", code="bad_response", retryable=True)
        data = b"".join(chunks)
        if dest is None:
            return data
        return _atomic_write_bytes(dest, data)

    def cancel_video(self, job_id: str) -> CancelResult:
        """Cancel/delete a video job via ``DELETE /v1/videos/{id}``.

        Verified against tela 0.5.20 on the RTX 6000D host: DELETE is accepted
        for queued, in-progress and completed jobs and returns
        ``{"deleted": true, "id": ..., "object": "video.deleted"}``; the job
        then disappears from ``GET /v1/videos/{id}``. A 409 conflict
        (``cannot delete a video job while in_progress``) is surfaced as a
        non-retryable failure.
        """
        try:
            job = self.get_video(job_id)
        except EngineError as exc:
            return CancelResult(
                ok=False,
                supported=False,
                status="not_found" if getattr(exc, "http_status", None) == 404 else "error",
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
            )
        try:
            resp = self._request(
                "DELETE", f"/v1/videos/{quote(str(job_id), safe='')}", timeout=self._control_timeout
            )
        except EngineError as exc:
            return CancelResult(
                ok=False,
                supported=getattr(exc, "http_status", None) != 409,
                status=job.status,
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
                raw=dict(job.raw),
            )
        raw = _json_or_empty(resp, secret=self._api_key)
        return CancelResult(ok=True, deleted=True, supported=True, status=job.status, raw=raw)

    # -- wait -------------------------------------------------------------
    def _progress_callback(
        self,
        on_progress: ProgressCallback | None,
        value: Any,
        message: str,
    ) -> None:
        if on_progress is None or not isinstance(value, (int, float)) or isinstance(value, bool):
            return
        if isinstance(value, int):
            # tela 0.5.20 reports progress as an integer percentage 0..100.
            frac = value / 100.0
        else:
            frac = float(value)
            if frac > 1.0:
                frac = frac / 100.0 if frac <= 100.0 else 1.0
        frac = max(0.0, min(1.0, frac))
        on_progress(frac, message)

    def wait_for_video(
        self,
        job_id: str,
        *,
        timeout: float = DEFAULT_RENDER_TIMEOUT,
        poll_interval: float | None = None,
        use_sse: bool = True,
        on_progress: ProgressCallback | None = None,
        cancel: CancelToken | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> VideoJob:
        clock = clock or time.monotonic
        sleep = sleep or time.sleep
        interval = self._poll_interval if poll_interval is None else poll_interval
        deadline = clock() + max(0.0, timeout)
        if cancel is not None and cancel.cancelled:
            return self._local_cancelled(job_id)
        if use_sse:
            sse_result = self._wait_sse(
                job_id,
                deadline=deadline,
                timeout=timeout,
                on_progress=on_progress,
                cancel=cancel,
                clock=clock,
            )
            if sse_result is not None:
                return sse_result
        # Poll fallback (or explicit poll mode).
        while True:
            if cancel is not None and cancel.cancelled:
                return self._local_cancelled(job_id)
            job = self.get_video(job_id)
            self._progress_callback(on_progress, job.progress, job.status)
            if job.is_terminal:
                if job.succeeded and on_progress is not None and job.progress != 1.0:
                    on_progress(1.0, "completed")
                return job
            remaining = deadline - clock()
            if remaining <= 0:
                raise EngineTimeout(
                    f"timed out waiting for tela video job {job_id} after {timeout}s "
                    f"(last status={job.status})"
                )
            sleep(min(max(interval, 0.0), remaining))

    def _local_cancelled(self, job_id: str) -> VideoJob:
        return VideoJob(
            job_id=job_id,
            status="cancelled",
            error="cancelled locally while waiting; the engine-side job must be stopped with DELETE /v1/videos/{id}",
            error_code="local_cancelled",
            raw={"_local_cancelled": True},
        )

    def _job_from_event(self, job_id: str, event: SseEvent) -> VideoJob | None:
        payload = event.json if isinstance(event.json, Mapping) else {}
        if event.kind == "completed":
            status = str(payload.get("status") or "completed")
        elif event.kind == "failed":
            status = str(payload.get("status") or "failed")
        elif event.kind == "cancelled":
            status = str(payload.get("status") or "cancelled")
        else:
            return None
        try:
            return VideoJob(
                job_id=str(payload.get("id") or payload.get("job_id") or job_id),
                status=status,
                progress=payload.get("progress") if isinstance(payload.get("progress"), (int, float)) else None,
                error=(str(payload.get("error")) if payload.get("error") else None),
                error_code=(str(payload.get("code") or payload.get("error_code") or "") or None),
                raw=dict(payload),
            )
        except Exception:
            return None

    def _wait_sse(
        self,
        job_id: str,
        *,
        deadline: float,
        timeout: float,
        on_progress: ProgressCallback | None,
        cancel: CancelToken | None,
        clock: Callable[[], float],
    ) -> VideoJob | None:
        """Consume ``/v1/videos/{id}/events``; return None to fall back to polling."""
        url = self._url(f"/v1/videos/{quote(str(job_id), safe='')}/events")
        headers = {**self._headers(for_url=url), "Accept": "text/event-stream"}
        parser = SSEParser()
        remaining = max(0.0, deadline - clock())
        try:
            with self._client.stream(
                "GET", url, headers=headers, timeout=remaining if remaining > 0 else timeout
            ) as resp:
                if resp.status_code in (404, 405, 501):
                    return None  # SSE endpoint unavailable -> poll
                if resp.status_code >= 400:
                    resp.read()
                    err = _map_http_error(resp, secret=self._api_key)
                    if err.retryable and resp.status_code in (500, 502, 503, 504):
                        return None
                    raise err
                for line in resp.iter_lines():
                    if cancel is not None and cancel.cancelled:
                        return self._local_cancelled(job_id)
                    for event in parser.feed(line):
                        result = self._handle_sse_event(job_id, event, on_progress)
                        if result is not None:
                            return result
                    if clock() > deadline:
                        raise EngineTimeout(
                            f"timed out waiting for tela video job {job_id} events after {timeout}s"
                        )
                for event in parser.flush():
                    result = self._handle_sse_event(job_id, event, on_progress)
                    if result is not None:
                        return result
        except EngineError:
            raise
        except Exception as exc:
            mapped = _map_exception(exc, secret=self._api_key)
            if isinstance(mapped, EngineUnavailable):
                return None
            raise mapped from exc
        return None

    def _handle_sse_event(
        self,
        job_id: str,
        event: SseEvent,
        on_progress: ProgressCallback | None,
    ) -> VideoJob | None:
        if event.kind == "progress":
            payload = event.json if isinstance(event.json, Mapping) else {}
            self._progress_callback(
                on_progress,
                payload.get("progress"),
                str(payload.get("status") or event.event or "progress"),
            )
            return None
        if event.kind == "heartbeat" or event.kind == "unknown":
            return None
        # Terminal event: prefer authoritative GET /v1/videos/{id}.
        try:
            return self.get_video(job_id)
        except EngineError:
            return self._job_from_event(job_id, event)

    # -- legacy render opt-in ---------------------------------------------
    def _render_legacy(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None,
        on_progress: ProgressCallback | None,
    ) -> RenderResult:
        started = time.monotonic()
        try:
            resp = self._client.post(
                self._url("/render"),
                json=build_render_payload(spec),
                headers=self._headers() or None,
                timeout=self._render_timeout,
            )
        except Exception as exc:
            err = _map_exception(exc, secret=self._api_key)
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(err),
                error_code=err.code,
                retryable=err.retryable,
            )
        elapsed = time.monotonic() - started
        if resp.status_code >= 400:
            err = _map_http_error(resp, secret=self._api_key)
            return RenderResult(
                success=False,
                elapsed=elapsed,
                error=str(err),
                error_code=err.code,
                retryable=err.retryable,
            )
        data = _json_or_empty(resp, secret=self._api_key)
        if on_progress:
            on_progress(1.0, "done")
        return _result_from_json(spec, data, elapsed)

    # -- render -----------------------------------------------------------
    def render(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> RenderResult:
        if cancel is not None and cancel.cancelled:
            return RenderResult(
                success=False, error="cancelled", error_code="cancelled", retryable=False, cancelled=True
            )
        if self._allow_legacy_render:
            return self._render_legacy(spec, cancel=cancel, on_progress=on_progress)
        if _spec_kind(spec) == "image":
            return self._render_image(spec, on_progress=on_progress)
        return self._render_video(spec, cancel=cancel, on_progress=on_progress)

    def _render_image(self, spec: RenderSpec, *, on_progress: ProgressCallback | None) -> RenderResult:
        started = time.monotonic()
        img = self.generate_image(spec)
        base_meta = {"image": img.metadata(), "endpoint": "/v1/images/generations"}
        raw = img.raw if isinstance(img.raw, Mapping) else {}
        model_name = raw.get("model")
        if isinstance(model_name, str) and model_name.strip():
            base_meta["model"] = model_name.strip()
            if model_name.strip().lower().endswith(".safetensors"):
                base_meta["checkpoint"] = model_name.strip()
        if not img.ok:
            image_error = img.error or "tela image render failed"
            codepage = codepage_advice_for(image_error, ops=self._path_ops)
            if codepage is not None:
                base_meta["codepage_diagnostics"] = codepage
                image_error = append_codepage_message(image_error, codepage)
            return RenderResult(
                success=False,
                elapsed=img.elapsed or time.monotonic() - started,
                error=image_error,
                error_code=img.error_code,
                retryable=img.retryable,
                metadata=base_meta,
            )
        dest = _output_destination(spec, ".png")
        try:
            if img.b64_json:
                try:
                    data = base64.b64decode(img.b64_json)
                except (binascii.Error, ValueError) as exc:
                    raise TelaError(
                        f"tela images response has invalid b64_json: {exc}",
                        code="bad_response",
                        retryable=True,
                    ) from exc
                _atomic_write_bytes(dest, data)
                path = str(dest)
            elif img.url:
                url = self._url(img.url)
                downloaded = self._download_artifact(url, dest)
                path = str(downloaded)
            elif img.image_id:
                path = str(self.download_image_content(img.image_id, dest))
            elif img.output_path:
                path = str(img.output_path)
            else:
                return RenderResult(
                    success=False,
                    elapsed=img.elapsed,
                    error="tela images response has no artifact (no b64_json/url/image id)",
                    error_code="no_artifact",
                    retryable=True,
                    metadata=base_meta,
                )
        except EngineError as exc:
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
                metadata=base_meta,
            )
        if on_progress:
            on_progress(1.0, "completed")
        return RenderResult(
            success=True,
            output_path=path,
            frames=1,
            duration=1 / spec.fps if spec.fps else None,
            audio_present=False,
            elapsed=img.elapsed or time.monotonic() - started,
            metadata=base_meta,
            status=img.status,
        )

    def _render_video(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None,
        on_progress: ProgressCallback | None,
    ) -> RenderResult:
        started = time.monotonic()
        job_id: str | None = None
        prepared = self._prepare_video(spec)
        prepared_meta = prepared.metadata()
        if not prepared.ok:
            first = prepared.errors[0]
            message = str(first.get("message") or "invalid tela video options")
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=message,
                error_code=str(first.get("code") or "invalid_request"),
                retryable=False,
                metadata={
                    **prepared_meta,
                    "diagnosis": error_detail(message),
                },
            )
        effective_spec = prepared.spec
        try:
            job = self._submit_video_prepared(prepared)
            job_id = job.job_id
            if not job_id:
                return RenderResult(
                    success=False,
                    elapsed=time.monotonic() - started,
                    error="tela /v1/videos response has no job id",
                    error_code="bad_response",
                    retryable=False,
                    metadata={
                        **prepared_meta,
                        "job": dict(job.raw),
                        "endpoint": "/v1/videos",
                    },
                )
            self._progress_callback(on_progress, job.progress, job.status)
            final = job
            if not final.is_terminal:
                final = self.wait_for_video(
                    job_id,
                    timeout=self._render_timeout,
                    on_progress=on_progress,
                    cancel=cancel,
                )
            meta = {
                **prepared_meta,
                "job_id": job_id,
                "status": final.status,
                "video": dict(final.raw),
                "endpoint": "/v1/videos",
            }
            raw_job = final.raw if isinstance(final.raw, Mapping) else {}
            model_name = raw_job.get("model")
            if isinstance(model_name, str) and model_name.strip():
                meta["model"] = model_name.strip()
                if model_name.strip().lower().endswith(".safetensors"):
                    meta["checkpoint"] = model_name.strip()
            lora_value = raw_job.get("lora") or raw_job.get("loras")
            if lora_value:
                meta["lora"] = lora_value
            preset_value = raw_job.get("preset")
            if isinstance(preset_value, str) and preset_value.strip():
                meta["preset"] = preset_value.strip()
            if final.local_cancelled:
                # Local cancel stops our wait; ask the engine to stop the job
                # too via DELETE /v1/videos/{id} instead of only dropping the
                # connection or killing the serve process.
                if job_id:
                    cancel_result = self.cancel_video(job_id)
                    meta["cancel"] = cancel_result.to_dict()
                    if cancel_result.ok and cancel_result.deleted:
                        meta["engine_cancel_confirmed"] = True
                return RenderResult(
                    success=False,
                    elapsed=time.monotonic() - started,
                    error=final.error or "cancelled",
                    error_code="local_cancelled",
                    retryable=False,
                    cancelled=True,
                    metadata=meta,
                    job_id=job_id,
                    status="cancelled",
                )
            if final.failed:
                retryable = (final.error_code or "").lower() in ("oom", "service_unavailable", "timeout")
                failure_text = final.error or f"tela video job {job_id} failed"
                codepage = codepage_advice_for(
                    failure_text,
                    args=_payload_path_args(prepared.payload),
                    ops=self._path_ops,
                )
                if codepage is not None:
                    meta["codepage_diagnostics"] = codepage
                    failure_text = append_codepage_message(failure_text, codepage)
                meta["diagnosis"] = error_detail(failure_text)
                return RenderResult(
                    success=False,
                    elapsed=time.monotonic() - started,
                    error=failure_text,
                    error_code=final.error_code or "job_failed",
                    retryable=retryable,
                    metadata=meta,
                    job_id=job_id,
                    status=final.status,
                )
            if final.cancelled:
                cancelled_text = final.error or "tela video job cancelled"
                codepage = codepage_advice_for(
                    cancelled_text,
                    args=_payload_path_args(prepared.payload),
                    ops=self._path_ops,
                )
                if codepage is not None:
                    meta["codepage_diagnostics"] = codepage
                    cancelled_text = append_codepage_message(cancelled_text, codepage)
                meta["diagnosis"] = error_detail(cancelled_text)
                return RenderResult(
                    success=False,
                    elapsed=time.monotonic() - started,
                    error=cancelled_text,
                    error_code=final.error_code or "cancelled",
                    retryable=False,
                    cancelled=True,
                    metadata=meta,
                    job_id=job_id,
                    status=final.status,
                )
            if not final.succeeded:
                unknown_text = f"tela video job ended in unrecognized status: {final.status}"
                meta["diagnosis"] = error_detail(unknown_text)
                return RenderResult(
                    success=False,
                    elapsed=time.monotonic() - started,
                    error=unknown_text,
                    error_code="unknown_status",
                    retryable=False,
                    metadata=meta,
                    job_id=job_id,
                    status=final.status,
                )
            dest = _output_destination(effective_spec, ".mp4")
            self.download_content(job_id, dest)
            if on_progress:
                on_progress(1.0, "completed")
            effective_frames = int(prepared.frame_plan["effective_frames"])
            return RenderResult(
                success=True,
                output_path=str(dest),
                frames=effective_frames,
                duration=effective_spec.duration if spec.fps else None,
                audio_present=self._audio_present(final.raw),
                elapsed=time.monotonic() - started,
                metadata=meta,
                job_id=job_id,
                status=final.status,
            )
        except EngineError as exc:
            failure_text = str(exc)
            failure_meta: dict[str, Any] = {
                **prepared_meta,
                **({"job_id": job_id} if job_id else {}),
            }
            codepage = codepage_advice_for(
                failure_text,
                args=_payload_path_args(prepared.payload),
                ops=self._path_ops,
            )
            if codepage is not None:
                failure_meta["codepage_diagnostics"] = codepage
                failure_text = append_codepage_message(failure_text, codepage)
            failure_meta["diagnosis"] = error_detail(failure_text)
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=failure_text,
                error_code=exc.code,
                retryable=exc.retryable,
                metadata=failure_meta,
                job_id=job_id,
            )

    @staticmethod
    def _audio_present(raw: Mapping[str, Any]) -> bool | None:
        for key in ("audio_present", "has_audio", "audio"):
            value = raw.get(key)
            if isinstance(value, bool):
                return value
        return None


# ---------------------------------------------------------------------------
# CLI adapter
# ---------------------------------------------------------------------------
def default_cli_runner(args: Sequence[str], env: Mapping[str, str], timeout: float) -> tuple[int, str, str]:
    # ``env`` only carries the injected overrides (COMFYUI_MODELS=off + TELA_*),
    # so merge the parent environment; otherwise the child loses TELA_MODELS,
    # TELA_CACHE, TEMP/TMP, USERPROFILE, PATH and SystemRoot (tela would fall
    # back to C: defaults).
    child_env = {**os.environ, **{str(k): str(v) for k, v in dict(env).items()}}
    if sys.platform == "win32":
        try:
            child_env = prepare_tela_paths(env=child_env, create_missing=True).env
        except Exception:  # pragma: no cover - defensive
            pass
    try:
        proc = subprocess.run(list(args), env=child_env, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise EngineTimeout(f"tela render timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise EngineUnavailable(f"tela executable not found: {exc}") from exc
    return proc.returncode, proc.stdout, proc.stderr


_CLI_EXTRA_FLAGS: Mapping[str, str] = {
    "preset": "--preset",
    "models": "--models",
    "window_frames": "--window-frames",
    "window_overlap": "--window-overlap",
    "window_rope": "--window-rope",
    "window_blend": "--window-blend",
    "vram_budget": "--vram-budget",
    "ram_budget": "--ram-budget",
    "gpu_limit": "--gpu-limit",
    "crf": "--crf",
    "pix_fmt": "--pix-fmt",
    "preview": "--preview",
    "preview_scale": "--preview-scale",
    "first_frame": "--first-frame",
    "last_frame": "--last-frame",
    "mask": "--mask",
    "denoise": "--denoise",
    "controlnet": "--controlnet",
    "upscaler": "--upscaler",
    "remake": "--remake",
    "width": "--width",
    "height": "--height",
    "size": "--size",
    "text_encoder": "--text-encoder",
    "image_vae": "--image-vae",
    "qkv_chunk": "--qkv-chunk",
    "cuda_graph": "--cuda-graph",
}

_CLI_SAMPLING_FLAGS: Mapping[str, str] = {
    "sampler": "--sampler",
    "steps": "--steps",
    "cfg": "--cfg",
    "shift": "--shift",
    "knots": "--knots",
    "denoise": "--denoise",
    "size": "--size",
    "width": "--width",
    "height": "--height",
}

_CLI_BOOL_FLAGS: Mapping[str, str] = {
    "facefix": "--facefix",
    "capture_hessians": "--capture-hessians",
    "spark_reblock_reuse": "--spark-reblock-reuse",
}

_CLI_HANDLED_EXTRA_KEYS: frozenset[str] = frozenset(
    {
        *_CLI_EXTRA_FLAGS,
        *_CLI_SAMPLING_FLAGS,
        *_CLI_BOOL_FLAGS,
        "quant",
        "cli_args",
        "lora_modes",
        "lora_mode",
        "audio_window",
        "audio_range",
        "audio_start",
        "audio_end",
        "render_id",
        "render_type",
        "download",
        "download_content",
        "windowed",
        "vram_gb",
        "chain",
        "task_kind",
    }
)


class TelaCliAdapter:
    """``tela render`` subprocess adapter aligned with 0.5.20 CLI flags."""

    def __init__(
        self,
        *,
        name: str = "tela-cli",
        executable: str = "tela",
        env: Mapping[str, str] | None = None,
        timeout: float = DEFAULT_RENDER_TIMEOUT,
        runner: CliRunner = default_cli_runner,
        path_ops: PathOps | None = None,
        platform: str | None = None,
        alias_root: str | os.PathLike[str] | None = None,
        data_root: str | os.PathLike[str] | None = None,
        anchor_root: str | os.PathLike[str] | None = None,
        capability_reader: Any | None = None,
        capability_cache: Any | None = None,
        capability_probe: bool | None = None,
    ) -> None:
        self.name = name
        self._exe = executable
        # Keep injected TELA_* vars and default ComfyUI fallback off.
        self._env = {"COMFYUI_MODELS": "off", **dict(env or {})}
        self._timeout = timeout
        self._runner = runner
        self._platform = platform or sys.platform
        self._path_ops = path_ops or PathOps(platform=self._platform)
        self._alias_root = alias_root
        self._data_root = data_root
        self._anchor_root = anchor_root
        self._capability_reader = capability_reader
        self._capability_cache = capability_cache
        self._capability_probe_enabled = (
            _env_bool(None, "TELA_CAPS_PROBE", True)
            if capability_probe is None
            else bool(capability_probe)
        )
        self._last_path_aliasing: dict[str, Any] | None = None
        self._last_cli_option_notes: list[str] = []

    def _prepared_env(self) -> dict[str, str]:
        if not self._path_ops.is_windows():
            return dict(self._env)
        try:
            prepared = prepare_tela_paths(
                env=self._env,
                alias_root=self._alias_root,
                data_root=self._data_root,
                anchor_root=self._anchor_root,
                create_missing=True,
                ops=self._path_ops,
            )
        except Exception:  # pragma: no cover - defensive
            return dict(self._env)
        return dict(prepared.env)

    def _alias_path_value(
        self,
        field_name: str,
        value: str,
        *,
        is_dir: bool,
        create_missing: bool,
        results: list[dict[str, Any]],
        warnings: list[dict[str, Any]],
    ) -> str:
        if not value.strip() or value.isascii() or not is_absolute_path(value):
            return value
        try:
            result = to_ascii_path_info(
                value,
                is_dir=is_dir,
                alias_root=self._alias_root,
                data_root=self._data_root,
                anchor_root=self._anchor_root,
                create_missing=create_missing,
                ops=self._path_ops,
            )
        except Exception as exc:  # pragma: no cover - defensive
            warnings.append(
                {
                    "code": "path_alias_fallback",
                    "field": field_name,
                    "reason": type(exc).__name__,
                }
            )
            return value
        results.append({"field": field_name, **result.to_dict()})
        if result.kind == "fallback":
            warnings.append(
                {
                    "code": "path_alias_fallback",
                    "field": field_name,
                    "reason": result.reason,
                }
            )
        return result.path

    def _alias_command(
        self, cmd: Sequence[str]
    ) -> tuple[list[str], dict[str, Any] | None]:
        args = [str(item) for item in cmd]
        if not self._path_ops.is_windows() or not args:
            return args, None
        results: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        # Never alias the executable: tela 0.5.20 locates its bundled
        # assets/qwen2-tokenizer and built-in presets relative to the real exe
        # path, and the original Unicode exe path works on Windows.
        path_flags = {
            "--ref": ("ref", False, False),
            "--lora": ("lora", False, False),
            "--preset": ("preset", False, False),
            "--first-frame": ("first_frame", False, False),
            "--last-frame": ("last_frame", False, False),
            "--mask": ("mask", False, False),
            "--controlnet": ("controlnet", False, False),
            "--upscaler": ("upscaler", False, False),
            "--text-encoder": ("text_encoder", False, False),
            "--image-vae": ("image_vae", False, False),
            "--audio": ("audio", False, False),
            "--tokenizer": ("tokenizer", False, True),
            "--spill-dir": ("spill_dir", False, True),
            "-o": ("output", True, False),
        }
        # Flags whose following token is a plain value, not another option.
        # Skipping them prevents a prompt like "--tokenizer=<dir>" from being
        # mistaken for the --tokenizer path flag and rewritten.
        value_only_flags = (
            set(_CLI_EXTRA_FLAGS.values())
            | set(_CLI_SAMPLING_FLAGS.values())
            | {"--prompt", "--frames", "--seed", "--quant"}
        ) - set(path_flags)
        index = 1
        while index < len(args):
            token = args[index]
            if token in value_only_flags:
                index += 2
                continue
            flag = token
            inline_value: str | None = None
            if token.startswith("--") and "=" in token:
                flag, inline_value = token.split("=", 1)
            spec = path_flags.get(flag)
            if spec is None:
                index += 1
                continue
            field_name, output_flag, is_dir = spec
            if inline_value is not None:
                value = inline_value
            elif index + 1 < len(args):
                value = args[index + 1]
            else:
                index += 1
                continue
            if flag == "--audio" and value.strip().lower() in (
                "none",
                "generate",
                "forced",
                "off",
                "auto",
            ):
                index += 1 if inline_value is not None else 2
                continue
            if output_flag:
                parent = os.path.dirname(value) or "."
                aliased_parent = self._alias_path_value(
                    "output_dir",
                    parent,
                    is_dir=True,
                    create_missing=True,
                    results=results,
                    warnings=warnings,
                )
                basename = os.path.basename(value)
                if not basename.isascii():
                    warnings.append(
                        {
                            "code": "output_name_not_ascii",
                            "field": "output",
                            "message": (
                                "output filename contains non-ASCII characters and "
                                "cannot be aliased before it exists"
                            ),
                        }
                    )
                new_value = os.path.join(aliased_parent, basename)
            elif flag == "--lora":
                path, suffix = _split_lora_value(value)
                new_value = (
                    self._alias_path_value(
                        field_name,
                        path,
                        is_dir=False,
                        create_missing=False,
                        results=results,
                        warnings=warnings,
                    )
                    + suffix
                )
            else:
                path, suffix = _split_path_suffix(value)
                new_value = (
                    self._alias_path_value(
                        field_name,
                        path,
                        is_dir=is_dir,
                        create_missing=False,
                        results=results,
                        warnings=warnings,
                    )
                    + suffix
                )
            if inline_value is not None:
                args[index] = f"{flag}={new_value}"
                index += 1
            else:
                args[index + 1] = new_value
                index += 2
        summary = (
            {
                "aliased": any(item.get("aliased") for item in results),
                "results": results,
                "warnings": warnings,
            }
            if results or warnings
            else None
        )
        return args, summary

    def build_command(self, spec: RenderSpec) -> list[str]:
        image = _spec_kind(spec) == "image"
        if spec.fps != 24:
            raise EngineRejected(
                f"tela 0.5.20 renders at fixed 24 fps; spec fps={spec.fps} is unsupported",
                code="unsupported_fps",
            )
        frames = 1 if image else spec.frames
        cmd = [self._exe, "render", "--prompt", spec.prompt, "--frames", str(frames)]
        for ref in spec.refs:
            cmd += ["--ref", ref]
        if spec.seed is not None:
            cmd += ["--seed", str(spec.seed)]
        if image:
            # Image-only checkpoints require single frame + no audio.
            cmd += ["--audio", "none"]
        else:
            cmd += ["--audio", format_audio_arg(spec)]
        extra = spec.extra or {}
        if spec.preset and not extra.get("preset"):
            cmd += ["--preset", spec.preset]
        lora_modes = extra.get("lora_modes")
        global_lora_mode = extra.get("lora_mode")
        for name, weight in spec.lora:
            mode = None
            if isinstance(lora_modes, Mapping):
                mode = lora_modes.get(name)
            mode = mode or global_lora_mode
            cmd += ["--lora", format_lora_arg(str(name), weight, str(mode) if mode else None)]
        # Sampling flags (from spec.sampling, then extra overrides).
        sampling: dict[str, Any] = dict(spec.sampling or {})
        for key, _flag in _CLI_SAMPLING_FLAGS.items():
            if key in extra and extra[key] is not None:
                sampling[key] = extra[key]
        emitted_flags: set[str] = set()
        for key, flag in _CLI_SAMPLING_FLAGS.items():
            if key in sampling and sampling[key] is not None:
                cmd += [flag, _format_number(sampling[key])]
                emitted_flags.add(flag)
        # Quant is repeatable: --quant part=type.  ``extra`` wins over
        # ``sampling`` (the latter can hold option keys preserved by
        # spec_from_video_payload) so duplicate declarations emit once.
        quant = extra["quant"] if extra.get("quant") is not None else sampling.get("quant")
        if isinstance(quant, Mapping):
            for part, kind in quant.items():
                cmd += ["--quant", f"{part}={kind}"]
        elif isinstance(quant, (list, tuple)):
            for item in quant:
                cmd += ["--quant", str(item)]
        elif isinstance(quant, str) and quant:
            cmd += ["--quant", quant]
        for key, flag in _CLI_EXTRA_FLAGS.items():
            if flag in emitted_flags:
                continue
            value = extra.get(key)
            if value is None:
                # Reference/media keys preserved in ``sampling`` by
                # spec_from_video_payload still map to CLI flags.
                value = sampling.get(key)
            if value is not None:
                cmd += [flag, _format_number(value)]
                emitted_flags.add(flag)
        cli_notes: list[str] = []
        handled_sampling_keys = (
            set(_CLI_SAMPLING_FLAGS)
            | set(_CLI_EXTRA_FLAGS)
            | set(_CLI_BOOL_FLAGS)
            | {"quant"}
        )
        unknown_keys = {
            key
            for key in (spec.sampling or {})
            if key not in handled_sampling_keys
        }
        unknown_keys.update(
            key for key in extra if key not in _CLI_HANDLED_EXTRA_KEYS
        )
        for key in sorted(unknown_keys):
            cli_notes.append(
                f"cli_option_ignored:{key}: no tela render flag mapping; value was not sent"
            )
        self._last_cli_option_notes = cli_notes
        for key, flag in _CLI_BOOL_FLAGS.items():
            # Preserve an explicit False in ``extra`` (do not fall back to a
            # sampling True); otherwise read from sampling as well.
            value = extra[key] if extra.get(key) is not None else sampling.get(key)
            if value is True:
                cmd += [flag]
        raw_args = extra.get("cli_args")
        if isinstance(raw_args, (list, tuple)):
            cmd += [str(a) for a in raw_args]
        suffix = ".png" if image else ".mp4"
        cmd += ["-o", str(_output_destination(spec, suffix))]
        aliased_cmd, summary = self._alias_command(cmd)
        self._last_path_aliasing = summary
        return aliased_cmd

    def _run_doctor(self) -> tuple[int, dict[str, Any] | None, str, str, str | None]:
        # Keep the original executable path: tela resolves bundled assets
        # (tokenizer/presets) relative to the real executable on Windows.
        executable = self._exe
        code, out, err = self._runner(
            [executable, "doctor", "--json"], self._prepared_env(), 30.0
        )
        doctor, error = parse_doctor_output(int(code), out, err)
        return int(code), doctor, out, err, error

    def probe(self) -> CapabilityReport:
        notes: list[str] = []
        try:
            code, doctor, _out, err, parse_error = self._run_doctor()
        except EngineError as exc:
            return CapabilityReport(
                engine=self.name,
                sync_render=Tri.YES,
                async_render=Tri.NO,
                notes=("doctor --json failed",),
                error=str(exc),
            )
        if doctor is None:
            msg = parse_error or f"doctor exited {code}: {err[:200]}"
            return CapabilityReport(
                engine=self.name,
                sync_render=Tri.YES,
                async_render=Tri.NO,
                notes=("doctor --json failed",),
                error=msg,
            )
        if code != 0:
            notes.append(f"doctor exited {code}; parsed stdout JSON anyway")
        missing, models_known = doctor_missing_components(doctor)
        doctor_ok = doctor.get("ok") if isinstance(doctor.get("ok"), bool) else None
        if doctor_ok is False:
            notes.append("doctor ok=false")
        if not models_known:
            notes.append("doctor JSON missing models field")
        if missing:
            notes.append("models missing: " + ", ".join(missing))
        notes.append(
            "CLI render is synchronous (0.5.20 fixed 24 fps, -o output, --audio/--lora/window flags aligned; "
            "real render not executed by probe)"
        )
        verified = bool(doctor_ok is True and models_known and not missing)
        error: str | None = None
        if doctor_ok is False:
            suffix = f": missing {', '.join(missing)}" if missing else ""
            error = f"doctor ok=false{suffix}"
        elif missing:
            error = "doctor reports missing models: " + ", ".join(missing)
        version = doctor.get("version")
        abi = doctor.get("abi_version")
        report = CapabilityReport(
            engine=self.name,
            version=str(version) if version is not None else None,
            abi_version=str(abi) if abi is not None else None,
            features={"http_health": Tri.NO, "audio_path": Tri.YES},
            sync_render=Tri.YES,
            async_render=Tri.NO,
            progress=Tri.UNKNOWN,
            cancel=Tri.UNKNOWN,
            doctor=dict(doctor),
            missing=tuple(missing),
            verified=verified,
            notes=tuple(notes),
            error=error,
        )
        if self._capability_probe_enabled:
            hints = probe_binary_capability_hints(
                self._exe,
                cache=self._capability_cache,
                reader=self._capability_reader,
            )
            if hints is not None:
                report = report.merge_capability_hints(hints)
        return report

    def health(self) -> HealthReport:
        started = time.monotonic()
        try:
            code, doctor, _out, err, parse_error = self._run_doctor()
        except EngineError as exc:
            return HealthReport(ok=False, status=exc.code, error=str(exc))
        latency = time.monotonic() - started
        if doctor is None:
            return HealthReport(
                ok=False,
                status="error",
                error=parse_error or f"doctor exited {code}: {err[:200]}",
                latency=latency,
            )
        doctor_ok = doctor.get("ok")
        ok = doctor_ok if isinstance(doctor_ok, bool) else (code == 0)
        missing, _ = doctor_missing_components(doctor)
        error = None
        if not ok:
            error = f"doctor ok=false: missing {', '.join(missing)}" if missing else "doctor reported not ok"
        elif code != 0:
            error = None  # stdout JSON authoritative when ok=true
        return HealthReport(
            ok=bool(ok),
            status="ok" if ok else "unhealthy",
            detail=dict(doctor),
            error=error,
            latency=latency,
        )

    def free(self) -> FreeResult:
        return FreeResult(ok=True, freed_mb=None)  # subprocess exits release VRAM

    def render(
        self,
        spec: RenderSpec,
        *,
        cancel: CancelToken | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> RenderResult:
        if cancel is not None and cancel.cancelled:
            return RenderResult(
                success=False, error="cancelled", error_code="cancelled", retryable=False, cancelled=True
            )
        started = time.monotonic()
        try:
            prepared = prepare_video_submission(
                spec,
                env={**self._env},
                transport="cli",
                ops=self._path_ops,
                alias_root=self._alias_root,
                data_root=self._data_root,
                anchor_root=self._anchor_root,
            )
        except EngineError as exc:
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
            )
        prepared_meta = prepared.metadata()
        if not prepared.ok:
            first = prepared.errors[0]
            message = str(first.get("message") or "invalid tela video options")
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=message,
                error_code=str(first.get("code") or "invalid_request"),
                retryable=False,
                metadata=prepared_meta,
            )
        adjusted_spec = spec_from_video_payload(prepared.spec, prepared.payload)
        try:
            cmd = self.build_command(adjusted_spec)
        except EngineError as exc:
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
                metadata=prepared_meta,
            )
        if self._last_cli_option_notes:
            cli_notes = list(self._last_cli_option_notes)
            option_validation = dict(prepared_meta.get("option_validation") or {})
            option_validation["notes"] = [
                *(option_validation.get("notes") or []),
                *cli_notes,
            ]
            prepared_meta = {
                **prepared_meta,
                "option_validation": option_validation,
                "cli_option_notes": cli_notes,
            }
        if self._last_path_aliasing is not None:
            prepared_meta = {
                **prepared_meta,
                "command_path_aliasing": self._last_path_aliasing,
            }
        try:
            code, out, err = self._runner(cmd, self._prepared_env(), self._timeout)
        except EngineError as exc:
            failure_text = str(exc)
            codepage = codepage_advice_for(
                failure_text, args=cmd, ops=self._path_ops
            )
            failure_meta = dict(prepared_meta)
            if codepage is not None:
                failure_meta["codepage_diagnostics"] = codepage
                failure_text = append_codepage_message(failure_text, codepage)
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=failure_text,
                error_code=exc.code,
                retryable=exc.retryable,
                metadata=failure_meta,
            )
        elapsed = time.monotonic() - started
        if code != 0:
            failure_text = f"tela render exited {code}: {err[:300]}"
            codepage = codepage_advice_for(
                failure_text + "\n" + (err or ""), args=cmd, ops=self._path_ops
            )
            failure_meta = dict(prepared_meta)
            if codepage is not None:
                failure_meta["codepage_diagnostics"] = codepage
                failure_text = append_codepage_message(failure_text, codepage)
            return RenderResult(
                success=False,
                elapsed=elapsed,
                error=failure_text,
                error_code="exit_nonzero",
                metadata=failure_meta,
            )
        output = cmd[cmd.index("-o") + 1]
        image = _spec_kind(adjusted_spec) == "image"
        effective_frames = (
            1 if image else int(prepared.frame_plan["effective_frames"])
        )
        if on_progress:
            on_progress(1.0, "completed")
        return RenderResult(
            success=True,
            output_path=output,
            frames=effective_frames,
            duration=(
                (1 / adjusted_spec.fps)
                if image
                else effective_frames / adjusted_spec.fps
            ),
            audio_present=False if image else None,
            elapsed=elapsed,
            metadata={"stdout": out[-500:], **prepared_meta},
            status="completed",
        )
