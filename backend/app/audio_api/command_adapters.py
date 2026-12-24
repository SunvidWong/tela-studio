"""Configurable local command/CLI audio backends.

Commands are always argv lists (JSON array or tokenized, never ``shell=True``),
run through :func:`app.jobs.subprocess_runner.run_process` with the <data_root>/
environment from :mod:`app.core.guards`, a bounded timeout and optional
cancellation.  Every output is written under ``data_root`` and must exist,
be non-empty and decode as a recognized audio format before it is accepted.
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

from ..core.config import Settings, adapter_flag, adapter_float, adapter_int, adapter_setting
from ..core.guards import build_env
from ..jobs.subprocess_runner import ProcessResult, run_process
from ..providers.base import Usage
from .adapters import (
    MusicRequest,
    MusicResult,
    TTSRequest,
    TTSResult,
    VoiceCloneRequest,
    VoiceCloneResult,
    VoiceDesignRequest,
    VoiceDesignResult,
)
from .audio_probe import (
    extract_number,
    ffprobe_duration,
    validate_audio_bytes,
)
from .errors import (
    AdapterBadOutput,
    AdapterCancelled,
    AdapterError,
    AdapterNotConfigured,
    AdapterOutputTooLarge,
    AdapterTimeout,
)

_CAP_DEFAULTS: dict[str, dict[str, str]] = {
    "music": {
        "prefix": "MUSIC",
        "provider": "command-ace-step",
        "model": "ace-step-1.5",
    },
    "sfx": {
        "prefix": "SFX",
        "provider": "command-ace-step-sfx",
        "model": "ace-step-1.5",
    },
    "tts": {
        "prefix": "TTS",
        "provider": "command-qwen3-tts",
        "model": "qwen3-tts",
    },
    "voice_design": {
        "prefix": "VOICE_DESIGN",
        "provider": "command-qwen3-tts-design",
        "model": "qwen3-tts-voice-design",
    },
    "voice_clone": {
        "prefix": "VOICE_CLONE",
        "provider": "command-qwen3-tts-clone",
        "model": "qwen3-tts-clone",
    },
}
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_SAFE_EXT = re.compile(r"^\.[A-Za-z0-9]{1,8}$")
_DEFAULT_MAX_BYTES = 50 * 1024 * 1024

CommandRunner = Callable[..., Any]


@dataclass(frozen=True)
class CommandAdapterConfig:
    capability: str
    provider_id: str
    model: str
    model_snapshot: str
    command_raw: str | None
    use_stdin: bool
    timeout: float
    max_bytes: int
    data_root: Path
    workdir: str
    out_ext: str
    ffprobe: str | None = None
    speed: float | None = None
    audio_format: str = "wav"


def _tokenize_command(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        raise AdapterNotConfigured(detail="command template is empty")
    if len(text) > 8192:
        raise AdapterNotConfigured(detail="command template is too long")
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            raise AdapterNotConfigured(detail="command JSON argv is not valid JSON") from None
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(isinstance(item, str) for item in parsed)
        ):
            raise AdapterNotConfigured(detail="command JSON argv must be a non-empty string array")
        argv = list(parsed)
    else:
        if os.name == "nt":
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
            raise AdapterNotConfigured(detail="command template produced no argv tokens")
    if any(not isinstance(item, str) or "\x00" in item for item in argv):
        raise AdapterNotConfigured(detail="command argv entries must be NUL-free strings")
    return argv


def load_command_config(
    settings: Settings | None,
    capability: str,
    *,
    data_root: str | os.PathLike[str] | None = None,
) -> CommandAdapterConfig:
    defaults = _CAP_DEFAULTS.get(capability)
    if defaults is None:
        raise ValueError(f"unknown audio capability {capability!r}")
    prefix = defaults["prefix"]
    if data_root is None and settings is not None:
        data_root = settings.data_root
    root = Path(data_root) if data_root is not None else Path.home() / ".tela"
    command_raw = adapter_setting(settings, f"TELA_{prefix}_CMD")
    use_stdin = adapter_flag(settings, f"TELA_{prefix}_CMD_STDIN", False)
    timeout = adapter_float(
        settings,
        f"TELA_{prefix}_CMD_TIMEOUT",
        adapter_float(settings, "TELA_AUDIO_CMD_TIMEOUT", 120.0, minimum=0.1, maximum=3600.0),
        minimum=0.1,
        maximum=3600.0,
    )
    max_bytes = adapter_int(
        settings,
        f"TELA_{prefix}_MAX_AUDIO_BYTES",
        adapter_int(
            settings,
            "TELA_AUDIO_MAX_AUDIO_BYTES",
            _DEFAULT_MAX_BYTES,
            minimum=64,
            maximum=1024 * 1024 * 1024,
        ),
        minimum=64,
        maximum=1024 * 1024 * 1024,
    )
    workdir = (
        adapter_setting(settings, f"TELA_{prefix}_CMD_WORKDIR")
        or adapter_setting(settings, "TELA_AUDIO_CMD_WORKDIR", "temp/audio-adapters")
        or "temp/audio-adapters"
    )
    out_ext = (
        adapter_setting(settings, f"TELA_{prefix}_OUT_EXT", ".wav") or ".wav"
    )
    ffprobe = adapter_setting(settings, "TELA_FFPROBE")
    speed = None
    if capability == "tts":
        speed_raw = adapter_setting(settings, "TELA_TTS_SPEED")
        if speed_raw is not None:
            try:
                speed = float(speed_raw)
            except ValueError:
                raise AdapterNotConfigured(detail="TELA_TTS_SPEED must be a number") from None
            if not 0.25 <= speed <= 4.0:
                raise AdapterNotConfigured(detail="TELA_TTS_SPEED must be within 0.25-4.0")
    audio_format = (
        adapter_setting(settings, "TELA_TTS_AUDIO_FORMAT", "wav") or "wav"
    ).lower()
    return CommandAdapterConfig(
        capability=capability,
        provider_id=adapter_setting(settings, f"TELA_{prefix}_PROVIDER", defaults["provider"])
        or defaults["provider"],
        model=adapter_setting(settings, f"TELA_{prefix}_MODEL", defaults["model"])
        or defaults["model"],
        model_snapshot=adapter_setting(
            settings, f"TELA_{prefix}_MODEL_SNAPSHOT", defaults["model"]
        )
        or defaults["model"],
        command_raw=command_raw,
        use_stdin=use_stdin,
        timeout=timeout,
        max_bytes=max_bytes,
        data_root=root,
        workdir=workdir,
        out_ext=out_ext,
        ffprobe=ffprobe,
        speed=speed,
        audio_format=audio_format,
    )


def default_command_runner(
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


def _resolve_under_root(root: Path, raw: str | os.PathLike[str], *, field_name: str) -> Path:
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


def _parse_usage(sidecar: Mapping[str, Any], duration: float | None) -> Usage:
    raw = sidecar.get("usage")
    data = dict(raw) if isinstance(raw, Mapping) else {}

    def _nonneg(name: str, default: int) -> int:
        value = data.get(name)
        if type(value) is int and value >= 0:
            return value
        return default

    return Usage(
        input_tokens=_nonneg("input_tokens", 0),
        output_tokens=_nonneg("output_tokens", 0),
        seconds=_nonneg(
            "seconds",
            max(1, math.ceil(duration)) if duration and duration > 0 else 0,
        ),
        calls=_nonneg("calls", 1),
    )


@dataclass
class CommandOutcome:
    out_path: Path
    run_dir: Path
    request_path: Path
    audio: bytes
    fmt: str
    duration: float | None
    sidecar: dict[str, Any]
    argv: list[str]
    stdout: str
    stderr: str
    request_json: dict[str, Any] = field(default_factory=dict)


class _CommandAudioBase:
    def __init__(
        self,
        config: CommandAdapterConfig,
        *,
        runner: CommandRunner | None = None,
        cancel: Any = None,
    ):
        self.config = config
        self.capability = config.capability
        self.prefix = _CAP_DEFAULTS[config.capability]["prefix"]
        self.provider_id = config.provider_id
        self.model = config.model
        self.model_snapshot = config.model_snapshot
        self.local = True
        self._runner = runner or default_command_runner
        self._cancel = cancel

    def _workdir(self) -> Path:
        return _resolve_under_root(
            self.config.data_root,
            self.config.workdir,
            field_name="audio command workdir",
        )

    def _out_ext(self) -> str:
        ext = self.config.out_ext
        if not _SAFE_EXT.match(ext or ""):
            raise AdapterNotConfigured(
                detail="audio command out extension must look like .wav",
            )
        return ext

    def _command_tokens(self) -> list[str]:
        if self.config.command_raw is None:
            raise AdapterNotConfigured(
                detail=(
                    f"{self.capability} command not configured "
                    f"(set TELA_{self.prefix}_CMD)"
                ),
            )
        return _tokenize_command(self.config.command_raw)

    def _substitute(self, tokens: list[str], substitutions: Mapping[str, Any]) -> list[str]:
        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in substitutions:
                raise AdapterNotConfigured(
                    detail=f"unknown command template placeholder {{{key}}}",
                )
            value = substitutions[key]
            return "" if value is None else str(value)

        return [_PLACEHOLDER.sub(replace, token) for token in tokens]

    def _base_substitutions(
        self,
        *,
        out_path: Path,
        out_dir: Path,
        request_path: Path,
        extra: Mapping[str, Any],
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "out_path": str(out_path),
            "out_dir": str(out_dir),
            "request_json": str(request_path),
            "run_dir": str(out_dir),
            "model": self.config.model,
            "provider": self.config.provider_id,
            "capability": self.capability,
        }
        result.update(extra)
        return result

    def _write_log(self, run_dir: Path, name: str, text: str) -> Path:
        target = run_dir / name
        data = (text or "")[:200_000]
        target.write_text(data, encoding="utf8", newline="\n")
        return target

    def _run_command(
        self,
        payload: Mapping[str, Any],
        *,
        substitutions: Mapping[str, Any],
    ) -> CommandOutcome:
        if self._cancel is not None and getattr(self._cancel, "cancelled", False):
            raise AdapterCancelled(detail=f"{self.capability} command cancelled before start")
        tokens = self._command_tokens()
        workroot = self._workdir()
        ext = self._out_ext()
        run_dir = _resolve_under_root(
            workroot, self.capability, field_name="audio command run dir"
        ) / ("run_" + uuid4().hex)
        run_dir = _resolve_under_root(
            self.config.data_root, run_dir, field_name="audio command run dir"
        )
        run_dir.mkdir(parents=True, exist_ok=True)
        out_path = _resolve_under_root(run_dir, f"out{ext}", field_name="audio out path")
        request_path = _resolve_under_root(run_dir, "request.json", field_name="request path")
        full_request = {
            "capability": self.capability,
            "provider": self.config.provider_id,
            "model": self.config.model,
            "out_path": str(out_path),
            "out_dir": str(run_dir),
            **dict(payload),
        }
        request_bytes = (
            json.dumps(full_request, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        ).encode("utf8")
        request_path.write_bytes(request_bytes)
        has_out_placeholder = any("{out_path}" in token for token in tokens)
        if not has_out_placeholder and not self.config.use_stdin:
            raise AdapterNotConfigured(
                detail=(
                    f"{self.capability} command template must include {{out_path}} "
                    f"or enable TELA_{self.prefix}_CMD_STDIN=1"
                ),
            )
        merged_subs = self._base_substitutions(
            out_path=out_path,
            out_dir=run_dir,
            request_path=request_path,
            extra=substitutions,
        )
        argv = self._substitute(tokens, merged_subs)
        env = build_env(self.config.data_root)
        env.update(
            {
                "TELA_AUDIO_ADAPTER_MODE": "command",
                "TELA_ADAPTER_CAPABILITY": self.capability,
                "TELA_ADAPTER_PROVIDER": self.config.provider_id,
                "TELA_ADAPTER_MODEL": self.config.model,
                "TELA_ADAPTER_TIMEOUT": f"{float(self.config.timeout):g}",
                "TELA_ADAPTER_OUT_PATH": str(out_path),
                "TELA_ADAPTER_OUT_DIR": str(run_dir),
                "TELA_ADAPTER_REQUEST_JSON": str(request_path),
            }
        )
        stdin_data = request_bytes if self.config.use_stdin else None
        try:
            result = self._runner(
                argv,
                stdin_data=stdin_data,
                env=env,
                cwd=run_dir,
                timeout=self.config.timeout,
                cancel=self._cancel,
            )
        except FileNotFoundError:
            raise AdapterNotConfigured(
                detail=f"{self.capability} command executable was not found",
            ) from None
        except (TimeoutError, subprocess.TimeoutExpired):
            raise AdapterTimeout(
                detail=f"{self.capability} command timed out after {self.config.timeout:.1f}s",
            ) from None
        except OSError as exc:
            raise AdapterError(
                "adapter_execution_failed",
                detail=f"{self.capability} command could not start ({type(exc).__name__})",
            ) from None
        stdout = str(_attr(result, "stdout", "") or "")
        stderr = str(_attr(result, "stderr", "") or "")
        self._write_log(run_dir, "stdout.log", stdout)
        self._write_log(run_dir, "stderr.log", stderr)
        if bool(_attr(result, "timed_out", False)):
            raise AdapterTimeout(
                detail=f"{self.capability} command timed out after {self.config.timeout:.1f}s",
            )
        if bool(_attr(result, "cancelled", False)):
            raise AdapterCancelled(detail=f"{self.capability} command was cancelled")
        returncode = _attr(result, "returncode", None)
        if returncode != 0:
            raise AdapterError(
                "adapter_command_failed",
                detail=(
                    f"{self.capability} command exited with {returncode}"
                    + (f": {_tail(stderr)}" if stderr.strip() else "")
                ),
            )
        if not out_path.is_file():
            raise AdapterBadOutput(
                detail=f"{self.capability} command succeeded but did not create {out_path.name}",
            )
        size = out_path.stat().st_size
        if size <= 0:
            raise AdapterBadOutput(detail=f"{self.capability} command output is empty")
        if size > self.config.max_bytes:
            raise AdapterOutputTooLarge(
                detail=f"{self.capability} output {size} bytes exceeds limit {self.config.max_bytes}",
            )
        audio = out_path.read_bytes()
        fmt, wav_duration = validate_audio_bytes(
            audio,
            max_bytes=self.config.max_bytes,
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
                        detail=f"{self.capability} sidecar metadata is not valid JSON",
                    ) from None
                if not isinstance(parsed, dict):
                    raise AdapterBadOutput(
                        detail=f"{self.capability} sidecar metadata must be a JSON object",
                    )
                sidecar = parsed
                break
        duration = extract_number(
            sidecar.get("duration_sec", sidecar.get("duration"))
        )
        if duration is None:
            duration = wav_duration
        if duration is None:
            duration = ffprobe_duration(
                out_path,
                ffprobe=self.config.ffprobe,
                timeout=min(30.0, self.config.timeout),
            )
        if duration is not None and duration <= 0:
            duration = None
        return CommandOutcome(
            out_path=out_path,
            run_dir=run_dir,
            request_path=request_path,
            audio=audio,
            fmt=fmt,
            duration=duration,
            sidecar=sidecar,
            argv=argv,
            stdout=stdout,
            stderr=stderr,
            request_json=full_request,
        )

    def _require_duration(self, outcome: CommandOutcome) -> float:
        if outcome.duration is None or outcome.duration <= 0:
            raise AdapterBadOutput(
                detail=(
                    f"{self.capability} command produced audio without duration metadata; "
                    "write a sidecar JSON with duration_sec, output WAV, or configure ffprobe"
                ),
            )
        return float(outcome.duration)

    def _metadata(self, outcome: CommandOutcome, *, kind: str) -> dict[str, Any]:
        data_root = Path(self.config.data_root).resolve()
        try:
            run_rel = outcome.run_dir.resolve().relative_to(data_root).as_posix()
        except (ValueError, OSError):
            run_rel = str(outcome.run_dir)
        metadata: dict[str, Any] = {
            "adapter_mode": "command",
            "real": True,
            "placeholder": False,
            "local": True,
            "capability": self.capability,
            "kind": kind,
            "audio_format": outcome.fmt,
            "sha256": hashlib.sha256(outcome.audio).hexdigest(),
            "command": list(outcome.argv),
            "run_dir": run_rel,
            "stdout_log": f"{run_rel}/stdout.log",
            "stderr_log": f"{run_rel}/stderr.log",
        }
        nested = outcome.sidecar.get("metadata")
        if isinstance(nested, Mapping):
            for key, value in nested.items():
                if key not in metadata:
                    metadata[key] = value
        for key in ("lufs", "true_peak_db", "words", "word_timestamps", "cues", "segments"):
            value = outcome.sidecar.get(key)
            if value is not None and key not in metadata:
                metadata[key] = value
        return metadata

    def _usage_and_cost(
        self, outcome: CommandOutcome
    ) -> tuple[Usage, int]:
        usage = _parse_usage(outcome.sidecar, outcome.duration)
        raw_cost = outcome.sidecar.get("cost_microcredits")
        cost = raw_cost if type(raw_cost) is int and raw_cost >= 0 else 0
        return usage, int(cost)

    def _request_id(self, outcome: CommandOutcome) -> str:
        return str(
            outcome.sidecar.get("request_id")
            or f"command-{outcome.run_dir.name.removeprefix('run_')[:12]}"
        )

    def _snapshot(self, outcome: CommandOutcome) -> str:
        return str(outcome.sidecar.get("model_snapshot") or self.config.model_snapshot)


class CommandMusicProvider(_CommandAudioBase):
    def generate(self, request: MusicRequest) -> MusicResult:
        payload = {
            "kind": request.kind,
            "prompt": request.prompt,
            "style": request.style,
            "lyrics": request.lyrics,
            "bpm": request.bpm,
            "duration_sec": float(request.duration_sec),
            "instrumental": bool(request.instrumental),
            "language": request.language,
            "episode_id": request.episode_id,
        }
        substitutions = {
            "kind": request.kind,
            "prompt": request.prompt,
            "style": request.style or "",
            "lyrics": request.lyrics or "",
            "bpm": "" if request.bpm is None else str(request.bpm),
            "duration_sec": f"{float(request.duration_sec):.3f}".rstrip("0").rstrip("."),
            "instrumental": "1" if request.instrumental else "0",
            "language": request.language or "",
            "episode_id": request.episode_id or "",
        }
        outcome = self._run_command(payload, substitutions=substitutions)
        duration = self._require_duration(outcome)
        usage, cost = self._usage_and_cost(outcome)
        metadata = self._metadata(outcome, kind=request.kind)
        metadata["requested_duration_sec"] = float(request.duration_sec)
        return MusicResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=self._snapshot(outcome),
            request_id=self._request_id(outcome),
            duration_sec=duration,
            audio=outcome.audio,
            usage=usage,
            cost_microcredits=cost,
            lufs=extract_number(outcome.sidecar.get("lufs")),
            true_peak_db=extract_number(outcome.sidecar.get("true_peak_db")),
            metadata=metadata,
        )


class CommandTTSProvider(_CommandAudioBase):
    def synthesize(self, request: TTSRequest) -> TTSResult:
        payload = {
            "text": request.text,
            "voice_id": request.voice_id,
            "language": request.language,
            "index": request.index,
            "speaker": request.speaker,
            "target_duration_sec": request.target_duration_sec,
            "speed": self.config.speed,
            "audio_format": self.config.audio_format,
        }
        if request.seed is not None:
            payload["seed"] = request.seed
        substitutions = {
            "text": request.text,
            "voice_id": request.voice_id,
            "language": request.language,
            "index": str(request.index),
            "speaker": request.speaker or "",
            "target_duration_sec": (
                ""
                if request.target_duration_sec is None
                else f"{float(request.target_duration_sec):.3f}".rstrip("0").rstrip(".")
            ),
            "speed": "" if self.config.speed is None else str(self.config.speed),
            "seed": "" if request.seed is None else str(request.seed),
            "audio_format": self.config.audio_format,
        }
        outcome = self._run_command(payload, substitutions=substitutions)
        duration = self._require_duration(outcome)
        usage, cost = self._usage_and_cost(outcome)
        metadata = self._metadata(outcome, kind="tts")
        metadata.update(
            {
                "voice_id": request.voice_id,
                "language": request.language,
                "speaker": request.speaker,
                "text": request.text,
                **({"seed": request.seed} if request.seed is not None else {}),
                "words": outcome.sidecar.get(
                    "words",
                    outcome.sidecar.get("word_timestamps", outcome.sidecar.get("cues")),
                ),
                "cues": outcome.sidecar.get(
                    "cues",
                    outcome.sidecar.get("word_timestamps", outcome.sidecar.get("words")),
                ),
            }
        )
        return TTSResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=self._snapshot(outcome),
            request_id=self._request_id(outcome),
            duration_sec=duration,
            audio=outcome.audio,
            usage=usage,
            cost_microcredits=cost,
            metadata=metadata,
        )


class CommandVoiceDesigner(_CommandAudioBase):
    def design(self, request: VoiceDesignRequest) -> VoiceDesignResult:
        payload = {
            "name": request.name,
            "description": request.description,
            "language": request.language,
            "role": request.role,
            "style": request.style,
        }
        substitutions = {
            "name": request.name,
            "description": request.description,
            "language": request.language,
            "role": request.role or "",
            "style": request.style or "",
        }
        outcome = self._run_command(payload, substitutions=substitutions)
        usage, cost = self._usage_and_cost(outcome)
        metadata = self._metadata(outcome, kind="voice_design")
        metadata.update(
            {
                "fake": False,
                "style": outcome.sidecar.get("style", request.style or "natural"),
                "description": outcome.sidecar.get("description", request.description),
                "language": outcome.sidecar.get("language", request.language),
                "role": outcome.sidecar.get("role", request.role),
                "provider": self.config.provider_id,
                "model": self.config.model,
            }
        )
        for key in ("speed", "pitch", "emotion", "tags", "voice_id"):
            if key in outcome.sidecar:
                metadata[key] = outcome.sidecar[key]
        return VoiceDesignResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=self._snapshot(outcome),
            request_id=self._request_id(outcome),
            metadata=metadata,
            usage=usage,
            cost_microcredits=cost,
            audio=outcome.audio,
        )


class CommandVoiceCloner(_CommandAudioBase):
    def clone(self, request: VoiceCloneRequest) -> VoiceCloneResult:
        if not request.ref_audio_path:
            raise AdapterError(
                "reference_audio_required",
                detail="voice clone requires ref_audio_path",
                status=422,
            )
        ref_path = _resolve_under_root(
            self.config.data_root, request.ref_audio_path, field_name="ref_audio_path"
        )
        if not ref_path.is_file():
            raise AdapterError(
                "reference_audio_missing",
                detail="ref_audio_path does not exist under data_root",
                status=422,
            )
        payload = {
            "voice_id": request.voice_id,
            "ref_audio_path": str(ref_path),
            "description": request.description,
            "style": request.style,
            "ref_text": request.ref_text,
        }
        substitutions = {
            "voice_id": request.voice_id,
            "ref_audio_path": str(ref_path),
            "description": request.description or "",
            "style": request.style or "",
            "ref_text": request.ref_text or "",
        }
        outcome = self._run_command(payload, substitutions=substitutions)
        usage, cost = self._usage_and_cost(outcome)
        metadata = self._metadata(outcome, kind="voice_clone")
        metadata.update(
            {
                "fake": False,
                "cloned": True,
                "voice_id": request.voice_id,
                "reference": str(request.ref_audio_path),
                "description": request.description,
                "style": request.style,
                "provider": self.config.provider_id,
                "model": self.config.model,
            }
        )
        return VoiceCloneResult(
            provider=self.config.provider_id,
            model=self.config.model,
            model_snapshot=self._snapshot(outcome),
            request_id=self._request_id(outcome),
            metadata=metadata,
            usage=usage,
            cost_microcredits=cost,
            audio=outcome.audio,
        )


__all__ = [
    "CommandAdapterConfig",
    "CommandMusicProvider",
    "CommandOutcome",
    "CommandRunner",
    "CommandTTSProvider",
    "CommandVoiceCloner",
    "CommandVoiceDesigner",
    "default_command_runner",
    "load_command_config",
]
