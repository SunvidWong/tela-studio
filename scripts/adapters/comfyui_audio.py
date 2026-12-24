#!/usr/bin/env python3
"""ComfyUI audio bridge for Tela Studio command adapters (music / SFX / TTS).

This script is the CLI that ``TELA_<CAP>_CMD`` invokes when Tela runs an audio
command adapter against a local ComfyUI server.  It follows the command
adapter contract in ``backend/app/audio_api/command_adapters.py``:

1. read the request JSON (``TELA_ADAPTER_REQUEST_JSON`` file, or ``--request-json``,
   or stdin when ``--stdin`` / ``TELA_ADAPTER_CMD_STDIN=1``);
2. build a ComfyUI API-format workflow for the capability
   (``music`` -> MiniMax Music 3, ``sfx`` -> MOSS-SoundEffect v2,
   ``tts`` / ``voice_design`` -> Qwen3-TTS VoiceDesign);
3. submit it via ``POST /prompt``, poll ``GET /history/{prompt_id}`` until the
   prompt finishes (or times out), download the audio via ``GET /view``;
4. write the generated audio to ``--out-path`` (``out.wav``), transcoding with
   ffmpeg when ComfyUI returns FLAC/MP3/Opus and a WAV was requested;
5. write ``<out_path>.json`` sidecar with the *measured* duration, the ComfyUI
   prompt id, seed, model files and timing so Tela can record provenance;
6. print a one-line JSON summary and exit 0.  Failures print to stderr and exit
   non-zero so the adapter surfaces ``adapter_command_failed`` with the tail.

Only the Python standard library is used (urllib / json / wave / subprocess).

Environment variables (all optional):

``TELA_COMFYUI_URL``                ComfyUI base URL (default ``http://127.0.0.1:8188``)
``TELA_COMFYUI_TIMEOUT``            wait budget in seconds for one prompt (default 1500)
``TELA_FFMPEG``                     ffmpeg executable (fallback: PATH, workbench tools dir)
``TELA_COMFYUI_SEED``               fixed seed for music/SFX/TTS (default: music/SFX random)
``TELA_COMFYUI_MUSIC_UNET``         diffusion model (default ``H3\\minimax_music3_dit_fp16.safetensors``)
``TELA_COMFYUI_MUSIC_CLIP``         text encoder (default ``minimax_music3_text_encoder_pruned_int8_convrot.safetensors``)
``TELA_COMFYUI_MUSIC_VAE``          audio VAE (default ``minimax_music3_dav.safetensors``)
``TELA_COMFYUI_MUSIC_STEPS``        KSampler steps (default 30)
``TELA_COMFYUI_MUSIC_CFG``          KSampler/text-encode cfg scale (default 1.7)
``TELA_COMFYUI_SFX_MODEL``          MOSS model folder (default ``MOSS-SoundEffect-v2.0``)
``TELA_COMFYUI_SFX_STEPS``          MOSS diffusion steps (default 100)
``TELA_COMFYUI_SFX_CFG``            MOSS cfg scale (default 4.0)
``TELA_COMFYUI_SFX_SIGMA_SHIFT``    MOSS flow shift (default 5.0)
``TELA_COMFYUI_TTS_MODEL_VARIANT``  Qwen3-TTS variant (default ``local:Qwen3-TTS-12Hz-1.7B-VoiceDesign``)
``TELA_COMFYUI_TTS_RUNTIME_MODE``   ``shared`` (default) / ``main`` / ``dedicated``
``TELA_COMFYUI_TTS_VOICE_INSTRUCTION`` default voice-design instruction for TTS
``TELA_COMFYUI_TTS_VOICE_MAP``      JSON file (or inline JSON) mapping ``voice_id`` / ``speaker``
                                    to ``{"instruction": ..., "seed": ..., "language": ...}``
                                    (``TELA_TTS_VOICE_MAP`` is accepted as an alias)
``TELA_COMFYUI_TTS_DESIGN_TEXT``    reference sentence used for ``voice_design``
``TELA_COMFYUI_ALLOW_REMOTE``       set ``1`` to allow a non-loopback ``TELA_COMFYUI_URL``
                                    (``TELA_AUDIO_ALLOW_ONLINE=1`` is accepted as an alias)
``TELA_ADAPTER_TIMEOUT``            adapter command timeout (set by Tela); the wait budget is
                                    clamped to ``timeout - 30s`` so a run can still cancel the
                                    ComfyUI prompt before Tela kills the bridge
``TELA_FFMPEG_TIMEOUT``             ffmpeg transcode timeout in seconds (default 300)

Only loopback ComfyUI endpoints (``127.0.0.1`` / ``localhost`` / ``::1``) are accepted
unless ``TELA_COMFYUI_ALLOW_REMOTE=1`` is set, mirroring Tela's egress gate.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

DEFAULT_SERVER = "http://127.0.0.1:8188"
DEFAULT_TIMEOUT = 1500.0
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
ADAPTER_TIMEOUT_MARGIN = 30.0
MIN_WAIT_TIMEOUT = 5.0
FFMPEG_TIMEOUT_DEFAULT = 300.0
CANCEL_TIMEOUT = 5.0
DEFAULT_TTS_INSTRUCTION = (
    "A clear, friendly, natural voice, close and front-centered to the microphone."
)

MUSIC_UNET = r"H3\minimax_music3_dit_fp16.safetensors"
MUSIC_CLIP = "minimax_music3_text_encoder_pruned_int8_convrot.safetensors"
MUSIC_VAE = "minimax_music3_dav.safetensors"
SFX_MODEL = "MOSS-SoundEffect-v2.0"
TTS_MODEL_VARIANT = "local:Qwen3-TTS-12Hz-1.7B-VoiceDesign"
TTS_DESIGN_TEXT = "Hello! This is your new voice. Let's tell a story together."

RUNTIME_MODE_LABELS = {
    "main": "Main Environment",
    "shared": "⚠️ Shared Runtime",
    "dedicated": "⚠️ Dedicated Runtime",
}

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

EXIT_OK = 0
EXIT_REQUEST_ERROR = 2
EXIT_COMFY_ERROR = 3
EXIT_OUTPUT_ERROR = 4


class BridgeError(RuntimeError):
    """Expected failure reported to the adapter stderr log (exit 2 by default)."""

    exit_code = EXIT_REQUEST_ERROR

    def __init__(self, message: str, *, exit_code: int | None = None):
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class ComfyError(BridgeError):
    """ComfyUI transport / queue / status failure (exit 3)."""

    exit_code = EXIT_COMFY_ERROR


class OutputError(BridgeError):
    """Audio download / transcode / output validation failure (exit 4)."""

    exit_code = EXIT_OUTPUT_ERROR


class BridgeCancelled(ComfyError):
    """Bridge interrupted by a signal; the ComfyUI prompt is cancelled."""


class BridgeTimeout(ComfyError):
    """Bridge wait budget expired; the ComfyUI prompt is cancelled."""


# ---------------------------------------------------------------------------
# request / option helpers
# ---------------------------------------------------------------------------


def _env_flag(name: str) -> bool:
    raw = os.environ.get(name)
    return raw is not None and raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:  # pragma: no cover - config error path
        raise BridgeError(f"{name} must be a number, got {raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(float(raw))
    except ValueError as exc:  # pragma: no cover - config error path
        raise BridgeError(f"{name} must be an integer, got {raw!r}") from exc


def _env_str(name: str, default: str | None = None) -> str | None:
    raw = os.environ.get(name)
    return raw if raw is not None and raw.strip() else default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _number(value: Any, default: float) -> float:
    try:
        if isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _resolve_seed(requested: Any, *, base: int | None, vary: bool) -> int:
    if base is not None and base > 0:
        extra = int(_number(requested, 0)) if vary else 0
        return (base + max(0, extra)) % 0xFFFFFFFFFFFFFFFF
    if base is not None and base == 0:
        return random.randint(1, 2**31 - 1)
    return random.randint(1, 2**31 - 1)


def _language_label(raw: Any) -> str:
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


def load_request(path: str | None, *, use_stdin: bool) -> dict[str, Any]:
    """Load the Tela command-adapter request JSON."""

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


def validate_server(raw: str | None) -> str:
    """Validate the ComfyUI base URL; loopback only unless explicitly allowed."""

    text = (raw or "").strip()
    if not text:
        raise BridgeError("ComfyUI server URL is empty")
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise BridgeError(f"invalid ComfyUI server URL {text!r}: {exc}") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BridgeError(
            f"ComfyUI server URL must be http(s) with a host, got {text!r}"
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise BridgeError(
            "ComfyUI server URL must not contain credentials, query or fragment"
        )
    host = parts.hostname.lower()
    if host not in LOOPBACK_HOSTS and not (
        _env_flag("TELA_COMFYUI_ALLOW_REMOTE") or _env_flag("TELA_AUDIO_ALLOW_ONLINE")
    ):
        raise BridgeError(
            f"ComfyUI host {host!r} is not loopback; set TELA_COMFYUI_ALLOW_REMOTE=1 "
            "(or TELA_AUDIO_ALLOW_ONLINE=1) to allow remote data egress"
        )
    return text.rstrip("/")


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
                raise BridgeError(
                    f"voice map {key!r} seed must be an integer"
                ) from exc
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
            or _env_str("TELA_COMFYUI_TTS_VOICE_INSTRUCTION")
            or _env_str("TELA_TTS_VOICE_INSTRUCTION")
            or DEFAULT_TTS_INSTRUCTION
        )
    seed: int | None = None
    if entry is not None and entry.get("seed") is not None:
        seed = int(entry["seed"])
    if seed is None:
        if default_seed is not None and default_seed > 0:
            seed = int(default_seed)
        else:
            raw_seed = _env_str("TELA_COMFYUI_SEED")
            seed = _env_int("TELA_COMFYUI_SEED", 0) if raw_seed else 12345
            if seed <= 0:
                seed = 12345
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


def compute_wait_timeout(requested: float | None) -> float:
    """Effective wait budget for one ComfyUI prompt.

    ``TELA_ADAPTER_TIMEOUT`` (set by Tela's command adapter) is respected with a
    30s margin so the bridge times out and cancels the ComfyUI prompt *before*
    Tela terminates the bridge process tree.  Never smaller than 5s; an explicit
    ``--timeout`` only ever lowers the budget, never exceeds the adapter timeout.
    """

    base: float
    if requested is not None:
        base = float(requested)
    else:
        base = _env_float("TELA_COMFYUI_TIMEOUT", DEFAULT_TIMEOUT)
    adapter_raw = os.environ.get("TELA_ADAPTER_TIMEOUT")
    if adapter_raw is not None and adapter_raw.strip():
        try:
            adapter_timeout = float(adapter_raw)
        except ValueError as exc:
            raise BridgeError(
                f"TELA_ADAPTER_TIMEOUT must be a number, got {adapter_raw!r}"
            ) from exc
        if adapter_timeout > 0:
            allowed = max(MIN_WAIT_TIMEOUT, adapter_timeout - ADAPTER_TIMEOUT_MARGIN)
            base = min(base, allowed)
    if base <= 0:
        raise BridgeError("wait timeout must be positive")
    return max(1.0, base)


def build_music_workflow(
    request: Mapping[str, Any],
    *,
    seed: int,
    unet: str | None = None,
    clip: str | None = None,
    vae: str | None = None,
    steps: int | None = None,
    cfg_scale: float | None = None,
    prefix: str = "audio/tela-music",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the MiniMax Music 3 API workflow (ComfyUI core nodes)."""

    prompt = str(request.get("prompt") or "").strip()
    if not prompt:
        raise BridgeError("music request requires a prompt")
    style = str(request.get("style") or "").strip()
    lyrics = str(request.get("lyrics") or "").strip()
    instrumental = bool(request.get("instrumental", True))
    bpm = request.get("bpm")
    duration = _clamp(_number(request.get("duration_sec"), 12.25), 1.0, 360.0)

    caption = prompt
    if style:
        caption = f"{caption}. Style: {style}"
    if bpm:
        caption = f"{caption}. {int(_number(bpm, 0))} BPM"
    if instrumental and not lyrics:
        caption = f"{caption}. Instrumental, no vocals."
    caption = caption[:2000] or prompt

    steps = int(steps if steps is not None else _env_int("TELA_COMFYUI_MUSIC_STEPS", 30))
    cfg = (
        float(cfg_scale)
        if cfg_scale is not None
        else _env_float("TELA_COMFYUI_MUSIC_CFG", 1.7)
    )
    unet = unet or _env_str("TELA_COMFYUI_MUSIC_UNET", MUSIC_UNET)
    clip = clip or _env_str("TELA_COMFYUI_MUSIC_CLIP", MUSIC_CLIP)
    vae = vae or _env_str("TELA_COMFYUI_MUSIC_VAE", MUSIC_VAE)

    workflow = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": unet, "weight_dtype": "default"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": clip, "type": "minimax", "device": "default"},
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "4": {
            "class_type": "MiniMaxMusic3TextEncode",
            "inputs": {
                "clip": ["2", 0],
                "caption": caption,
                "lyrics": lyrics,
                "seed": int(seed),
                "max_duration": round(duration, 2),
                "cfg_scale": cfg,
                "top_k": 50,
            },
        },
        "5": {
            "class_type": "ConditioningZeroOut",
            "inputs": {"conditioning": ["4", 0]},
        },
        "6": {
            "class_type": "EmptyMiniMaxMusic3LatentAudio",
            "inputs": {"seconds": ["4", 1], "batch_size": 1},
        },
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "seed": int(seed),
                "steps": steps,
                "cfg": cfg,
                "sampler_name": "euler",
                "scheduler": "simple",
                "positive": ["4", 0],
                "negative": ["5", 0],
                "latent_image": ["6", 0],
                "denoise": 1.0,
            },
        },
        "8": {
            "class_type": "VAEDecodeAudio",
            "inputs": {"samples": ["7", 0], "vae": ["3", 0]},
        },
        "9": {
            "class_type": "SaveAudioAdvanced",
            "inputs": {
                "audio": ["8", 0],
                "filename_prefix": prefix,
                "format": "flac",
            },
        },
    }
    meta = {
        "workflow": "minimax_music3",
        "seed": int(seed),
        "steps": steps,
        "cfg_scale": cfg,
        "max_duration": round(duration, 2),
        "instrumental": instrumental,
        "model_files": {"unet": unet, "clip": clip, "vae": vae},
        "caption": caption,
    }
    return workflow, meta


