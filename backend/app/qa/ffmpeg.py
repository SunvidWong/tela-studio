"""Thin, dependency-free ffmpeg / ffprobe wrappers for video QA.

Only the Python standard library is used (``subprocess`` with argv lists, never
``shell=True``).  Every helper returns structured errors instead of raising so
optional filters or tools can degrade to WARN/SKIP in the pipeline.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config

_NUM = r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"
_SCDET_RE = re.compile(rf"lavfi\.scd\.score:\s*({_NUM}).*?lavfi\.scd\.time:\s*({_NUM})")
_BLACK_RE = re.compile(rf"black_start:({_NUM})\s+black_end:({_NUM})\s+black_duration:({_NUM})")
_FREEZE_START_RE = re.compile(rf"freeze_start:\s*({_NUM})")
_FREEZE_END_RE = re.compile(rf"freeze_end:\s*({_NUM})")
_FREEZE_DURATION_RE = re.compile(rf"freeze_duration:\s*({_NUM})")
_SILENCE_TOKEN_RE = re.compile(rf"silence_(start|end):\s*({_NUM})")
_VMAF_RE = re.compile(rf"VMAF score:\s*({_NUM})")
_PSNR_RE = re.compile(rf"average:\s*({_NUM}|inf|-inf)")
_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)
_LUFS_RE = re.compile(rf"Integrated loudness:\s*\n\s*I:\s*({_NUM})\s+LUFS")
_LRA_RE = re.compile(rf"Loudness range:\s*\n\s*LRA:\s*({_NUM})\s+LU")
_TP_RE = re.compile(rf"True peak:\s*\n\s*Peak:\s*({_NUM})\s+dBFS")

_UNAVAILABLE_PREFIX = "unavailable: "
_FAILED_PREFIX = "failed: "


def error_kind(error: str | None) -> str | None:
    """Classify a tool error as ``unavailable`` (missing filter/tool) or ``failed``."""

    if not error:
        return None
    if error.startswith(_UNAVAILABLE_PREFIX):
        return "unavailable"
    return "failed"


def error_message(error: str | None) -> str:
    """Strip the internal kind prefix for display."""

    if not error:
        return ""
    for prefix in (_UNAVAILABLE_PREFIX, _FAILED_PREFIX):
        if error.startswith(prefix):
            return error[len(prefix) :]
    return error


def _missing_filter_error(result: ToolResult) -> bool:
    text = (result.stderr or result.stdout or "").lower()
    return any(
        marker in text
        for marker in (
            "no such filter",
            "unknown filter",
            "filter not found",
            "option not found",
        )
    )


def process_failure(result: ToolResult, label: str, *, partial_count: int = 0) -> str:
    if _missing_filter_error(result):
        detail = result.tail() or result.error or f"{label} unavailable"
        return f"{_UNAVAILABLE_PREFIX}{label} filter unavailable: {detail}"
    if result.timed_out:
        reason = result.error or "timed out"
    elif result.returncode is not None:
        reason = f"exit code {result.returncode}"
    else:
        reason = result.error or "could not start"
    partial = f" (discarded {partial_count} partial result(s))" if partial_count else ""
    detail = result.tail(500)
    return f"{_FAILED_PREFIX}{label} failed: {reason}{partial}" + (f": {detail}" if detail else "")


def _merge_errors(errors: list[str]) -> str | None:
    if not errors:
        return None
    failed = [item for item in errors if error_kind(item) == "failed"]
    ordered = failed + [item for item in errors if error_kind(item) != "failed"]
    prefix = _FAILED_PREFIX if failed else _UNAVAILABLE_PREFIX
    return prefix + "; ".join(error_message(item) for item in ordered)


def _resolve_binary(value: str | None, default_name: str) -> str | None:
    if value:
        if Path(value).is_file():
            return value
        return shutil.which(value)
    return shutil.which(default_name)


def _effective_timeout(tooling: Tooling, timeout: float | None, *, floor: float = 0.0) -> float:
    if timeout is not None:
        return float(timeout)
    return max(float(tooling.timeout_sec), float(floor))


class Tooling:
    """Locates ffmpeg/ffprobe and runs argv commands with a timeout."""

    def __init__(
        self,
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
        *,
        timeout_sec: float = config.DEFAULT_TIMEOUT_SEC,
    ):
        self.ffmpeg = _resolve_binary(ffmpeg or os.environ.get(config.FFMPEG_ENV), "ffmpeg")
        self.ffprobe = _resolve_binary(ffprobe or os.environ.get(config.FFPROBE_ENV), "ffprobe")
        self.timeout_sec = timeout_sec
        self._filters_cache: dict[str, bool] = {}

    @property
    def ffmpeg_available(self) -> bool:
        return bool(self.ffmpeg)

    @property
    def ffprobe_available(self) -> bool:
        return bool(self.ffprobe)

    def run(self, argv: list[str], *, timeout: float | None = None) -> ToolResult:
        return _run_command(argv, timeout if timeout is not None else self.timeout_sec)


@dataclass
class ToolResult:
    ok: bool
    command: tuple[str, ...]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    stdout_bytes: bytes = b""
    timed_out: bool = False
    error: str | None = None

    def tail(self, limit: int = 1200) -> str:
        text = (self.error or self.stderr or self.stdout).strip()
        return text[-limit:]


def _run_command(argv: list[str], timeout: float) -> ToolResult:
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=False,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or b""
        stderr = exc.stderr or b""
        return ToolResult(
            ok=False,
            command=tuple(argv),
            returncode=None,
            stdout=stdout.decode("utf-8", "replace") if isinstance(stdout, bytes) else str(stdout),
            stderr=stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else str(stderr),
            stdout_bytes=stdout if isinstance(stdout, bytes) else b"",
            timed_out=True,
            error=f"command timed out after {timeout:.0f}s",
        )
    except OSError as exc:
        return ToolResult(
            ok=False,
            command=tuple(argv),
            returncode=None,
            error=f"{argv[0]}: {exc}",
        )
    stdout_bytes = completed.stdout or b""
    stderr_bytes = completed.stderr or b""
    return ToolResult(
        ok=completed.returncode == 0,
        command=tuple(argv),
        returncode=completed.returncode,
        stdout=stdout_bytes.decode("utf-8", "replace"),
        stderr=stderr_bytes.decode("utf-8", "replace"),
        stdout_bytes=stdout_bytes,
        error=None if completed.returncode == 0 else f"exit code {completed.returncode}",
    )


# ---------------------------------------------------------------------------
# Probing
# ---------------------------------------------------------------------------


@dataclass
class MediaStreamInfo:
    index: int
    codec_type: str
    codec_name: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    avg_frame_rate: str | None = None
    r_frame_rate: str | None = None
    pix_fmt: str | None = None
    duration_sec: float | None = None
    nb_frames: int | None = None
    sample_rate: int | None = None
    channels: int | None = None
    channel_layout: str | None = None
    bit_rate: int | None = None
    language: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "codec_type": self.codec_type,
            "codec_name": self.codec_name,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "pix_fmt": self.pix_fmt,
            "duration_sec": self.duration_sec,
            "nb_frames": self.nb_frames,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "channel_layout": self.channel_layout,
            "bit_rate": self.bit_rate,
            "language": self.language,
        }


@dataclass
class MediaInfo:
    path: str
    ok: bool
    error: str | None = None
    format_name: str | None = None
    container_names: tuple[str, ...] = ()
    duration_sec: float | None = None
    size_bytes: int | None = None
    bit_rate: int | None = None
    format_long_name: str | None = None
    major_brand: str | None = None
    compatible_brands: str | None = None
    ebml_doc_type: str | None = None
    video: MediaStreamInfo | None = None
    audio: MediaStreamInfo | None = None
    subtitle_streams: tuple[MediaStreamInfo, ...] = ()
    stream_count: int = 0
    tags: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "ok": self.ok,
            "error": self.error,
            "format_name": self.format_name,
            "container_names": list(self.container_names),
            "duration_sec": self.duration_sec,
            "size_bytes": self.size_bytes,
            "bit_rate": self.bit_rate,
            "format_long_name": self.format_long_name,
            "major_brand": self.major_brand,
            "compatible_brands": self.compatible_brands,
            "ebml_doc_type": self.ebml_doc_type,
            "video": self.video.to_dict() if self.video else None,
            "audio": self.audio.to_dict() if self.audio else None,
            "subtitle_streams": [stream.to_dict() for stream in self.subtitle_streams],
            "stream_count": self.stream_count,
            "tags": dict(self.tags),
        }


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _positive_float(value: Any) -> float | None:
    number = _to_float(value)
    return number if number is not None and number > 0 else None


def _to_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _parse_rate(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in ("N/A", "0/0"):
        return None
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            denominator = float(den)
            if denominator == 0:
                return None
            return float(num) / denominator
        rate = float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return rate if math.isfinite(rate) and rate > 0 else None


def _stream_info(raw: dict[str, Any]) -> MediaStreamInfo:
    tags = raw.get("tags") or {}
    return MediaStreamInfo(
        index=int(raw.get("index", 0) or 0),
        codec_type=str(raw.get("codec_type") or "unknown"),
        codec_name=raw.get("codec_name"),
        width=_to_int(raw.get("width")),
        height=_to_int(raw.get("height")),
        fps=_parse_rate(raw.get("avg_frame_rate")) or _parse_rate(raw.get("r_frame_rate")),
        avg_frame_rate=raw.get("avg_frame_rate"),
        r_frame_rate=raw.get("r_frame_rate"),
        pix_fmt=raw.get("pix_fmt"),
        duration_sec=_positive_float(raw.get("duration")),
        nb_frames=_to_int(raw.get("nb_frames")),
        sample_rate=_to_int(raw.get("sample_rate")),
        channels=_to_int(raw.get("channels")),
        channel_layout=raw.get("channel_layout"),
        bit_rate=_to_int(raw.get("bit_rate")),
        language=tags.get("language") if isinstance(tags, dict) else None,
    )


def probe_media(tooling: Tooling, path: str, *, timeout: float | None = None) -> MediaInfo:
    if not tooling.ffprobe_available:
        return MediaInfo(path=path, ok=False, error="ffprobe not found (set TELA_FFPROBE or install ffmpeg)")
    cmd = [
        str(tooling.ffprobe),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        path,
    ]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    if not result.ok:
        message = result.tail() or result.error or "ffprobe failed"
        return MediaInfo(path=path, ok=False, error=message)
    try:
        payload = json.loads(result.stdout)
    except ValueError as exc:
        return MediaInfo(path=path, ok=False, error=f"invalid ffprobe JSON: {exc}")
    fmt = payload.get("format") or {}
    streams = [_stream_info(raw) for raw in payload.get("streams") or [] if isinstance(raw, dict)]
    video = next((stream for stream in streams if stream.codec_type == "video"), None)
    audio = next((stream for stream in streams if stream.codec_type == "audio"), None)
    subtitles = tuple(stream for stream in streams if stream.codec_type == "subtitle")
    format_name = fmt.get("format_name")
    container_names = tuple(part for part in str(format_name or "").split(",") if part)
    duration = _positive_float(fmt.get("duration"))
    if duration is None:
        candidates = [s.duration_sec for s in streams if s.duration_sec is not None]
        if candidates:
            duration = max(candidates)
    fmt_tags = fmt.get("tags") if isinstance(fmt.get("tags"), dict) else {}
    header = _sniff_container_header(path)
    major_brand = (
        str(fmt_tags.get("major_brand") or fmt_tags.get("MAJOR_BRAND") or "").strip().lower()
        or header.get("ftyp_brand")
    )
    compatible_brands = (
        str(fmt_tags.get("compatible_brands") or fmt_tags.get("COMPATIBLE_BRANDS") or "").strip()
        or None
    )
    return MediaInfo(
        path=path,
        ok=True,
        format_name=format_name,
        container_names=container_names,
        duration_sec=duration,
        size_bytes=_to_int(fmt.get("size")),
        bit_rate=_to_int(fmt.get("bit_rate")),
        format_long_name=fmt.get("format_long_name"),
        major_brand=major_brand,
        compatible_brands=compatible_brands,
        ebml_doc_type=header.get("ebml_doc_type"),
        video=video,
        audio=audio,
        subtitle_streams=subtitles,
        stream_count=len(streams),
        tags={k: v for k, v in fmt.items() if k in ("format_long_name", "nb_streams", "tags")},
    )


def _sniff_container_header(path: str) -> dict[str, str | None]:
    """Read the first bytes to resolve ISO-BMFF brand and EBML DocType."""

    result: dict[str, str | None] = {"ftyp_brand": None, "ebml_doc_type": None}
    try:
        with Path(path).open("rb") as handle:
            head = handle.read(64)
    except OSError:
        return result
    if head.startswith(b"\x1aE\xdf\xa3"):
        index = head.find(b"\x42\x82")
        if index >= 0 and index + 3 < len(head):
            size_byte = head[index + 2]
            if size_byte & 0x80:
                length = size_byte & 0x7F
                payload = head[index + 3 : index + 3 + length]
                doc = payload.decode("ascii", "ignore").strip().lower()
                if doc in ("webm", "matroska"):
                    result["ebml_doc_type"] = doc
        return result
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12].decode("ascii", "ignore").strip().lower()
        if brand:
            result["ftyp_brand"] = brand
    return result


# ---------------------------------------------------------------------------
# Frame timestamps / timing
# ---------------------------------------------------------------------------


def frame_times(
    tooling: Tooling,
    path: str,
    *,
    stream_index: int | None = None,
    timeout: float | None = None,
) -> tuple[list[float], str | None]:
    """Return decoded video frame timestamps (seconds) or a structured error."""

    if not tooling.ffprobe_available:
        return [], f"{_UNAVAILABLE_PREFIX}ffprobe not found"

    def _parse_times(text: str) -> list[float]:
        parsed: list[float] = []
        for line in text.splitlines():
            token = line.strip().strip(",")
            if not token or token.upper() == "N/A":
                continue
            try:
                value = float(token)
            except ValueError:
                continue
            if math.isfinite(value):
                parsed.append(value)
        return parsed

    for field_name in ("best_effort_timestamp_time", "pts_time"):
        cmd = [
            str(tooling.ffprobe),
            "-v",
            "error",
            "-select_streams",
            str(stream_index) if stream_index is not None else "v:0",
            "-show_entries",
            f"frame={field_name}",
            "-of",
            "csv=p=0",
            path,
        ]
        result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
        if not result.ok:
            partial_count = len(_parse_times(result.stdout))
            return [], process_failure(result, "ffprobe frame query", partial_count=partial_count)
        times = _parse_times(result.stdout)
        if times:
            return times, None
    return [], None


def count_video_frames(
    tooling: Tooling,
    path: str,
    *,
    stream_index: int | None = None,
    timeout: float | None = None,
) -> tuple[int | None, str | None]:
    """Count decoded frames even when the container has no frame timestamps."""

    if not tooling.ffprobe_available:
        return None, f"{_UNAVAILABLE_PREFIX}ffprobe not found"
    cmd = [
        str(tooling.ffprobe),
        "-v",
        "error",
        "-select_streams",
        str(stream_index) if stream_index is not None else "v:0",
        "-count_frames",
        "-show_entries",
        "stream=nb_read_frames",
        "-of",
        "csv=p=0",
        path,
    ]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    if not result.ok:
        return None, process_failure(result, "ffprobe frame count query")
    count: int | None = None
    for line in result.stdout.splitlines():
        token = line.strip().strip(",")
        if not token:
            continue
        try:
            count = int(token)
        except ValueError:
            continue
    return count, None


# ---------------------------------------------------------------------------
# Video filters: black / freeze / scene cuts
# ---------------------------------------------------------------------------


def _ffmpeg_base(tooling: Tooling) -> list[str]:
    return [str(tooling.ffmpeg), "-hide_banner", "-nostdin"]


def detect_black(
    tooling: Tooling,
    path: str,
    *,
    min_duration_sec: float,
    pixel_threshold: float,
    video_stream_index: int | None = None,
    duration_sec: float | None = None,
    timeout: float | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    if not tooling.ffmpeg_available:
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg not found"
    if not supports_filter(tooling, "blackdetect"):
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg blackdetect filter unavailable"
    vf = f"blackdetect=d={min_duration_sec:.3f}:pix_th={pixel_threshold:.3f}"
    cmd = [*_ffmpeg_base(tooling), "-i", path]
    if video_stream_index is not None:
        cmd += ["-map", f"0:{int(video_stream_index)}"]
    cmd += ["-vf", vf, "-an", "-f", "null", "-"]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    segments: list[dict[str, Any]] = []
    for match in _BLACK_RE.finditer(result.stderr):
        start = float(match.group(1))
        end = float(match.group(2))
        duration = float(match.group(3))
        segments.append({"start_sec": start, "end_sec": end, "duration_sec": duration})
    if not result.ok:
        return [], process_failure(result, "blackdetect", partial_count=len(segments))
    return sorted(segments, key=lambda item: item["start_sec"]), None


def detect_freeze(
    tooling: Tooling,
    path: str,
    *,
    min_duration_sec: float,
    noise: float,
    video_stream_index: int | None = None,
    duration_sec: float | None = None,
    timeout: float | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    if not tooling.ffmpeg_available:
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg not found"
    if not supports_filter(tooling, "freezedetect"):
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg freezedetect filter unavailable"
    vf = f"freezedetect=n={noise:.4f}:d={min_duration_sec:.3f}"
    cmd = [*_ffmpeg_base(tooling), "-i", path]
    if video_stream_index is not None:
        cmd += ["-map", f"0:{int(video_stream_index)}"]
    cmd += ["-vf", vf, "-an", "-f", "null", "-"]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    segments, _ = _parse_freeze(result.stderr, duration_sec)
    if not result.ok:
        return [], process_failure(result, "freezedetect", partial_count=len(segments))
    return segments, None


def _parse_freeze(text: str, duration_sec: float | None) -> tuple[list[dict[str, Any]], float | None]:
    segments: list[dict[str, Any]] = []
    pending_start: float | None = None
    for line in text.splitlines():
        start_match = _FREEZE_START_RE.search(line)
        if start_match:
            if pending_start is not None:
                segments.append(_freeze_segment(pending_start, duration_sec))
            pending_start = float(start_match.group(1))
            continue
        end_match = _FREEZE_END_RE.search(line)
        if end_match and pending_start is not None:
            end = float(end_match.group(1))
            segments.append(_freeze_segment(pending_start, end))
            pending_start = None
    if pending_start is not None:
        segments.append(_freeze_segment(pending_start, duration_sec))
    return sorted(segments, key=lambda item: item["start_sec"]), pending_start


def _freeze_segment(start: float, end: float | None) -> dict[str, Any]:
    resolved_end = end if end is not None else start
    return {
        "start_sec": start,
        "end_sec": resolved_end,
        "duration_sec": max(0.0, resolved_end - start),
    }


def detect_cuts_scdet(
    tooling: Tooling,
    path: str,
    *,
    threshold: float,
    video_stream_index: int | None = None,
    timeout: float | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    if not tooling.ffmpeg_available:
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg not found"
    if not supports_filter(tooling, "scdet"):
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg scdet filter unavailable"
    vf = f"scdet=threshold={threshold:.3f}"
    cmd = [*_ffmpeg_base(tooling), "-i", path]
    if video_stream_index is not None:
        cmd += ["-map", f"0:{int(video_stream_index)}"]
    cmd += ["-vf", vf, "-an", "-f", "null", "-"]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    cuts: list[dict[str, Any]] = []
    for match in _SCDET_RE.finditer(result.stderr):
        cuts.append(
            {
                "time_sec": float(match.group(2)),
                "score": float(match.group(1)),
                "source": "ffmpeg_scdet",
            }
        )
    if not result.ok:
        return [], process_failure(result, "scdet", partial_count=len(cuts))
    return sorted(cuts, key=lambda item: item["time_sec"]), None


def extract_gray_frames(
    tooling: Tooling,
    path: str,
    *,
    start_frame: int,
    end_frame: int,
    width: int = 64,
    height: int = 36,
    video_stream_index: int | None = None,
    timeout: float | None = None,
) -> tuple[list[bytes], str | None]:
    """Decode an inclusive/exclusive frame window as tiny grayscale raw frames.

    Used to confirm near-threshold cut candidates with a frame-to-frame visual
    change metric (SSIM drop / frame difference) without shipping a heavyweight
    image dependency.
    """

    if not tooling.ffmpeg_available:
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg not found"
    start = max(0, int(start_frame))
    end = max(start + 1, int(end_frame))
    vf = (
        f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,"
        f"scale={int(width)}:{int(height)}:flags=area,format=gray"
    )
    cmd = [*_ffmpeg_base(tooling), "-i", path]
    if video_stream_index is not None:
        cmd += ["-map", f"0:{int(video_stream_index)}"]
    cmd += ["-vf", vf, "-an", "-f", "rawvideo", "-"]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    frame_size = int(width) * int(height)
    raw = result.stdout_bytes or b""
    frames = [raw[index : index + frame_size] for index in range(0, len(raw) - frame_size + 1, frame_size)]
    if not result.ok:
        return [], process_failure(result, "frame confirmation", partial_count=len(frames))
    return frames, None


# ---------------------------------------------------------------------------
# Audio: silence / loudness
# ---------------------------------------------------------------------------


def _parse_silence(text: str, duration_sec: float | None) -> list[dict[str, Any]]:
    events = _SILENCE_TOKEN_RE.findall(text)
    segments: list[dict[str, Any]] = []
    pending_start: float | None = None
    for kind, raw in events:
        value = float(raw)
        if kind == "start":
            pending_start = max(0.0, value)
        elif pending_start is not None:
            end = max(pending_start, value)
            segments.append(
                {
                    "start_sec": pending_start,
                    "end_sec": end,
                    "duration_sec": end - pending_start,
                }
            )
            pending_start = None
    if pending_start is not None and duration_sec is not None and duration_sec > pending_start:
        segments.append(
            {
                "start_sec": pending_start,
                "end_sec": duration_sec,
                "duration_sec": duration_sec - pending_start,
            }
        )
    return sorted(segments, key=lambda item: item["start_sec"])


def detect_silence(
    tooling: Tooling,
    path: str,
    *,
    noise_db: float,
    min_duration_sec: float,
    start_sec: float | None = None,
    end_sec: float | None = None,
    duration_sec: float | None = None,
    audio_stream_index: int | None = None,
    timeout: float | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    if not tooling.ffmpeg_available:
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg not found"
    if not supports_filter(tooling, "silencedetect"):
        return [], f"{_UNAVAILABLE_PREFIX}ffmpeg silencedetect filter unavailable"
    offset = max(0.0, float(start_sec)) if start_sec is not None else 0.0
    if start_sec is None:
        local_duration = duration_sec
    elif end_sec is not None:
        local_duration = max(0.0, float(end_sec) - offset)
    elif duration_sec is not None:
        local_duration = max(0.0, float(duration_sec) - offset)
    else:
        local_duration = None
    filter_parts: list[str] = []
    if start_sec is not None or end_sec is not None:
        trim_start = max(0.0, float(start_sec or 0.0))
        trim_end = float(end_sec) if end_sec is not None else 1e9
        filter_parts.append(f"atrim=start={trim_start:.6f}:end={trim_end:.6f},asetpts=PTS-STARTPTS")
    filter_parts.append(f"silencedetect=noise={noise_db:.1f}dB:d={min_duration_sec:.4f}")
    cmd = [*_ffmpeg_base(tooling), "-i", path]
    if audio_stream_index is not None:
        cmd += ["-map", f"0:{int(audio_stream_index)}"]
    cmd += ["-vn", "-af", ",".join(filter_parts), "-f", "null", "-"]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    segments = _parse_silence(result.stderr, local_duration)
    if start_sec is not None:
        # Silence filter timestamps are relative to the trimmed window.
        for segment in segments:
            segment["start_sec"] = segment["start_sec"] + offset
            segment["end_sec"] = segment["end_sec"] + offset
    if not result.ok:
        return [], process_failure(result, "silencedetect", partial_count=len(segments))
    return segments, None


def measure_loudness(
    tooling: Tooling,
    path: str,
    *,
    audio_stream_index: int | None = None,
    timeout: float | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Measure integrated LUFS, LRA and true peak (EBU R128)."""

    if not tooling.ffmpeg_available:
        return None, f"{_UNAVAILABLE_PREFIX}ffmpeg not found"
    errors: list[str] = []
    data: dict[str, Any] = {
        "integrated_lufs": None,
        "loudness_range_lu": None,
        "true_peak_db": None,
        "method": None,
    }
    if supports_filter(tooling, "ebur128"):
        cmd = [
            *_ffmpeg_base(tooling),
            "-i",
            path,
            *(["-map", f"0:{int(audio_stream_index)}"] if audio_stream_index is not None else []),
            "-vn",
            "-af",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ]
        result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
        if result.ok:
            text = result.stderr
            summary = text.rsplit("Summary:", 1)[-1] if "Summary:" in text else text
            i_match = _LUFS_RE.search(summary)
            lra_match = _LRA_RE.search(summary)
            tp_match = _TP_RE.search(summary)
            data.update(
                {
                    "integrated_lufs": float(i_match.group(1)) if i_match else None,
                    "loudness_range_lu": float(lra_match.group(1)) if lra_match else None,
                    "true_peak_db": float(tp_match.group(1)) if tp_match else None,
                    "method": "ebur128",
                }
            )
        else:
            partial = 1 if ("Summary:" in result.stderr or _LUFS_RE.search(result.stderr)) else 0
            errors.append(process_failure(result, "ebur128", partial_count=partial))
    else:
        errors.append(f"{_UNAVAILABLE_PREFIX}ffmpeg ebur128 filter unavailable")
    # Fallback: loudnorm JSON (older builds / slightly different ebur128 output).
    if supports_filter(tooling, "loudnorm"):
        fallback_cmd = [
            *_ffmpeg_base(tooling),
            "-i",
            path,
            *(["-map", f"0:{int(audio_stream_index)}"] if audio_stream_index is not None else []),
            "-vn",
            "-af",
            "loudnorm=print_format=json",
            "-f",
            "null",
            "-",
        ]
        fb = tooling.run(fallback_cmd, timeout=_effective_timeout(tooling, timeout))
        payload: dict[str, Any] | None = None
        if fb.ok:
            for match in _LOUDNORM_JSON_RE.finditer(fb.stderr):
                candidate = match.group(0)
                if "input_i" not in candidate:
                    continue
                try:
                    parsed = json.loads(candidate)
                except ValueError:
                    continue
                if isinstance(parsed, dict) and "input_i" in parsed:
                    payload = parsed
            if payload is None:
                errors.append(f"{_FAILED_PREFIX}loudnorm did not emit JSON metrics")
        else:
            partial = 1 if '"input_i"' in fb.stderr else 0
            errors.append(process_failure(fb, "loudnorm", partial_count=partial))
        if payload is not None:
            if data["integrated_lufs"] is None:
                data["integrated_lufs"] = _to_float(payload.get("input_i"))
            if data["true_peak_db"] is None:
                data["true_peak_db"] = _to_float(payload.get("input_tp"))
            if data["loudness_range_lu"] is None:
                data["loudness_range_lu"] = _to_float(payload.get("input_lra"))
            data["method"] = "ebur128+loudnorm" if data["method"] == "ebur128" else "loudnorm"
    else:
        errors.append(f"{_UNAVAILABLE_PREFIX}ffmpeg loudnorm filter unavailable")
    if data["integrated_lufs"] is not None and data["true_peak_db"] is not None:
        return data, None
    if data["integrated_lufs"] is None and data["true_peak_db"] is None:
        combined = _merge_errors(errors) or f"{_FAILED_PREFIX}loudness measurement failed"
        return None, combined
    # A partial metric is still returned with an explicit error so callers can
    # mark the missing side as failed instead of silently accepting it.
    return data, (_merge_errors(errors) if errors else None)


