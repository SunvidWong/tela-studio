"""Lip-sync adapter protocol, deterministic fake and configurable command backend.

The real Wav2Lip backend is invoked through an argv-list command
adapter (never ``shell=True``) that receives ``{video_path}``, ``{audio_path}``
and writes the lip-synced video to ``{out_path}`` plus an optional JSON
sidecar.  Outputs stay under ``data_root`` and are validated (container
signature, non-empty, size cap, optional duration metadata) before being
accepted.

Default mode is ``unavailable``: ``POST /api/v1/audio/lipsync`` keeps the
structured 501 ``lipsync_planned`` contract until an operator explicitly sets
``TELA_LIPSYNC_ADAPTER_MODE=command`` (or injects a fake adapter in tests).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shlex
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..core.config import (
    Settings,
    adapter_float,
    adapter_int,
    adapter_mode,
    adapter_setting,
)
from ..core.guards import build_env
from ..jobs.subprocess_runner import ProcessResult, run_process
from ..providers.base import Usage
from .audio_probe import extract_number, ffprobe_duration
from .errors import (
    AdapterBadOutput,
    AdapterCancelled,
    AdapterError,
    AdapterNotConfigured,
    AdapterOutputTooLarge,
    AdapterTimeout,
)

LIPSYNC_ADAPTER_MODES = ("unavailable", "mock", "command")
LIPSYNC_OPTION_KEYS = frozenset({"box", "pads", "detector", "device", "resize_factor"})
LIPSYNC_DEVICES = frozenset({"auto", "cuda", "cpu"})
LIPSYNC_DETECTORS = frozenset({"auto", "sfd", "yunet", "box"})
_DEFAULT_MAX_BYTES = 500 * 1024 * 1024
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_SAFE_EXT = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
_DEFAULT_WAV2LIP_DIR = os.getenv("TELA_WAV2LIP_DIR") or str(
    Path(os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio")))
    / "models"
    / "lipsync"
    / "wav2lip"
)


@dataclass(frozen=True)
class LipSyncRequest:
    video_path: str
    audio_path: str
    episode_id: str | None = None
    dubbing_job_id: str | None = None
    backend: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LipSyncResult:
    provider: str
    model: str
    model_snapshot: str
    request_id: str
    video: bytes
    duration_sec: float | None
    usage: Usage
    cost_microcredits: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class LipSyncProvider:
    provider_id: str
    model: str
    local: bool

    def apply(self, request: LipSyncRequest) -> LipSyncResult:  # pragma: no cover - protocol
        raise NotImplementedError


class FakeLipSyncProvider:
    """Deterministic fake for tests; never claims to be real video."""

    def __init__(
        self,
        *,
        provider_id: str = "fake-lipsync",
        model: str = "wav2lip-fake",
        local: bool = True,
        error: BaseException | None = None,
        duration_sec: float | None = 12.25,
        video: bytes | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        self.provider_id = provider_id
        self.model = model
        self.local = local
        self.error = error
        self.duration_sec = duration_sec
        self.video = video
        self.metadata = dict(metadata or {})
        self.calls = 0

    def apply(self, request: LipSyncRequest) -> LipSyncResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        payload = {
            "fake": True,
            "provider": self.provider_id,
            "model": self.model,
            "video_path": request.video_path,
            "audio_path": request.audio_path,
            "episode_id": request.episode_id,
            "dubbing_job_id": request.dubbing_job_id,
            "call": self.calls,
        }
        video = self.video or (
            b"\x00\x00\x00\x18ftypisom"
            + json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf8")
        )
        duration = self.duration_sec
        if duration is None:
            duration = request.options.get("duration_sec")
        return LipSyncResult(
            provider=self.provider_id,
            model=self.model,
            model_snapshot=self.model,
            request_id=f"{self.provider_id}-{self.calls:04d}",
            video=video,
            duration_sec=float(duration) if isinstance(duration, (int, float)) else None,
            usage=Usage(seconds=max(1, math.ceil(float(duration or 1.0))), calls=1),
            metadata={
                "local": self.local,
                "placeholder": True,
                "real": False,
                "adapter_mode": "mock",
                "backend": "fake",
                **self.metadata,
            },
        )


@dataclass(frozen=True)
class LipSyncCommandConfig:
    provider_id: str
    model: str
    model_snapshot: str
    command_raw: str | None
    timeout: float
    max_bytes: int
    data_root: Path
    workdir: str
    out_ext: str
    ffprobe: str | None = None
    wav2lip_dir: str = _DEFAULT_WAV2LIP_DIR
    checkpoint: str = ""
    yunet_model: str = ""
    device: str = "auto"


def load_lipsync_command_config(
    settings: Settings | None,
    *,
    data_root: str | Path | None = None,
) -> LipSyncCommandConfig:
    if data_root is None and settings is not None:
        data_root = settings.data_root
    root = Path(data_root) if data_root is not None else Path.home() / ".tela"
    return LipSyncCommandConfig(
        provider_id=adapter_setting(settings, "TELA_LIPSYNC_PROVIDER", "command-wav2lip")
        or "command-wav2lip",
        model=adapter_setting(settings, "TELA_LIPSYNC_MODEL", "wav2lip-gan")
        or "wav2lip-gan",
        model_snapshot=adapter_setting(
            settings, "TELA_LIPSYNC_MODEL_SNAPSHOT", "wav2lip_gan.pth"
        )
        or "wav2lip_gan.pth",
        command_raw=adapter_setting(settings, "TELA_LIPSYNC_CMD"),
        timeout=adapter_float(
            settings, "TELA_LIPSYNC_CMD_TIMEOUT", 600.0, minimum=5.0, maximum=7200.0
        ),
        max_bytes=adapter_int(
            settings,
            "TELA_LIPSYNC_MAX_VIDEO_BYTES",
            _DEFAULT_MAX_BYTES,
            minimum=1024,
            maximum=4 * 1024 * 1024 * 1024,
        ),
        data_root=root,
        workdir=adapter_setting(
            settings, "TELA_LIPSYNC_CMD_WORKDIR", "temp/lipsync-adapters"
        )
        or "temp/lipsync-adapters",
        out_ext=adapter_setting(settings, "TELA_LIPSYNC_OUT_EXT", ".mp4") or ".mp4",
        ffprobe=adapter_setting(settings, "TELA_FFPROBE"),
        wav2lip_dir=adapter_setting(
            settings, "TELA_WAV2LIP_DIR", _DEFAULT_WAV2LIP_DIR
        )
        or _DEFAULT_WAV2LIP_DIR,
        checkpoint=adapter_setting(settings, "TELA_WAV2LIP_CHECKPOINT", "") or "",
        yunet_model=adapter_setting(settings, "TELA_YUNET_MODEL", "") or "",
        device=adapter_setting(settings, "TELA_LIPSYNC_DEVICE", "auto") or "auto",
    )


def resolve_lipsync_mode(settings: Settings | None = None) -> str:
    mode = adapter_mode(
        settings, "lipsync_adapter_mode", "TELA_LIPSYNC_ADAPTER_MODE", "unavailable"
    )
    if mode in ("off", "none", "disabled"):
        mode = "unavailable"
    if mode not in LIPSYNC_ADAPTER_MODES:
        raise ValueError(
            f"invalid TELA_LIPSYNC_ADAPTER_MODE={mode!r}; "
            f"expected one of {', '.join(LIPSYNC_ADAPTER_MODES)}"
        )
    return mode


def build_lipsync_adapter(
    settings: Settings | None = None,
) -> LipSyncProvider | None:
    mode = resolve_lipsync_mode(settings)
    if mode == "unavailable":
        return None
    if mode == "mock":
        return FakeLipSyncProvider()
    return CommandLipSyncProvider(load_lipsync_command_config(settings))


def _tokenize_command(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        raise AdapterNotConfigured(detail="lip sync command template is empty")
    if len(text) > 16384:
        raise AdapterNotConfigured(detail="lip sync command template is too long")
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            raise AdapterNotConfigured(
                detail="lip sync command JSON argv is not valid JSON"
            ) from None
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(isinstance(item, str) for item in parsed)
        ):
            raise AdapterNotConfigured(
                detail="lip sync command JSON argv must be a non-empty string array"
            )
        argv = list(parsed)
    else:
        if __import__("os").name == "nt":
            parts = shlex.split(text, posix=False)
            argv = [
                part[1:-1]
                if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"')
                else part
                for part in parts
            ]
        else:
            argv = shlex.split(text)
        if not argv:
            raise AdapterNotConfigured(detail="lip sync command produced no argv tokens")
    if any(not isinstance(item, str) or "\x00" in item for item in argv):
        raise AdapterNotConfigured(detail="lip sync argv entries must be NUL-free strings")
    return argv


def default_lipsync_runner(
    argv: list[str],
    *,
    stdin_data: bytes | None = None,
    env: Mapping[str, str],
    cwd: Path,
    timeout: float,
    cancel: Any = None,
) -> ProcessResult:
    return run_process(
        argv,
        base_env=env,
        inherit_env=False,
        cwd=cwd,
        timeout=timeout,
        cancel=cancel,
        stdin_data=stdin_data,
    )


def _resolve_under_root(root: Path, raw: str | Path, *, field_name: str) -> Path:
    root_path = Path(root).expanduser().resolve()
    candidate = Path(raw).expanduser()
    target = candidate.resolve() if candidate.is_absolute() else (root_path / candidate).resolve()
    if target.drive.upper() == "C:" or not target.is_relative_to(root_path):
        raise AdapterError(
            "invalid_path",
            detail=f"{field_name} must stay inside data_root",
            status=422,
        )
    return target


def _attr(result: Any, name: str, default: Any = None) -> Any:
    if isinstance(result, Mapping):
        return result.get(name, default)
    return getattr(result, name, default)


def _tail(text: Any, limit: int = 300) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned[-limit:]


def _is_video_bytes(data: bytes) -> bool:
    if len(data) < 12:
        return False
    if b"ftyp" in data[:64]:
        return True
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"AVI ":
        return True
    return False


def _safe_config_path(value: Any, *, field: str) -> str:
    """Server-configured paths only: reject option-like/UNC/control values."""

    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise AdapterNotConfigured(detail=f"{field} must be a string")
    text = value.strip()
    if (
        not text
        or len(text) > 1024
        or text.startswith("-")
        or text.startswith(("\\\\", "//"))
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise AdapterNotConfigured(
            detail=f"{field} must be a local filesystem path (no UNC/option-like values)"
        )
    return text


def _enum_option(
    value: Any, allowed: frozenset[str], default: str, *, field: str
) -> str:
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        raise AdapterBadOutput(detail=f"lip sync option {field} must be a string")
    text = value.strip().lower()
    if text not in allowed:
        raise AdapterBadOutput(
            detail=f"lip sync option {field} must be one of {', '.join(sorted(allowed))}"
        )
    return text


def _int_option(
    value: Any, default: int, *, field: str, minimum: int = 1, maximum: int = 8
) -> str:
    if value is None or value == "":
        return str(default)
    if isinstance(value, bool):
        raise AdapterBadOutput(detail=f"lip sync option {field} must be an integer")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise AdapterBadOutput(detail=f"lip sync option {field} must be an integer")
    if not (minimum <= number <= maximum):
        raise AdapterBadOutput(
            detail=f"lip sync option {field} must be within {minimum}..{maximum}"
        )
    return str(number)


def _int_list_option(
    value: Any,
    default: str,
    *,
    length: int,
    field: str,
    minimum: int = 0,
    maximum: int = 100000,
) -> list[int]:
    if value is None or value == "":
        return [int(part) for part in default.split()]
    if isinstance(value, str):
        parts = [part for part in value.replace(",", " ").split() if part]
    elif isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        raise AdapterBadOutput(detail=f"lip sync option {field} must be an integer list")
    if len(parts) != length:
        raise AdapterBadOutput(
            detail=f"lip sync option {field} requires {length} integers"
        )
    numbers: list[int] = []
    for part in parts:
        text = str(part).strip()
        if not text or (text[0] == "-" and not text[1:].isdigit()) or (
            not text.lstrip("-").isdigit()
        ):
            raise AdapterBadOutput(
                detail=f"lip sync option {field} must contain integers"
            )
        number = int(text)
        if not (minimum <= number <= maximum):
            raise AdapterBadOutput(
                detail=f"lip sync option {field} values must be within {minimum}..{maximum}"
            )
        numbers.append(number)
    return numbers


def _box_option(value: Any) -> str:
    numbers = _int_list_option(
        value, "", length=4, field="box", minimum=0, maximum=100000
    )
    if not numbers:
        return ""
    top, bottom, left, right = numbers
    if bottom <= top or right <= left:
        raise AdapterBadOutput(
            detail="lip sync option box requires top < bottom and left < right"
        )
    return " ".join(str(number) for number in numbers)


def _pads_option(value: Any) -> str:
    numbers = _int_list_option(
        value, "0 10 0 0", length=4, field="pads", minimum=0, maximum=10000
    )
    return " ".join(str(number) for number in numbers)


def _validate_option_keys(options: Any) -> dict[str, Any]:
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise AdapterBadOutput(detail="lip sync options must be an object")
    unknown = sorted(set(options) - LIPSYNC_OPTION_KEYS)
    if unknown:
        raise AdapterBadOutput(
            detail=(
                "unsupported lip sync option(s): "
                + ", ".join(unknown)
                + " (server-side TELA_WAV2LIP_DIR/TELA_WAV2LIP_CHECKPOINT/"
                "TELA_YUNET_MODEL configure paths)"
            )
        )
    return options


def validate_lipsync_options(options: Any) -> dict[str, Any]:
    """Validate caller options (keys and value domains) for lip-sync jobs."""

    validated = _validate_option_keys(options)
    _enum_option(validated.get("device"), LIPSYNC_DEVICES, "auto", field="device")
    _enum_option(
        validated.get("detector"), LIPSYNC_DETECTORS, "auto", field="detector"
    )
    _box_option(validated.get("box"))
    _pads_option(validated.get("pads"))
    _int_option(validated.get("resize_factor"), 1, field="resize_factor")
    return validated


class CommandLipSyncProvider:
    """Run an argv-list lip-sync command producing an mp4 under data_root."""

    local = True

    def __init__(
        self,
        config: LipSyncCommandConfig,
        *,
        runner: Callable[..., Any] | None = None,
        cancel: Any = None,
    ):
        self.config = config
        self.provider_id = config.provider_id
        self.model = config.model
        self.model_snapshot = config.model_snapshot
        self._runner = runner or default_lipsync_runner
        self._cancel = cancel

    def _command_tokens(self) -> list[str]:
        if self.config.command_raw is None:
            raise AdapterNotConfigured(
                detail="lip sync command not configured (set TELA_LIPSYNC_CMD)",
            )
        return _tokenize_command(self.config.command_raw)

    def _workdir(self) -> Path:
        return _resolve_under_root(
            self.config.data_root,
            self.config.workdir,
            field_name="lip sync command workdir",
        )

    def _substitute(self, tokens: list[str], substitutions: Mapping[str, Any]) -> list[str]:
        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in substitutions:
                raise AdapterNotConfigured(
                    detail=f"unknown lip sync command placeholder {{{key}}}",
                )
            value = substitutions[key]
            return "" if value is None else str(value)

        return [_PLACEHOLDER.sub(replace, token) for token in tokens]

    def apply(self, request: LipSyncRequest) -> LipSyncResult:
        if self._cancel is not None and getattr(self._cancel, "cancelled", False):
            raise AdapterCancelled(detail="lip sync command cancelled before start")
        options = validate_lipsync_options(request.options)
        repo_dir = _safe_config_path(self.config.wav2lip_dir, field="TELA_WAV2LIP_DIR")
        checkpoint = _safe_config_path(
            self.config.checkpoint, field="TELA_WAV2LIP_CHECKPOINT"
        )
        yunet_model = _safe_config_path(
            self.config.yunet_model, field="TELA_YUNET_MODEL"
        )
        device = _enum_option(
            options.get("device"),
            LIPSYNC_DEVICES,
            _enum_option(self.config.device, LIPSYNC_DEVICES, "auto", field="device"),
            field="device",
        )
        detector = _enum_option(
            options.get("detector"), LIPSYNC_DETECTORS, "auto", field="detector"
        )
        box = _box_option(options.get("box"))
        pads = _pads_option(options.get("pads"))
        resize_factor = _int_option(options.get("resize_factor"), 1, field="resize_factor")
        tokens = self._command_tokens()
        if not any("{out_path}" in token for token in tokens):
            raise AdapterNotConfigured(
                detail="lip sync command template must include {out_path}"
            )
        ext = self.config.out_ext
        if not _SAFE_EXT.match(ext or ""):
            raise AdapterNotConfigured(detail="lip sync out extension must look like .mp4")
        run_dir = self._workdir() / "lipsync" / ("run_" + uuid4().hex)
        run_dir = _resolve_under_root(
            self.config.data_root, run_dir, field_name="lip sync run dir"
        )
        run_dir.mkdir(parents=True, exist_ok=True)
        out_path = _resolve_under_root(
            run_dir, f"out{ext}", field_name="lip sync out path"
        )
        request_path = _resolve_under_root(
            run_dir, "request.json", field_name="request path"
        )
        payload = {
            "capability": "lipsync",
            "provider": self.config.provider_id,
            "model": self.config.model,
            "video_path": request.video_path,
            "audio_path": request.audio_path,
            "episode_id": request.episode_id,
            "dubbing_job_id": request.dubbing_job_id,
            "backend": request.backend,
            "options": dict(request.options or {}),
            "out_path": str(out_path),
            "out_dir": str(run_dir),
        }
        request_bytes = (
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf8")
        request_path.write_bytes(request_bytes)
        substitutions = {
            "video_path": request.video_path,
            "audio_path": request.audio_path,
            "video": request.video_path,
            "audio": request.audio_path,
            "out_path": str(out_path),
            "out_dir": str(run_dir),
            "request_json": str(request_path),
            "episode_id": request.episode_id or "",
            "dubbing_job_id": request.dubbing_job_id or "",
            "backend": request.backend or "",
            "model": self.config.model,
            "provider": self.config.provider_id,
            "capability": "lipsync",
            "repo_dir": repo_dir,
            "checkpoint": checkpoint,
            "device": device,
            "detector": detector,
            "box": box,
            "pads": pads,
            "resize_factor": resize_factor,
            "yunet_model": yunet_model,
        }
        argv = self._substitute(tokens, substitutions)
        env = build_env(self.config.data_root)
        env.update(
            {
                "TELA_AUDIO_ADAPTER_MODE": "command",
                "TELA_ADAPTER_CAPABILITY": "lipsync",
                "TELA_ADAPTER_PROVIDER": self.config.provider_id,
                "TELA_ADAPTER_MODEL": self.config.model,
                "TELA_ADAPTER_TIMEOUT": f"{float(self.config.timeout):g}",
                "TELA_ADAPTER_OUT_PATH": str(out_path),
                "TELA_ADAPTER_OUT_DIR": str(run_dir),
                "TELA_ADAPTER_REQUEST_JSON": str(request_path),
            }
        )
        try:
            result = self._runner(
                argv,
                stdin_data=None,
                env=env,
                cwd=run_dir,
                timeout=self.config.timeout,
                cancel=self._cancel,
            )
        except FileNotFoundError:
            raise AdapterNotConfigured(
                detail="lip sync command executable was not found"
            ) from None
        except (TimeoutError, subprocess.TimeoutExpired):
            raise AdapterTimeout(
                detail=f"lip sync command timed out after {self.config.timeout:.1f}s"
            ) from None
        except OSError as exc:
            raise AdapterError(
                "adapter_execution_failed",
                detail=f"lip sync command could not start ({type(exc).__name__})",
            ) from None
        stdout = str(_attr(result, "stdout", "") or "")
        stderr = str(_attr(result, "stderr", "") or "")
        (run_dir / "stdout.log").write_text(stdout[:200_000], encoding="utf8", newline="\n")
        (run_dir / "stderr.log").write_text(stderr[:200_000], encoding="utf8", newline="\n")
        if bool(_attr(result, "timed_out", False)):
            raise AdapterTimeout(
                detail=f"lip sync command timed out after {self.config.timeout:.1f}s"
            )
        if bool(_attr(result, "cancelled", False)):
            raise AdapterCancelled(detail="lip sync command was cancelled")
        returncode = _attr(result, "returncode", None)
        if returncode != 0:
            raise AdapterError(
                "adapter_command_failed",
                detail=(
                    f"lip sync command exited with {returncode}"
                    + (f": {_tail(stderr)}" if stderr.strip() else "")
                ),
            )
        if not out_path.is_file():
            raise AdapterBadOutput(
                detail=f"lip sync command succeeded but did not create {out_path.name}"
            )
        size = out_path.stat().st_size
        if size <= 0:
            raise AdapterBadOutput(detail="lip sync command output is empty")
        if size > self.config.max_bytes:
            raise AdapterOutputTooLarge(
                detail=f"lip sync output {size} bytes exceeds limit {self.config.max_bytes}"
            )
        video = out_path.read_bytes()
        if not _is_video_bytes(video):
            raise AdapterBadOutput(
                detail="lip sync command output is not a recognized video container"
            )
        sidecar: dict[str, Any] = {}
        for candidate in (
            Path(str(out_path) + ".json"),
            out_path.with_suffix(".json"),
        ):
            if candidate.is_file():
                try:
                    parsed = json.loads(candidate.read_text(encoding="utf8"))
                except (ValueError, OSError):
                    raise AdapterBadOutput(
                        detail="lip sync sidecar metadata is not valid JSON"
                    ) from None
                if not isinstance(parsed, dict):
                    raise AdapterBadOutput(
                        detail="lip sync sidecar metadata must be a JSON object"
                    )
                sidecar = parsed
                break
        duration = extract_number(sidecar.get("duration_sec", sidecar.get("duration")))
        if duration is None:
            duration = ffprobe_duration(
                out_path,
                ffprobe=self.config.ffprobe,
                timeout=min(30.0, self.config.timeout),
            )
        if duration is not None and duration <= 0:
            duration = None
        data_root = Path(self.config.data_root).resolve()
        try:
            run_rel = run_dir.resolve().relative_to(data_root).as_posix()
        except (ValueError, OSError):
            run_rel = str(run_dir)
        metadata: dict[str, Any] = {
            "adapter_mode": "command",
            "real": True,
            "placeholder": False,
            "local": True,
            "capability": "lipsync",
            "kind": "lipsync",
            "backend": str(sidecar.get("backend") or request.backend or "wav2lip"),
            "sha256": hashlib.sha256(video).hexdigest(),
            "size_bytes": size,
            "command": list(argv),
            "run_dir": run_rel,
            "stdout_log": f"{run_rel}/stdout.log",
            "stderr_log": f"{run_rel}/stderr.log",
            "sidecar": sidecar,
        }
        nested = sidecar.get("metadata")
        if isinstance(nested, Mapping):
            for key, value in nested.items():
                if key not in metadata:
                    metadata[key] = value
        for key in (
            "frames",
            "fps",
            "width",
            "height",
            "faces_detected",
            "face_detected_ratio",
            "lip_sync_metrics",
            "license_status",
            "license_notes",
        ):
            if key in sidecar and key not in metadata:
                metadata[key] = sidecar[key]
        usage = Usage(seconds=max(1, math.ceil(duration or 1.0)), calls=1)
        return LipSyncResult(
            provider=self.provider_id,
            model=str(sidecar.get("model") or self.config.model),
            model_snapshot=str(sidecar.get("model_snapshot") or self.config.model_snapshot),
            request_id=str(
                sidecar.get("request_id")
                or f"lipsync-{run_dir.name.removeprefix('run_')[:12]}"
            ),
            video=video,
            duration_sec=duration,
            usage=usage,
            cost_microcredits=0,
            metadata=metadata,
        )


__all__ = [
    "LIPSYNC_ADAPTER_MODES",
    "CommandLipSyncProvider",
    "FakeLipSyncProvider",
    "LipSyncCommandConfig",
    "LipSyncProvider",
    "LipSyncRequest",
    "LipSyncResult",
    "build_lipsync_adapter",
    "default_lipsync_runner",
    "load_lipsync_command_config",
    "resolve_lipsync_mode",
]
