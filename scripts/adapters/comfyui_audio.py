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
``TELA_FFMPEG``                     ffmpeg executable (fallback: PATH, P: tools dir)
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
``TELA_COMFYUI_TTS_VOICE_INSTRUCTION`` voice-design instruction for TTS/voice design
``TELA_COMFYUI_TTS_DESIGN_TEXT``    reference sentence used for ``voice_design``
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path
from typing import Any, Iterable, Mapping

DEFAULT_SERVER = "http://127.0.0.1:8188"
DEFAULT_TIMEOUT = 1500.0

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
    """Expected failure that is reported to the adapter stderr log."""


# ---------------------------------------------------------------------------
# request / option helpers
# ---------------------------------------------------------------------------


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


def _env_str(name: str, default: str) -> str:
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the Qwen3-TTS VoiceDesign API workflow.

    ``tts`` speaks ``request["text"]`` with a designed voice (the design
    instruction comes from ``TELA_COMFYUI_TTS_VOICE_INSTRUCTION`` or the
    request ``description``).  ``voice_design`` speaks a fixed reference
    sentence described by ``request["description"]``.
    """

    if capability == "voice_design":
        instruction = str(request.get("description") or "").strip()
        text = (
            str(design_text or "").strip()
            or _env_str("TELA_COMFYUI_TTS_DESIGN_TEXT", TTS_DESIGN_TEXT)
        )
        if not instruction:
            raise BridgeError("voice_design request requires a description")
        raw_language = request.get("language")
    else:
        text = str(request.get("text") or "").strip()
        if not text:
            raise BridgeError("tts request requires text")
        instruction = (
            voice_instruction
            or _env_str(
                "TELA_COMFYUI_TTS_VOICE_INSTRUCTION",
                "",
            )
            or str(request.get("description") or "").strip()
            or "A clear, friendly, natural voice, close and front-centered to the microphone."
        )
        raw_language = request.get("language")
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
                "seed": int(seed),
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
        "seed": int(seed),
        "language": language,
        "voice_instruction": instruction[:1000],
        "model_files": {"qwen3_tts": variant},
        "runtime_mode": runtime_label,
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
        return json.loads(response.read().decode("utf8"))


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
        raise BridgeError(f"ComfyUI rejected the prompt (HTTP {exc.code}): {detail}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise BridgeError(f"ComfyUI request failed: {exc}") from exc
    if not isinstance(response, dict):
        raise BridgeError("ComfyUI /prompt returned a non-object response")
    if response.get("node_errors"):
        raise BridgeError(
            "ComfyUI node errors: "
            + json.dumps(response["node_errors"], ensure_ascii=True)[:1500]
        )
    prompt_id = response.get("prompt_id")
    if not isinstance(prompt_id, str) or not prompt_id:
        raise BridgeError("ComfyUI /prompt did not return a prompt_id")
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
            raise BridgeError(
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
                raise BridgeError("ComfyUI history entry is not an object")
            status = entry.get("status")
            status_str = ""
            if isinstance(status, dict):
                status_str = str(status.get("status_str") or "")
                if status_str == "error":
                    message = json.dumps(status.get("messages", []), ensure_ascii=True)[:1500]
                    raise BridgeError(f"ComfyUI prompt failed: {message}")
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
        raise BridgeError("ComfyUI history entry has no outputs")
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
    raise BridgeError("ComfyUI finished without an audio output entry")


def download_output(server: str, output: Mapping[str, str]) -> bytes:
    query = urllib.parse.urlencode(
        {
            "filename": output["filename"],
            "subfolder": output.get("subfolder", ""),
            "type": output.get("type", "output"),
        }
    )
    try:
        data = http_get_bytes(server.rstrip("/") + "/view?" + query)
    except urllib.error.HTTPError as exc:
        raise BridgeError(f"ComfyUI /view failed (HTTP {exc.code})") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise BridgeError(f"ComfyUI /view failed: {exc}") from exc
    if not data:
        raise BridgeError("ComfyUI returned an empty audio file")
    return data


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
    if data[:4] == b"fLaC":
        return "flac"
    return "bin"


def find_ffmpeg(explicit: str | None = None) -> str | None:
    candidates = [explicit, os.environ.get("TELA_FFMPEG")]
    candidates.append(shutil.which("ffmpeg"))
    candidates.append(shutil.which("ffmpeg.exe"))
    candidates.extend(
        [
            r"<tela-root>\tools\ffmpeg\bin\ffmpeg.exe",
            r"<tela-root>\tools\ffmpeg\ffmpeg.exe",
        ]
    )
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


def _convert_with_ffmpeg(source: Path, target: Path, ffmpeg: str) -> None:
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
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    if result.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
        raise BridgeError(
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
        raise BridgeError("ComfyUI output is not a recognized audio file")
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
            raise BridgeError(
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
        raise BridgeError("written audio file is empty")
    duration = wav_duration_seconds(out_path) if out_path.suffix.lower() == ".wav" else None
    if duration is None and out_path.suffix.lower() == ".wav":
        raise BridgeError("converted WAV has no readable duration")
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    if capability == "music":
        return build_music_workflow(request, seed=seed, prefix=prefix)
    if capability == "sfx":
        return build_sfx_workflow(request, seed=seed, prefix=prefix)
    if capability in ("tts", "voice_design"):
        return build_tts_workflow(
            request, seed=seed, capability=capability, prefix=prefix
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


def run_bridge(
    *,
    capability: str,
    out_path: Path,
    request: Mapping[str, Any],
    server: str,
    timeout: float,
    ffmpeg: str | None = None,
    poll_interval: float = 2.0,
) -> dict[str, Any]:
    started = time.monotonic()
    seed = _seed_for(capability, request)
    prefix = f"audio/tela-{capability}-{out_path.stem}"[:120]
    workflow, meta = _workflow_for(capability, request, seed=seed, prefix=prefix)
    prompt_id = submit_prompt(server, workflow, meta=meta)
    entry = wait_for_history(server, prompt_id, timeout=timeout, poll_interval=poll_interval)
    output = find_audio_output(entry)
    data = download_output(server, output)
    written = write_audio_output(data, out_path, ffmpeg=ffmpeg)
    elapsed = round(time.monotonic() - started, 3)
    duration = written["duration_sec"]
    if duration is None:
        duration = _number(request.get("duration_sec"), 0.0) or None
    sidecar: dict[str, Any] = {
        "duration_sec": duration,
        "request_id": prompt_id,
        "model_snapshot": f"{meta['workflow']}@comfyui",
        "usage": {
            "seconds": max(1, int(round(duration))) if duration else 0,
            "calls": 1,
        },
        "metadata": {
            "comfyui": {
                "server": server,
                "prompt_id": prompt_id,
                "output": output,
                "elapsed_sec": elapsed,
                "audio_format": written["source_format"],
                "source_bytes": written["bytes"],
                "out_bytes": out_path.stat().st_size,
                **meta,
            },
            "source_format": written["source_format"],
        },
    }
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
        "source_format": written["source_format"],
        "bytes": out_path.stat().st_size,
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
        help="ComfyUI base URL (default: TELA_COMFYUI_URL or http://127.0.0.1:8188)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Seconds to wait for one prompt (default: TELA_COMFYUI_TIMEOUT or 1500)",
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
        help="Override the TTS voice-design instruction",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if not args.out_path:
            raise BridgeError("--out-path (or TELA_ADAPTER_OUT_PATH) is required")
        out_path = Path(args.out_path)
        if out_path.suffix.lower() == "":
            out_path = out_path.with_suffix(".wav")
        request = load_request(args.request_json, use_stdin=args.stdin)
        if args.voice_instruction:
            os.environ["TELA_COMFYUI_TTS_VOICE_INSTRUCTION"] = args.voice_instruction
        timeout = (
            float(args.timeout)
            if args.timeout is not None
            else _env_float("TELA_COMFYUI_TIMEOUT", DEFAULT_TIMEOUT)
        )
        summary = run_bridge(
            capability=args.capability,
            out_path=out_path,
            request=request,
            server=args.server,
            timeout=timeout,
            ffmpeg=args.ffmpeg,
            poll_interval=max(0.05, float(args.poll_interval)),
        )
    except BridgeError as exc:
        print(f"comfyui_audio bridge error: {exc}", file=sys.stderr)
        return EXIT_REQUEST_ERROR
    except Exception as exc:  # pragma: no cover - defensive top-level handler
        print(f"comfyui_audio bridge failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_COMFY_ERROR
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True))
    return EXIT_OK


__all__ = [
    "BridgeError",
    "build_music_workflow",
    "build_sfx_workflow",
    "build_tts_workflow",
    "download_output",
    "find_audio_output",
    "find_ffmpeg",
    "load_request",
    "main",
    "run_bridge",
    "sniff_format",
    "submit_prompt",
    "wait_for_history",
    "wav_duration_seconds",
    "write_audio_output",
]


if __name__ == "__main__":
    raise SystemExit(main())