# ---------------------------------------------------------------------------
# Frames / subtitles extraction
# ---------------------------------------------------------------------------


def extract_jpeg(
    tooling: Tooling,
    video_path: str,
    time_sec: float,
    *,
    stream_index: int | None = None,
    width: int = config.THUMBNAIL_WIDTH,
    timeout: float | None = None,
) -> bytes | None:
    if not tooling.ffmpeg_available:
        return None
    cmd = [
        *_ffmpeg_base(tooling),
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, time_sec):.3f}",
        "-i",
        video_path,
        *(["-map", f"0:{int(stream_index)}"] if stream_index is not None else []),
        "-frames:v",
        "1",
        "-vf",
        f"scale={int(width)}:-2",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-",
    ]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    if not result.ok or not result.stdout_bytes:
        return None
    return result.stdout_bytes


def extract_subtitle_stream(
    tooling: Tooling, video_path: str, stream_index: int, *, timeout: float | None = None
) -> tuple[str | None, str | None]:
    if not tooling.ffmpeg_available:
        return None, "ffmpeg not found"
    cmd = [
        *_ffmpeg_base(tooling),
        "-loglevel",
        "error",
        "-i",
        video_path,
        "-map",
        f"0:{int(stream_index)}",
        "-c:s",
        "srt",
        "-f",
        "srt",
        "-",
    ]
    result = tooling.run(cmd, timeout=_effective_timeout(tooling, timeout))
    if not result.ok or not result.stdout.strip():
        return None, result.tail() or result.error or "subtitle extraction returned no data"
    return result.stdout, None


