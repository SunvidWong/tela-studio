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
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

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
from .tela_messages import TelaExplanation, error_detail, explain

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
    if spec.lora:
        modes = (spec.extra or {}).get("lora_modes")
        global_mode = (spec.extra or {}).get("lora_mode")
        loras: list[str] = []
        for name, weight in spec.lora:
            mode = None
            if isinstance(modes, Mapping):
                mode = modes.get(name)
            mode = mode or global_mode
            loras.append(format_lora_arg(str(name), weight, str(mode) if mode else None))
        # tela 0.5.20 /v1/videos: ``lora`` is a string or an array of strings
        # (objects are rejected with "'lora' entries must be strings").
        payload["lora"] = loras
    if spec.sampling:
        # tela 0.5.20 has no nested ``sampling`` field ("'sampling' must be a
        # scalar value"); sampling keys are top-level CLI-style options.
        for key, value in dict(spec.sampling).items():
            if value is not None and key not in payload:
                payload[key] = value
    if spec.checkpoint:
        payload["checkpoint"] = spec.checkpoint
    for key, value in (spec.extra or {}).items():
        if key in _INTERNAL_EXTRA_KEYS or key in (
            "lora_modes",
            "lora_mode",
            "audio_window",
            "audio_range",
            "preset",
        ):
            continue
        if value is not None:
            payload[key] = value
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
            args = [self._doctor_executable, "doctor", "--json"]
            try:
                code, out, err = self._cli_runner(args, self._env, self._control_timeout * 3)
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

        return CapabilityReport(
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
    def submit_video(self, spec: RenderSpec) -> VideoJob:
        payload = build_video_payload(spec)
        data = self._request_json("POST", "/v1/videos", json=payload, timeout=self._render_timeout)
        return self._parse_video_job(data, None)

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
            return RenderResult(
                success=False,
                elapsed=img.elapsed or time.monotonic() - started,
                error=img.error,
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
        try:
            job = self.submit_video(spec)
            job_id = job.job_id
            if not job_id:
                return RenderResult(
                    success=False,
                    elapsed=time.monotonic() - started,
                    error="tela /v1/videos response has no job id",
                    error_code="bad_response",
                    retryable=False,
                    metadata={"job": dict(job.raw), "endpoint": "/v1/videos"},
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
                meta["diagnosis"] = error_detail(final.error or "tela video job cancelled")
                return RenderResult(
                    success=False,
                    elapsed=time.monotonic() - started,
                    error=final.error or "tela video job cancelled",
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
            dest = _output_destination(spec, ".mp4")
            self.download_content(job_id, dest)
            if on_progress:
                on_progress(1.0, "completed")
            return RenderResult(
                success=True,
                output_path=str(dest),
                frames=spec.frames,
                duration=spec.duration,
                audio_present=self._audio_present(final.raw),
                elapsed=time.monotonic() - started,
                metadata=meta,
                job_id=job_id,
                status=final.status,
            )
        except EngineError as exc:
            failure_meta: dict[str, Any] = {"job_id": job_id} if job_id else {}
            failure_meta["diagnosis"] = error_detail(str(exc))
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(exc),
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
}

_CLI_BOOL_FLAGS: Mapping[str, str] = {
    "facefix": "--facefix",
    "capture_hessians": "--capture-hessians",
    "spark_reblock_reuse": "--spark-reblock-reuse",
}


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
    ) -> None:
        self.name = name
        self._exe = executable
        # Keep injected TELA_* vars and default ComfyUI fallback off.
        self._env = {"COMFYUI_MODELS": "off", **dict(env or {})}
        self._timeout = timeout
        self._runner = runner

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
            if key in extra and key not in sampling:
                sampling[key] = extra[key]
        for key, flag in _CLI_SAMPLING_FLAGS.items():
            if key in sampling and sampling[key] is not None:
                cmd += [flag, _format_number(sampling[key])]
        # Quant is repeatable: --quant part=type
        quant = extra.get("quant")
        if isinstance(quant, Mapping):
            for part, kind in quant.items():
                cmd += ["--quant", f"{part}={kind}"]
        elif isinstance(quant, (list, tuple)):
            for item in quant:
                cmd += ["--quant", str(item)]
        elif isinstance(quant, str) and quant:
            cmd += ["--quant", quant]
        for key, flag in _CLI_EXTRA_FLAGS.items():
            if key in extra and extra[key] is not None:
                cmd += [flag, _format_number(extra[key])]
        for key, flag in _CLI_BOOL_FLAGS.items():
            if extra.get(key) is True:
                cmd += [flag]
        raw_args = extra.get("cli_args")
        if isinstance(raw_args, (list, tuple)):
            cmd += [str(a) for a in raw_args]
        suffix = ".png" if image else ".mp4"
        cmd += ["-o", str(_output_destination(spec, suffix))]
        return cmd

    def _run_doctor(self) -> tuple[int, dict[str, Any] | None, str, str, str | None]:
        code, out, err = self._runner([self._exe, "doctor", "--json"], self._env, 30.0)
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
        return CapabilityReport(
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
            cmd = self.build_command(spec)
        except EngineError as exc:
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
            )
        try:
            code, out, err = self._runner(cmd, self._env, self._timeout)
        except EngineError as exc:
            return RenderResult(
                success=False,
                elapsed=time.monotonic() - started,
                error=str(exc),
                error_code=exc.code,
                retryable=exc.retryable,
            )
        elapsed = time.monotonic() - started
        if code != 0:
            return RenderResult(
                success=False,
                elapsed=elapsed,
                error=f"tela render exited {code}: {err[:300]}",
                error_code="exit_nonzero",
            )
        output = cmd[cmd.index("-o") + 1]
        image = _spec_kind(spec) == "image"
        if on_progress:
            on_progress(1.0, "completed")
        return RenderResult(
            success=True,
            output_path=output,
            frames=1 if image else spec.frames,
            duration=(1 / spec.fps) if image else spec.duration,
            audio_present=False if image else None,
            elapsed=elapsed,
            metadata={"stdout": out[-500:]},
            status="completed",
        )