def build_sfx_workflow(
    request: Mapping[str, Any],
    *,
    seed: int,
    model: str | None = None,
    steps: int | None = None,
    cfg_scale: float | None = None,
    sigma_shift: float | None = None,
    prefix: str = "audio/tela-sfx",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the MOSS-SoundEffect v2 API workflow (tts_audio_suite node)."""

    prompt = str(request.get("prompt") or "").strip()
    if not prompt:
        raise BridgeError("sfx request requires a prompt")
    style = str(request.get("style") or "").strip()
    description = f"{prompt}. Style: {style}" if style else prompt
    duration = _clamp(_number(request.get("duration_sec"), 2.0), 0.5, 300.0)
    steps = int(steps if steps is not None else _env_int("TELA_COMFYUI_SFX_STEPS", 100))
    cfg = (
        float(cfg_scale)
        if cfg_scale is not None
        else _env_float("TELA_COMFYUI_SFX_CFG", 4.0)
    )
    shift = (
        float(sigma_shift)
        if sigma_shift is not None
        else _env_float("TELA_COMFYUI_SFX_SIGMA_SHIFT", 5.0)
    )
    model = model or _env_str("TELA_COMFYUI_SFX_MODEL", SFX_MODEL)

    workflow = {
        "1": {
            "class_type": "MossSoundEffectV2EngineNode",
            "inputs": {
                "model": model,
                "device": "auto",
                "dtype": "auto",
                "inference_steps": steps,
                "cfg_scale": cfg,
                "sigma_shift": shift,
                "negative_prompt": "",
            },
        },
        "2": {
            "class_type": "UnifiedSoundEffectsNode",
            "inputs": {
                "TTS_engine": ["1", 0],
                "description": description[:2000],
                "duration_seconds": round(duration, 2),
                "seed": int(seed),
                "crossfade_seconds": 1.0,
                "enable_audio_cache": False,
            },
        },
        "3": {
            "class_type": "SaveAudioAdvanced",
            "inputs": {
                "audio": ["2", 0],
                "filename_prefix": prefix,
                "format": "flac",
            },
        },
    }
    meta = {
        "workflow": "moss_soundeffect_v2",
        "seed": int(seed),
        "steps": steps,
        "cfg_scale": cfg,
        "sigma_shift": shift,
        "duration_sec": round(duration, 2),
        "model_files": {"moss": model},
    }
    return workflow, meta


def build_tts_workflow(
    request: Mapping[str, Any],
    *,
    seed: int,
    capability: str = "tts",
    model_variant: str | None = None,
    runtime_mode: str | None = None,
    voice_instruction: str | None = None,
    design_text: str | None = None,
    prefix: str = "audio/tela-tts",
    voice_map: Mapping[str, Mapping[str, Any]] | None = None,
    voice_map_source: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the Qwen3-TTS VoiceDesign API workflow.

    ``tts`` resolves the voice from ``request["voice_id"]`` / ``request["speaker"]``
    against ``voice_map`` (falling back to the configured default instruction and
    recording a warning); ``voice_design`` speaks a fixed reference sentence
    described by ``request["description"]``.
    """

    voice_meta: dict[str, Any] = {
        "voice_id": None,
        "speaker": None,
        "voice_resolved_by": "descriptor",
        "voice_warning": None,
        "voice_map_source": voice_map_source,
    }
    if capability == "voice_design":
        instruction = str(request.get("description") or "").strip()
        extra = [str(request.get(key) or "").strip() for key in ("role", "style")]
        if extra:
            instruction = ", ".join(part for part in [instruction, *extra] if part)
        text = (
            str(design_text or "").strip()
            or _env_str("TELA_COMFYUI_TTS_DESIGN_TEXT", TTS_DESIGN_TEXT)
        )
        if not instruction:
            raise BridgeError("voice_design request requires a description")
        raw_language = request.get("language")
        effective_seed = int(seed)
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
        effective_seed = int(voice["seed"])
        raw_language = voice["language"] or request.get("language")
        voice_meta = {
            "voice_id": voice["voice_id"],
            "speaker": voice["speaker"],
            "voice_resolved_by": voice["resolved_by"],
            "voice_warning": voice["warning"],
            "voice_map_source": voice_map_source,
        }
    language = _language_label(raw_language)
    variant = model_variant or _env_str(
        "TELA_COMFYUI_TTS_MODEL_VARIANT", TTS_MODEL_VARIANT
    )
    mode_key = (
        (runtime_mode or _env_str("TELA_COMFYUI_TTS_RUNTIME_MODE", "shared"))
        .strip()
        .lower()
    )
    runtime_label = RUNTIME_MODE_LABELS.get(mode_key, RUNTIME_MODE_LABELS["shared"])

    workflow = {
        "1": {
            "class_type": "Qwen3TTSEngineNode",
            "inputs": {
                "model_variant": variant,
                "device": "auto",
                "voice_preset": "None (Zero-shot / Custom)",
                "language": language,
                "instruct": "",
                "top_k": 50,
                "top_p": 1.0,
                "temperature": 0.9,
                "repetition_penalty": 1.05,
                "max_new_tokens": 2048,
                "dtype": "auto",
                "attn_implementation": "auto",
                "use_torch_compile": False,
                "use_cuda_graphs": False,
                "compile_mode": "default",
                "asr_use_forced_aligner": False,
                "runtime_mode": runtime_label,
            },
        },
        "2": {
            "class_type": "UnifiedVoiceDesignerNode",
            "inputs": {
                "TTS_engine": ["1", 0],
                "reference_text": text,
                "seed": int(effective_seed),
                "voice_instruction": instruction[:1000],
            },
        },
        "3": {
            "class_type": "SaveAudioAdvanced",
            "inputs": {
                "audio": ["2", 1],
                "filename_prefix": prefix,
                "format": "flac",
            },
        },
    }
    meta = {
        "workflow": "qwen3_tts_voicedesign",
        "capability": capability,
        "seed": int(effective_seed),
        "language": language,
        "voice_instruction": instruction[:1000],
        "model_files": {"qwen3_tts": variant},
        "runtime_mode": runtime_label,
        **voice_meta,
    }
    return workflow, meta


# ---------------------------------------------------------------------------
# ComfyUI HTTP client (stdlib only; patchable for tests)
# ---------------------------------------------------------------------------


def http_post_json(url: str, payload: Mapping[str, Any], timeout: float = 60.0) -> Any:
    data = json.dumps(payload).encode("utf8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf8").strip()
    return json.loads(body) if body else None


def http_get_json(url: str, timeout: float = 60.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf8"))


def http_get_bytes(url: str, timeout: float = 120.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


def submit_prompt(
    server: str,
    workflow: Mapping[str, Any],
    *,
    client_id: str = "tela-studio",
    meta: Mapping[str, Any] | None = None,
) -> str:
    try:
        response = http_post_json(
            server.rstrip("/") + "/prompt",
            {"prompt": workflow, "client_id": client_id, **({"extra_data": dict(meta)} if meta else {})},
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf8", "replace")[:2000]
        raise ComfyError(f"ComfyUI rejected the prompt (HTTP {exc.code}): {detail}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ComfyError(f"ComfyUI request failed: {exc}") from exc
    if not isinstance(response, dict):
        raise ComfyError("ComfyUI /prompt returned a non-object response")
    if response.get("node_errors"):
        raise ComfyError(
            "ComfyUI node errors: "
            + json.dumps(response["node_errors"], ensure_ascii=True)[:1500]
        )
    prompt_id = response.get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id:
        raise ComfyError("ComfyUI /prompt did not return a prompt_id")
    return prompt_id


def wait_for_history(
    server: str,
    prompt_id: str,
    *,
    timeout: float,
    poll_interval: float = 2.0,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> dict[str, Any]:
    base = server.rstrip("/")
    deadline = monotonic() + timeout
    last_error: str | None = None
    while True:
        if monotonic() >= deadline:
            raise BridgeTimeout(
                f"timed out after {timeout:.0f}s waiting for ComfyUI prompt {prompt_id}"
                + (f" ({last_error})" if last_error else "")
            )
        try:
            history = http_get_json(f"{base}/history/{prompt_id}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_error = f"history poll error: {exc}"
            sleep(poll_interval)
            continue
        if isinstance(history, dict) and prompt_id in history:
            entry = history[prompt_id]
            if not isinstance(entry, dict):
                raise ComfyError("ComfyUI history entry is not an object")
            status = entry.get("status")
            status_str = ""
            if isinstance(status, dict):
                status_str = str(status.get("status_str") or "")
                if status_str == "error":
                    message = json.dumps(status.get("messages", []), ensure_ascii=True)[:1500]
                    raise ComfyError(f"ComfyUI prompt failed: {message}")
                if status.get("completed") is False or (
                    status_str and status_str != "success"
                ):
                    sleep(poll_interval)
                    continue
            if isinstance(entry.get("outputs"), dict) and entry["outputs"]:
                return entry
            if status_str == "success":
                return entry
        sleep(poll_interval)


def find_audio_output(entry: Mapping[str, Any]) -> dict[str, str]:
    outputs = entry.get("outputs")
    if not isinstance(outputs, Mapping):
        raise ComfyError("ComfyUI history entry has no outputs")
    for node_id in sorted(outputs, key=str):
        node = outputs[node_id]
        if not isinstance(node, Mapping):
            continue
        audio = node.get("audio")
        candidates: Iterable[Any] = audio if isinstance(audio, list) else []
        for item in candidates:
            if isinstance(item, Mapping) and item.get("filename"):
                return {
                    "filename": str(item["filename"]),
                    "subfolder": str(item.get("subfolder") or ""),
                    "type": str(item.get("type") or "output"),
                    "node_id": str(node_id),
                }
    raise ComfyError("ComfyUI finished without an audio output entry")


def download_output(server: str, output: Mapping[str, str]) -> bytes:
    query = urllib.parse.urlencode(
        {
            "filename": output["filename"],
            "subfolder": output.get("subfolder", ""),
            "type": output.get("type", "output"),
        }
    )
    base = validate_server(server)
    try:
        data = http_get_bytes(base + "/view?" + query)
    except urllib.error.HTTPError as exc:
        raise ComfyError(f"ComfyUI /view failed (HTTP {exc.code})") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ComfyError(f"ComfyUI /view failed: {exc}") from exc
    if not data:
        raise ComfyError("ComfyUI returned an empty audio file")
    return data


def cancel_prompt(
    server: str, prompt_id: str, *, timeout: float = CANCEL_TIMEOUT
) -> dict[str, Any]:
    """Best-effort cancel of one ComfyUI prompt (queued or running).

    Uses ComfyUI's state-agnostic ``POST /api/jobs/{prompt_id}/cancel`` first
    (atomically dequeues or interrupts only that prompt), then falls back to
    ``POST /queue {"delete": [prompt_id]}`` plus a targeted
    ``POST /interrupt {"prompt_id": prompt_id}`` on older servers.  Never
    raises: cancellation is cleanup on timeout / error / signal paths.
    """

    base = server.rstrip("/")
    attempts: list[dict[str, Any]] = []
    quoted = urllib.parse.quote(prompt_id, safe="")
    try:
        response = http_post_json(f"{base}/api/jobs/{quoted}/cancel", {}, timeout=timeout)
        attempts.append({"endpoint": "api/jobs/cancel", "ok": True, "response": response})
        return {"prompt_id": prompt_id, "cancelled": True, "attempts": attempts}
    except Exception as exc:
        attempts.append(
            {
                "endpoint": "api/jobs/cancel",
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )
    for endpoint, payload in (
        ("queue", {"delete": [prompt_id]}),
        ("interrupt", {"prompt_id": prompt_id}),
    ):
        try:
            http_post_json(f"{base}/{endpoint}", payload, timeout=timeout)
            attempts.append({"endpoint": endpoint, "ok": True})
        except Exception as exc:
            attempts.append(
                {
                    "endpoint": endpoint,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return {
        "prompt_id": prompt_id,
        "cancelled": any(item["ok"] for item in attempts),
        "attempts": attempts,
    }


# ---------------------------------------------------------------------------
# audio conversion and probing
# ---------------------------------------------------------------------------


def sniff_format(data: bytes) -> str:
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "mp3"
    if data[:4] == b"OggS":
        return "ogg"
    return "bin"


def find_ffmpeg(explicit: str | None = None) -> str | None:
    candidates = [explicit, os.environ.get("TELA_FFMPEG")]
    candidates.append(shutil.which("ffmpeg"))
    candidates.append(shutil.which("ffmpeg.exe"))
    tools_root = Path(
        os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio"))
    ) / "tools" / "ffmpeg"
    candidates.extend([str(tools_root / "bin" / "ffmpeg.exe"), str(tools_root / "ffmpeg.exe")])
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def wav_duration_seconds(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate()
            if rate <= 0:
                return None
            duration = frames / float(rate)
            return round(duration, 6) if duration > 0 else None
    except (wave.Error, OSError, EOFError):
        return None


def ffmpeg_timeout() -> float:
    return max(1.0, _env_float("TELA_FFMPEG_TIMEOUT", FFMPEG_TIMEOUT_DEFAULT))


def _convert_with_ffmpeg(
    source: Path, target: Path, ffmpeg: str, *, timeout: float | None = None
) -> None:
    argv = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-i",
        str(source),
        "-c:a",
        "pcm_s16le",
        str(target),
    ]
    limit = float(timeout) if timeout is not None else ffmpeg_timeout()
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, check=False, timeout=limit
        )
    except subprocess.TimeoutExpired as exc:
        raise OutputError(
            f"ffmpeg timed out after {limit:.0f}s converting {source.name}"
        ) from exc
    if result.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
        raise OutputError(
            f"ffmpeg failed to convert {source.name} to WAV: "
            + (result.stderr.strip()[-300:] or f"rc={result.returncode}")
        )


def write_audio_output(
    data: bytes, out_path: Path, *, ffmpeg: str | None = None
) -> dict[str, Any]:
    """Write ``data`` to ``out_path`` (converting to WAV when needed)."""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    source_format = sniff_format(data)
    if source_format == "bin":
        raise OutputError("ComfyUI output is not a recognized audio file")
    target_suffix = out_path.suffix.lower() or ".wav"
    convert = not (
        (target_suffix == ".wav" and source_format == "wav")
        or (target_suffix == ".flac" and source_format == "flac")
        or (target_suffix == ".mp3" and source_format == "mp3")
        or (target_suffix == ".ogg" and source_format == "ogg")
    )
    if not convert:
        out_path.write_bytes(data)
    else:
        binary = find_ffmpeg(ffmpeg)
        if binary is None:
            raise OutputError(
                f"need ffmpeg to convert ComfyUI {source_format} output to {target_suffix}"
            )
        temp_source = out_path.with_name(f"_comfy_source_{out_path.stem}.{source_format}")
        temp_source.write_bytes(data)
        try:
            _convert_with_ffmpeg(temp_source, out_path, binary)
        finally:
            try:
                temp_source.unlink()
            except OSError:
                pass
    size = out_path.stat().st_size
    if size <= 0:
        raise OutputError("written audio file is empty")
    duration = wav_duration_seconds(out_path) if out_path.suffix.lower() == ".wav" else None
    if duration is None and out_path.suffix.lower() == ".wav":
        raise OutputError("converted WAV has no readable duration")
    return {
        "source_format": source_format,
        "bytes": size,
        "duration_sec": duration,
    }


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------


def _workflow_for(
    capability: str,
    request: Mapping[str, Any],
    *,
    seed: int,
    prefix: str,
    voice_instruction: str | None = None,
    voice_map: Mapping[str, Mapping[str, Any]] | None = None,
    voice_map_source: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if capability == "music":
        return build_music_workflow(request, seed=seed, prefix=prefix)
    if capability == "sfx":
        return build_sfx_workflow(request, seed=seed, prefix=prefix)
    if capability in ("tts", "voice_design"):
        return build_tts_workflow(
            request,
            seed=seed,
            capability=capability,
            prefix=prefix,
            voice_instruction=voice_instruction,
            voice_map=voice_map,
            voice_map_source=voice_map_source,
        )
    raise BridgeError(f"unsupported capability {capability!r} for the ComfyUI bridge")


def _seed_for(capability: str, request: Mapping[str, Any]) -> int:
    base_raw = os.environ.get("TELA_COMFYUI_SEED")
    base: int | None = None
    if base_raw is not None and base_raw.strip():
        base = _env_int("TELA_COMFYUI_SEED", 0)
    if capability in ("tts", "voice_design"):
        # VoiceDesign derives the speaker from instruction + seed: keep the seed
        # identical across lines so every dubbing line uses the same designed voice.
        fixed = base if base is not None and base > 0 else 12345
        return fixed % 0xFFFFFFFFFFFFFFFF
    return _resolve_seed(request.get("seed"), base=base, vary=False)


def _write_prompt_marker(path: Path, payload: Mapping[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
    except OSError:
        pass


def _install_signal_handlers():
    """Translate SIGTERM/SIGINT/SIGBREAK into BridgeCancelled so we can clean up."""

    previous: dict[int, Any] = {}

    def _raise_cancel(signum, _frame):
        raise BridgeCancelled(f"cancelled by signal {signum}")

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, _raise_cancel)
        except (ValueError, OSError):
            continue
    return previous


def _restore_signal_handlers(previous: Mapping[int, Any]) -> None:
    for sig, handler in previous.items():
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError, TypeError):
            continue


def run_bridge(
    *,
    capability: str,
    out_path: Path,
    request: Mapping[str, Any],
    server: str,
    timeout: float | None = None,
    ffmpeg: str | None = None,
    poll_interval: float = 2.0,
    voice_instruction: str | None = None,
    voice_map: Mapping[str, Mapping[str, Any]] | None = None,
    voice_map_source: str | None = None,
    cancel_timeout: float = CANCEL_TIMEOUT,
) -> dict[str, Any]:
    server = validate_server(server)
    wait_timeout = compute_wait_timeout(timeout)
    started = time.monotonic()
    seed = _seed_for(capability, request)
    prefix = f"audio/tela-{capability}-{out_path.stem}"[:120]
    workflow, meta = _workflow_for(
        capability,
        request,
        seed=seed,
        prefix=prefix,
        voice_instruction=voice_instruction,
        voice_map=voice_map,
        voice_map_source=voice_map_source,
    )
    seed = int(meta.get("seed", seed))
    warning = meta.get("voice_warning")
    if warning:
        print(f"comfyui_audio warning: {warning}", file=sys.stderr)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prompt_id = submit_prompt(server, workflow, meta=meta)
    marker_path = out_path.parent / "comfyui_prompt.json"
    marker: dict[str, Any] = {
        "server": server,
        "prompt_id": prompt_id,
        "capability": capability,
        "workflow": meta["workflow"],
        "seed": seed,
        "status": "running",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _write_prompt_marker(marker_path, marker)
    cancellation: dict[str, Any] | None = None
    try:
        entry = wait_for_history(
            server, prompt_id, timeout=wait_timeout, poll_interval=poll_interval
        )
        output = find_audio_output(entry)
        data = download_output(server, output)
        written = write_audio_output(data, out_path, ffmpeg=ffmpeg)
    except BaseException as exc:
        cancellation = cancel_prompt(server, prompt_id, timeout=cancel_timeout)
        marker.update(
            {
                "status": "cancelled"
                if isinstance(exc, (BridgeTimeout, BridgeCancelled, KeyboardInterrupt))
                else "failed",
                "error": f"{type(exc).__name__}: {exc}"[:500],
                "cancellation": cancellation,
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
        )
        _write_prompt_marker(marker_path, marker)
        if cancellation.get("cancelled"):
            print(
                f"comfyui_audio: requested ComfyUI cancel for prompt {prompt_id} "
                f"({[a['endpoint'] for a in cancellation['attempts'] if a['ok']]})",
                file=sys.stderr,
            )
        raise
    elapsed = round(time.monotonic() - started, 3)
    duration = written["duration_sec"]
    if duration is None:
        duration = _number(request.get("duration_sec"), 0.0) or None
    marker.update(
        {
            "status": "succeeded",
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "output": output,
            "elapsed_sec": elapsed,
        }
    )
    _write_prompt_marker(marker_path, marker)
    sidecar: dict[str, Any] = {
        "duration_sec": duration,
        "request_id": prompt_id,
        "model_snapshot": f"{meta['workflow']}@comfyui",
        "usage": {
            "seconds": max(1, round(duration)) if duration else 0,
            "calls": 1,
        },
        "metadata": {
            "comfyui": {
                "server": server,
                "prompt_id": prompt_id,
                "output": output,
                "elapsed_sec": elapsed,
                "wait_timeout_sec": round(wait_timeout, 3),
                "audio_format": written["source_format"],
                "source_bytes": written["bytes"],
                "out_bytes": out_path.stat().st_size,
                **meta,
            },
            "source_format": written["source_format"],
        },
    }
    if warning:
        sidecar["metadata"]["voice_warning"] = warning
    sidecar_path = Path(str(out_path) + ".json")
    sidecar_path.write_text(
        json.dumps(sidecar, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    return {
        "ok": True,
        "capability": capability,
        "out_path": str(out_path),
        "sidecar": str(sidecar_path),
        "duration_sec": duration,
        "prompt_id": prompt_id,
        "workflow": meta["workflow"],
        "seed": seed,
        "elapsed_sec": elapsed,
        "wait_timeout_sec": round(wait_timeout, 3),
        "source_format": written["source_format"],
        "bytes": out_path.stat().st_size,
        "voice_id": meta.get("voice_id"),
        "voice_resolved_by": meta.get("voice_resolved_by"),
        "voice_warning": warning,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ComfyUI audio bridge for Tela Studio command adapters"
    )
    parser.add_argument(
        "--out-path",
        default=os.environ.get("TELA_ADAPTER_OUT_PATH"),
        help="Output audio path (default: TELA_ADAPTER_OUT_PATH from the adapter)",
    )
    parser.add_argument(
        "--capability",
        default=os.environ.get("TELA_ADAPTER_CAPABILITY", "music"),
        choices=["music", "sfx", "tts", "voice_design"],
    )
    parser.add_argument(
        "--server",
        default=os.environ.get("TELA_COMFYUI_URL", DEFAULT_SERVER),
        help=(
            "ComfyUI base URL (default: TELA_COMFYUI_URL or http://127.0.0.1:8188); "
            "loopback only unless TELA_COMFYUI_ALLOW_REMOTE=1"
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help=(
            "Seconds to wait for one prompt (default: TELA_COMFYUI_TIMEOUT or 1500, "
            "clamped to TELA_ADAPTER_TIMEOUT - 30s when the adapter sets it)"
        ),
    )
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument(
        "--request-json",
        default=None,
        help="Request JSON path (default: TELA_ADAPTER_REQUEST_JSON)",
    )
    parser.add_argument("--stdin", action="store_true", help="Read request JSON from stdin")
    parser.add_argument("--ffmpeg", default=None, help="ffmpeg executable path")
    parser.add_argument(
        "--voice-instruction",
        default=None,
        help="Default TTS voice-design instruction (per-voice map wins when matched)",
    )
    parser.add_argument(
        "--voice-map",
        default=None,
        help=(
            "Voice map JSON file or inline JSON keyed by voice_id/speaker "
            "(default: TELA_COMFYUI_TTS_VOICE_MAP or TELA_TTS_VOICE_MAP)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    previous_handlers: dict[int, Any] = {}
    try:
        if not args.out_path:
            raise BridgeError("--out-path (or TELA_ADAPTER_OUT_PATH) is required")
        out_path = Path(args.out_path)
        if out_path.suffix.lower() == "":
            out_path = out_path.with_suffix(".wav")
        request = load_request(args.request_json, use_stdin=args.stdin)
        voice_map, voice_map_source = load_voice_map(
            args.voice_map
            or _env_str("TELA_COMFYUI_TTS_VOICE_MAP")
            or _env_str("TELA_TTS_VOICE_MAP")
        )
        previous_handlers = _install_signal_handlers()
        summary = run_bridge(
            capability=args.capability,
            out_path=out_path,
            request=request,
            server=args.server,
            timeout=args.timeout,
            ffmpeg=args.ffmpeg,
            poll_interval=max(0.05, float(args.poll_interval)),
            voice_instruction=args.voice_instruction,
            voice_map=voice_map,
            voice_map_source=voice_map_source,
        )
    except BridgeError as exc:
        print(f"comfyui_audio bridge error: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("comfyui_audio bridge cancelled", file=sys.stderr)
        return EXIT_COMFY_ERROR
    except Exception as exc:  # pragma: no cover - defensive top-level handler
        print(f"comfyui_audio bridge failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_COMFY_ERROR
    finally:
        _restore_signal_handlers(previous_handlers)
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True))
    return EXIT_OK


__all__ = [
    "BridgeCancelled",
    "BridgeError",
    "BridgeTimeout",
    "ComfyError",
    "OutputError",
    "build_music_workflow",
    "build_sfx_workflow",
    "build_tts_workflow",
    "cancel_prompt",
    "compute_wait_timeout",
    "download_output",
    "ffmpeg_timeout",
    "find_audio_output",
    "find_ffmpeg",
    "load_request",
    "load_voice_map",
    "main",
    "resolve_tts_voice",
    "run_bridge",
    "sniff_format",
    "submit_prompt",
    "validate_server",
    "wait_for_history",
    "wav_duration_seconds",
    "write_audio_output",
]


if __name__ == "__main__":
    raise SystemExit(main())
