"""Q1a audio technical checks for Tela Studio (plan v4.7 Q1a).

Q1a is a technical, non-blocking gate on every audio asset / mix:
duration <= 12.25 s, integrated loudness near -16 LUFS, true peak <= -1 dBTP,
silence segments and clipping/pops.  It never judges pronunciation or how a
voice sounds: those are Q2 human/Whisper items and are only flagged as hints.

``AudioProbe`` is a ``Protocol`` so tests and other backends can inject fake
measurements.  ``FfmpegAudioProbe`` shells out to ``ffprobe`` / ``ffmpeg``
using argv lists (no shell), with a timeout and structured errors when a tool
is missing or a file cannot be decoded.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from .timeline import LoudnormSettings, TimelineError, validate_binary, validate_path_arg


class AudioQAError(ValueError):
    """Invalid Q1a input."""


# ---------------------------------------------------------------------------
# Probe data structures
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProbeErrorInfo:
    code: str
    message: str
    command: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "command": list(self.command) if self.command else None,
        }


@dataclass(frozen=True)
class SilenceSegment:
    start_sec: float
    end_sec: float
    duration_sec: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "duration_sec": self.duration_sec,
        }


@dataclass(frozen=True)
class AudioMeasurements:
    """Everything Q1a measures for one audio file."""

    path: str
    duration_sec: float | None = None
    integrated_lufs: float | None = None
    true_peak_db: float | None = None
    loudness_range_lu: float | None = None
    max_volume_db: float | None = None
    mean_volume_db: float | None = None
    silence_segments: tuple[SilenceSegment, ...] = ()
    silence_available: bool = True
    clipping_samples: int | None = None
    has_audio_stream: bool | None = None
    sample_rate: int | None = None
    channels: int | None = None
    errors: tuple[ProbeErrorInfo, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "duration_sec": self.duration_sec,
            "integrated_lufs": self.integrated_lufs,
            "true_peak_db": self.true_peak_db,
            "loudness_range_lu": self.loudness_range_lu,
            "max_volume_db": self.max_volume_db,
            "mean_volume_db": self.mean_volume_db,
            "silence_segments": [seg.to_dict() for seg in self.silence_segments],
            "silence_available": self.silence_available,
            "clipping_samples": self.clipping_samples,
            "has_audio_stream": self.has_audio_stream,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "errors": [err.to_dict() for err in self.errors],
        }


@runtime_checkable
class AudioProbe(Protocol):
    """Injectable audio probe (fake in tests, ffmpeg in production)."""

    def probe(self, path: str) -> AudioMeasurements:
        ...


# ---------------------------------------------------------------------------
# ffmpeg / ffprobe probe implementation
# ---------------------------------------------------------------------------

_NUM = r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"
_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)
_SILENCE_EVENT_RE = re.compile(rf"silence_(start|end):\s*({_NUM})")
_SILENCE_DURATION_RE = re.compile(rf"silence_duration:\s*({_NUM})")
_MAX_VOLUME_RE = re.compile(rf"max_volume:\s*({_NUM})\s*dB")
_MEAN_VOLUME_RE = re.compile(rf"mean_volume:\s*({_NUM})\s*dB")
# volumedetect prints histogram magnitudes without a sign ("histogram_12db"
# means -12 dB), so only "histogram_0db" is true full-scale clipping.
_HISTOGRAM_ZERO_RE = re.compile(r"histogram_0db:\s*(\d+)")
_ASTATS_PEAK_RE = re.compile(rf"Peak level dB:\s*({_NUM})")
_ASTATS_PEAK_COUNT_RE = re.compile(r"Peak count:\s*(\d+)")


def _strip_unit(text: str | None) -> str | None:
    if text is None:
        return None
    return text.strip().strip('"').strip("'")


def _parse_float(text: Any) -> float | None:
    value = _strip_unit(text if isinstance(text, str) else str(text))
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return number


def _parse_loudnorm(output: str) -> dict[str, float | None]:
    payload: dict[str, Any] | None = None
    for match in _LOUDNORM_JSON_RE.finditer(output):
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
        return {}
    return {
        "integrated_lufs": _parse_float(payload.get("input_i")),
        "true_peak_db": _parse_float(payload.get("input_tp")),
        "loudness_range_lu": _parse_float(payload.get("input_lra")),
    }


def _parse_silence_segments(output: str, duration_sec: float | None) -> list[SilenceSegment]:
    events = _SILENCE_EVENT_RE.findall(output)
    segments: list[SilenceSegment] = []
    pending_start: float | None = None
    for kind, raw in events:
        value = _parse_float(raw)
        if value is None:
            continue
        if kind == "start":
            pending_start = max(0.0, value)
        elif kind == "end" and pending_start is not None:
            end = max(pending_start, value)
            if end - pending_start > 1e-6:
                segments.append(
                    SilenceSegment(
                        start_sec=pending_start,
                        end_sec=end,
                        duration_sec=end - pending_start,
                    )
                )
            pending_start = None
    if pending_start is not None and duration_sec is not None and duration_sec > pending_start + 1e-6:
        segments.append(
            SilenceSegment(
                start_sec=pending_start,
                end_sec=duration_sec,
                duration_sec=duration_sec - pending_start,
            )
        )
    return segments


def _parse_volumedetect(output: str) -> dict[str, Any]:
    max_volume = None
    mean_volume = None
    match = _MAX_VOLUME_RE.search(output)
    if match:
        max_volume = _parse_float(match.group(1))
    match = _MEAN_VOLUME_RE.search(output)
    if match:
        mean_volume = _parse_float(match.group(1))
    clip_counts = [int(count) for count in _HISTOGRAM_ZERO_RE.findall(output)]
    histogram_zero = sum(clip_counts) if clip_counts else None
    clipping_samples: int | None
    if histogram_zero is not None:
        clipping_samples = histogram_zero
    elif max_volume is not None and max_volume < -0.05:
        clipping_samples = 0
    else:
        clipping_samples = None
    return {
        "max_volume_db": max_volume,
        "mean_volume_db": mean_volume,
        "clipping_samples": clipping_samples,
    }


class FfmpegAudioProbe:
    """Real probe built on ffprobe + ffmpeg (loudnorm/silencedetect/volumedetect).

    All commands use argv lists (never ``shell=True``), pass a timeout, and
    convert missing tools / decode failures into ``ProbeErrorInfo`` entries
    instead of raising.
    """

    def __init__(
        self,
        ffmpeg: str = "ffmpeg",
        ffprobe: str = "ffprobe",
        *,
        timeout_sec: float = 120.0,
        silence_threshold_db: float = -50.0,
        silence_min_sec: float = 0.5,
        loudnorm_target: LoudnormSettings | None = None,
        runner: Callable[..., Any] | None = None,
    ) -> None:
        self.ffmpeg = validate_binary(ffmpeg, field_name="ffmpeg")
        self.ffprobe = validate_binary(ffprobe, field_name="ffprobe")
        if isinstance(timeout_sec, bool) or not isinstance(timeout_sec, (int, float)):
            raise AudioQAError("timeout_sec must be a number")
        if not math.isfinite(float(timeout_sec)) or timeout_sec <= 0:
            raise AudioQAError("timeout_sec must be > 0")
        self.timeout_sec = float(timeout_sec)
        if isinstance(silence_threshold_db, bool) or not isinstance(
            silence_threshold_db, (int, float)
        ):
            raise AudioQAError("silence_threshold_db must be a number")
        if not (-120.0 <= float(silence_threshold_db) <= 0.0):
            raise AudioQAError("silence_threshold_db must be within [-120, 0] dB")
        self.silence_threshold_db = float(silence_threshold_db)
        if isinstance(silence_min_sec, bool) or not isinstance(
            silence_min_sec, (int, float)
        ):
            raise AudioQAError("silence_min_sec must be a number")
        if not (float(silence_min_sec) > 0):
            raise AudioQAError("silence_min_sec must be > 0")
        self.silence_min_sec = float(silence_min_sec)
        self.loudnorm_target = loudnorm_target or LoudnormSettings.master_default()
        self._runner = runner or subprocess.run

    # -- subprocess wrapper --------------------------------------------------

    def _run(
        self, argv: Sequence[str], *, tool: str
    ) -> tuple[Any | None, ProbeErrorInfo | None]:
        command = tuple(argv)
        try:
            proc = self._runner(
                list(command),
                capture_output=True,
                text=True,
                timeout=self.timeout_sec,
            )
        except FileNotFoundError as exc:
            return None, ProbeErrorInfo(
                f"{tool}_missing",
                f"{tool} executable not found: {exc}",
                command[:1],
            )
        except subprocess.TimeoutExpired:
            return None, ProbeErrorInfo(
                "timeout",
                f"{tool} timed out after {self.timeout_sec}s",
                command,
            )
        except OSError as exc:
            return None, ProbeErrorInfo(
                f"{tool}_error",
                f"failed to run {tool}: {exc}",
                command[:1],
            )
        returncode = getattr(proc, "returncode", 0)
        if returncode != 0:
            stderr = getattr(proc, "stderr", "") or ""
            tail = stderr.strip()[-400:]
            return proc, ProbeErrorInfo(
                "command_failed",
                f"{tool} exited with {returncode}: {tail}",
                command,
            )
        return proc, None

    @staticmethod
    def _combined_output(proc: Any) -> str:
        stderr = getattr(proc, "stderr", "") or ""
        stdout = getattr(proc, "stdout", "") or ""
        if stderr and stdout:
            return f"{stderr}\n{stdout}"
        return stderr or stdout

    # -- probe ---------------------------------------------------------------

    def probe(self, path: str) -> AudioMeasurements:
        try:
            validated = validate_path_arg(path, field_name="audio path")
        except TimelineError as exc:
            return AudioMeasurements(
                path=str(path),
                silence_available=False,
                errors=(ProbeErrorInfo("invalid_path", str(exc)),),
            )
        if not os.path.isfile(validated):
            return AudioMeasurements(
                path=validated,
                silence_available=False,
                errors=(
                    ProbeErrorInfo(
                        "file_not_found", f"audio file not found: {validated}"
                    ),
                ),
            )

        errors: list[ProbeErrorInfo] = []
        values: dict[str, Any] = {
            "path": validated,
            "silence_available": False,
        }

        # 1) ffprobe: duration + audio stream metadata.
        ffprobe_argv = [
            self.ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,sample_rate,channels",
            validated,
        ]
        proc, err = self._run(ffprobe_argv, tool="ffprobe")
        if err is not None:
            errors.append(err)
        else:
            stdout = getattr(proc, "stdout", "") or ""
            try:
                payload = json.loads(stdout)
            except ValueError as exc:
                errors.append(
                    ProbeErrorInfo("ffprobe_parse_error", f"invalid ffprobe JSON: {exc}")
                )
            else:
                raw_format = payload.get("format") or {}
                values["duration_sec"] = _parse_float(raw_format.get("duration"))
                streams = payload.get("streams") or []
                audio_streams = [
                    stream for stream in streams if stream.get("codec_type") == "audio"
                ]
                values["has_audio_stream"] = bool(audio_streams)
                if audio_streams:
                    first = audio_streams[0]
                    values["sample_rate"] = int(first["sample_rate"]) if _parse_float(
                        first.get("sample_rate")
                    ) is not None else None
                    values["channels"] = int(first["channels"]) if _parse_float(
                        first.get("channels")
                    ) is not None else None
                else:
                    errors.append(
                        ProbeErrorInfo(
                            "no_audio_stream",
                            "file contains no decodable audio stream",
                        )
                    )
                    return AudioMeasurements(errors=tuple(errors), **values)

        # 2) loudnorm first pass: integrated LUFS + true peak.
        target = self.loudnorm_target
        loudnorm_argv = [
            self.ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            validated,
            "-af",
            f"{target.filter_str()}:print_format=json",
            "-f",
            "null",
            "-",
        ]
        proc, err = self._run(loudnorm_argv, tool="ffmpeg")
        if err is not None:
            errors.append(err)
            if err.code == "ffmpeg_missing":
                return AudioMeasurements(errors=tuple(errors), **values)
        else:
            parsed = _parse_loudnorm(self._combined_output(proc))
            if not parsed:
                errors.append(
                    ProbeErrorInfo(
                        "loudnorm_parse_error", "could not parse loudnorm JSON output"
                    )
                )
            else:
                values.update(parsed)

        # 3) silencedetect: silence segments.
        silence_argv = [
            self.ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            validated,
            "-af",
            (
                f"silencedetect=noise={self.silence_threshold_db}dB"
                f":d={self.silence_min_sec}"
            ),
            "-f",
            "null",
            "-",
        ]
        proc, err = self._run(silence_argv, tool="ffmpeg")
        if err is not None:
            errors.append(err)
        else:
            segments = _parse_silence_segments(
                self._combined_output(proc), values.get("duration_sec")
            )
            values["silence_segments"] = tuple(segments)
            values["silence_available"] = True

        # 4) volumedetect: max/mean volume and clipping samples at 0 dBFS.
        volume_argv = [
            self.ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            validated,
            "-af",
            "volumedetect",
            "-f",
            "null",
            "-",
        ]
        proc, err = self._run(volume_argv, tool="ffmpeg")
        if err is not None:
            errors.append(err)
        else:
            values.update(_parse_volumedetect(self._combined_output(proc)))

        # 5) astats fallback for peak level (only if volumedetect gave nothing).
        if values.get("max_volume_db") is None:
            astats_argv = [
                self.ffmpeg,
                "-hide_banner",
                "-nostats",
                "-i",
                validated,
                "-af",
                "astats=metadata=0:reset=0",
                "-f",
                "null",
                "-",
            ]
            proc, err = self._run(astats_argv, tool="ffmpeg")
            if err is None:
                astats_output = self._combined_output(proc)
                peak_match = _ASTATS_PEAK_RE.search(astats_output)
                if peak_match:
                    values["max_volume_db"] = _parse_float(peak_match.group(1))
                if values.get("clipping_samples") is None:
                    count_match = _ASTATS_PEAK_COUNT_RE.search(astats_output)
                    peak = values.get("max_volume_db")
                    # Only treat astats peak count as clipping when the peak
                    # actually reaches full scale.
                    if count_match and peak is not None and peak >= -0.05:
                        values["clipping_samples"] = int(count_match.group(1))

        return AudioMeasurements(errors=tuple(errors), **values)


# ---------------------------------------------------------------------------
# Q1a checks
# ---------------------------------------------------------------------------


class CheckStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    UNSURE = "unsure"


@dataclass(frozen=True)
class AudioCheckResult:
    """Result of one Q1a check item."""

    name: str
    status: CheckStatus
    measured: Any
    threshold: Any
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status.value,
            "measured": self.measured,
            "threshold": self.threshold,
            "message": self.message,
        }


@dataclass(frozen=True)
class AudioQ1aReport:
    """Collection of Q1a check results for one audio asset/mix."""

    path: str
    results: tuple[AudioCheckResult, ...]
    probe_errors: tuple[ProbeErrorInfo, ...] = ()
    measurements: AudioMeasurements | None = None

    @property
    def status(self) -> CheckStatus:
        statuses = [result.status for result in self.results]
        if any(status is CheckStatus.FAIL for status in statuses):
            return CheckStatus.FAIL
        if any(status is CheckStatus.UNSURE for status in statuses):
            return CheckStatus.UNSURE
        return CheckStatus.PASS

    @property
    def passed(self) -> bool:
        """True only when every check passed (no fail and no unsure)."""

        return self.status is CheckStatus.PASS

    @property
    def has_failures(self) -> bool:
        return any(result.status is CheckStatus.FAIL for result in self.results)

    @property
    def needs_human_review(self) -> bool:
        return any(result.status is not CheckStatus.PASS for result in self.results)

    def by_name(self, name: str) -> AudioCheckResult | None:
        for result in self.results:
            if result.name == name:
                return result
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "status": self.status.value,
            "passed": self.passed,
            "needs_human_review": self.needs_human_review,
            "results": [result.to_dict() for result in self.results],
            "probe_errors": [err.to_dict() for err in self.probe_errors],
            "measurements": (
                self.measurements.to_dict() if self.measurements is not None else None
            ),
        }


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AudioQAError(f"{name} must be a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise AudioQAError(f"{name} must be finite")
    return number


def _status_from_availability(value: bool | None) -> CheckStatus:
    if value is None:
        return CheckStatus.UNSURE
    return CheckStatus.PASS if value else CheckStatus.FAIL


def check_audio_q1a(
    path: str,
    expected_max_duration: float = 12.25,
    *,
    probe: AudioProbe | None = None,
    target_lufs: float = -16.0,
    lufs_tolerance: float = 1.5,
    max_true_peak_db: float = -1.0,
    max_silence_segment_sec: float = 2.0,
    max_silence_total_sec: float = 3.0,
    clipping_threshold_samples: int = 0,
    min_duration_sec: float = 0.01,
    duration_tolerance_sec: float = 1e-3,
) -> AudioQ1aReport:
    """Run Q1a technical audio checks and return per-item results.

    Checks: audio stream present, duration <= ``expected_max_duration``
    (default 12.25 s per shot), integrated loudness near -16 LUFS, true peak
    <= -1 dBTP, silence segments, clipping/pops.  Pronunciation and listening
    quality are intentionally NOT judged here (Q2 human sample review only);
    unmeasurable items are marked ``unsure`` rather than pass/fail.
    """

    max_duration = _finite(expected_max_duration, "expected_max_duration")
    if max_duration <= 0:
        raise AudioQAError("expected_max_duration must be > 0")
    target = _finite(target_lufs, "target_lufs")
    tolerance = _finite(lufs_tolerance, "lufs_tolerance")
    if tolerance < 0:
        raise AudioQAError("lufs_tolerance must be >= 0")
    max_tp = _finite(max_true_peak_db, "max_true_peak_db")
    if max_tp > 0:
        raise AudioQAError("max_true_peak_db must be <= 0")
    max_silence_seg = (
        None
        if max_silence_segment_sec is None
        else _finite(max_silence_segment_sec, "max_silence_segment_sec")
    )
    max_silence_total = (
        None
        if max_silence_total_sec is None
        else _finite(max_silence_total_sec, "max_silence_total_sec")
    )
    if max_silence_seg is not None and max_silence_seg <= 0:
        raise AudioQAError("max_silence_segment_sec must be > 0 or None")
    if max_silence_total is not None and max_silence_total <= 0:
        raise AudioQAError("max_silence_total_sec must be > 0 or None")
    if isinstance(clipping_threshold_samples, bool) or not isinstance(
        clipping_threshold_samples, int
    ):
        raise AudioQAError("clipping_threshold_samples must be an integer")
    if clipping_threshold_samples < 0:
        raise AudioQAError("clipping_threshold_samples must be >= 0")
    min_duration = _finite(min_duration_sec, "min_duration_sec")
    if min_duration < 0:
        raise AudioQAError("min_duration_sec must be >= 0")
    duration_tol = _finite(duration_tolerance_sec, "duration_tolerance_sec")
    if duration_tol < 0:
        raise AudioQAError("duration_tolerance_sec must be >= 0")

    actual_probe: AudioProbe = probe if probe is not None else FfmpegAudioProbe()
    if not hasattr(actual_probe, "probe") or not callable(actual_probe.probe):
        raise AudioQAError("probe must provide a callable probe(path) method")

    measurements: AudioMeasurements
    try:
        measurements = actual_probe.probe(path)
    except Exception as exc:  # probe bug should become a structured unsure
        measurements = AudioMeasurements(
            path=str(path),
            silence_available=False,
            errors=(
                ProbeErrorInfo(
                    "probe_exception", f"{type(exc).__name__}: {exc}"
                ),
            ),
        )
    if not isinstance(measurements, AudioMeasurements):
        raise AudioQAError(
            "probe.probe(path) must return AudioMeasurements, got "
            f"{type(measurements).__name__}"
        )

    results: list[AudioCheckResult] = []
    probe_errors = tuple(measurements.errors)

    def error_suffix() -> str:
        if not probe_errors:
            return ""
        codes = ", ".join(err.code for err in probe_errors)
        return f" (probe errors: {codes})"

    # 1) Audio stream / decodable.
    stream_status = _status_from_availability(measurements.has_audio_stream)
    results.append(
        AudioCheckResult(
            name="audio_stream",
            status=stream_status,
            measured=measurements.has_audio_stream,
            threshold=True,
            message=(
                "audio stream present"
                if stream_status is CheckStatus.PASS
                else "audio stream missing"
                if stream_status is CheckStatus.FAIL
                else f"audio stream could not be verified{error_suffix()}"
            ),
        )
    )

    # 2) Duration <= expected_max_duration (12.25 s default).
    duration = measurements.duration_sec
    if duration is None:
        results.append(
            AudioCheckResult(
                name="duration",
                status=CheckStatus.UNSURE,
                measured=None,
                threshold={"min_sec": min_duration, "max_sec": max_duration},
                message=f"duration unavailable{error_suffix()}",
            )
        )
    elif duration > max_duration + duration_tol:
        results.append(
            AudioCheckResult(
                name="duration",
                status=CheckStatus.FAIL,
                measured=duration,
                threshold={"min_sec": min_duration, "max_sec": max_duration},
                message=(
                    f"duration {duration:.3f}s exceeds limit {max_duration:.3f}s "
                    f"by {duration - max_duration:.3f}s"
                ),
            )
        )
    elif duration < min_duration:
        results.append(
            AudioCheckResult(
                name="duration",
                status=CheckStatus.FAIL,
                measured=duration,
                threshold={"min_sec": min_duration, "max_sec": max_duration},
                message=f"duration {duration:.3f}s is shorter than minimum {min_duration:.3f}s",
            )
        )
    else:
        results.append(
            AudioCheckResult(
                name="duration",
                status=CheckStatus.PASS,
                measured=duration,
                threshold={"min_sec": min_duration, "max_sec": max_duration},
                message=f"duration {duration:.3f}s within limit {max_duration:.3f}s",
            )
        )

    # 3) Integrated loudness near target (-16 LUFS).
    lufs = measurements.integrated_lufs
    lufs_threshold = {
        "target_lufs": target,
        "tolerance_lu": tolerance,
        "min_lufs": target - tolerance,
        "max_lufs": target + tolerance,
    }
    if lufs is None:
        results.append(
            AudioCheckResult(
                name="loudness_lufs",
                status=CheckStatus.UNSURE,
                measured=None,
                threshold=lufs_threshold,
                message=f"integrated loudness unavailable{error_suffix()}",
            )
        )
    else:
        delta = lufs - target
        if abs(delta) <= tolerance + 1e-9:
            results.append(
                AudioCheckResult(
                    name="loudness_lufs",
                    status=CheckStatus.PASS,
                    measured=lufs,
                    threshold=lufs_threshold,
                    message=(
                        f"loudness {lufs:.2f} LUFS within "
                        f"{target:.1f} ± {tolerance:.1f} LU"
                    ),
                )
            )
        else:
            results.append(
                AudioCheckResult(
                    name="loudness_lufs",
                    status=CheckStatus.FAIL,
                    measured=lufs,
                    threshold=lufs_threshold,
                    message=(
                        f"loudness {lufs:.2f} LUFS is {delta:+.2f} LU from "
                        f"target {target:.1f} LUFS (tolerance {tolerance:.1f} LU)"
                    ),
                )
            )

    # 4) True peak <= -1 dBTP.
    true_peak = measurements.true_peak_db
    tp_threshold = {"max_true_peak_db": max_tp}
    if true_peak is None:
        results.append(
            AudioCheckResult(
                name="true_peak",
                status=CheckStatus.UNSURE,
                measured=None,
                threshold=tp_threshold,
                message=f"true peak unavailable{error_suffix()}",
            )
        )
    elif true_peak <= max_tp + 1e-6:
        results.append(
            AudioCheckResult(
                name="true_peak",
                status=CheckStatus.PASS,
                measured=true_peak,
                threshold=tp_threshold,
                message=f"true peak {true_peak:.2f} dBTP <= {max_tp:.1f} dBTP",
            )
        )
    else:
        results.append(
            AudioCheckResult(
                name="true_peak",
                status=CheckStatus.FAIL,
                measured=true_peak,
                threshold=tp_threshold,
                message=(
                    f"true peak {true_peak:.2f} dBTP exceeds {max_tp:.1f} dBTP "
                    f"by {true_peak - max_tp:.2f} dB"
                ),
            )
        )

    # 5) Silence segments.
    if not measurements.silence_available:
        results.append(
            AudioCheckResult(
                name="silence",
                status=CheckStatus.UNSURE,
                measured=None,
                threshold={
                    "max_segment_sec": max_silence_seg,
                    "max_total_sec": max_silence_total,
                },
                message=f"silence detection unavailable{error_suffix()}",
            )
        )
    else:
        segments = measurements.silence_segments
        longest = max((seg.duration_sec for seg in segments), default=0.0)
        total = sum(seg.duration_sec for seg in segments)
        measured_silence = {
            "segment_count": len(segments),
            "longest_sec": longest,
            "total_sec": total,
            "segments": [seg.to_dict() for seg in segments],
        }
        threshold_silence = {
            "max_segment_sec": max_silence_seg,
            "max_total_sec": max_silence_total,
        }
        too_long = max_silence_seg is not None and longest >= max_silence_seg - 1e-9
        too_much = max_silence_total is not None and total >= max_silence_total - 1e-9
        if too_long or too_much:
            reasons = []
            if too_long:
                reasons.append(
                    f"longest silence {longest:.2f}s >= {max_silence_seg:.2f}s"
                )
            if too_much:
                reasons.append(
                    f"total silence {total:.2f}s >= {max_silence_total:.2f}s"
                )
            results.append(
                AudioCheckResult(
                    name="silence",
                    status=CheckStatus.FAIL,
                    measured=measured_silence,
                    threshold=threshold_silence,
                    message="; ".join(reasons),
                )
            )
        else:
            results.append(
                AudioCheckResult(
                    name="silence",
                    status=CheckStatus.PASS,
                    measured=measured_silence,
                    threshold=threshold_silence,
                    message=(
                        f"{len(segments)} silence segment(s), longest "
                        f"{longest:.2f}s, total {total:.2f}s"
                    ),
                )
            )

    # 6) Clipping / pops.
    clipping = measurements.clipping_samples
    clipping_threshold = {
        "max_clipping_samples": clipping_threshold_samples,
        "max_volume_db": measurements.max_volume_db,
    }
    if clipping is None:
        results.append(
            AudioCheckResult(
                name="clipping",
                status=CheckStatus.UNSURE,
                measured={"clipping_samples": None, "max_volume_db": measurements.max_volume_db},
                threshold=clipping_threshold,
                message=f"clipping measurement unavailable{error_suffix()}",
            )
        )
    elif clipping > clipping_threshold_samples:
        results.append(
            AudioCheckResult(
                name="clipping",
                status=CheckStatus.FAIL,
                measured={"clipping_samples": clipping, "max_volume_db": measurements.max_volume_db},
                threshold=clipping_threshold,
                message=(
                    f"{clipping} clipped sample(s) at 0 dBFS "
                    f"(allowed {clipping_threshold_samples})"
                ),
            )
        )
    else:
        results.append(
            AudioCheckResult(
                name="clipping",
                status=CheckStatus.PASS,
                measured={"clipping_samples": clipping, "max_volume_db": measurements.max_volume_db},
                threshold=clipping_threshold,
                message="no clipping detected at 0 dBFS",
            )
        )

    # 7) Probe health: any tool/parse error marks the report unsure.
    if probe_errors:
        results.append(
            AudioCheckResult(
                name="probe_health",
                status=CheckStatus.UNSURE,
                measured=[err.code for err in probe_errors],
                threshold="no probe errors",
                message="; ".join(
                    f"{err.code}: {err.message}" for err in probe_errors
                )[:500],
            )
        )
    else:
        results.append(
            AudioCheckResult(
                name="probe_health",
                status=CheckStatus.PASS,
                measured=[],
                threshold="no probe errors",
                message="probe completed without errors",
            )
        )

    return AudioQ1aReport(
        path=measurements.path or str(path),
        results=tuple(results),
        probe_errors=probe_errors,
        measurements=measurements,
    )
