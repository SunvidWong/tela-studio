#!/usr/bin/env python3
"""Local Qwen3-TTS VoiceDesign bridge for Tela Studio command adapters.

Runs the Qwen3-TTS 12Hz 1.7B VoiceDesign checkpoint directly through the
``qwen_tts`` implementation that ships with the ComfyUI ``tts_audio_suite``
custom node (``engines/qwen3_tts/impl``) under the legacy Transformers 4
runtime that the suite already manages (``runtimes/shared_legacy_t4``).

Why not the ComfyUI node itself?  On gpu-host the suite's isolated runtime
worker crashes with ``ModuleNotFoundError: No module named 'utils.runtimes';
'utils' is not a package`` because ComfyUI puts every custom-node directory on
``PYTHONPATH`` and a sibling node ships a top-level ``utils.py`` that shadows
the suite's ``utils`` package.  Until that upstream issue is fixed, running the
bundled model code directly is the reliable path for Tela ``TTS`` /
``VOICE_DESIGN`` command adapters.

Command-adapter contract (see ``backend/app/audio_api/command_adapters.py``):

* read request JSON from ``TELA_ADAPTER_REQUEST_JSON`` / ``--request-json`` /
  stdin (``--stdin``);
* for ``tts``: speak ``request["text"]`` with the designed voice described by
  ``--voice-instruction`` / ``TELA_QWEN_TTS_VOICE_INSTRUCTION`` (fallback:
  ``request["description"]``, then a clear neutral voice);
* for ``voice_design``: speak ``--design-text`` (default
  ``TELA_QWEN_TTS_DESIGN_TEXT``) using ``request["description"]`` as the voice
  instruction;
* write WAV to ``--out-path`` and ``<out_path>.json`` sidecar with the measured
  duration, peak/RMS levels, seed, model dir and instruction;
* print one JSON summary line; exit non-zero with a stderr message on failure.

Environment variables:

``TELA_QWEN_TTS_MODEL_DIR``     model directory (``Qwen3-TTS-12Hz-1.7B-VoiceDesign``)
``TELA_QWEN_TTS_IMPL_DIR``      directory that contains the ``qwen_tts`` package
``TELA_QWEN_TTS_VOICE_INSTRUCTION`` voice-design instruction for ``tts``
``TELA_QWEN_TTS_DESIGN_TEXT``   reference text spoken for ``voice_design``
``TELA_QWEN_TTS_SEED``          fixed seed shared by every line (default 12345)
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
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_MODEL_DIR = (
    r"<comfyui-root>\ComfyUI-Shared\models\TTS\qwen3_tts"
    r"\Qwen3-TTS-12Hz-1.7B-VoiceDesign"
)
DEFAULT_IMPL_DIR = (
    r"<comfyui-root>\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes"
    r"\tts_audio_suite\engines\qwen3_tts\impl"
)
DEFAULT_SEED = 12345
DEFAULT_VOICE_INSTRUCTION = (
    "A clear, friendly, natural voice, close and front-centered to the microphone."
)
DEFAULT_DESIGN_TEXT = (
    "Hello! This is a voice design preview. Let's tell a story together."
)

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
    """Expected failure reported to the adapter stderr log."""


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


def resolve_prompt(
    request: Mapping[str, Any],
    *,
    capability: str = "tts",
    voice_instruction: str | None = None,
    design_text: str | None = None,
    language: str | None = None,
    seed: int | None = None,
    model_dir: str | None = None,
    impl_dir: str | None = None,
    device: str | None = None,
    dtype: str | None = None,
    max_new_tokens: int | None = None,
) -> dict[str, Any]:
    """Turn a Tela command-adapter request into a generation prompt."""

    if capability not in ("tts", "voice_design"):
        raise BridgeError(f"unsupported capability {capability!r} for Qwen3-TTS")
    if capability == "voice_design":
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
    else:
        text = str(request.get("text") or "").strip()
        if not text:
            raise BridgeError("tts request requires text")
        instruction = (
            (voice_instruction or "").strip()
            or _env("TELA_QWEN_TTS_VOICE_INSTRUCTION")
            or _env("TELA_TTS_VOICE_INSTRUCTION")
            or str(request.get("description") or "").strip()
            or DEFAULT_VOICE_INSTRUCTION
        )
    resolved_seed = seed
    if resolved_seed is None:
        raw_seed = _env("TELA_QWEN_TTS_SEED")
        resolved_seed = int(raw_seed) if raw_seed else DEFAULT_SEED
    resolved_language = language_label(
        language if language is not None else request.get("language")
    )
    return {
        "capability": capability,
        "text": text,
        "instruction": instruction[:1000],
        "language": resolved_language,
        "seed": int(resolved_seed),
        "model_dir": (
            model_dir or _env("TELA_QWEN_TTS_MODEL_DIR") or DEFAULT_MODEL_DIR
        ),
        "impl_dir": impl_dir or _env("TELA_QWEN_TTS_IMPL_DIR") or DEFAULT_IMPL_DIR,
        "device": device or _env("TELA_QWEN_TTS_DEVICE") or "cuda:0",
        "dtype": dtype or _env("TELA_QWEN_TTS_DTYPE") or "bfloat16",
        "max_new_tokens": int(
            max_new_tokens
            if max_new_tokens is not None
            else (_env("TELA_QWEN_TTS_MAX_NEW_TOKENS") or 2048)
        ),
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
        if magnitude > peak:
            peak = magnitude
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

    path.parent.mkdir(parents=True, exist_ok=True)
    frames = bytearray()
    for raw in samples:
        value = float(raw)
        if value > 1.0:
            value = 1.0
        elif value < -1.0:
            value = -1.0
        frames += struct.pack("<h", int(round(value * 32767.0)))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(bytes(frames))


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
        raise BridgeError(
            f"writing {suffix} requires the 'soundfile' package; use a .wav out path"
        ) from exc
    out_path.parent.mkdir(parents=True, exist_ok=True)
    soundfile.write(str(out_path), list(samples), int(sample_rate))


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
    """Load Qwen3-TTS VoiceDesign and synthesize one utterance (heavy path)."""

    try:
        import torch  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover - environment error path
        raise BridgeError(
            f"torch is required to run Qwen3-TTS locally: {type(exc).__name__}"
        ) from exc
    impl_dir = str(prompt["impl_dir"])
    if impl_dir and impl_dir not in sys.path:
        sys.path.insert(0, impl_dir)
    try:
        from qwen_tts import Qwen3TTSModel  # type: ignore[import-not-found]
    except Exception as exc:
        raise BridgeError(
            f"qwen_tts implementation not importable from {impl_dir}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc

    dtype_name = str(prompt.get("dtype") or "bfloat16")
    dtype = getattr(torch, dtype_name, torch.bfloat16)
    model = Qwen3TTSModel.from_pretrained(
        str(prompt["model_dir"]), device_map=str(prompt.get("device") or "cuda:0"), dtype=dtype
    )
    torch.manual_seed(int(prompt["seed"]))
    if str(prompt.get("device") or "cuda:0").startswith("cuda") and torch.cuda.is_available():
        torch.cuda.manual_seed_all(int(prompt["seed"]))
    wavs, sample_rate = model.generate_voice_design(
        text=str(prompt["text"]),
        instruct=str(prompt["instruction"]),
        language=str(prompt["language"]),
        max_new_tokens=int(prompt.get("max_new_tokens") or 2048),
    )
    if not wavs:
        raise BridgeError("Qwen3-TTS returned no audio")
    samples = wavs[0]
    return samples, int(sample_rate)


def _model_name(model_dir: Any) -> str:
    """Basename of a model directory (accepts Windows separators on POSIX)."""

    return Path(str(model_dir).replace("\\", "/")).name or str(model_dir)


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
    return {
        "duration_sec": duration_sec,
        "request_id": f"qwen3-{uuid.uuid4().hex[:12]}",
        "model_snapshot": f"{model_name}@local",
        "usage": {
            "seconds": max(1, int(math.ceil(duration_sec))) if duration_sec else 0,
            "calls": 1,
        },
        "metadata": {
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
            "peak_dbfs": stats.get("peak_dbfs"),
            "rms_dbfs": stats.get("rms_dbfs"),
            "samples": stats.get("samples"),
            "audio_format": "wav",
            "out_bytes": int(out_bytes),
            "elapsed_sec": round(float(elapsed_sec), 3),
        },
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
    if generator is None:
        generator = generate_audio
    samples, sample_rate = generator(prompt)
    write_audio_file(out_path, samples, sample_rate)
    if not out_path.is_file() or out_path.stat().st_size <= 0:
        raise BridgeError(f"did not write audio to {out_path}")
    duration = wav_duration_seconds(out_path) if out_path.suffix.lower() == ".wav" else None
    if duration is None:
        duration = round(len(samples) / float(sample_rate), 6) if sample_rate else 0.0
    if not duration or duration <= 0:
        raise BridgeError("generated audio has zero duration")
    stats = waveform_stats(samples)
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
        "peak_dbfs": stats.get("peak_dbfs"),
        "rms_dbfs": stats.get("rms_dbfs"),
        "elapsed_sec": sidecar["metadata"]["elapsed_sec"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Local Qwen3-TTS VoiceDesign bridge for Tela command adapters"
    )
    parser.add_argument(
        "--out-path",
        default=os.environ.get("TELA_ADAPTER_OUT_PATH"),
        help="Output audio path (default: TELA_ADAPTER_OUT_PATH)",
    )
    parser.add_argument(
        "--capability",
        default=os.environ.get("TELA_ADAPTER_CAPABILITY", "tts"),
        choices=["tts", "voice_design"],
    )
    parser.add_argument("--request-json", default=None)
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--impl-dir", default=None)
    parser.add_argument("--device", default=None)
    parser.add_argument("--dtype", default=None)
    parser.add_argument("--language", default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--max-new-tokens", type=int, default=None)
    parser.add_argument("--voice-instruction", default=None)
    parser.add_argument("--design-text", default=None)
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
        options = {
            "voice_instruction": args.voice_instruction,
            "design_text": args.design_text,
            "language": args.language,
            "seed": args.seed,
            "model_dir": args.model_dir,
            "impl_dir": args.impl_dir,
            "device": args.device,
            "dtype": args.dtype,
            "max_new_tokens": args.max_new_tokens,
        }
        summary = run_bridge(
            capability=args.capability,
            out_path=out_path,
            request=request,
            prompt_options=options,
        )
    except BridgeError as exc:
        print(f"qwen3_tts_local error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # pragma: no cover - defensive top-level handler
        print(
            f"qwen3_tts_local failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 3
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True))
    return 0


__all__ = [
    "BridgeError",
    "build_parser",
    "build_sidecar",
    "generate_audio",
    "language_label",
    "load_request",
    "main",
    "resolve_prompt",
    "run_bridge",
    "wav_duration_seconds",
    "waveform_stats",
    "write_audio_file",
    "write_wav",
]


if __name__ == "__main__":
    raise SystemExit(main())
