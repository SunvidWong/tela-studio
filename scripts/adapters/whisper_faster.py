#!/usr/bin/env python3
"""faster-whisper CLI bridge for Tela Studio ``TELA_WHISPER_CMD``.

``backend/app/delivery/transcript.py`` runs ``TELA_WHISPER_CMD`` as an argv
list (never through a shell) and normalizes JSON / SRT from stdout or
``<audio>.json``.  This script is a thin wrapper around the already-installed
``faster-whisper`` package so the Tela delivery pipeline (subtitles re-align +
dialogue check) can transcribe the final mix offline:

* the model is loaded from a **local** CTranslate2 directory (no network);
  by default it resolves a HuggingFace cache repository under
  ``TELA_WHISPER_HF_HUB`` (defaults to ``$HF_HOME/hub`` or
  ``~/.cache/huggingface/hub``, which should hold
  ``Systran/faster-whisper-small.en`` and ``Systran/faster-whisper-medium``)
  or an explicit ``--model-dir`` / ``TELA_WHISPER_MODEL_DIR``;
* prints one JSON document to stdout
  ``{"segments": [{"start": 0.0, "end": 1.25, "text": "..."}], ...}`` and
  optionally also writes ``<out-dir>/<audio-stem>.json``;
* exits 2 for request/config errors, 3 for model/transcription failures and 4
  for output errors.

Example command template (``WhisperCliProvider`` takes a **command string**,
not a JSON argv array; quote Windows paths that contain spaces)::

    TELA_WHISPER_CMD = '<comfyui-root>\\.venv\\Scripts\\python.exe "<tela-root>\\app\\scripts\\adapters\\whisper_faster.py" --model small.en --audio {audio}'

The provider appends ``--language <lang>`` automatically when the request
specifies a language and the template has no ``--language`` flag.

Environment variables:

``TELA_WHISPER_MODEL_DIR``      explicit CTranslate2 model directory
``TELA_WHISPER_MODEL``          model name (``small.en`` / ``medium``) or path
``TELA_WHISPER_HF_HUB``         HuggingFace cache hub root (default ``$HF_HOME/hub`` or ``~/.cache/huggingface/hub``)
``TELA_WHISPER_DEVICE``         ``cpu`` (default) / ``cuda`` / ``auto``
``TELA_WHISPER_COMPUTE_TYPE``   ``int8`` default on CPU, ``float16`` on CUDA
``TELA_WHISPER_BEAM_SIZE``      beam size (default 5)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_MODEL = "small.en"
DEFAULT_HF_HUB = os.getenv("TELA_WHISPER_HF_HUB") or str(
    Path(os.getenv("HF_HOME", str(Path.home() / ".cache" / "huggingface"))) / "hub"
)
DEFAULT_DEVICE = "cpu"
DEFAULT_BEAM_SIZE = 5

EXIT_OK = 0
EXIT_REQUEST_ERROR = 2
EXIT_TRANSCRIBE_ERROR = 3
EXIT_OUTPUT_ERROR = 4

MODEL_ALIASES = {
    "small": "small",
    "small.en": "small.en",
    "small-en": "small.en",
    "medium": "medium",
    "medium.en": "medium.en",
    "medium-en": "medium.en",
    "base": "base",
    "base.en": "base.en",
    "base-en": "base.en",
}

MODEL_REPOS = {
    "small": "models--Systran--faster-whisper-small",
    "small.en": "models--Systran--faster-whisper-small.en",
    "medium": "models--Systran--faster-whisper-medium",
    "medium.en": "models--Systran--faster-whisper-medium.en",
    "base": "models--Systran--faster-whisper-base",
    "base.en": "models--Systran--faster-whisper-base.en",
}

ENGLISH_ONLY_RE = re.compile(
    r"(?:^|[/\-])(?:tiny|base|small|medium|large(?:-v[0-9]+)?)\.en(?:$|[/.])",
    re.IGNORECASE,
)

LANGUAGES = {
    "en": "en",
    "english": "en",
    "zh": "zh",
    "cn": "zh",
    "chinese": "zh",
    "ja": "ja",
    "jp": "ja",
    "japanese": "ja",
    "ko": "ko",
    "korean": "ko",
    "de": "de",
    "german": "de",
    "fr": "fr",
    "french": "fr",
    "es": "es",
    "spanish": "es",
    "ru": "ru",
    "russian": "ru",
    "pt": "pt",
    "portuguese": "pt",
    "it": "it",
    "italian": "it",
}


class BridgeError(RuntimeError):
    """Expected failure reported to stderr (exit 2 by default)."""

    exit_code = EXIT_REQUEST_ERROR

    def __init__(self, message: str, *, exit_code: int | None = None):
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class TranscribeError(BridgeError):
    """Model loading / transcription failure (exit 3)."""

    exit_code = EXIT_TRANSCRIBE_ERROR


class OutputError(BridgeError):
    """Output write failure (exit 4)."""

    exit_code = EXIT_OUTPUT_ERROR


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


def language_code(raw: Any) -> str | None:
    """Map a Tela language value to an ISO code; empty/auto -> None."""

    text = str(raw or "").strip()
    if not text:
        return None
    lowered = text.lower()
    if lowered in ("auto", "none", "null"):
        return None
    if lowered.startswith(("en-", "en_")):
        return "en"
    return LANGUAGES.get(lowered, lowered)


def _snapshot_dir(repo_root: Path) -> Path | None:
    snapshots = repo_root / "snapshots"
    if not snapshots.is_dir():
        return None
    ref_file = repo_root / "refs" / "main"
    if ref_file.is_file():
        rev = ref_file.read_text(encoding="utf8").strip()
        candidate = snapshots / rev
        if candidate.is_dir():
            return candidate
    for child in sorted(snapshots.iterdir()):
        if child.is_dir():
            return child
    return None


def _looks_like_model_dir(path: Path) -> bool:
    return (path / "model.bin").is_file() and (path / "config.json").is_file()


def resolve_model_dir(
    *,
    model_dir: str | None = None,
    model: str | None = None,
    hf_hub: str | None = None,
) -> Path:
    """Resolve the local CTranslate2 model directory (never downloads)."""

    explicit = (model_dir or "").strip() or _env("TELA_WHISPER_MODEL_DIR")
    if explicit:
        candidate = Path(explicit)
        if not _looks_like_model_dir(candidate):
            raise BridgeError(
                f"whisper model dir is missing model.bin/config.json: {candidate}"
            )
        return candidate
    name = (model or "").strip() or _env("TELA_WHISPER_MODEL") or DEFAULT_MODEL
    candidate = Path(name)
    if candidate.is_dir():
        if not _looks_like_model_dir(candidate):
            raise BridgeError(
                f"whisper model dir is missing model.bin/config.json: {candidate}"
            )
        return candidate
    key = MODEL_ALIASES.get(name.lower(), name)
    repo = MODEL_REPOS.get(key) or f"models--Systran--faster-whisper-{key}"
    hub = Path((hf_hub or "").strip() or _env("TELA_WHISPER_HF_HUB") or DEFAULT_HF_HUB)
    repo_root = hub / repo
    if not repo_root.is_dir():
        raise BridgeError(
            f"whisper model {name!r} not found under HF hub {hub} (expected {repo})"
        )
    snapshot = _snapshot_dir(repo_root)
    if snapshot is None or not _looks_like_model_dir(snapshot):
        raise BridgeError(f"whisper model {name!r} has no complete snapshot in {repo_root}")
    return snapshot


def model_is_english_only(model_dir: str | os.PathLike[str], model_name: str | None = None) -> bool:
    """Return True when the selected CTranslate2 model is an English-only (.en)."""

    for raw in (str(model_dir or ""), str(model_name or "")):
        text = raw.replace("\\", "/").lower()
        if ENGLISH_ONLY_RE.search(text):
            return True
    return False


def resolve_prompt(
    *,
    audio: str,
    model_dir: str | None = None,
    model: str | None = None,
    hf_hub: str | None = None,
    language: str | None = None,
    device: str | None = None,
    compute_type: str | None = None,
    beam_size: int | None = None,
) -> dict[str, Any]:
    audio_path = Path(str(audio or "").strip())
    if not str(audio or "").strip():
        raise BridgeError("whisper_faster requires --audio <path>")
    if not audio_path.is_file():
        raise BridgeError(f"audio file not found: {audio_path}")
    model_path = resolve_model_dir(model_dir=model_dir, model=model, hf_hub=hf_hub)
    name_hint = (model or "").strip()
    if not name_hint and not (model_dir or "").strip() and not _env("TELA_WHISPER_MODEL_DIR"):
        name_hint = _env("TELA_WHISPER_MODEL") or ""
    english_only = model_is_english_only(model_path, name_hint)
    resolved_language = language_code(
        language if language is not None else _env("TELA_WHISPER_LANGUAGE")
    )
    if english_only and resolved_language and resolved_language != "en":
        label = (
            (model or "").strip()
            or _env("TELA_WHISPER_MODEL")
            or model_path.name
        )
        raise BridgeError(
            f"model {label!r} is English-only but language "
            f"{resolved_language!r} was requested; use a multilingual model "
            "(e.g. --model medium) or omit --language"
        )
    resolved_device = (device or "").strip() or _env("TELA_WHISPER_DEVICE") or DEFAULT_DEVICE
    resolved_device = resolved_device.lower()
    if resolved_device not in ("cpu", "cuda", "auto"):
        raise BridgeError(f"unsupported device {resolved_device!r} (cpu/cuda/auto)")
    resolved_compute = (compute_type or "").strip() or _env("TELA_WHISPER_COMPUTE_TYPE")
    if not resolved_compute:
        resolved_compute = "float16" if resolved_device == "cuda" else "int8"
    if beam_size is None:
        beam_size = _env_int_checked("TELA_WHISPER_BEAM_SIZE", DEFAULT_BEAM_SIZE)
    if int(beam_size) <= 0:
        raise BridgeError("beam size must be positive")
    return {
        "audio": str(audio_path),
        "model_dir": str(model_path),
        "language": resolved_language,
        "english_only": english_only,
        "device": resolved_device,
        "compute_type": resolved_compute,
        "beam_size": int(beam_size),
    }


def _segment_dict(segment: Any) -> dict[str, Any] | None:
    text = str(getattr(segment, "text", None) or "").strip()
    if not text:
        return None
    start = getattr(segment, "start", None)
    end = getattr(segment, "end", None)
    try:
        start_f = max(0.0, float(start))
        end_f = float(end)
    except (TypeError, ValueError):
        return None
    if end_f <= start_f:
        end_f = start_f + 0.01
    item: dict[str, Any] = {
        "start": round(start_f, 3),
        "end": round(end_f, 3),
        "text": text,
    }
    avg_logprob = getattr(segment, "avg_logprob", None)
    if isinstance(avg_logprob, (int, float)):
        item["avg_logprob"] = round(float(avg_logprob), 4)
    return item


def transcribe(prompt: Mapping[str, Any]) -> dict[str, Any]:
    """Run faster-whisper on the audio and return the JSON payload."""

    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]
    except Exception as exc:
        raise TranscribeError(
            f"faster-whisper is not importable: {type(exc).__name__}: {exc}"
        ) from exc
    started = time.monotonic()
    try:
        model = WhisperModel(
            str(prompt["model_dir"]),
            device=str(prompt["device"]),
            compute_type=str(prompt["compute_type"]),
        )
        segments_iter, info = model.transcribe(
            str(prompt["audio"]),
            language=prompt.get("language"),
            beam_size=int(prompt["beam_size"]),
            word_timestamps=False,
        )
        segments = [
            item
            for item in (_segment_dict(segment) for segment in segments_iter)
            if item is not None
        ]
    except BridgeError:
        raise
    except Exception as exc:
        raise TranscribeError(
            f"faster-whisper transcription failed: {type(exc).__name__}: {exc}"
        ) from exc
    duration = getattr(info, "duration", None)
    if not isinstance(duration, (int, float)):
        duration = None
    detected = getattr(info, "language", None) or prompt.get("language")
    return {
        "provider": "faster-whisper",
        "model_dir": str(prompt["model_dir"]),
        "language": detected,
        "duration_sec": round(float(duration), 3) if duration is not None else None,
        "segments": segments,
        "elapsed_sec": round(time.monotonic() - started, 3),
    }


def _srt_timestamp(seconds: float) -> str:
    total_ms = round(max(0.0, float(seconds)) * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def write_output(
    out_dir: str | None,
    audio: str,
    payload: Mapping[str, Any],
    *,
    output_format: str = "json",
) -> Path | None:
    fmt = str(output_format or "json").strip().lower()
    if fmt not in ("json", "srt", "txt"):
        raise BridgeError(f"unsupported output format {output_format!r} (json/srt/txt)")
    if not out_dir or not str(out_dir).strip():
        return None
    target_dir = Path(out_dir)
    target = target_dir / f"{Path(audio).stem}.{fmt}"
    segments = [item for item in payload.get("segments") or [] if isinstance(item, Mapping)]
    if fmt == "json":
        content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif fmt == "srt":
        blocks = []
        for index, item in enumerate(segments, start=1):
            text = item.get("text") or ""
            blocks.append(
                f"{index}\n"
                f"{_srt_timestamp(float(item.get('start') or 0.0))} --> "
                f"{_srt_timestamp(float(item.get('end') or 0.0))}\n"
                f"{text}\n"
            )
        content = "\n".join(blocks)
    else:
        content = "\n".join(str(item.get("text") or "") for item in segments) + "\n"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf8")
    except OSError as exc:
        raise OutputError(f"could not write {target}: {exc}") from exc
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline faster-whisper bridge for Tela TELA_WHISPER_CMD"
    )
    parser.add_argument("audio_positional", nargs="?", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--audio", default=None, help="Audio file to transcribe")
    parser.add_argument("--model", default=None, help="Model name (small.en/medium) or directory")
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--hf-hub", default=None)
    parser.add_argument("--language", default=None)
    parser.add_argument(
        "-o",
        "--out-dir",
        "--output_dir",
        "--output-dir",
        dest="out_dir",
        default=None,
        help="Directory for optional <stem>.json/.srt/.txt output",
    )
    parser.add_argument(
        "--output-format",
        "--output_format",
        dest="output_format",
        default="json",
        help="json (default), srt or txt; stdout is always segments JSON",
    )
    parser.add_argument("--device", default=None)
    parser.add_argument("--compute-type", default=None)
    parser.add_argument("--beam-size", type=int, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        audio = args.audio or args.audio_positional
        prompt = resolve_prompt(
            audio=audio,
            model_dir=args.model_dir,
            model=args.model,
            hf_hub=args.hf_hub,
            language=args.language,
            device=args.device,
            compute_type=args.compute_type,
            beam_size=args.beam_size,
        )
        payload = transcribe(prompt)
        write_output(
            args.out_dir,
            prompt["audio"],
            payload,
            output_format=args.output_format,
        )
    except BridgeError as exc:
        print(f"whisper_faster error: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("whisper_faster cancelled", file=sys.stderr)
        return EXIT_TRANSCRIBE_ERROR
    except Exception as exc:  # pragma: no cover - defensive top-level handler
        print(f"whisper_faster failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_TRANSCRIBE_ERROR
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return EXIT_OK


__all__ = [
    "DEFAULT_HF_HUB",
    "DEFAULT_MODEL",
    "BridgeError",
    "OutputError",
    "TranscribeError",
    "build_parser",
    "language_code",
    "main",
    "resolve_model_dir",
    "resolve_prompt",
    "transcribe",
    "write_output",
]


if __name__ == "__main__":
    raise SystemExit(main())