# ---------------------------------------------------------------------------
# Filter availability / baseline segment metrics
# ---------------------------------------------------------------------------


def supports_filter(tooling: Tooling, name: str) -> bool:
    if name in tooling._filters_cache:
        return tooling._filters_cache[name]
    if not tooling.ffmpeg_available:
        tooling._filters_cache[name] = False
        return False
    result = tooling.run(
        [str(tooling.ffmpeg), "-hide_banner", "-filters"],
        timeout=_effective_timeout(tooling, None),
    )
    available = result.ok and re.search(rf"(^|\s){re.escape(name)}(\s|$)", result.stdout) is not None
    tooling._filters_cache[name] = available
    return available


def segment_similarity_metrics(
    tooling: Tooling,
    current_path: str,
    reference_path: str,
    segments: list[dict[str, Any]],
    *,
    width: int | None = None,
    height: int | None = None,
    timeout: float | None = None,
) -> list[dict[str, Any]]:
    """Compute per-segment VMAF/PSNR of ``current_path`` against ``reference_path``."""

    vmaf_ok = supports_filter(tooling, "libvmaf")
    psnr_ok = supports_filter(tooling, "psnr")
    results: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        start = max(0.0, float(segment["start_sec"]))
        end = float(segment["end_sec"])
        entry: dict[str, Any] = {
            "index": int(segment.get("index", index)),
            "start_sec": start,
            "end_sec": end,
            "vmaf": None,
            "vmaf_error": None,
            "psnr_db": None,
            "psnr_infinite": False,
            "psnr_error": None,
        }
        if end <= start:
            entry["vmaf_error"] = entry["psnr_error"] = "empty segment"
            results.append(entry)
            continue
        for metric, available in (("vmaf", vmaf_ok), ("psnr", psnr_ok)):
            if not available:
                entry[f"{metric}_error"] = f"{_UNAVAILABLE_PREFIX}ffmpeg filter {metric} unavailable"
                continue
            scale = f",scale={int(width)}:{int(height)},setsar=1" if width and height else ""
            graph = (
                f"[0:v]trim=start={start:.6f}:end={end:.6f},setpts=PTS-STARTPTS,format=yuv420p[a];"
                f"[1:v]trim=start={start:.6f}:end={end:.6f},setpts=PTS-STARTPTS{scale},format=yuv420p[b];"
                f"[a][b]{'libvmaf' if metric == 'vmaf' else 'psnr'}"
            )
            cmd = [
                *_ffmpeg_base(tooling),
                "-loglevel",
                "info",
                "-i",
                current_path,
                "-i",
                reference_path,
                "-lavfi",
                graph,
                "-an",
                "-f",
                "null",
                "-",
            ]
            result = tooling.run(
                cmd,
                timeout=_effective_timeout(
                    tooling,
                    timeout,
                    floor=config.METRIC_TIMEOUT_FLOOR_SEC,
                ),
            )
            if not result.ok:
                partial = 1 if (_VMAF_RE.search(result.stderr) if metric == "vmaf" else _PSNR_RE.search(result.stderr)) else 0
                entry[f"{metric}_error"] = process_failure(result, metric, partial_count=partial)
                continue
            if metric == "vmaf":
                match = _VMAF_RE.search(result.stderr)
                if match:
                    entry["vmaf"] = float(match.group(1))
                else:
                    entry["vmaf_error"] = f"{_FAILED_PREFIX}libvmaf did not report a score"
            else:
                match = _PSNR_RE.search(result.stderr)
                if match:
                    raw = match.group(1)
                    if raw.endswith("inf"):
                        entry["psnr_infinite"] = True
                    else:
                        entry["psnr_db"] = float(raw)
                else:
                    entry["psnr_error"] = f"{_FAILED_PREFIX}psnr did not report a score"
        results.append(entry)
    return results
