#!/usr/bin/env python3
"""Local Qwen3-TTS bridge (VoiceDesign/tts + Base voice clone) for Tela adapters.

Runs the Qwen3-TTS 12Hz 1.7B VoiceDesign (``tts`` / ``voice_design``) or Base
(``voice_clone``) checkpoint directly through the ``qwen_tts`` implementation
that ships with the ComfyUI ``tts_audio_suite`` v5.8.3 custom node
(``engines/qwen3_tts/impl``) under the legacy Transformers 4 runtime that the
suite already manages (``runtimes/shared_legacy_t4``).

Why not the ComfyUI node itself?  On some installations the suite's isolated runtime
worker crashes with ``ModuleNotFoundError: No module named 'utils.runtimes';
'utils' is not a package`` because ComfyUI puts every custom-node directory on
``PYTHONPATH`` and a sibling node ships a top-level ``utils.py`` that shadows
the suite's ``utils`` package.  Until that upstream issue is fixed, running the
bundled model code directly is the reliable path for Tela ``TTS`` /
``VOICE_DESIGN`` command adapters.  To check whether a newer ``tts_audio_suite``
has fixed it, start ComfyUI and request ``/object_info/Qwen3TTSEngineNode`` and
run a ``UnifiedVoiceDesignerNode`` prompt with ``local:Qwen3-TTS-12Hz-1.7B-VoiceDesign``
(see scripts/adapters/README.md); if the isolated worker starts, the ComfyUI
path in ``comfyui_audio.py --capability tts`` can be used again.

Command-adapter contract (see ``backend/app/audio_api/command_adapters.py``):

* read request JSON from ``TELA_ADAPTER_REQUEST_JSON`` / ``--request-json`` /
  stdin (``--stdin``);
* for ``tts``: resolve the voice from ``request["voice_id"]`` /
  ``request["speaker"]`` against a voice map (``TELA_QWEN_TTS_VOICE_MAP`` /
  ``TELA_TTS_VOICE_MAP``; JSON file or inline JSON mapping
  ``{voice_id: {"instruction", "seed", "language"}}``), falling back to
  ``--voice-instruction`` / ``TELA_QWEN_TTS_VOICE_INSTRUCTION`` /
  ``TELA_TTS_VOICE_INSTRUCTION`` and then a clear neutral default.  A warning is
  printed to stderr and written to the sidecar whenever a ``voice_id``/``speaker``
  is present but the map is missing or has no matching entry;
* for ``voice_design``: speak ``--design-text`` (default
  ``TELA_QWEN_TTS_DESIGN_TEXT``) using ``request["description"]`` as the voice
  instruction;
* for ``voice_clone``: load the Base checkpoint (``base_model_dir`` /
  ``TELA_QWEN_TTS_BASE_MODEL_DIR`` / ``TELA_QWEN_TTS_CLONE_MODEL_DIR``, then
  ``model_dir`` after verifying ``config.json`` is ``tts_model_type=base``,
  then ``DEFAULT_BASE_MODEL_DIR``), clone ``request["ref_audio_path"]`` and
  speak ``--clone-text`` / ``TELA_QWEN_TTS_CLONE_TEXT`` (default
  ``DEFAULT_CLONE_TEXT``).  Only ``ref_text`` supplied **with the request**
  (``request["ref_text"]`` / ``--ref-text``) — or the guarded manual-CLI pair
  ``TELA_QWEN_TTS_CLONE_REF_AUDIO`` + ``TELA_QWEN_TTS_CLONE_REF_TEXT`` when the
  audio path matches — selects ICL mode (reference transcript + speech codes).
  A bare global ``TELA_QWEN_TTS_CLONE_REF_TEXT`` is ignored with a warning so
  one voice's transcript can never be paired with another voice's reference
  audio; without a matching transcript the speaker-embedding-only mode
  (``x_vector_only_mode``) is used unless
  ``TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY`` overrides it;
* write WAV to ``--out-path`` and ``<out_path>.json`` sidecar with the measured
  duration, peak/RMS levels, seed, model dir, instruction and voice resolution;
* print one JSON summary line; exit non-zero on failure
  (2 = request/config, 3 = model/generation, 4 = audio output).

Environment variables:

``TELA_QWEN_TTS_MODEL_DIR``     model directory (``Qwen3-TTS-12Hz-1.7B-VoiceDesign``)
``TELA_QWEN_TTS_BASE_MODEL_DIR`` Base (voice-clone) model directory; ``TELA_QWEN_TTS_CLONE_MODEL_DIR`` alias
``TELA_QWEN_TTS_IMPL_DIR``      directory that contains the ``qwen_tts`` package
``TELA_QWEN_TTS_VOICE_INSTRUCTION`` default voice-design instruction for ``tts``
``TELA_TTS_VOICE_INSTRUCTION``  alias for the default instruction
``TELA_QWEN_TTS_VOICE_MAP``     voice map JSON file or inline JSON (``TELA_TTS_VOICE_MAP`` alias)
``TELA_QWEN_TTS_DESIGN_TEXT``   reference text spoken for ``voice_design``
``TELA_QWEN_TTS_CLONE_TEXT``    sentence spoken for ``voice_clone``
``TELA_QWEN_TTS_CLONE_REF_TEXT`` manual-CLI reference transcript; ignored for requests unless
                                ``TELA_QWEN_TTS_CLONE_REF_AUDIO`` matches ref_audio_path
``TELA_QWEN_TTS_CLONE_REF_AUDIO`` reference audio path guard paired with the env transcript
``TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY`` ``1``/``0`` override for clone mode selection
``TELA_QWEN_TTS_CLONE_LANGUAGE`` language for ``voice_clone`` (default Auto)
``TELA_QWEN_TTS_SEED``          fixed seed per voice (default 12345)
``TELA_QWEN_TTS_DEVICE``        ``cuda:0`` (default) / ``cuda`` / ``cpu``
``TELA_QWEN_TTS_DTYPE``         ``bfloat16`` (default) / ``float16`` / ``float32``
``TELA_QWEN_TTS_MAX_NEW_TOKENS`` generation cap (default 2048)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import struct
import sys
import time
import uuid
import wave
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

_COMFY_ROOT = Path(os.getenv("TELA_COMFYUI_ROOT", str(Path.home() / "ComfyUI")))
_HF_HOME = Path(os.getenv("HF_HOME", str(Path.home() / ".cache" / "huggingface")))
DEFAULT_MODEL_DIR = os.getenv("TELA_QWEN_TTS_MODEL_DIR") or str(
    _COMFY_ROOT / "models" / "TTS" / "qwen3_tts" / "Qwen3-TTS-12Hz-1.7B-VoiceDesign"
)
DEFAULT_BASE_MODEL_DIR = os.getenv("TELA_QWEN_TTS_BASE_MODEL_DIR") or str(
    _HF_HOME / "hub" / "models--Qwen--Qwen3-TTS-12Hz-1.7B-Base" / "snapshots"
)
DEFAULT_IMPL_DIR = os.getenv("TELA_QWEN_TTS_IMPL_DIR") or str(
    _COMFY_ROOT / "custom_nodes" / "tts_audio_suite" / "engines" / "qwen3_tts" / "impl"
)
DEFAULT_SEED = 12345
DEFAULT_VOICE_INSTRUCTION = (
    "A clear, friendly, natural voice, close and front-centered to the microphone."
)
DEFAULT_DESIGN_TEXT = (
    "Hello! This is a voice design preview. Let's tell a story together."
)
DEFAULT_CLONE_TEXT = (
    "Hello! This is a voice clone preview. Let's tell a story together."
)
MIN_PEAK_DBFS = -60.0

EXIT_OK = 0
EXIT_REQUEST_ERROR = 2
EXIT_GENERATION_ERROR = 3
EXIT_OUTPUT_ERROR = 4

LANGUAGES = {
    "en": "English",
    "english": "English",
    "zh": "Chinese",
    "cn": "Chinese",
    "chinese": "Chinese",
    "ja": "Japanese",
    "jp": "Japanese",
    "japanese": "Japanese",
    "ko": "Korean",
    "korean": "Korean",
    "de": "German",
    "german": "German",
    "fr": "French",
    "french": "French",
    "ru": "Russian",
    "russian": "Russian",
    "pt": "Portuguese",
    "portuguese": "Portuguese",
    "es": "Spanish",
    "spanish": "Spanish",
    "it": "Italian",
    "italian": "Italian",
}


class BridgeError(RuntimeError):
    """Expected failure reported to the adapter stderr log (exit 2 by default)."""

    exit_code = EXIT_REQUEST_ERROR

    def __init__(self, message: str, *, exit_code: int | None = None):
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class GenerationError(BridgeError):
    """Model loading / inference failure (exit 3)."""

    exit_code = EXIT_GENERATION_ERROR


class OutputError(BridgeError):
    """Audio output write / validation failure (exit 4)."""

    exit_code = EXIT_OUTPUT_ERROR


def language_label(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return "Auto"
    mapped = LANGUAGES.get(text.lower())
    if mapped:
        return mapped
    for value in LANGUAGES.values():
        if value.lower() == text.lower():
            return value
    return "Auto"


def _env(name: str, default: str | None = None) -> str | None:
    raw = os.environ.get(name)
    return raw if raw is not None and raw.strip() else default


def _env_int_checked(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise BridgeError(f"{name} must be an integer, got {raw!r}") from exc


def _same_path(a: str, b: str) -> bool:
    try:
        pa = str(Path(a).resolve())
        pb = str(Path(b).resolve())
    except OSError:
        pa, pb = str(Path(a)), str(Path(b))
    return os.path.normcase(pa) == os.path.normcase(pb)


def _validate_clone_model_dir(model_dir: Any) -> None:
    path = Path(str(model_dir))
    config_path = path / "config.json"
    if not config_path.is_file():
        return
    try:
        config = json.loads(config_path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return
    if not isinstance(config, Mapping):
        return
    model_type = str(config.get("tts_model_type") or "").strip().lower()
    if model_type and model_type != "base":
        raise BridgeError(
            "voice_clone requires a Base model (tts_model_type='base'), "
            f"got tts_model_type={model_type!r} at {path}"
        )


def display_path(raw: Any) -> str | None:
    """Metadata-safe path: relative to data_root when possible, else basename."""

    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        posix = PurePosixPath(text)
        if posix.is_absolute():
            # POSIX-style absolute path seen on a non-POSIX host (e.g.
            # ``/elsewhere/outside.wav`` on Windows): it is external to the
            # data root, so metadata only exposes the basename.
            return posix.name or text
        return path.as_posix()
    for env_name in ("TELA_DATA_ROOT", "TELA_WORKBENCH_ROOT"):
        root = _env(env_name)
        if not root:
            continue
        try:
            return path.resolve().relative_to(Path(root).resolve()).as_posix()
        except (ValueError, OSError):
            continue
    return path.name or text


def load_request(path: str | None, *, use_stdin: bool) -> dict[str, Any]:
    raw: str | None = None
    source = path or os.environ.get("TELA_ADAPTER_REQUEST_JSON")
    if source:
        candidate = Path(source)
        if candidate.is_file():
            raw = candidate.read_text(encoding="utf8")
    if raw is None and (use_stdin or not sys.stdin.isatty()):
        raw = sys.stdin.read()
    if not raw or not raw.strip():
        raise BridgeError("no request JSON provided (TELA_ADAPTER_REQUEST_JSON or stdin)")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise BridgeError(f"request JSON is invalid: {exc}") from exc
    if not isinstance(data, dict):
        raise BridgeError("request JSON must be an object")
    return data


def load_voice_map(raw: str | None) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Load a voice map: a JSON file path or inline JSON ``{voice_id: {...}}``."""

    if raw is None or not raw.strip():
        return {}, None
    text = raw.strip()
    source: str | None
    if text.startswith("{"):
        source = "inline"
        payload = text
    else:
        path = Path(text)
        source = str(path)
        if not path.is_file():
            raise BridgeError(f"voice map file not found: {text}")
        try:
            payload = path.read_text(encoding="utf8")
        except OSError as exc:
            raise BridgeError(f"voice map file is not readable: {exc}") from exc
    try:
        data = json.loads(payload)
    except ValueError as exc:
        raise BridgeError(f"voice map is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise BridgeError("voice map must be a JSON object keyed by voice_id or speaker")
    entries: dict[str, dict[str, Any]] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(value, Mapping):
            raise BridgeError("voice map entries must be objects keyed by non-empty strings")
        entry: dict[str, Any] = {}
        instruction = value.get("instruction")
        if instruction is not None:
            if not isinstance(instruction, str):
                raise BridgeError(f"voice map {key!r} instruction must be a string")
            if instruction.strip():
                entry["instruction"] = instruction.strip()
        seed = value.get("seed")
        if seed is not None:
            if isinstance(seed, bool):
                raise BridgeError(f"voice map {key!r} seed must be an integer")
            try:
                entry["seed"] = int(seed)
            except (TypeError, ValueError) as exc:
                raise BridgeError(f"voice map {key!r} seed must be an integer") from exc
            if entry["seed"] <= 0:
                raise BridgeError(f"voice map {key!r} seed must be positive")
        language = value.get("language")
        if language is not None:
            if not isinstance(language, str):
                raise BridgeError(f"voice map {key!r} language must be a string")
            if language.strip():
                entry["language"] = language.strip()
        entries[key.strip()] = entry
    return entries, source


def resolve_tts_voice(
    request: Mapping[str, Any],
    *,
    voice_map: Mapping[str, Mapping[str, Any]] | None = None,
    voice_map_source: str | None = None,
    voice_instruction: str | None = None,
    default_seed: int | None = None,
) -> dict[str, Any]:
    """Resolve the per-request voice from ``voice_id`` / ``speaker`` + voice map.

    Falls back to the configured default instruction/seed and records a warning
    when a ``voice_id``/``speaker`` is present but missing from the map.
    """

    voice_id = str(request.get("voice_id") or "").strip() or None
    speaker = str(request.get("speaker") or "").strip() or None
    entries = voice_map or {}
    entry: Mapping[str, Any] | None = None
    resolved_by = "default"
    if voice_id and voice_id in entries:
        entry = entries[voice_id]
        resolved_by = "voice_id"
    elif speaker and speaker in entries:
        entry = entries[speaker]
        resolved_by = "speaker"
    warning: str | None = None
    if entry is None and (voice_id or speaker) and entries:
        warning = (
            f"voice {voice_id or speaker!r} not found in voice map; "
            "using the default instruction/seed"
        )
    elif entry is None and (voice_id or speaker) and voice_map_source is None:
        warning = (
            f"no voice map configured for voice {voice_id or speaker!r}; "
            "all characters share the default instruction/seed"
        )
    instruction = ""
    if entry is not None:
        instruction = str(entry.get("instruction") or "").strip()
    if not instruction:
        instruction = (
            (voice_instruction or "").strip()
            or _env("TELA_QWEN_TTS_VOICE_INSTRUCTION")
            or _env("TELA_TTS_VOICE_INSTRUCTION")
            or DEFAULT_VOICE_INSTRUCTION
        )
    seed: int | None = None
    if entry is not None and entry.get("seed") is not None:
        seed = int(entry["seed"])
    if seed is None:
        if default_seed is not None and default_seed > 0:
            seed = int(default_seed)
        else:
            seed = _env_int_checked("TELA_QWEN_TTS_SEED", DEFAULT_SEED)
            if seed <= 0:
                seed = DEFAULT_SEED
    language = entry.get("language") if entry is not None else None
    return {
        "voice_id": voice_id,
        "speaker": speaker,
        "resolved_by": resolved_by,
        "instruction": instruction[:1000],
        "seed": int(seed),
        "language": language,
        "warning": warning,
        "voice_map_source": voice_map_source,
    }


def resolve_prompt(
    request: Mapping[str, Any],
    *,
    capability: str = "tts",
    voice_instruction: str | None = None,
    design_text: str | None = None,
    language: str | None = None,
    seed: int | None = None,
    seed_override: int | None = None,
    model_dir: str | None = None,
    base_model_dir: str | None = None,
    impl_dir: str | None = None,
    device: str | None = None,
    dtype: str | None = None,
    max_new_tokens: int | None = None,
    clone_text: str | None = None,
    ref_text: str | None = None,
    x_vector_only_mode: bool | None = None,
    voice_map: Mapping[str, Mapping[str, Any]] | None = None,
    voice_map_source: str | None = None,
) -> dict[str, Any]:
    """Turn a Tela command-adapter request into a generation prompt."""

    if capability not in ("tts", "voice_design", "voice_clone"):
        raise BridgeError(f"unsupported capability {capability!r} for Qwen3-TTS")
    voice_meta: dict[str, Any] = {
        "voice_id": None,
        "speaker": None,
        "resolved_by": "descriptor",
        "voice_warning": None,
        "voice_map_source": voice_map_source,
    }
    clone_meta: dict[str, Any] = {
        "ref_audio_path": None,
        "ref_text": None,
        "x_vector_only_mode": None,
        "description": None,
        "style": None,
        "clone_warning": None,
    }
    if capability == "voice_clone":
        ref_audio = str(request.get("ref_audio_path") or "").strip()
        if not ref_audio:
            raise BridgeError("voice_clone request requires ref_audio_path")
        text = (
            (clone_text or "").strip()
            or _env("TELA_QWEN_TTS_CLONE_TEXT")
            or DEFAULT_CLONE_TEXT
        )
        effective_ref_text = (
            (ref_text or "").strip()
            or str(request.get("ref_text") or "").strip()
        ) or None
        clone_warning: str | None = None
        if effective_ref_text is None:
            env_ref_text = (_env("TELA_QWEN_TTS_CLONE_REF_TEXT") or "").strip() or None
            if env_ref_text:
                env_ref_audio = _env("TELA_QWEN_TTS_CLONE_REF_AUDIO")
                if env_ref_audio and _same_path(env_ref_audio, ref_audio):
                    effective_ref_text = env_ref_text
                    clone_warning = (
                        "using TELA_QWEN_TTS_CLONE_REF_TEXT because "
                        "TELA_QWEN_TTS_CLONE_REF_AUDIO matches ref_audio_path"
                    )
                else:
                    clone_warning = (
                        "ignored TELA_QWEN_TTS_CLONE_REF_TEXT: pass ref_text in the "
                        "clone request, or set TELA_QWEN_TTS_CLONE_REF_AUDIO to the "
                        "same reference audio path"
                    )
        if x_vector_only_mode is None:
            env_flag = _env("TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY")
            if env_flag is None:
                x_vector_only_mode = not bool(effective_ref_text)
            else:
                x_vector_only_mode = env_flag.strip().lower() in ("1", "true", "yes", "on")
        if not x_vector_only_mode and not effective_ref_text:
            raise BridgeError(
                "voice_clone ICL mode requires ref_text in the request "
                "(--ref-text), or enable x_vector_only_mode"
            )
        instruction = " ".join(
            part
            for part in (
                str(request.get("description") or "").strip(),
                str(request.get("style") or "").strip(),
            )
            if part
        )
        resolved_seed_value = (
            seed
            if seed is not None
            else _env_int_checked("TELA_QWEN_TTS_SEED", DEFAULT_SEED)
        )
        raw_language = (
            language
            if language is not None
            else (request.get("language") or _env("TELA_QWEN_TTS_CLONE_LANGUAGE"))
        )
        resolved_model_dir = (
            base_model_dir
            or _env("TELA_QWEN_TTS_BASE_MODEL_DIR")
            or _env("TELA_QWEN_TTS_CLONE_MODEL_DIR")
            or model_dir
            or DEFAULT_BASE_MODEL_DIR
        )
        _validate_clone_model_dir(resolved_model_dir)
        clone_meta = {
            "ref_audio_path": ref_audio,
            "ref_text": effective_ref_text,
            "x_vector_only_mode": bool(x_vector_only_mode),
            "description": str(request.get("description") or "").strip() or None,
            "style": str(request.get("style") or "").strip() or None,
            "clone_warning": clone_warning,
        }
        voice_meta = {
            "voice_id": str(request.get("voice_id") or "").strip() or None,
            "speaker": None,
            "resolved_by": "clone",
            "voice_warning": None,
            "voice_map_source": voice_map_source,
        }
    elif capability == "voice_design":
        description = str(request.get("description") or "").strip()
        if not description:
            raise BridgeError("voice_design request requires a description")
        extra = [str(request.get(key) or "").strip() for key in ("role", "style")]
        instruction = ", ".join(part for part in [description, *extra] if part)
        text = (
            (design_text or "").strip()
            or _env("TELA_QWEN_TTS_DESIGN_TEXT")
            or DEFAULT_DESIGN_TEXT
        )
        resolved_seed_value = (
            seed
            if seed is not None
            else _env_int_checked("TELA_QWEN_TTS_SEED", DEFAULT_SEED)
        )
        raw_language = language if language is not None else request.get("language")
        resolved_model_dir = (
            model_dir or _env("TELA_QWEN_TTS_MODEL_DIR") or DEFAULT_MODEL_DIR
        )
    else:
        text = str(request.get("text") or "").strip()
        if not text:
            raise BridgeError("tts request requires text")
        voice = resolve_tts_voice(
            request,
            voice_map=voice_map,
            voice_map_source=voice_map_source,
            voice_instruction=voice_instruction,
            default_seed=seed,
        )
        instruction = voice["instruction"]
        resolved_seed_value = int(voice["seed"])
        if seed_override is not None:
            resolved_seed_value = int(seed_override)
        raw_language = (
            voice["language"]
            if voice["language"] is not None
            else (language if language is not None else request.get("language"))
        )
        voice_meta = {
            "voice_id": voice["voice_id"],
            "speaker": voice["speaker"],
            "resolved_by": voice["resolved_by"],
            "voice_warning": voice["warning"],
            "voice_map_source": voice_map_source,
        }
        resolved_model_dir = (
            model_dir or _env("TELA_QWEN_TTS_MODEL_DIR") or DEFAULT_MODEL_DIR
        )
    resolved_language = language_label(raw_language)
    if max_new_tokens is None:
        max_new_tokens = _env_int_checked("TELA_QWEN_TTS_MAX_NEW_TOKENS", 2048)
    if int(max_new_tokens) <= 0:
        raise BridgeError("TELA_QWEN_TTS_MAX_NEW_TOKENS must be positive")
    return {
        "capability": capability,
        "text": text,
        "instruction": instruction[:1000],
        "language": resolved_language,
        "seed": int(resolved_seed_value),
        "model_dir": resolved_model_dir,
        "impl_dir": impl_dir or _env("TELA_QWEN_TTS_IMPL_DIR") or DEFAULT_IMPL_DIR,
        "device": device or _env("TELA_QWEN_TTS_DEVICE") or "cuda:0",
        "dtype": dtype or _env("TELA_QWEN_TTS_DTYPE") or "bfloat16",
        "max_new_tokens": int(max_new_tokens),
        **clone_meta,
        **voice_meta,
    }


def waveform_stats(samples: Sequence[float]) -> dict[str, float | int | None]:
    """Peak/RMS levels in dBFS from float samples in [-1, 1]."""

    count = len(samples)
    if count == 0:
        return {"samples": 0, "peak_dbfs": None, "rms_dbfs": None}
    peak = 0.0
    total = 0.0
    for raw in samples:
        value = float(raw)
        magnitude = abs(value)
        peak = max(peak, magnitude)
        total += value * value
    rms = math.sqrt(total / count)
    floor = 1e-9

    def dbfs(value: float) -> float:
        return round(20.0 * math.log10(max(floor, value)), 2)

    return {
        "samples": count,
        "peak_dbfs": dbfs(peak),
        "rms_dbfs": dbfs(rms),
        "peak": round(peak, 6),
        "rms": round(rms, 6),
    }


def write_wav(path: Path, samples: Sequence[float], sample_rate: int) -> None:
    """Write mono 16-bit PCM WAV without third-party dependencies."""

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        frames = bytearray()
        for raw in samples:
            value = float(raw)
            if value > 1.0:
                value = 1.0
            elif value < -1.0:
                value = -1.0
            frames += struct.pack("<h", round(value * 32767.0))
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(int(sample_rate))
            handle.writeframes(bytes(frames))
    except (OSError, wave.Error, struct.error, TypeError, ValueError) as exc:
        raise OutputError(f"could not write WAV {path}: {exc}") from exc


def write_audio_file(
    out_path: Path, samples: Sequence[float], sample_rate: int
) -> None:
    suffix = out_path.suffix.lower() or ".wav"
    if suffix == ".wav":
        write_wav(out_path, samples, sample_rate)
        return
    try:
        import soundfile  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover - optional dependency path
        raise OutputError(
            f"writing {suffix} requires the 'soundfile' package; use a .wav out path"
        ) from exc
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        soundfile.write(str(out_path), list(samples), int(sample_rate))
    except OSError as exc:
        raise OutputError(f"could not write {out_path}: {exc}") from exc


def wav_duration_seconds(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            if rate <= 0:
                return None
            duration = handle.getnframes() / float(rate)
            return round(duration, 6) if duration > 0 else None
    except (wave.Error, OSError, EOFError):
        return None


def generate_audio(
    prompt: Mapping[str, Any],
) -> tuple[Sequence[float], int]:
    """Load Qwen3-TTS (VoiceDesign or Base) and synthesize one utterance."""

    try:
        import torch  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover - environment error path
        raise GenerationError(
            f"torch is required to run Qwen3-TTS locally: {type(exc).__name__}"
        ) from exc
    impl_dir = str(prompt["impl_dir"])
    if impl_dir and impl_dir not in sys.path:
        sys.path.insert(0, impl_dir)
    try:
        from qwen_tts import Qwen3TTSModel  # type: ignore[import-not-found]
    except Exception as exc:
        raise GenerationError(
            f"qwen_tts implementation not importable from {impl_dir}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc

    dtype_name = str(prompt.get("dtype") or "bfloat16")
    dtype = getattr(torch, dtype_name, torch.bfloat16)
    seed = int(prompt["seed"])
    try:
        model = Qwen3TTSModel.from_pretrained(
            str(prompt["model_dir"]),
            device_map=str(prompt.get("device") or "cuda:0"),
            dtype=dtype,
        )
        torch.manual_seed(seed)
        if (
            str(prompt.get("device") or "cuda:0").startswith("cuda")
            and torch.cuda.is_available()
        ):
            torch.cuda.manual_seed_all(seed)
        if str(prompt.get("capability")) == "voice_clone":
            wavs, sample_rate = model.generate_voice_clone(
                text=str(prompt["text"]),
                language=str(prompt["language"]),
                ref_audio=str(prompt["ref_audio_path"]),
                ref_text=prompt.get("ref_text"),
                x_vector_only_mode=bool(prompt.get("x_vector_only_mode")),
                max_new_tokens=int(prompt.get("max_new_tokens") or 2048),
            )
        else:
            wavs, sample_rate = model.generate_voice_design(
                text=str(prompt["text"]),
                instruct=str(prompt["instruction"]),
                language=str(prompt["language"]),
                max_new_tokens=int(prompt.get("max_new_tokens") or 2048),
            )
    except BridgeError:
        raise
    except Exception as exc:
        raise GenerationError(
            f"Qwen3-TTS generation failed: {type(exc).__name__}: {exc}"
        ) from exc
    if not wavs:
        raise GenerationError("Qwen3-TTS returned no audio")
    return wavs[0], int(sample_rate)


def _model_name(model_dir: Any) -> str:
    """Basename of a model directory (accepts Windows separators on POSIX)."""

    text = str(model_dir).replace("\\", "/")
    lowered = text.lower()
    if "qwen3-tts-12hz-1.7b-base" in lowered or "qwen3-tts-12hz-0.6b-base" in lowered:
        return (
            "Qwen3-TTS-12Hz-0.6B-Base"
            if "0.6b" in lowered
            else "Qwen3-TTS-12Hz-1.7B-Base"
        )
    if "voicedesign" in lowered:
        return "Qwen3-TTS-12Hz-1.7B-VoiceDesign"
    return Path(text).name or str(model_dir)


def build_sidecar(
    prompt: Mapping[str, Any],
    *,
    sample_rate: int,
    duration_sec: float,
    stats: Mapping[str, Any],
    out_bytes: int,
    elapsed_sec: float,
    request: Mapping[str, Any],
) -> dict[str, Any]:
    model_dir = Path(str(prompt["model_dir"]))
    model_name = _model_name(prompt["model_dir"])
    provider = str(request.get("provider") or "command-qwen3-tts")
    metadata: dict[str, Any] = {
        "engine": "qwen3_tts_local",
        "capability": prompt["capability"],
        "provider": provider,
        "model_dir": str(model_dir),
        "model_name": model_name,
        "sample_rate": int(sample_rate),
        "seed": int(prompt["seed"]),
        "language": prompt["language"],
        "instruction": prompt["instruction"],
        "text": prompt["text"],
        "device": prompt["device"],
        "dtype": prompt["dtype"],
        "voice_id": prompt.get("voice_id"),
        "speaker": prompt.get("speaker"),
        "voice_resolved_by": prompt.get("resolved_by"),
        "voice_warning": prompt.get("voice_warning"),
        "voice_map_source": prompt.get("voice_map_source"),
        "peak_dbfs": stats.get("peak_dbfs"),
        "rms_dbfs": stats.get("rms_dbfs"),
        "samples": stats.get("samples"),
        "audio_format": "wav",
        "out_bytes": int(out_bytes),
        "elapsed_sec": round(float(elapsed_sec), 3),
    }
    if prompt["capability"] == "voice_clone":
        metadata["cloned"] = True
        metadata["ref_audio_path"] = display_path(prompt.get("ref_audio_path"))
        metadata["ref_text"] = prompt.get("ref_text")
        metadata["x_vector_only_mode"] = bool(prompt.get("x_vector_only_mode"))
        metadata["clone_mode"] = (
            "x_vector_only" if prompt.get("x_vector_only_mode") else "icl"
        )
        metadata["clone_warning"] = prompt.get("clone_warning")
        metadata["description"] = prompt.get("description")
        metadata["style"] = prompt.get("style")
    return {
        "duration_sec": duration_sec,
        "request_id": f"qwen3-{uuid.uuid4().hex[:12]}",
        "model_snapshot": f"{model_name}@local",
        "usage": {
            "seconds": max(1, math.ceil(duration_sec)) if duration_sec else 0,
            "calls": 1,
        },
        "metadata": metadata,
    }


def run_bridge(
    *,
    capability: str,
    out_path: Path,
    request: Mapping[str, Any],
    prompt_options: Mapping[str, Any] | None = None,
    generator=None,
) -> dict[str, Any]:
    started = time.monotonic()
    prompt = resolve_prompt(request, capability=capability, **dict(prompt_options or {}))
    warning = prompt.get("voice_warning") or prompt.get("clone_warning")
    if warning:
        print(f"qwen3_tts_local warning: {warning}", file=sys.stderr)
    if generator is None:
        generator = generate_audio
    samples, sample_rate = generator(prompt)
    write_audio_file(out_path, samples, sample_rate)
    if not out_path.is_file() or out_path.stat().st_size <= 0:
        raise OutputError(f"did not write audio to {out_path}")
    duration = wav_duration_seconds(out_path) if out_path.suffix.lower() == ".wav" else None
    if duration is None:
        duration = round(len(samples) / float(sample_rate), 6) if sample_rate else 0.0
    if not duration or duration <= 0:
        raise OutputError("generated audio has zero duration")
    stats = waveform_stats(samples)
    peak = stats.get("peak_dbfs")
    if peak is None or float(peak) < MIN_PEAK_DBFS:
        try:
            out_path.unlink()
        except OSError:
            pass
        raise OutputError(
            f"generated audio is silent or near-silent "
            f"(peak {peak} dBFS < {MIN_PEAK_DBFS} dBFS)"
        )
    sidecar = build_sidecar(
        prompt,
        sample_rate=sample_rate,
        duration_sec=duration,
        stats=stats,
        out_bytes=out_path.stat().st_size,
        elapsed_sec=time.monotonic() - started,
        request=request,
    )
    sidecar_path = Path(str(out_path) + ".json")
    sidecar_path.write_text(
        json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    return {
        "ok": True,
        "capability": prompt["capability"],
        "out_path": str(out_path),
        "sidecar": str(sidecar_path),
        "duration_sec": duration,
        "request_id": sidecar["request_id"],
        "sample_rate": int(sample_rate),
        "seed": int(prompt["seed"]),
        "language": prompt["language"],
        "voice_id": prompt.get("voice_id"),
        "speaker": prompt.get("speaker"),
        "voice_resolved_by": prompt.get("resolved_by"),
        "voice_warning": warning,
        "peak_dbfs": stats.get("peak_dbfs"),
        "rms_dbfs": stats.get("rms_dbfs"),
        "ref_audio_path": display_path(prompt.get("ref_audio_path")),
        "x_vector_only_mode": prompt.get("x_vector_only_mode"),
        "clone_warning": prompt.get("clone_warning"),
        "elapsed_sec": sidecar["metadata"]["elapsed_sec"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local Qwen3-TTS bridge (VoiceDesign/tts/voice_clone) for Tela adapters"
    )
    parser.add_argument(
        "--out-path",
        default=os.environ.get("TELA_ADAPTER_OUT_PATH"),
        help="Output audio path (default: TELA_ADAPTER_OUT_PATH)",
    )
    parser.add_argument(
        "--capability",
        default=os.environ.get("TELA_ADAPTER_CAPABILITY", "tts"),
        choices=["tts", "voice_design", "voice_clone"],
    )
    parser.add_argument("--request-json", default=None)
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--base-model-dir", default=None)
    parser.add_argument("--impl-dir", default=None)
    parser.add_argument("--device", default=None)
    parser.add_argument("--dtype", default=None)
    parser.add_argument("--language", default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--max-new-tokens", type=int, default=None)
    parser.add_argument("--voice-instruction", default=None)
    parser.add_argument(
        "--voice-map",
        default=None,
        help=(
            "Voice map JSON file or inline JSON keyed by voice_id/speaker "
            "(default: TELA_QWEN_TTS_VOICE_MAP or TELA_TTS_VOICE_MAP)"
        ),
    )
    parser.add_argument("--design-text", default=None)
    parser.add_argument("--clone-text", default=None)
    parser.add_argument("--ref-text", default=None)
    parser.add_argument(
        "--x-vector-only",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override voice-clone mode (default: ICL when ref_text is given, else x-vector only)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if not args.out_path:
            raise BridgeError("--out-path (or TELA_ADAPTER_OUT_PATH) is required")
        out_path = Path(args.out_path)
        if out_path.suffix == "":
            out_path = out_path.with_suffix(".wav")
        request = load_request(args.request_json, use_stdin=args.stdin)
        # Per-request seed from the command adapter payload (used by dubbing
        # single-line rerun); an explicit CLI --seed always wins.
        request_seed = request.get("seed")
        seed_override: int | None = None
        if args.seed is None and request_seed is not None:
            if (
                isinstance(request_seed, bool)
                or not isinstance(request_seed, int)
                or request_seed < 0
            ):
                raise BridgeError("request seed must be a non-negative integer")
            seed_override = int(request_seed)
        effective_seed = args.seed if args.seed is not None else seed_override
        voice_map, voice_map_source = load_voice_map(
            args.voice_map
            or _env("TELA_QWEN_TTS_VOICE_MAP")
            or _env("TELA_TTS_VOICE_MAP")
        )
        options = {
            "voice_instruction": args.voice_instruction,
            "design_text": args.design_text,
            "language": args.language,
            "seed": effective_seed,
            "seed_override": seed_override,
            "model_dir": args.model_dir,
            "base_model_dir": args.base_model_dir,
            "impl_dir": args.impl_dir,
            "device": args.device,
            "dtype": args.dtype,
            "max_new_tokens": args.max_new_tokens,
            "clone_text": args.clone_text,
            "ref_text": args.ref_text,
            "x_vector_only_mode": args.x_vector_only,
            "voice_map": voice_map,
            "voice_map_source": voice_map_source,
        }
        summary = run_bridge(
            capability=args.capability,
            out_path=out_path,
            request=request,
            prompt_options=options,
        )
    except BridgeError as exc:
        print(f"qwen3_tts_local error: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("qwen3_tts_local cancelled", file=sys.stderr)
        return EXIT_GENERATION_ERROR
    except Exception as exc:  # pragma: no cover - defensive top-level handler
        print(
            f"qwen3_tts_local failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return EXIT_GENERATION_ERROR
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True))
    return EXIT_OK


__all__ = [
    "DEFAULT_BASE_MODEL_DIR",
    "DEFAULT_CLONE_TEXT",
    "BridgeError",
    "GenerationError",
    "OutputError",
    "build_parser",
    "build_sidecar",
    "generate_audio",
    "language_label",
    "load_request",
    "load_voice_map",
    "main",
    "resolve_prompt",
    "resolve_tts_voice",
    "run_bridge",
    "wav_duration_seconds",
    "waveform_stats",
    "write_audio_file",
    "write_wav",
]


if __name__ == "__main__":
    raise SystemExit(main())
