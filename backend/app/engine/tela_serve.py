"""Async lifecycle manager for a local ``tela serve`` process.

What it does
------------
* Builds the ``tela serve`` argv/env from a :class:`TelaServeProfile` (pure,
  testable; paths are passed as single argv entries so Windows backslash paths
  and non-ASCII path strings never go through a shell).
* Picks a free TCP port starting from the preferred one and falling back to
  the next free candidate when the port is occupied or reserved.
* Spawns the process, captures merged stdout/stderr into a bounded ring buffer
  (ANSI stripped, ``\\r`` progress lines split), binds a Windows Job Object when
  available (falls back to ``taskkill /F /T``), and waits for ``GET /health`` to
  report ready with bounded exponential backoff (max 900 s).
* Restarts only when the launch-affecting profile changes; an unchanged
  profile while the process is alive and ready is reused.
* Cancels an in-flight render through the engine API (``DELETE /v1/videos/{id}``
  via :meth:`TelaAdapter.cancel_video`) instead of killing the process; killing
  the server is only an explicit last-resort fallback.
* Surfaces structured errors (code + explanation + fix hints from
  :mod:`app.engine.tela_messages` + log tail) for the API layer.

Everything that performs I/O (spawn, health probe, port check, clock, sleep,
kill-tree) is injectable, so the whole state machine is covered by tests
without a GPU, a tela binary or a real network listener.
"""
from __future__ import annotations

import asyncio
import codecs
import contextlib
import hashlib
import inspect
import json
import logging
import math
import os
import re
import signal
import socket
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from enum import Enum
from pathlib import Path
from typing import Any

from app.core import jobobject
from app.core.jobobject import CREATE_NEW_PROCESS_GROUP, CREATE_SUSPENDED
from app.core.paths import (
    TELA_PATH_ENV_DIRS,
    TELA_PATH_ENV_KEYS,
    AliasResult,
    PathOps,
    codepage_diagnostics,
    is_codepage_error,
    to_ascii_path_info,
)

from .tela_messages import TelaExplanation, error_detail, explain, explain_tail

logger = logging.getLogger(__name__)
engine_logger = logging.getLogger("tela.engine.serve")

__all__ = [
    "DEFAULT_PORT",
    "MAX_LOG_LINES",
    "MAX_READY_TIMEOUT",
    "HealthProbe",
    "LogRing",
    "ServePathPlan",
    "ServeState",
    "TelaServeError",
    "TelaServeManager",
    "TelaServeProfile",
    "bind_windows_job",
    "build_serve_command",
    "build_serve_env",
    "check_health_http",
    "default_kill_tree",
    "default_serve_executable",
    "merge_env",
    "parse_windows_excluded_port_ranges",
    "pick_serve_port",
    "port_in_ranges",
    "prepare_serve_paths",
    "profile_secrets",
    "redact_command",
    "redact_lines",
    "redact_text",
    "serve_profile_from_env",
    "socket_port_is_free",
    "strip_ansi",
    "wait_for_ready",
    "windows_process_handle",
    "windows_taskkill_argv",
]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_READY_TIMEOUT = 900.0
MAX_READY_TIMEOUT = 900.0
MAX_LOG_LINES = 600
MAX_LOG_LINE_CHARS = 4000
READY_POLL_INITIAL = 1.0
READY_POLL_FACTOR = 1.5
READY_POLL_MAX = 5.0
TERMINATE_GRACE = 5.0
WINDOWS_JOB_EXIT_TIMEOUT = 15.0
PORT_FALLBACK_ATTEMPTS = 20
_LOG_TAIL_LINES = 20
_SECRET_FLAG_RE = re.compile(
    r"(?:^|[-_])(?:api[-_]?key|token|secret|password|passwd|auth|authorization|credential|key)(?:$|[-_])",
    re.IGNORECASE,
)
_SECRET_ENV_RE = re.compile(
    r"(?:^|[-_])(?:api[-_]?key|token|secret|password|passwd|auth|authorization|credential|key|cookie)(?:$|[-_])",
    re.IGNORECASE,
)
_SECRET_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{4,}"), "Bearer ***"),
    (re.compile(r"(?i)\b(?:sk|pk|rk)-[A-Za-z0-9._\-]{6,}"), "***"),
    (
        re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd)\s*[:=]\s*[^\s,;\"']+"),
        r"\1=***",
    ),
)

_ANSI_RE = re.compile(
    r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|\([A-Za-z0-9])"
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_VRAM_RE = re.compile(r"^(?:auto|(\d+)\s*(gb|mb))$", re.IGNORECASE)


class ServeState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    STOPPING = "stopping"
    FAILED = "failed"


class TelaServeError(Exception):
    """Structured failure from the serve lifecycle (code + explanation + hints)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 503,
        detail: Mapping[str, Any] | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.detail = dict(detail or {})
        self.retryable = retryable

    def to_error_detail(self) -> dict[str, Any]:
        out = {"message": self.message, **self.detail}
        if self.retryable is not None:
            out.setdefault("retryable", self.retryable)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, **self.to_error_detail()}


class _StartAborted(Exception):
    """Internal signal: an in-flight start was cancelled by stop()."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _error_from_explanation(
    code: str,
    message: str,
    *,
    explanation: TelaExplanation | dict[str, Any],
    status: int = 503,
    **extra: Any,
) -> TelaServeError:
    detail: dict[str, Any] = {}
    if isinstance(explanation, TelaExplanation):
        detail["explanation"] = explanation.to_dict()
        detail["hints"] = list(explanation.hints)
    else:
        detail["explanation"] = dict(explanation)
        detail["hints"] = list(explanation.get("hints") or [])
    detail.update(extra)
    return TelaServeError(code, message, status=status, detail=detail)


