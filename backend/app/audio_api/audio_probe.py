"""Small audio payload helpers: format sniffing and WAV duration parsing.

Real adapters must never invent a duration.  WAV files are parsed directly
(no subprocess); other containers can be probed with an explicitly configured
``ffprobe`` or must provide ``duration_sec`` in their JSON response/sidecar.
"""

from __future__ import annotations

import math
import os
import shutil
import struct
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..jobs.subprocess_runner import run_process
from .errors import AdapterBadOutput, AdapterOutputTooLarge

FORMAT_EXTENSIONS = {
    "wav": ".wav",
    "mp3": ".mp3",
    "ogg": ".ogg",
    "flac": ".flac",
    "m4a": ".m4a",
    "webm": ".webm",
    "bin": ".bin",
}


def sniff_audio_format(data: bytes, content_type: str | None = None) -> str:
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "wav"
    if data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "mp3"
    if data.startswith(b"OggS"):
        return "ogg"
    if data.startswith(b"fLaC"):
        return "flac"
    if data[4:8] == b"ftyp":
        return "m4a"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    mapping = {
        "audio/wav": "wav",
        "audio/x-wav": "wav",
        "audio/wave": "wav",
        "audio/mpeg": "mp3",
        "audio/mp3": "mp3",
        "audio/ogg": "ogg",
        "audio/flac": "flac",
        "audio/mp4": "m4a",
        "audio/webm": "webm",
    }
    return mapping.get(kind, "bin")


def encode_wav_header(*, sample_rate: int = 8000, channels: int = 1, data_size: int = 0) -> bytes:
    """Build a minimal canonical 16-bit PCM WAV header (useful for fixtures)."""

    bits = 16
    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    data_size = max(0, int(data_size))
    return (
        b"RIFF"
        + struct.pack("<I", 36 + data_size)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, channels, sample_rate, byte_rate, block_align, bits)
        + b"data"
        + struct.pack("<I", data_size)
    )


def parse_wav_duration(data: bytes) -> float | None:
    """Return exact WAV duration in seconds, or ``None`` when not a valid WAV."""

    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    offset = 12
    byte_rate: int | None = None
    sample_rate: int | None = None
    channels: int | None = None
    bits: int | None = None
    data_size: int | None = None
    available = len(data)
    while offset + 8 <= available:
        chunk_id = data[offset : offset + 4]
        (size,) = struct.unpack("<I", data[offset + 4 : offset + 8])
        body = offset + 8
        if chunk_id == b"fmt ":
            if size < 16 or body + 16 > available:
                return None
            _format, channels, sample_rate, byte_rate, _align, bits = struct.unpack(
                "<HHIIHH", data[body : body + 16]
            )
        elif chunk_id == b"data":
            data_size = size
            # Streaming writers sometimes leave 0 / 0xFFFFFFFF; use actual bytes.
            if data_size == 0 or data_size == 0xFFFFFFFF or body + data_size > available:
                data_size = max(0, available - body)
            if byte_rate is None and sample_rate and channels and bits:
                byte_rate = sample_rate * channels * max(1, bits // 8)
            if byte_rate and byte_rate > 0:
                duration = data_size / float(byte_rate)
                if math.isfinite(duration) and duration >= 0:
                    return round(duration, 6)
            return None
        next_offset = body + size + (size & 1)
        if next_offset <= offset:
            return None
        offset = next_offset
    return None


def validate_audio_bytes(
    data: bytes,
    *,
    max_bytes: int,
    content_type: str | None = None,
) -> tuple[str, float | None]:
    """Validate non-empty/size/format; return ``(format, wav_duration)``."""

    if not data:
        raise AdapterBadOutput(detail="adapter returned empty audio payload")
    if len(data) > max_bytes:
        raise AdapterOutputTooLarge(
            detail=f"audio payload {len(data)} bytes exceeds limit {max_bytes}"
        )
    fmt = sniff_audio_format(data, content_type)
    if fmt == "bin":
        raise AdapterBadOutput(
            detail="audio payload is not a recognized wav/mp3/ogg/flac/m4a/webm file"
        )
    duration = parse_wav_duration(data) if fmt == "wav" else None
    if fmt == "wav" and (duration is None or duration <= 0):
        raise AdapterBadOutput(detail="wav payload is invalid or has zero duration")
    return fmt, duration


def extension_for_format(fmt: str, default: str = ".bin") -> str:
    return FORMAT_EXTENSIONS.get(fmt, default)


def find_ffprobe(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit if Path(explicit).is_file() else None
    env_value = os.getenv("TELA_FFPROBE")
    if env_value and Path(env_value).is_file():
        return env_value
    found = shutil.which("ffprobe")
    if found:
        return found
    tools_root = Path(
        os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio"))
    ) / "tools"
    for candidate in (
        tools_root / "ffmpeg" / "bin" / "ffprobe.exe",
        tools_root / "ffmpeg" / "ffprobe.exe",
        tools_root / "ffprobe.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def ffprobe_duration(
    path: str | os.PathLike[str],
    *,
    ffprobe: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 30.0,
) -> float | None:
    """Probe duration with ffprobe when available; never raises."""

    binary = find_ffprobe(ffprobe)
    if not binary:
        return None
    try:
        result = run_process(
            [
                binary,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                os.fspath(path),
            ],
            env=dict(env or {}),
            inherit_env=env is None,
            timeout=max(1.0, float(timeout)),
        )
    except Exception:
        return None
    if not result.ok:
        return None
    try:
        value = float(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return round(value, 6)


def extract_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


__all__ = [
    "FORMAT_EXTENSIONS",
    "encode_wav_header",
    "extension_for_format",
    "extract_number",
    "ffprobe_duration",
    "find_ffprobe",
    "parse_wav_duration",
    "sniff_audio_format",
    "validate_audio_bytes",
]