# ---------------------------------------------------------------------------
# Pure helpers: profile, argv, env
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TelaServeProfile:
    """Launch-affecting settings of one ``tela serve`` instance.

    ``port`` is only a *preferred* port: the manager falls back to the next
    free port when it is occupied, so ``port`` (and ``ready_timeout``) are
    excluded from :meth:`key` — a fallback rebind does not count as a profile
    change and does not force a restart.
    """

    preset: str | None = None
    checkpoint: str | None = None
    models_dir: str | None = None
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    vram_budget: str | None = None
    spark: bool | None = None
    spark_reblock_reuse: bool = False
    preload_codecs: bool = False
    allow_local_paths: bool = False
    gpu_limit: int | None = None
    text_encoder: str | None = None
    quant: tuple[tuple[str, str], ...] = ()
    loras: tuple[tuple[str, float, str | None], ...] = ()
    crf: int | None = None
    pix_fmt: str | None = None
    extra_args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    ready_timeout: float = DEFAULT_READY_TIMEOUT
    gpu_index: int | None = None
    cache_dir: str | None = None

    def __post_init__(self) -> None:
        if self.preset and self.checkpoint:
            raise ValueError("tela serve takes --preset or --checkpoint, not both")
        for name in ("preset", "checkpoint", "models_dir", "text_encoder", "cache_dir"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{name} must be a non-empty string or None")
                object.__setattr__(self, name, value.strip())
        if not isinstance(self.host, str) or not self.host.strip():
            raise ValueError("host must be a non-empty string")
        object.__setattr__(self, "host", self.host.strip())
        if isinstance(self.port, bool) or not isinstance(self.port, int) or not 1 <= self.port <= 65535:
            raise ValueError("port must be an integer in 1..65535")
        if self.vram_budget is not None:
            budget = str(self.vram_budget).strip()
            if not _VRAM_RE.match(budget):
                raise ValueError("vram_budget must be 'auto' or '<N>gb' / '<N>mb'")
            object.__setattr__(self, "vram_budget", budget)
        if self.gpu_limit is not None and (
            isinstance(self.gpu_limit, bool) or not 1 <= int(self.gpu_limit) <= 100
        ):
            raise ValueError("gpu_limit must be in 1..100")
        if self.gpu_index is not None and (
            isinstance(self.gpu_index, bool) or not isinstance(self.gpu_index, int) or self.gpu_index < 0
        ):
            raise ValueError("gpu_index must be a non-negative integer or None")
        if self.crf is not None and (isinstance(self.crf, bool) or not 0 <= int(self.crf) <= 51):
            raise ValueError("crf must be in 0..51")
        if self.pix_fmt is not None and self.pix_fmt not in ("yuv420p", "yuv444p"):
            raise ValueError("pix_fmt must be 'yuv420p' or 'yuv444p'")
        timeout = float(self.ready_timeout)
        if not math.isfinite(timeout) or timeout <= 0 or timeout > MAX_READY_TIMEOUT:
            raise ValueError(f"ready_timeout must be in (0, {MAX_READY_TIMEOUT:g}] seconds")
        object.__setattr__(self, "ready_timeout", timeout)
        quant: list[tuple[str, str]] = []
        for part, kind in self.quant or ():
            if not str(part).strip() or not str(kind).strip():
                raise ValueError("quant entries must be 'part=type' with non-empty values")
            quant.append((str(part).strip(), str(kind).strip()))
        object.__setattr__(self, "quant", tuple(quant))
        loras: list[tuple[str, float, str | None]] = []
        for name, weight, mode in self.loras or ():
            if not str(name).strip():
                raise ValueError("lora name must be non-empty")
            w = float(weight)
            if not math.isfinite(w):
                raise ValueError("lora weight must be finite")
            if mode not in (None, "fold", "branch", "ref"):
                raise ValueError("lora mode must be fold|branch|ref")
            loras.append((str(name).strip(), w, str(mode) if mode else None))
        object.__setattr__(self, "loras", tuple(loras))
        args = tuple(self.extra_args or ())
        if not all(isinstance(arg, str) and arg for arg in args):
            raise ValueError("extra_args must be non-empty strings")
        object.__setattr__(self, "extra_args", args)
        env_items = tuple((str(k), str(v)) for k, v in (self.env or ()))
        if not all(key.strip() for key, _ in env_items):
            raise ValueError("env keys must be non-empty")
        object.__setattr__(self, "env", env_items)

    def with_port(self, port: int) -> TelaServeProfile:
        return replace(self, port=int(port))

    def key(self) -> str:
        """Stable identity (sha256) of the launch-affecting profile.

        Ignores ``port`` / ``ready_timeout`` and hashes the canonical payload
        so the key exposed in status never contains secret env values.
        """
        payload = {
            "preset": self.preset,
            "checkpoint": self.checkpoint,
            "models_dir": self.models_dir,
            "host": self.host,
            "vram_budget": self.vram_budget,
            "spark": self.spark,
            "spark_reblock_reuse": self.spark_reblock_reuse,
            "preload_codecs": self.preload_codecs,
            "allow_local_paths": self.allow_local_paths,
            "gpu_limit": self.gpu_limit,
            "text_encoder": self.text_encoder,
            "quant": [list(item) for item in self.quant],
            "loras": [list(item) for item in self.loras],
            "crf": self.crf,
            "pix_fmt": self.pix_fmt,
            "extra_args": list(self.extra_args),
            "env": sorted([list(item) for item in self.env]),
            "gpu_index": self.gpu_index,
            "cache_dir": self.cache_dir,
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf8")).hexdigest()

    def summary(self) -> dict[str, Any]:
        """JSON-friendly profile view; env values are never exposed, args are redacted."""
        return {
            "preset": self.preset,
            "checkpoint": self.checkpoint,
            "models_dir": self.models_dir,
            "host": self.host,
            "port": self.port,
            "vram_budget": self.vram_budget,
            "spark": self.spark,
            "spark_reblock_reuse": self.spark_reblock_reuse,
            "preload_codecs": self.preload_codecs,
            "allow_local_paths": self.allow_local_paths,
            "gpu_limit": self.gpu_limit,
            "text_encoder": self.text_encoder,
            "quant": dict(self.quant),
            "loras": [
                {"name": name, "weight": weight, "mode": mode} for name, weight, mode in self.loras
            ],
            "crf": self.crf,
            "pix_fmt": self.pix_fmt,
            "extra_args": redact_command(self.extra_args),
            "env_keys": sorted({key for key, _ in self.env}),
            "ready_timeout": self.ready_timeout,
            "gpu_index": self.gpu_index,
            "cache_dir": self.cache_dir,
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> TelaServeProfile:
        raw = dict(data or {})
        quant_raw = raw.get("quant") or ()
        if isinstance(quant_raw, Mapping):
            quant = tuple(sorted((str(k), str(v)) for k, v in quant_raw.items()))
        else:
            quant = tuple((str(item[0]), str(item[1])) for item in quant_raw)
        loras_raw = raw.get("loras") or ()
        loras: list[tuple[str, float, str | None]] = []
        for item in loras_raw:
            if isinstance(item, Mapping):
                loras.append(
                    (
                        str(item.get("name", "")),
                        float(item.get("weight", 1.0)),
                        str(item["mode"]) if item.get("mode") else None,
                    )
                )
            else:
                seq = tuple(item)
                mode = seq[2] if len(seq) > 2 else None
                loras.append((str(seq[0]), float(seq[1]), str(mode) if mode else None))
        env_raw = raw.get("env") or {}
        if isinstance(env_raw, Mapping):
            env = tuple(sorted((str(k), str(v)) for k, v in env_raw.items()))
        else:
            env = tuple(sorted((str(k), str(v)) for k, v in env_raw))
        extra_args = tuple(str(arg) for arg in (raw.get("extra_args") or ()))
        kwargs: dict[str, Any] = {
            "preset": raw.get("preset"),
            "checkpoint": raw.get("checkpoint"),
            "models_dir": raw.get("models_dir"),
            "host": raw.get("host") or DEFAULT_HOST,
            "port": raw.get("port") if raw.get("port") is not None else DEFAULT_PORT,
            "vram_budget": raw.get("vram_budget"),
            "spark": raw.get("spark"),
            "spark_reblock_reuse": bool(raw.get("spark_reblock_reuse", False)),
            "preload_codecs": bool(raw.get("preload_codecs", False)),
            "allow_local_paths": bool(raw.get("allow_local_paths", False)),
            "gpu_limit": raw.get("gpu_limit"),
            "text_encoder": raw.get("text_encoder"),
            "quant": quant,
            "loras": tuple(loras),
            "crf": raw.get("crf"),
            "pix_fmt": raw.get("pix_fmt"),
            "extra_args": extra_args,
            "env": env,
            "gpu_index": raw.get("gpu_index"),
            "cache_dir": raw.get("cache_dir"),
        }
        if raw.get("ready_timeout") is not None:
            kwargs["ready_timeout"] = raw.get("ready_timeout")
        known = {item.name for item in fields(cls)}
        return cls(**{k: v for k, v in kwargs.items() if k in known})


def _format_weight(weight: float) -> str:
    if isinstance(weight, float) and weight.is_integer():
        return str(int(weight))
    return str(weight)


def format_serve_lora(name: str, weight: float, mode: str | None = None) -> str:
    base = f"{name}:{_format_weight(weight)}"
    return f"{base}:{mode}" if mode else base


@dataclass(frozen=True)
class ServePathPlan:
    """Structured outcome of ASCII path aliasing for one serve launch."""

    profile: TelaServeProfile
    executable: str
    env: dict[str, str]
    aliased: bool = False
    entries: tuple[tuple[str, AliasResult], ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "aliased": self.aliased,
            "warnings": list(self.warnings),
            "results": [
                {"field": field_name, **result.to_dict()}
                for field_name, result in self.entries
            ],
        }


_SERVE_PATH_FLAGS: Mapping[str, bool] = {
    "--models": True,
    "--preset": False,
    "--checkpoint": False,
    "--text-encoder": False,
    "--lora": False,
    "--api-key-file": False,
    "--output-dir": True,
    "--converted-dir": True,
    "--cache": True,
    "--spill-dir": True,
    "--tokenizer": True,
}

def _platform_path_ops(platform: str | None, path_ops: PathOps | None = None) -> PathOps:
    if path_ops is not None:
        return path_ops
    active = platform or sys.platform
    if active == sys.platform:
        return PathOps()
    return PathOps(platform=active, os_name="nt" if active.startswith("win") else "posix")


def _looks_like_path(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    return "/" in text or "\\" in text or "." in text or (len(text) > 1 and text[1] == ":")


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


def _alias_one(
    value: str,
    *,
    is_dir: bool,
    create_missing: bool,
    ops: PathOps,
    alias_root: str | os.PathLike[str] | None,
    data_root: str | os.PathLike[str] | None,
    anchor_root: str | os.PathLike[str] | None,
) -> AliasResult:
    return to_ascii_path_info(
        value,
        is_dir=is_dir,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
        create_missing=create_missing,
        ops=ops,
    )


def _record_alias(
    field_name: str,
    value: str,
    result: AliasResult,
    entries: list[tuple[str, AliasResult]],
    warnings: list[str],
) -> str:
    entries.append((field_name, result))
    if result.kind == "fallback":
        warnings.append(f"path_alias_fallback:{field_name}:{result.reason}")
    elif result.aliased and not result.path.isascii():
        warnings.append(f"path_alias_not_ascii:{field_name}")
    return result.path


def _alias_profile_paths(
    profile: TelaServeProfile,
    executable: str,
    *,
    ops: PathOps,
    alias_root: str | os.PathLike[str] | None,
    data_root: str | os.PathLike[str] | None,
    anchor_root: str | os.PathLike[str] | None = None,
) -> tuple[TelaServeProfile, str, tuple[tuple[str, AliasResult], ...], tuple[str, ...]]:
    """Alias every disk path in a serve profile/argv on Windows (POSIX no-op)."""
    if not ops.is_windows():
        return profile, executable, (), ()
    entries: list[tuple[str, AliasResult]] = []
    warnings: list[str] = []

    def convert(
        field_name: str,
        value: str | None,
        *,
        is_dir: bool,
        create_missing: bool = False,
    ) -> str | None:
        if value is None or not value.strip() or value.isascii():
            return value
        result = _alias_one(
            value,
            is_dir=is_dir,
            create_missing=create_missing,
            ops=ops,
            alias_root=alias_root,
            data_root=data_root,
            anchor_root=anchor_root,
        )
        return _record_alias(field_name, value, result, entries, warnings)

    # tela 0.5.20 resolves its bundled assets (assets/qwen2-tokenizer and
    # built-in presets) relative to the executable path.  An isolated hardlink
    # alias has no assets/ sibling, so serve fails late with "tokenizer not
    # found".  On Windows tela accepts the original Unicode executable path,
    # so never alias the executable itself (models/preset/LoRA/env still do).
    new_executable = executable
    models_dir = convert("models_dir", profile.models_dir, is_dir=True)
    preset = convert("preset", profile.preset, is_dir=False)
    checkpoint = convert("checkpoint", profile.checkpoint, is_dir=False)
    text_encoder = convert("text_encoder", profile.text_encoder, is_dir=False)
    cache_dir = convert("cache_dir", profile.cache_dir, is_dir=True, create_missing=True)

    new_loras: list[tuple[str, float, str | None]] = []
    for index, (name, weight, mode) in enumerate(profile.loras):
        if _looks_like_path(name) and not name.isascii():
            converted = convert(f"loras[{index}]", name, is_dir=False)
            name = converted or name
        new_loras.append((name, weight, mode))

    new_args: list[str] = []
    args = list(profile.extra_args)
    idx = 0
    while idx < len(args):
        arg = args[idx]
        flag = arg
        inline_value: str | None = None
        if arg.startswith("--") and "=" in arg:
            flag, inline_value = arg.split("=", 1)
        is_dir = _SERVE_PATH_FLAGS.get(flag)
        if is_dir is None:
            new_args.append(arg)
            idx += 1
            continue
        if inline_value is not None:
            value = inline_value
            target_kind = f"extra_args.{flag.lstrip('-')}"
        elif idx + 1 < len(args):
            value = args[idx + 1]
            target_kind = f"extra_args.{flag.lstrip('-')}"
        else:
            new_args.append(arg)
            idx += 1
            continue
        new_value = value
        if not value.isascii():
            path_part, suffix = (
                _split_lora_value(value) if flag == "--lora" else (value, "")
            )
            if flag != "--lora" or _looks_like_path(path_part):
                result = _alias_one(
                    path_part,
                    is_dir=is_dir,
                    create_missing=False,
                    ops=ops,
                    alias_root=alias_root,
                    data_root=data_root,
                    anchor_root=anchor_root,
                )
                new_value = (
                    _record_alias(target_kind, value, result, entries, warnings) + suffix
                )
        if inline_value is not None:
            new_args.append(f"{flag}={new_value}")
            idx += 1
        else:
            new_args.extend([flag, new_value])
            idx += 2

    new_profile = replace(
        profile,
        models_dir=models_dir,
        preset=preset,
        checkpoint=checkpoint,
        text_encoder=text_encoder,
        cache_dir=cache_dir,
        loras=tuple(new_loras),
        extra_args=tuple(new_args),
    )
    return new_profile, new_executable, tuple(entries), tuple(warnings)


def _alias_env_paths(
    env: Mapping[str, str],
    *,
    ops: PathOps,
    alias_root: str | os.PathLike[str] | None,
    data_root: str | os.PathLike[str] | None,
    anchor_root: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, str], tuple[tuple[str, AliasResult], ...], tuple[str, ...]]:
    """Alias known tela/TEMP path env vars; unrelated keys stay byte-for-byte."""
    out = {str(k): str(v) for k, v in env.items()}
    if not ops.is_windows():
        return out, (), ()
    entries: list[tuple[str, AliasResult]] = []
    warnings: list[str] = []
    for key in list(out):
        canonical = key.upper()
        if canonical not in TELA_PATH_ENV_KEYS:
            continue
        value = out[key]
        if not value.strip() or value.isascii():
            continue
        is_dir = canonical in TELA_PATH_ENV_DIRS
        result = _alias_one(
            value,
            is_dir=is_dir,
            create_missing=is_dir,
            ops=ops,
            alias_root=alias_root,
            data_root=data_root,
            anchor_root=anchor_root,
        )
        out[key] = _record_alias(f"env.{canonical}", value, result, entries, warnings)
    return out, tuple(entries), tuple(warnings)


def prepare_serve_paths(
    profile: TelaServeProfile,
    executable: str,
    *,
    base_env: Mapping[str, str] | None = None,
    platform: str | None = None,
    path_ops: PathOps | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
) -> ServePathPlan:
    """Build the aliased serve argv/profile/env plan for one launch.

    POSIX is a pure no-op. On Windows every disk path in the launch profile,
    argv and env goes through :mod:`app.core.paths` (junction / hardlink /
    copy fallback). Alias failures fall back to the original path but are
    returned as structured warnings so the manager can log and expose them.
    """
    ops = _platform_path_ops(platform, path_ops)
    raw_env = build_serve_env(
        profile,
        base_env=base_env,
        platform=platform,
        path_ops=ops,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
        _raw=True,
    )
    if not ops.is_windows():
        return ServePathPlan(profile=profile, executable=executable, env=raw_env)
    new_profile, new_executable, profile_entries, profile_warnings = _alias_profile_paths(
        profile,
        executable,
        ops=ops,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
    )
    new_env, env_entries, env_warnings = _alias_env_paths(
        raw_env,
        ops=ops,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
    )
    # Keep TELA_CACHE consistent with the aliased profile.cache_dir.
    if new_profile.cache_dir and new_profile.cache_dir != profile.cache_dir:
        for key in list(new_env):
            if key.upper() == "TELA_CACHE":
                new_env[key] = new_profile.cache_dir
    entries = profile_entries + env_entries
    warnings = profile_warnings + env_warnings
    return ServePathPlan(
        profile=new_profile,
        executable=new_executable,
        env=new_env,
        aliased=any(result.aliased for _, result in entries),
        entries=entries,
        warnings=warnings,
    )


def _build_serve_argv(
    profile: TelaServeProfile, executable: str, listen_port: int
) -> list[str]:
    exe = str(executable or "").strip()
    if not exe:
        raise ValueError("executable is required")
    argv: list[str] = [exe, "serve"]
    if profile.models_dir:
        argv += ["--models", profile.models_dir]
    if profile.preset:
        argv += ["--preset", profile.preset]
    elif profile.checkpoint:
        argv += ["--checkpoint", profile.checkpoint]
    argv += ["--listen", f"{profile.host}:{listen_port}"]
    if profile.vram_budget:
        argv += ["--vram-budget", profile.vram_budget]
    if profile.spark is not None:
        argv += ["--spark", "on" if profile.spark else "off"]
    if profile.spark_reblock_reuse:
        argv.append("--spark-reblock-reuse")
    if profile.preload_codecs:
        argv.append("--preload-codecs")
    if profile.allow_local_paths:
        argv.append("--allow-local-paths")
    if profile.gpu_limit is not None:
        argv += ["--gpu-limit", str(profile.gpu_limit)]
    if profile.text_encoder:
        argv += ["--text-encoder", profile.text_encoder]
    for part, kind in profile.quant:
        argv += ["--quant", f"{part}={kind}"]
    for name, weight, mode in profile.loras:
        argv += ["--lora", format_serve_lora(name, weight, mode)]
    if profile.crf is not None:
        argv += ["--crf", str(profile.crf)]
    if profile.pix_fmt:
        argv += ["--pix-fmt", profile.pix_fmt]
    argv += list(profile.extra_args)
    return argv


def build_serve_command(
    profile: TelaServeProfile,
    executable: str,
    *,
    port: int | None = None,
    platform: str | None = None,
    path_ops: PathOps | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Build the ``tela serve`` argv list (no shell, paths stay single args).

    On Windows, non-ASCII disk paths are passed through the ASCII alias layer;
    the executable itself is kept as-is so tela can find its bundled
    ``assets/`` (tokenizer/presets).  POSIX returns the original paths
    unchanged.
    """
    if not str(executable or "").strip():
        raise ValueError("executable is required")
    listen_port = profile.port if port is None else int(port)
    ops = _platform_path_ops(platform, path_ops)
    aliased_profile, aliased_exe, _entries, _warnings = _alias_profile_paths(
        profile,
        str(executable),
        ops=ops,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
    )
    return _build_serve_argv(aliased_profile, aliased_exe, listen_port)


def _is_secret_flag(name: str) -> bool:
    return bool(_SECRET_FLAG_RE.search(str(name).lstrip("-")))


def redact_command(argv: Sequence[str]) -> list[str]:
    """Mask values of secret-bearing flags before logging an argv list."""
    out: list[str] = []
    mask_next = False
    for arg in argv:
        text = str(arg)
        if mask_next:
            out.append("***")
            mask_next = False
            continue
        if text.startswith("-") and "=" not in text and _is_secret_flag(text):
            out.append(text)
            mask_next = True
            continue
        if text.startswith("-") and "=" in text:
            name = text.split("=", 1)[0]
            if _is_secret_flag(name):
                out.append(f"{name}=***")
                continue
        out.append(text)
    return out


def redact_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Mask known secret values and common credential shapes in text."""
    out = str(text)
    for secret in sorted((str(s) for s in secrets if s), key=len, reverse=True):
        if len(secret) >= 3:
            out = out.replace(secret, "***")
    for pattern, replacement in _SECRET_TEXT_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def redact_lines(lines: Iterable[str], secrets: Iterable[str] = ()) -> list[str]:
    values = tuple(secrets)
    return [redact_text(line, values) for line in lines]


def profile_secrets(profile: TelaServeProfile) -> tuple[str, ...]:
    """Collect literal secret values from a profile (env + secret-bearing args)."""
    found: set[str] = set()
    for key, value in profile.env:
        if value and len(value) >= 3 and _SECRET_ENV_RE.search(str(key)):
            found.add(str(value))
    args = [str(arg) for arg in profile.extra_args]
    index = 0
    while index < len(args):
        arg = args[index]
        if arg.startswith("-") and "=" in arg:
            name, value = arg.split("=", 1)
            if _is_secret_flag(name) and len(value) >= 3:
                found.add(value)
        elif arg.startswith("-") and _is_secret_flag(arg) and index + 1 < len(args):
            value = args[index + 1]
            if len(value) >= 3:
                found.add(value)
            index += 1
        index += 1
    return tuple(sorted(found, key=len, reverse=True))


def merge_env(
    base: Mapping[str, str] | None,
    overrides: Mapping[str, str] | None,
    *,
    case_insensitive: bool = False,
) -> dict[str, str]:
    """Merge env dicts; on Windows keys are matched case-insensitively."""
    out = {str(k): str(v) for k, v in (base or {}).items()}
    for key, value in (overrides or {}).items():
        name = str(key)
        if case_insensitive:
            for existing in [k for k in out if k.lower() == name.lower()]:
                out.pop(existing, None)
        out[name] = str(value)
    return out


def build_serve_env(
    profile: TelaServeProfile,
    *,
    base_env: Mapping[str, str] | None = None,
    platform: str | None = None,
    path_ops: PathOps | None = None,
    alias_root: str | os.PathLike[str] | None = None,
    data_root: str | os.PathLike[str] | None = None,
    anchor_root: str | os.PathLike[str] | None = None,
    _raw: bool = False,
) -> dict[str, str]:
    """Build the child env: NO_COLOR, selected GPU, cache dir, profile overrides.

    On Windows the known tela/TEMP path variables are routed through the ASCII
    alias layer (``app.core.paths``); POSIX keeps every value unchanged.
    """
    active_platform = platform or sys.platform
    env = dict(os.environ if base_env is None else base_env)
    overrides: dict[str, str] = {"NO_COLOR": "1"}
    if profile.cache_dir:
        overrides["TELA_CACHE"] = profile.cache_dir
    if profile.gpu_index is not None:
        overrides["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
        overrides["CUDA_VISIBLE_DEVICES"] = str(profile.gpu_index)
    for key, value in profile.env:
        overrides[key] = value
    merged = merge_env(env, overrides, case_insensitive=active_platform == "win32")
    if _raw:
        return merged
    ops = _platform_path_ops(active_platform, path_ops)
    if not ops.is_windows():
        return merged
    aliased, _entries, _warnings = _alias_env_paths(
        merged,
        ops=ops,
        alias_root=alias_root,
        data_root=data_root,
        anchor_root=anchor_root,
    )
    return aliased


# ---------------------------------------------------------------------------
# Pure helpers: port selection
# ---------------------------------------------------------------------------
def port_in_ranges(port: int, ranges: Iterable[tuple[int, int]]) -> bool:
    return any(1 <= lo <= port <= hi <= 65535 for lo, hi in ranges)


def parse_windows_excluded_port_ranges(text: str) -> tuple[tuple[int, int], ...]:
    """Parse ``netsh interface ipv4 show excludedportrange protocol=tcp`` output."""
    ranges: list[tuple[int, int]] = []
    for line in (text or "").splitlines():
        numbers = [int(n) for n in re.findall(r"\d+", line)]
        if len(numbers) < 2:
            continue
        start, end = numbers[0], numbers[1]
        if 1 <= start <= end <= 65535 and (start, end) not in ranges:
            ranges.append((start, end))
    ranges.sort()
    return tuple(ranges)


def socket_port_is_free(host: str, port: int, *, timeout: float = 0.25) -> bool:
    """True when a TCP listener could bind ``host:port`` right now."""
    address = (host or DEFAULT_HOST).strip()
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    if address.startswith("[") and address.endswith("]"):
        address = address[1:-1]
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            # No SO_REUSEADDR: on Windows it allows hijacking an active listener.
            sock.bind((address, port))
        return True
    except OSError:
        return False


def pick_serve_port(
    preferred: int,
    *,
    is_free: Callable[[int], bool] | None = None,
    host: str = DEFAULT_HOST,
    reserved: Iterable[int] = (),
    reserved_ranges: Iterable[tuple[int, int]] = (),
    attempts: int = PORT_FALLBACK_ATTEMPTS,
) -> int:
    """Return the preferred port when usable, otherwise the next free one."""
    if not isinstance(preferred, int) or not 1 <= preferred <= 65535:
        raise TelaServeError(
            "invalid_profile",
            f"invalid preferred port {preferred!r}",
            status=422,
            detail={"hint": "port 必须是 1..65535 的整数"},
        )
    checker = is_free or (lambda port: socket_port_is_free(host, port))
    reserved_set = {int(p) for p in reserved}
    ranges = tuple(reserved_ranges)
    total = max(1, int(attempts))
    tried: list[int] = []
    for offset in range(total):
        candidate = preferred + offset
        if candidate > 65535:
            break
        tried.append(candidate)
        if candidate in reserved_set or port_in_ranges(candidate, ranges):
            continue
        if checker(candidate):
            return candidate
    raise TelaServeError(
        "port_unavailable",
        f"no free TCP port near {preferred} (tried {len(tried)} candidate(s))",
        status=503,
        detail={
            "preferred_port": preferred,
            "tried_ports": tried,
            "explanation": {
                "code": "port_unavailable",
                "title": "找不到可用端口",
                "detail": "首选端口及其后的候选端口都被占用，或被 Windows 保留端口区间排除。",
                "hints": [
                    "停掉占用端口的旧进程，或允许启动器继续向后找空闲端口。",
                    "用 netsh interface ipv4 show excludedportrange protocol=tcp 检查保留区间。",
                ],
            },
            "hints": [
                "停掉占用端口的旧进程，或允许启动器继续向后找空闲端口。",
                "用 netsh interface ipv4 show excludedportrange protocol=tcp 检查保留区间。",
            ],
        },
    )


# ---------------------------------------------------------------------------
# Pure helpers: log ring buffer
# ---------------------------------------------------------------------------
def strip_ansi(text: str) -> str:
    cleaned = _ANSI_RE.sub("", text)
    return _CONTROL_RE.sub("", cleaned)


class LogRing:
    """Bounded ring buffer for process output (ANSI-stripped, line-split)."""

    def __init__(
        self,
        capacity: int = MAX_LOG_LINES,
        max_line_chars: int = MAX_LOG_LINE_CHARS,
        sink: Callable[[str], None] | None = None,
    ) -> None:
        self.capacity = max(1, int(capacity))
        self.max_line_chars = max(1, int(max_line_chars))
        self._sink = sink
        self._lines: deque[str] = deque(maxlen=self.capacity)
        self._partial = ""
        self._partial_truncated = False
        self._appended = 0
        self._lock = threading.Lock()

    @property
    def dropped(self) -> int:
        return max(0, self._appended - self.capacity)

    def _clean(self, line: str) -> str:
        cleaned = strip_ansi(line).rstrip()
        if len(cleaned) > self.max_line_chars:
            cleaned = cleaned[: self.max_line_chars - 3] + "..."
        return cleaned

    def _emit(self, lines: list[str]) -> None:
        if self._sink is None:
            return
        for line in lines:
            try:
                self._sink(line)
            except Exception:  # pragma: no cover - logging must never break serve
                pass

    def feed(self, data: str | bytes) -> list[str]:
        if isinstance(data, bytes):
            data = data.decode("utf-8", errors="replace")
        with self._lock:
            previous_truncated = self._partial_truncated
            text = self._partial + data
            text = text.replace("\r\n", "\n").replace("\r", "\n")
            parts = text.split("\n")
            self._partial = parts.pop()
            partial_truncated = bool(previous_truncated and not parts)
            if len(self._partial) > self.max_line_chars:
                # A single line without newline must not grow without bound.
                self._partial = self._partial[: self.max_line_chars]
                partial_truncated = True
            fresh: list[str] = []
            for index, raw in enumerate(parts):
                if previous_truncated and index == 0 and raw:
                    raw = raw + "x"
                line = self._clean(raw)
                if not line:
                    continue
                self._lines.append(line)
                self._appended += 1
                fresh.append(line)
            self._partial_truncated = partial_truncated
        self._emit(fresh)
        return fresh

    def flush(self) -> list[str]:
        line: str | None = None
        with self._lock:
            rest, self._partial = self._partial, ""
            if rest.strip():
                if self._partial_truncated:
                    rest += "x"
                self._partial_truncated = False
                cleaned = self._clean(rest)
                if cleaned:
                    self._lines.append(cleaned)
                    self._appended += 1
                    line = cleaned
        if line is None:
            return []
        self._emit([line])
        return [line]

    def append_line(self, line: str) -> None:
        self.feed(f"{line}\n")

    def lines(self, tail: int | None = None) -> list[str]:
        with self._lock:
            snapshot = list(self._lines)
        if tail is not None:
            n = max(0, int(tail))
            if n == 0:
                return []
            return snapshot[-n:]
        return snapshot

    def text(self, tail: int | None = None) -> str:
        return "\n".join(self.lines(tail))

    def __len__(self) -> int:
        with self._lock:
            return len(self._lines)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()
            self._partial = ""
            self._partial_truncated = False
            self._appended = 0


# ---------------------------------------------------------------------------
# Readiness polling
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class HealthProbe:
    ok: bool
    status: str = ""
    error: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


async def check_health_http(
    base_url: str,
    *,
    timeout: float = 2.0,
    transport: Any = None,
) -> HealthProbe:
    """``GET /health`` probe; usable only when ``ready is True and ok is not False``."""
    import httpx

    url = base_url.rstrip("/") + "/health"
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=timeout, transport=transport) as client:
            resp = await client.get(url)
    except Exception as exc:
        return HealthProbe(False, "error", f"{type(exc).__name__}: {exc}")
    if resp.status_code >= 400:
        return HealthProbe(False, str(resp.status_code), f"HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception:
        return HealthProbe(False, "bad_response", "tela /health returned no JSON")
    if not isinstance(data, Mapping):
        return HealthProbe(False, "bad_response", "tela /health returned a non-object JSON value")
    ready = data.get("ready")
    ok_flag = data.get("ok")
    status = str(data.get("status") if data.get("status") is not None else "unknown")
    usable = ready is True and ok_flag is not False
    if usable:
        return HealthProbe(True, status, None, detail=dict(data))
    return HealthProbe(
        False,
        status,
        f"tela not ready (status={status}, ready={ready!r}, ok={ok_flag!r})",
        detail=dict(data),
    )


HealthProbeFn = Callable[[str], Awaitable[HealthProbe]]


async def wait_for_ready(
    base_url: str,
    *,
    timeout: float = DEFAULT_READY_TIMEOUT,
    probe: HealthProbeFn | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    initial: float = READY_POLL_INITIAL,
    factor: float = READY_POLL_FACTOR,
    cap: float = READY_POLL_MAX,
) -> tuple[HealthProbe, int]:
    """Poll ``/health`` with exponential backoff until ready or timeout.

    ``timeout`` is clamped to ``MAX_READY_TIMEOUT`` (900 s). Returns
    ``(probe, poll_count)``; raises :class:`TelaServeError` with code
    ``ready_timeout`` when the deadline expires.
    """
    active_probe: HealthProbeFn = probe or check_health_http
    limit = max(0.0, min(float(timeout), MAX_READY_TIMEOUT))
    started = clock()
    deadline = started + limit
    interval = max(0.0, float(initial))
    polls = 0
    last = HealthProbe(False, "starting", "not polled yet")
    while True:
        polls += 1
        last = await active_probe(base_url)
        if last.ok:
            return last, polls
        remaining = deadline - clock()
        if remaining <= 0:
            raise TelaServeError(
                "ready_timeout",
                f"tela serve did not report ready within {limit:g}s "
                f"(last status={last.status or 'unknown'}, polls={polls})",
                status=503,
                detail={
                    "timeout": limit,
                    "polls": polls,
                    "last_status": last.status,
                    "last_error": last.error,
                },
                retryable=True,
            )
        delay = min(max(interval, 0.0), float(cap), remaining)
        await sleep(delay)
        interval = min(float(cap), max(interval * float(factor), 0.05))


# ---------------------------------------------------------------------------
# Windows / POSIX process helpers
# ---------------------------------------------------------------------------
def windows_process_handle(proc: Any) -> int | None:
    """Best-effort handle for an asyncio subprocess on Windows."""
    transport = getattr(proc, "_transport", None)
    inner = getattr(transport, "_proc", None)
    handle = getattr(inner, "_handle", None)
    if handle is None:
        return None
    try:
        value = int(handle)
    except (TypeError, ValueError):
        return None
    return value or None


def bind_windows_job(proc: Any, job: Any) -> bool:
    """Assign a suspended child to the Job Object and resume it."""
    if job is None:
        return False
    handle = getattr(proc, "_handle", None)
    if handle is None:
        handle = windows_process_handle(proc)
    if handle is None:
        return False
    try:
        job.assign(int(handle))
        job.resume(int(handle))
        return True
    except Exception:
        return False


def windows_taskkill_argv(pid: int) -> list[str]:
    return ["taskkill", "/F", "/T", "/PID", str(int(pid))]


async def default_kill_tree(pid: int, *, platform: str | None = None) -> None:
    """Kill the whole child process tree (Windows taskkill / POSIX killpg)."""
    active_platform = platform or sys.platform
    if active_platform == "win32":
        try:
            proc = await asyncio.create_subprocess_exec(
                *windows_taskkill_argv(pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:
            pass
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        # ``pid`` is the recorded process-group id (equal to the leader pid
        # because the child starts with start_new_session=True); kill the
        # group directly so grandchildren are reaped even after the leader
        # has already been reaped.
        os.killpg(int(pid), signal.SIGKILL)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.kill(int(pid), signal.SIGKILL)


async def _wait_exit(proc: Any) -> int | None:
    wait = getattr(proc, "wait", None)
    if callable(wait):
        result = wait()
        if inspect.isawaitable(result):
            result = await result
        return result if isinstance(result, int) else getattr(proc, "returncode", None)
    while getattr(proc, "returncode", None) is None:
        await asyncio.sleep(0.02)
    return getattr(proc, "returncode", None)


def _process_alive(proc: Any) -> bool:
    return proc is not None and getattr(proc, "returncode", None) is None


def _close_job(job: Any) -> None:
    if job is None:
        return
    with contextlib.suppress(Exception):
        if not getattr(job, "terminated", False):
            job.terminate()
    with contextlib.suppress(Exception):
        job.close()


def client_base_url(host: str, port: int | None) -> str | None:
    if port is None:
        return None
    address = host.strip()
    if address in ("0.0.0.0", "::", "[::]"):
        address = "127.0.0.1"
    if ":" in address and not address.startswith("["):
        address = f"[{address}]"
    return f"http://{address}:{int(port)}"


# ---------------------------------------------------------------------------
# Env-driven defaults
# ---------------------------------------------------------------------------
def _env_flag(env: Mapping[str, str], name: str) -> bool:
    return str(env.get(name, "")).strip().lower() in ("1", "true", "yes", "on")


def _env_int(env: Mapping[str, str], name: str) -> int | None:
    raw = str(env.get(name, "")).strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _env_float(env: Mapping[str, str], name: str) -> float | None:
    raw = str(env.get(name, "")).strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def serve_profile_from_env(env: Mapping[str, str] | None = None) -> TelaServeProfile:
    """Build a default profile from ``TELA_SERVE_*`` variables (invalid numbers ignored)."""
    source = os.environ if env is None else env

    def text(name: str) -> str | None:
        value = str(source.get(name, "")).strip()
        return value or None

    spark_raw = (text("TELA_SERVE_SPARK") or "").lower()
    spark: bool | None = None
    if spark_raw in ("1", "true", "yes", "on"):
        spark = True
    elif spark_raw in ("0", "false", "no", "off"):
        spark = False
    preset = text("TELA_SERVE_PRESET")
    checkpoint = None if preset else text("TELA_SERVE_CHECKPOINT")
    gpu_limit = _env_int(source, "TELA_SERVE_GPU_LIMIT")
    crf = _env_int(source, "TELA_SERVE_CRF")
    gpu_index = _env_int(source, "TELA_SERVE_GPU_INDEX")
    if gpu_index is None:
        # Global tela GPU selection fallback shared with render leases.
        gpu_index = _env_int(source, "TELA_TELA_GPU_INDEX")
    vram_budget = text("TELA_SERVE_VRAM_BUDGET")
    if vram_budget is not None and not _VRAM_RE.match(vram_budget):
        vram_budget = None
    pix_fmt = text("TELA_SERVE_PIX_FMT")
    if pix_fmt not in (None, "yuv420p", "yuv444p"):
        pix_fmt = None
    kwargs: dict[str, Any] = {
        "preset": preset,
        "checkpoint": checkpoint,
        "models_dir": text("TELA_SERVE_MODELS_DIR"),
        "host": text("TELA_SERVE_HOST") or DEFAULT_HOST,
        "vram_budget": vram_budget,
        "spark": spark,
        "spark_reblock_reuse": _env_flag(source, "TELA_SERVE_SPARK_REBLOCK_REUSE"),
        "preload_codecs": _env_flag(source, "TELA_SERVE_PRELOAD_CODECS"),
        "allow_local_paths": _env_flag(source, "TELA_SERVE_ALLOW_LOCAL_PATHS"),
        "gpu_limit": gpu_limit if gpu_limit is not None and 1 <= gpu_limit <= 100 else None,
        "text_encoder": text("TELA_SERVE_TEXT_ENCODER"),
        "crf": crf if crf is not None and 0 <= crf <= 51 else None,
        "pix_fmt": pix_fmt,
        "gpu_index": gpu_index if gpu_index is not None and gpu_index >= 0 else None,
        "cache_dir": text("TELA_SERVE_CACHE_DIR"),
    }
    port = _env_int(source, "TELA_SERVE_PORT")
    if port is not None and 1 <= port <= 65535:
        kwargs["port"] = port
    timeout = _env_float(source, "TELA_SERVE_READY_TIMEOUT")
    if timeout is not None and 0 < timeout <= MAX_READY_TIMEOUT:
        kwargs["ready_timeout"] = timeout
    return TelaServeProfile(**kwargs)


def default_serve_executable() -> str:
    env_exe = os.getenv("TELA_SERVE_EXECUTABLE") or os.getenv("TELA_DOCTOR_EXECUTABLE")
    if env_exe and env_exe.strip():
        return env_exe.strip()
    if sys.platform == "win32":
        root = Path(os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio")))
        return str(root / "tools" / "tela" / "bin" / "tela.exe")
    return "tela"


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------
SpawnFn = Callable[[Sequence[str], Mapping[str, str], str | Path | None], Awaitable[tuple[Any, Any]]]
PortCheckFn = Callable[[str, int], bool]
KillTreeFn = Callable[[int], Awaitable[None]]


class TelaServeManager:
    """Owns at most one ``tela serve`` child process."""

    def __init__(
        self,
        *,
        executable: str | None = None,
        default_profile: TelaServeProfile | None = None,
        base_env: Mapping[str, str] | None = None,
        cwd: str | Path | None = None,
        health_probe: HealthProbeFn | None = None,
        spawn: SpawnFn | None = None,
        clock: Callable[[], float] = time.time,
        wait_clock: Callable[[], float] = time.monotonic,
        wait_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        platform: str | None = None,
        log_capacity: int = MAX_LOG_LINES,
        job_factory: Callable[[], Any] | None = None,
        kill_tree: KillTreeFn | None = None,
        is_port_free: PortCheckFn | None = None,
        reserved_ports: Iterable[int] = (),
        reserved_ranges: Iterable[tuple[int, int]] = (),
        poll_initial: float = READY_POLL_INITIAL,
        poll_factor: float = READY_POLL_FACTOR,
        poll_cap: float = READY_POLL_MAX,
        terminate_grace: float = TERMINATE_GRACE,
        on_base_url_change: Callable[[str | None], None] | None = None,
        path_ops: PathOps | None = None,
        alias_root: str | os.PathLike[str] | None = None,
        data_root: str | os.PathLike[str] | None = None,
        anchor_root: str | os.PathLike[str] | None = None,
        preflight: Callable[[TelaServeProfile], Any] | None = None,
        log_sink: Callable[[str], None] | None = None,
    ) -> None:
        self.executable = str(executable).strip() if executable else default_serve_executable()
        if default_profile is None:
            try:
                default_profile = serve_profile_from_env()
            except ValueError as exc:
                logger.warning("ignoring invalid TELA_SERVE_* profile settings: %s", exc)
                default_profile = TelaServeProfile()
        self.default_profile = default_profile
        self._base_env = None if base_env is None else dict(base_env)
        self._cwd = cwd
        self._health_probe: HealthProbeFn = health_probe or check_health_http
        self._spawn: SpawnFn = spawn or self._default_spawn
        self._clock = clock
        self._wait_clock = wait_clock
        self._wait_sleep = wait_sleep
        self._platform = platform or sys.platform
        self._job_factory = job_factory or jobobject.create_job_object
        self._kill_tree: KillTreeFn = kill_tree or (
            lambda pid: default_kill_tree(pid, platform=self._platform)
        )
        self._is_port_free: PortCheckFn = is_port_free or socket_port_is_free
        self._reserved_ports = tuple(int(p) for p in reserved_ports)
        self._reserved_ranges = tuple(reserved_ranges)
        self._poll_initial = float(poll_initial)
        self._poll_factor = float(poll_factor)
        self._poll_cap = float(poll_cap)
        self._terminate_grace = max(0.0, float(terminate_grace))
        self._on_base_url_change = on_base_url_change
        self._path_ops = path_ops
        self._alias_root = alias_root
        self._data_root = data_root
        self._anchor_root = anchor_root
        self._last_path_aliasing: dict[str, Any] | None = None
        self._last_launch_argv: list[str] = []
        self._preflight = preflight
        self._notified_base_url: str | None = None
        self._log_sink = log_sink or self._persist_engine_log
        self._logs = LogRing(log_capacity, sink=self._log_sink)
        self._state = ServeState.STOPPED
        self._proc: Any = None
        self._job_object: Any = None
        self._log_task: asyncio.Task[Any] | None = None
        self._start_abort: asyncio.Event | None = None
        self._start_abort_reason: str | None = None
        self._start_aborted_by_stop = False
        self._stop_generation = 0
        self._pending_start_requests = 0
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._last_start_action: str | None = None
        self._start_ready_task: asyncio.Task[Any] | None = None
        self._start_exit_task: asyncio.Task[Any] | None = None
        self._pid: int | None = None
        self._pgid: int | None = None
        self._port: int | None = None
        self._active_profile: TelaServeProfile | None = None
        self._profile_key: str | None = None
        self._secrets: tuple[str, ...] = ()
        self._started_at: float | None = None
        self._ready_at: float | None = None
        self._last_error: dict[str, Any] | None = None
        self._last_stop: dict[str, Any] | None = None
        self._restarts = 0
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    def _persist_engine_log(self, line: str) -> None:
        """Mirror redacted serve output into the rotating engine log file."""

        engine_logger.info("%s", redact_text(line, self._secrets))

    def _diagnostics_ops(self) -> PathOps:
        if self._path_ops is not None:
            return self._path_ops
        return _platform_path_ops(self._platform)

    def _codepage_diagnostics_for(
        self, *texts: str | None
    ) -> dict[str, Any] | None:
        joined = "\n".join(str(text) for text in texts if text)
        if not is_codepage_error(joined):
            return None
        try:
            diag = codepage_diagnostics(
                joined,
                args=self._last_launch_argv or None,
                ops=self._diagnostics_ops(),
            )
        except Exception as exc:  # pragma: no cover - defensive
            return {
                "platform": self._platform,
                "error_1113_detected": True,
                "messages": [],
                "error": f"{type(exc).__name__}: {exc}",
            }
        diag["launch_args"] = list(self._last_launch_argv)
        return diag

    # -- helpers ---------------------------------------------------------
    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def _alive(self) -> bool:
        return _process_alive(self._proc)

    def _notify_base_url(self, url: str | None) -> None:
        if url == self._notified_base_url:
            return
        self._notified_base_url = url
        callback = self._on_base_url_change
        if callback is not None:
            try:
                callback(url)
            except Exception:  # pragma: no cover - defensive
                logger.exception("tela serve base_url callback failed")

    def _request_start_abort(self, reason: str) -> None:
        event = self._start_abort
        if event is None:
            return
        if reason == "stop":
            self._start_aborted_by_stop = True
        self._start_abort_reason = reason
        event.set()

    def _abort_if_stale(self, generation: int, stage: str) -> None:
        """Raise start_cancelled when a stop happened since ``generation``."""
        if self._stop_generation != generation:
            self._start_aborted_by_stop = True
            raise TelaServeError(
                "start_cancelled",
                f"tela serve start was cancelled ({stage})",
                status=409,
                detail={"reason": "stop", "stage": stage},
            )

    def _tree_id(self, pid: int | None) -> int | None:
        if pid is None:
            return None
        if self._platform != "win32":
            return int(self._pgid if self._pgid is not None else pid)
        return int(pid)

    def _effective_state(self) -> ServeState:
        if self._state is ServeState.READY and not self._alive():
            self._notify_base_url(None)
            return ServeState.FAILED
        if self._pending_start_requests > 0 and self._state is not ServeState.STARTING:
            return ServeState.STARTING
        return self._state

    @property
    def ready(self) -> bool:
        return self._effective_state() is ServeState.READY

    def _is_ready_process(self) -> bool:
        """True when the live process is ready (ignores pending start requests)."""
        return self._state is ServeState.READY and self._alive()

    @property
    def active_profile(self) -> TelaServeProfile | None:
        """Currently active launch profile (None while stopped/failed)."""
        return self._active_profile

    @property
    def base_url(self) -> str | None:
        if self._active_profile is None or self._port is None:
            return None
        return client_base_url(self._active_profile.host, self._port)

    def _status_locked(self, action: str | None = None) -> dict[str, Any]:
        effective = self._effective_state()
        alive = self._alive()
        now = self._clock()
        active = self._active_profile
        uptime = None
        if effective is ServeState.READY and self._ready_at is not None:
            uptime = max(0.0, now - self._ready_at)
        payload: dict[str, Any] = {
            "state": effective.value,
            "ready": effective is ServeState.READY,
            "pid": self._pid if alive else None,
            "port": self._port if active is not None else None,
            "host": active.host if active is not None else None,
            "base_url": self.base_url if active is not None else None,
            "profile": active.summary() if active is not None else None,
            "profile_key": self._profile_key if active is not None else None,
            "started_at": self._started_at,
            "ready_at": self._ready_at,
            "uptime_sec": round(uptime, 3) if uptime is not None else None,
            "restarts": self._restarts,
            "last_error": self._last_error,
            "last_stop": self._last_stop,
            "executable": self.executable,
            "platform": self._platform,
            "log_lines": len(self._logs),
            "log_capacity": self._logs.capacity,
            "pending_starts": self._pending_start_requests,
            "last_action": self._last_start_action,
            "path_aliasing": self._last_path_aliasing,
        }
        if action:
            payload["action"] = action
        return payload

    def status(self) -> dict[str, Any]:
        return self._status_locked()

    def logs(self, tail: int = 100) -> dict[str, Any]:
        lines = redact_lines(self._logs.lines(tail), self._secrets)
        return {
            "lines": lines,
            "count": len(self._logs),
            "returned": len(lines),
            "capacity": self._logs.capacity,
            "dropped": self._logs.dropped,
            "state": self._effective_state().value,
        }

    # -- spawning --------------------------------------------------------
    async def _default_spawn(
        self, argv: Sequence[str], env: Mapping[str, str], cwd: str | Path | None
    ) -> tuple[Any, Any]:
        kwargs: dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
            "stdin": asyncio.subprocess.DEVNULL,
            "cwd": str(cwd) if cwd is not None else None,
            "env": dict(env),
        }
        if self._platform == "win32":
            job = None
            with contextlib.suppress(Exception):
                job = self._job_factory()
            if job is not None:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *argv, creationflags=CREATE_SUSPENDED, **kwargs
                    )
                except Exception:
                    _close_job(job)
                    raise
                if bind_windows_job(proc, job):
                    return proc, job
                # Could not attach the suspended child: clean it up and fall
                # back to a normal spawn killed via taskkill /F /T.
                with contextlib.suppress(Exception):
                    proc.kill()
                    await proc.wait()
                _close_job(job)
            proc = await asyncio.create_subprocess_exec(
                *argv, creationflags=CREATE_NEW_PROCESS_GROUP, **kwargs
            )
            return proc, None
        proc = await asyncio.create_subprocess_exec(*argv, start_new_session=True, **kwargs)
        return proc, None

    async def _read_logs(self, proc: Any) -> None:
        stdout = getattr(proc, "stdout", None)
        if stdout is None:
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                chunk = await stdout.read(4096)
                if not chunk:
                    break
                text = decoder.decode(chunk)
                if text:
                    self._logs.feed(redact_text(text, self._secrets))
            tail = decoder.decode(b"", final=True)
            if tail:
                self._logs.feed(redact_text(tail, self._secrets))
            self._logs.flush()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            self._logs.feed(f"[serve] log reader stopped: {type(exc).__name__}: {exc}")

    async def _cancel_task(self, task: asyncio.Task[Any] | None) -> None:
        if task is None:
            return
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    async def _drain_log_task(self, timeout: float = 0.5) -> None:
        task = self._log_task
        self._log_task = None
        if task is None:
            return
        if not task.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        await self._cancel_task(task)

    @staticmethod
    def _terminate_job(job: Any) -> None:
        if job is None:
            return
        with contextlib.suppress(Exception):
            job.terminate()
        with contextlib.suppress(Exception):
            job.close()

    async def _terminate_proc(self, proc: Any, pid: int | None, job: Any) -> None:
        if job is not None:
            self._terminate_job(job)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                # TerminateJobObject can take several seconds to tear down a
                # CUDA process; wait for the process object so stop() does not
                # return while the engine is still exiting.
                await asyncio.wait_for(
                    _wait_exit(proc),
                    timeout=max(self._terminate_grace, WINDOWS_JOB_EXIT_TIMEOUT),
                )
            if _process_alive(proc):
                with contextlib.suppress(Exception):
                    proc.kill()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait_for(_wait_exit(proc), timeout=1.0)
            return
        if proc is None:
            return
        alive_at_entry = _process_alive(proc)
        if not alive_at_entry:
            # Parent already exited: never signal a possibly-reused PID.
            return
        tree_id = self._tree_id(pid)
        if self._platform == "win32" and tree_id is not None:
            # Without a Job Object, terminate() only kills the parent process.
            # taskkill /F /T must run while the parent PID is still valid.
            with contextlib.suppress(Exception):
                await self._kill_tree(tree_id)
        if _process_alive(proc):
            with contextlib.suppress(Exception):
                proc.terminate()
            try:
                await asyncio.wait_for(_wait_exit(proc), timeout=self._terminate_grace)
            except (asyncio.CancelledError, Exception):
                pass
        if self._platform != "win32" and tree_id is not None:
            # POSIX: clean the whole recorded process group even when the
            # leader exited on SIGTERM (grandchildren would otherwise survive).
            with contextlib.suppress(Exception):
                await self._kill_tree(tree_id)
        if _process_alive(proc):
            with contextlib.suppress(Exception):
                proc.kill()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(_wait_exit(proc), timeout=2.0)

    # -- lifecycle -------------------------------------------------------
    def _pick_port(self, profile: TelaServeProfile) -> int:
        return pick_serve_port(
            profile.port,
            is_free=lambda port: self._is_port_free(profile.host, port),
            host=profile.host,
            reserved=self._reserved_ports,
            reserved_ranges=self._reserved_ranges,
        )

    def _preflight_disabled(self, profile: TelaServeProfile) -> bool:
        disabled_values = {"0", "off", "false", "no", "disable", "disabled"}
        sources: list[Mapping[str, Any]] = [os.environ]
        if self._base_env:
            sources.append(self._base_env)
        if getattr(profile, "env", None):
            sources.append(dict(profile.env))
        for source in sources:
            value = source.get("TELA_SERVE_PREFLIGHT")
            if value is not None and str(value).strip().lower() in disabled_values:
                return True
        return False

    async def _run_preflight(self, profile: TelaServeProfile) -> Any:
        fn = self._preflight
        if fn is None:
            from .tela_preflight import preflight_serve_profile

            fn = preflight_serve_profile
        try:
            result = await asyncio.to_thread(fn, profile)
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as exc:
            logger.warning("tela serve preflight skipped: %s", exc)
            return None

    def _preflight_error(self, result: Any, profile: TelaServeProfile) -> TelaServeError:
        message = redact_text(
            str(getattr(result, "error", None) or "tela serve preflight failed"),
            profile_secrets(profile),
        )
        code = str(getattr(result, "code", None) or "preflight_failed")
        explanation = explain(message)
        hints = tuple(str(item) for item in (getattr(result, "hints", ()) or ()))
        if not hints:
            hints = tuple(explanation.hints)
        detail: dict[str, Any] = {
            "explanation": explanation.to_dict(),
            "hints": list(hints),
            "logs_tail": [],
        }
        try:
            preflight_doc = result.to_dict() if hasattr(result, "to_dict") else result
        except Exception:  # pragma: no cover - defensive
            preflight_doc = None
        if isinstance(preflight_doc, Mapping):
            doc = dict(preflight_doc)
            doc["hints"] = list(hints)
            detail["preflight"] = doc
        return TelaServeError(
            code,
            message,
            status=422,
            detail=detail,
            retryable=False,
        )

    async def _cleanup_resources(
        self, proc: Any, job: Any, *, capture_logs: bool = True, log_timeout: float = 0.3
    ) -> list[str]:
        if capture_logs:
            await self._drain_log_task(timeout=log_timeout)
        tail = self._logs.lines(_LOG_TAIL_LINES)
        if proc is not None:
            await self._terminate_proc(proc, self._pid, job)
        await self._drain_log_task(timeout=0.2)
        self._proc = None
        self._job_object = None
        self._pid = None
        self._pgid = None
        self._start_ready_task = None
        self._start_exit_task = None
        self._notify_base_url(None)
        return tail

    def _clear_active_profile(self) -> None:
        self._active_profile = None
        self._port = None
        self._profile_key = None

    def _detect_pgid(self, proc: Any) -> int | None:
        pid = getattr(proc, "pid", None)
        if self._platform == "win32" or not isinstance(pid, int):
            return None
        getpgid = getattr(os, "getpgid", None)
        if getpgid is None:
            return pid
        try:
            return getpgid(pid)
        except (OSError, AttributeError):
            return pid

    async def _fail_start(
        self,
        code: str,
        message: str,
        proc: Any,
        job: Any,
        *,
        status: int = 503,
        retryable: bool | None = None,
        extra_detail: Mapping[str, Any] | None = None,
        fallback_hints: Sequence[str] = (),
        log_timeout: float = 0.3,
    ) -> TelaServeError:
        tail = await self._cleanup_resources(proc, job, capture_logs=True, log_timeout=log_timeout)
        tail = redact_lines(tail, self._secrets)
        detail = dict(extra_detail or {})
        detail["logs_tail"] = tail
        explanation = (
            explain_tail("\n".join(tail), exclude_codes=("engine_loading",))
            if tail
            else explain_tail("process exited", exclude_codes=("engine_loading",))
        )
        detail["explanation"] = explanation.to_dict()
        if explanation.known:
            detail["hints"] = list(explanation.hints)
        elif fallback_hints:
            detail["hints"] = list(fallback_hints)
        else:
            detail["hints"] = list(explanation.hints)
        codepage = self._codepage_diagnostics_for(message, *tail)
        if codepage is not None:
            detail["codepage_diagnostics"] = codepage
            hints = list(detail.get("hints") or [])
            for advice in codepage.get("messages") or ():
                if advice not in hints:
                    hints.append(advice)
            detail["hints"] = hints
        error = TelaServeError(
            code,
            redact_text(message, self._secrets),
            status=status,
            detail=detail,
            retryable=retryable,
        )
        self._state = ServeState.FAILED
        self._last_error = error.to_dict()
        self._clear_active_profile()
        return error

    async def _handle_start_timeout(
        self, exc: TelaServeError, proc: Any, job: Any
    ) -> TelaServeError:
        return await self._fail_start(
            "ready_timeout",
            exc.message,
            proc,
            job,
            status=503,
            retryable=True,
            extra_detail=dict(exc.detail),
            fallback_hints=(
                "确认显卡驱动、显存余量与模型文件正常。",
                "查看日志尾部定位卡在哪一步；加载最长等待 900 秒。",
            ),
            log_timeout=0.2,
        )

    async def _handle_process_exit(
        self, proc: Any, job: Any, code: int | None
    ) -> TelaServeError:
        if code is None:
            code = getattr(proc, "returncode", None)
        profile_key = self._profile_key
        return await self._fail_start(
            "process_exited",
            f"tela serve exited before /health reported ready (exit code={code})",
            proc,
            job,
            status=503,
            extra_detail={"returncode": code, "profile_key": profile_key},
            fallback_hints=(
                "看日志最后几行：常见是 checkpoint 不存在、显存不足、驱动过旧或端口被占。",
                "确认 preset 与模型路径正确后再启动。",
            ),
            log_timeout=0.5,
        )

    async def _start_locked(
        self, profile: TelaServeProfile, *, generation: int | None = None
    ) -> dict[str, Any]:
        if generation is None:
            generation = self._stop_generation

        def check_stale(stage: str) -> None:
            if self._stop_generation != generation:
                self._start_aborted_by_stop = True
                raise _StartAborted("stop")

        abort_event = asyncio.Event()
        self._start_abort = abort_event
        self._start_abort_reason = None
        ready_task: asyncio.Task[Any] | None = None
        exit_task: asyncio.Task[Any] | None = None
        proc: Any = None
        job: Any = None
        try:
            check_stale("queued")
            if self._proc is not None:
                if self._alive():
                    await self._stop_locked("restart")
                else:
                    await self._cleanup_resources(
                        self._proc, self._job_object, capture_logs=True, log_timeout=0.3
                    )
                    self._state = ServeState.STOPPED
                    self._clear_active_profile()
            elif self._job_object is not None:
                self._terminate_job(self._job_object)
                self._job_object = None
            check_stale("old_process_stopped")
            self._state = ServeState.STARTING
            self._last_error = None
            self._ready_at = None
            self._started_at = None
            self._profile_key = None
            self._active_profile = None
            self._port = None
            self._secrets = ()
            self._last_path_aliasing = None
            self._last_launch_argv = []
            self._logs.clear()
            if self._preflight_disabled(profile):
                self._logs.append_line(
                    "[serve] preflight disabled via TELA_SERVE_PREFLIGHT"
                )
                preflight_result = None
            else:
                preflight_result = await self._run_preflight(profile)
                check_stale("preflight")
            if preflight_result is not None and not bool(
                getattr(preflight_result, "ok", True)
            ):
                error = self._preflight_error(preflight_result, profile)
                self._state = ServeState.FAILED
                self._last_error = error.to_dict()
                self._clear_active_profile()
                self._notify_base_url(None)
                self._logs.append_line(
                    redact_text(
                        f"[serve] preflight failed [{error.code}]: {error.message}",
                        profile_secrets(profile),
                    )
                )
                raise error
            try:
                port = self._pick_port(profile)
            except TelaServeError as exc:
                self._state = ServeState.FAILED
                self._last_error = exc.to_dict()
                self._clear_active_profile()
                self._notify_base_url(None)
                raise
            active = profile.with_port(port)
            self._active_profile = active
            self._port = port
            try:
                plan = prepare_serve_paths(
                    active,
                    self.executable,
                    base_env=self._base_env,
                    platform=self._platform,
                    path_ops=self._path_ops,
                    alias_root=self._alias_root,
                    data_root=self._data_root,
                    anchor_root=self._anchor_root,
                )
                argv = _build_serve_argv(plan.profile, plan.executable, port)
                env = plan.env
            except ValueError as exc:
                self._state = ServeState.FAILED
                error = TelaServeError(
                    "invalid_profile", f"invalid tela serve profile: {exc}", status=422
                )
                self._last_error = error.to_dict()
                self._clear_active_profile()
                self._notify_base_url(None)
                raise error from exc
            self._secrets = profile_secrets(active)
            self._last_launch_argv = redact_command(argv)
            self._last_path_aliasing = plan.to_dict()
            self._active_profile = plan.profile
            self._logs.append_line(
                redact_text(
                    "[serve] launch: " + " ".join(redact_command(argv)), self._secrets
                )
            )
            if plan.aliased or plan.warnings:
                self._logs.append_line(
                    redact_text(
                        f"[serve] path aliasing: aliased={plan.aliased} "
                        f"warnings={len(plan.warnings)}",
                        self._secrets,
                    )
                )
                for warning in plan.warnings:
                    self._logs.append_line(
                        redact_text(f"[serve] path warning: {warning}", self._secrets)
                    )
                if plan.warnings:
                    logger.warning(
                        "tela serve path aliasing warnings: %s",
                        ", ".join(plan.warnings),
                    )
            check_stale("before_spawn")
            try:
                proc, job = await self._spawn(argv, env, self._cwd)
            except FileNotFoundError as exc:
                self._state = ServeState.FAILED
                error = TelaServeError(
                    "executable_not_found",
                    f"tela executable not found: {self.executable}",
                    status=503,
                    detail={
                        "executable": self.executable,
                        "hints": [
                            "设置 TELA_SERVE_EXECUTABLE 或 TELA_DOCTOR_EXECUTABLE 指向 tela 可执行文件。",
                            "Windows 上确认盘符（如 D:）已挂载且路径正确。",
                        ],
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                self._last_error = error.to_dict()
                self._clear_active_profile()
                self._notify_base_url(None)
                raise error from exc
            except (PermissionError, OSError) as exc:
                self._state = ServeState.FAILED
                error = TelaServeError(
                    "spawn_failed",
                    f"failed to launch tela serve: {type(exc).__name__}: {exc}",
                    status=503,
                    detail={
                        "executable": self.executable,
                        "hints": [
                            "检查可执行文件权限、路径拼写，以及是否被安全软件拦截。",
                            "确认没有旧的 tela 进程持有同名文件。",
                        ],
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                self._last_error = error.to_dict()
                self._clear_active_profile()
                self._notify_base_url(None)
                raise error from exc
            self._proc = proc
            self._job_object = job
            self._pid = getattr(proc, "pid", None)
            self._pgid = self._detect_pgid(proc)
            self._started_at = self._clock()
            self._profile_key = profile.key()
            check_stale("after_spawn")
            self._log_task = asyncio.create_task(
                self._read_logs(proc), name="tela-serve-logs"
            )
            base_url = client_base_url(active.host, port) or "http://127.0.0.1:8765"
            ready_task = asyncio.create_task(
                wait_for_ready(
                    base_url,
                    timeout=active.ready_timeout,
                    probe=self._health_probe,
                    clock=self._wait_clock,
                    sleep=self._wait_sleep,
                    initial=self._poll_initial,
                    factor=self._poll_factor,
                    cap=self._poll_cap,
                ),
                name="tela-serve-ready",
            )
            exit_task = asyncio.create_task(_wait_exit(proc), name="tela-serve-exit")
            abort_task = asyncio.create_task(abort_event.wait(), name="tela-serve-abort")
            self._start_ready_task = ready_task
            self._start_exit_task = exit_task
            try:
                done, _pending = await asyncio.wait(
                    {ready_task, exit_task, abort_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if abort_task in done:
                    raise _StartAborted(self._start_abort_reason or "cancelled")
                if ready_task in done and not exit_task.done():
                    await self._cancel_task(exit_task)
                    try:
                        probe_result, polls = ready_task.result()
                    except TelaServeError as exc:
                        raise await self._handle_start_timeout(exc, proc, job) from exc
                    if not self._alive():
                        raise await self._handle_process_exit(proc, job, None)
                    self._state = ServeState.READY
                    self._ready_at = self._clock()
                    self._last_error = None
                    self._notify_base_url(self.base_url)
                    logger.info(
                        "tela serve ready on %s (pid=%s, polls=%s, status=%s)",
                        base_url,
                        self._pid,
                        polls,
                        probe_result.status,
                    )
                    return self._status_locked(action="started")
                await self._cancel_task(ready_task)
                code = None
                if exit_task.done() and not exit_task.cancelled():
                    with contextlib.suppress(Exception):
                        code = exit_task.result()
                raise await self._handle_process_exit(proc, job, code)
            finally:
                await self._cancel_task(abort_task)
        except _StartAborted as exc:
            await self._cancel_task(ready_task)
            await self._cancel_task(exit_task)
            await self._cleanup_resources(proc, job, capture_logs=False, log_timeout=0.2)
            self._state = ServeState.STOPPED
            self._last_error = None
            self._last_stop = {
                "reason": "start_cancelled",
                "detail": exc.reason,
                "pid": getattr(proc, "pid", None) if proc is not None else None,
                "port": self._port,
                "at": self._clock(),
                "returncode": getattr(proc, "returncode", None) if proc is not None else None,
            }
            self._clear_active_profile()
            self._notify_base_url(None)
            raise TelaServeError(
                "start_cancelled",
                f"tela serve start was cancelled ({exc.reason})",
                status=409,
                detail={"reason": exc.reason},
            ) from exc
        except asyncio.CancelledError:
            await self._cancel_task(ready_task)
            await self._cancel_task(exit_task)
            await self._cleanup_resources(proc, job, capture_logs=False, log_timeout=0.2)
            self._state = ServeState.STOPPED
            self._last_error = None
            self._last_stop = {
                "reason": "task_cancelled",
                "pid": getattr(proc, "pid", None) if proc is not None else None,
                "port": self._port,
                "at": self._clock(),
                "returncode": getattr(proc, "returncode", None) if proc is not None else None,
            }
            self._clear_active_profile()
            self._notify_base_url(None)
            raise
        except TelaServeError:
            await self._cancel_task(ready_task)
            await self._cancel_task(exit_task)
            if proc is not None and self._proc is proc:
                await self._cleanup_resources(proc, job, capture_logs=True, log_timeout=0.2)
            self._clear_active_profile()
            self._notify_base_url(None)
            raise
        except (KeyboardInterrupt, SystemExit):
            await self._cancel_task(ready_task)
            await self._cancel_task(exit_task)
            if proc is not None and self._proc is proc:
                await self._cleanup_resources(proc, job, capture_logs=False, log_timeout=0.2)
            self._state = ServeState.STOPPED
            self._clear_active_profile()
            self._notify_base_url(None)
            raise
        except BaseException as exc:
            await self._cancel_task(ready_task)
            await self._cancel_task(exit_task)
            if proc is not None and self._proc is proc:
                tail = await self._cleanup_resources(
                    proc, job, capture_logs=True, log_timeout=0.2
                )
            else:
                tail = self._logs.lines(_LOG_TAIL_LINES)
            tail = redact_lines(tail, self._secrets)
            explanation = (
                explain_tail("\n".join(tail), exclude_codes=("engine_loading",))
                if tail
                else explain_tail("process exited", exclude_codes=("engine_loading",))
            )
            error = TelaServeError(
                "start_failed",
                redact_text(
                    f"unexpected error while starting tela serve: {type(exc).__name__}: {exc}",
                    self._secrets,
                ),
                status=503,
                detail={
                    "explanation": explanation.to_dict(),
                    "hints": list(explanation.hints),
                    "logs_tail": tail,
                    "error": redact_text(f"{type(exc).__name__}: {exc}", self._secrets),
                },
            )
            codepage = self._codepage_diagnostics_for(str(exc), *tail)
            if codepage is not None:
                error.detail["codepage_diagnostics"] = codepage
                hints = list(error.detail.get("hints") or [])
                for advice in codepage.get("messages") or ():
                    if advice not in hints:
                        hints.append(advice)
                error.detail["hints"] = hints
            self._state = ServeState.FAILED
            self._last_error = error.to_dict()
            self._clear_active_profile()
            self._notify_base_url(None)
            raise error from exc
        finally:
            self._start_ready_task = None
            self._start_exit_task = None
            if self._start_abort is abort_event:
                self._start_abort = None
                self._start_abort_reason = None

    def request_start(self, profile: TelaServeProfile | None = None) -> dict[str, Any]:
        """Queue a start in the background and return immediately (API 202).

        The returned snapshot shows ``state="starting"`` (``pending_starts``
        >= 1) even before the task acquires the lifecycle lock; callers poll
        :meth:`status` until ``state`` is ``ready``/``failed``/``stopped`` and
        ``pending_starts`` is back to 0.
        """
        target = profile or self.default_profile
        if not isinstance(target, TelaServeProfile):
            target = TelaServeProfile.from_mapping(target)  # type: ignore[arg-type]
        loop = asyncio.get_running_loop()
        generation = self._stop_generation
        self._pending_start_requests += 1
        task = loop.create_task(
            self._run_background_start(target, generation),
            name="tela-serve-bg-start",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return {
            **self._status_locked(action="starting"),
            "requested_profile": target.summary(),
        }

    async def _run_background_start(
        self, target: TelaServeProfile, generation: int
    ) -> None:
        try:
            status = await self.ensure_running(target, _generation=generation)
            self._last_start_action = status.get("action")
        except asyncio.CancelledError:
            self._last_start_action = "cancelled"
            raise
        except TelaServeError as exc:
            if exc.code == "start_cancelled":
                self._last_start_action = "cancelled"
            else:
                self._last_start_action = "failed"
                if self._last_error is None:
                    self._last_error = exc.to_dict()
                    self._state = ServeState.FAILED
                self._clear_active_profile()
                self._notify_base_url(None)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("background tela serve start failed")
            self._last_start_action = "failed"
            self._state = ServeState.FAILED
            self._last_error = {
                "code": "start_failed",
                "message": redact_text(f"{type(exc).__name__}: {exc}", self._secrets),
                "hints": ["查看服务日志后重试。"],
            }
            self._clear_active_profile()
            self._notify_base_url(None)
        finally:
            self._pending_start_requests = max(0, self._pending_start_requests - 1)
            task = asyncio.current_task()
            if task is not None:
                self._background_tasks.discard(task)

    async def _drain_background_starts(
        self,
        tasks: Iterable[asyncio.Task[Any]] | None = None,
        *,
        timeout: float = 2.0,
    ) -> None:
        source = self._background_tasks if tasks is None else tasks
        tasks = [task for task in source if not task.done()]
        if not tasks:
            return
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def start(
        self,
        profile: TelaServeProfile | None = None,
        *,
        _generation: int | None = None,
    ) -> dict[str, Any]:
        target = profile or self.default_profile
        if not isinstance(target, TelaServeProfile):
            target = TelaServeProfile.from_mapping(target)  # type: ignore[arg-type]
        generation = self._stop_generation if _generation is None else _generation
        async with self._get_lock():
            self._abort_if_stale(generation, "queued")
            return await self._start_locked(target, generation=generation)

    async def ensure_running(
        self,
        profile: TelaServeProfile | None = None,
        *,
        _generation: int | None = None,
    ) -> dict[str, Any]:
        """Reuse a ready process on the same profile; otherwise (re)start."""
        target = profile or self.default_profile
        if not isinstance(target, TelaServeProfile):
            target = TelaServeProfile.from_mapping(target)  # type: ignore[arg-type]
        generation = self._stop_generation if _generation is None else _generation
        async with self._get_lock():
            self._abort_if_stale(generation, "queued")
            alive = self._alive()
            same_profile = self._profile_key == target.key()
            if alive and self._is_ready_process() and same_profile:
                return self._status_locked(action="reused")
            if alive:
                reason = "profile_changed" if not same_profile else "restart"
                await self._stop_locked(reason)
                self._abort_if_stale(generation, "old_process_stopped")
                self._restarts += 1
                status = await self._start_locked(target, generation=generation)
                status["action"] = "restarted"
                return status
            had_previous = (
                self._profile_key is not None
                or self._state is ServeState.FAILED
                or self._proc is not None
            )
            self._abort_if_stale(generation, "before_start")
            if had_previous:
                self._restarts += 1
            status = await self._start_locked(target, generation=generation)
            status["action"] = "restarted" if had_previous else "started"
            return status

    async def _stop_locked(self, reason: str) -> dict[str, Any]:
        proc = self._proc
        job = self._job_object
        pid = self._pid
        if proc is None:
            if job is not None:
                self._terminate_job(job)
                self._job_object = None
                self._state = ServeState.STOPPED
                self._last_error = None
                self._last_stop = {
                    "reason": reason,
                    "pid": None,
                    "port": self._port,
                    "at": self._clock(),
                    "returncode": None,
                }
                self._clear_active_profile()
                self._notify_base_url(None)
                return self._status_locked(action="stopped")
            self._state = ServeState.STOPPED
            return self._status_locked(action="noop")
        self._state = ServeState.STOPPING
        await self._terminate_proc(proc, pid, job)
        await self._drain_log_task(timeout=0.5)
        self._proc = None
        self._job_object = None
        self._pid = None
        self._pgid = None
        self._state = ServeState.STOPPED
        self._last_stop = {
            "reason": reason,
            "pid": pid,
            "port": self._port,
            "at": self._clock(),
            "returncode": getattr(proc, "returncode", None),
        }
        self._last_error = None
        self._clear_active_profile()
        self._notify_base_url(None)
        return self._status_locked(action="stopped")

    async def stop(self, reason: str = "api") -> dict[str, Any]:
        self._stop_generation += 1
        self._request_start_abort("stop")
        # Snapshot only the background starts that existed when stop began:
        # a new start requested while stop is still running (e.g. right after
        # the user clicks stop then start) belongs to the new generation and
        # must not be drained/cancelled by this stop call.
        stale_starts = [task for task in self._background_tasks if not task.done()]
        async with self._get_lock():
            aborted = self._start_aborted_by_stop
            self._start_aborted_by_stop = False
            if self._proc is None and self._job_object is None:
                if aborted:
                    result = self._status_locked(action="stopped")
                else:
                    result = await self._stop_locked(reason)
            else:
                result = await self._stop_locked(reason)
        await self._drain_background_starts(stale_starts)
        return self._status_locked(action=result.get("action"))

    shutdown = stop

    # -- cancellation via engine API -------------------------------------
    async def cancel_render(
        self,
        job_id: str,
        adapter: Any,
        *,
        force_restart: bool = False,
    ) -> dict[str, Any]:
        """Cancel an in-flight render with ``DELETE /v1/videos/{id}`` first.

        ``adapter`` needs a ``cancel_video(job_id)`` method returning an object
        with ``ok``/``deleted``/``status``/``error`` (like
        :class:`app.engine.tela.CancelResult`). Killing/restarting the serve
        process only happens when ``force_restart=True`` and the API cancel was
        not confirmed.
        """
        if not isinstance(job_id, str) or not job_id.strip():
            raise TelaServeError(
                "invalid_request", "job_id is required", status=422, detail={"field": "job_id"}
            )
        generation = self._stop_generation
        job_id = job_id.strip()
        cancel_fn = getattr(adapter, "cancel_video", None)
        if not callable(cancel_fn):
            raise TelaServeError(
                "invalid_request",
                "adapter does not support cancel_video",
                status=422,
                detail={"field": "adapter"},
            )
        result = await asyncio.to_thread(cancel_fn, job_id)
        if inspect.isawaitable(result):
            result = await result
        deleted = bool(getattr(result, "deleted", False))
        ok = bool(getattr(result, "ok", False))
        engine_status = getattr(result, "status", None)
        error_text = getattr(result, "error", None)
        base: dict[str, Any] = {
            "job_id": job_id,
            "engine_status": engine_status,
            "deleted": deleted,
            "restarted": False,
        }
        if ok and deleted:
            return {
                **base,
                "cancelled": True,
                "method": "delete",
                "error": None,
                "explanation": None,
            }
        if engine_status == "not_found":
            return {
                **base,
                "cancelled": True,
                "method": "not_found",
                "error": None,
                "explanation": None,
            }
        text = redact_text(
            error_text or f"tela cancel failed for job {job_id} (status={engine_status})",
            self._secrets,
        )
        explanation = error_detail(text)
        failure = {
            **base,
            "cancelled": False,
            "method": "none",
            "error": text,
            "explanation": explanation,
        }
        if not force_restart:
            return failure
        async with self._get_lock():
            self._abort_if_stale(generation, "cancel_restart")
            active = self._active_profile
            if not self._alive() or active is None:
                return {
                    **failure,
                    "note": "no running tela serve process to restart; API cancel was not confirmed",
                }
            await self._stop_locked("cancel_fallback")
            self._abort_if_stale(generation, "cancel_old_stopped")
            self._restarts += 1
            try:
                await self._start_locked(active, generation=generation)
                restarted = True
                restart_error = None
            except TelaServeError as exc:
                restarted = False
                restart_error = exc.to_dict()
            return {
                **failure,
                "cancelled": True,
                "method": "process_restart",
                "restarted": restarted,
                "restart_error": restart_error,
                "note": "API cancel was not confirmed; the serve process was restarted as a last resort",
            }
