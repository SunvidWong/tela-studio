"""Q1 automatic technical video checks (plan v4.7).

Q1 is non-blocking: resolution, 294 frames, 12.25 s duration, audio stream
presence, no black/frozen frames and decodable. Real video probing is not
required for tests: inject a ``VideoProbe`` fake returning
``VideoMeasurements``.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ..core.errors import Error
from . import migrations, repository
from .media import find_binary, path_within_root, run_command
from .models import (
    CheckItem,
    CheckStatus,
    GateCheckReport,
    ReviewGate,
    ReviewVerdict,
    SubjectType,
    verdict_from_checks,
)


@dataclass(frozen=True)
class VideoProbeError:
    code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True)
class VideoMeasurements:
    path: str
    decodable: bool | None = None
    width: int | None = None
    height: int | None = None
    frame_count: int | None = None
    duration_sec: float | None = None
    fps: float | None = None
    has_audio_stream: bool | None = None
    black_frames: int | None = None
    frozen_frames: int | None = None
    errors: tuple[VideoProbeError, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["errors"] = [error.to_dict() for error in self.errors]
        return data


@runtime_checkable
class VideoProbe(Protocol):
    def probe(self, path: str) -> VideoMeasurements:
        ...


class UnavailableVideoProbe:
    """Fallback probe: returns unmeasurable values (-> unsure, never pass)."""

    def probe(self, path: str) -> VideoMeasurements:
        return VideoMeasurements(
            path=str(path),
            errors=(
                VideoProbeError(
                    "probe_unavailable",
                    "no VideoProbe was configured for Q1 checks",
                ),
            ),
        )




# ---------------------------------------------------------------------------
# Real ffprobe/ffmpeg based probe (default production implementation)
# ---------------------------------------------------------------------------


def _parse_rate(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in ("0/0", "N/A"):
        return None
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            numerator = float(num)
            denominator = float(den)
        except ValueError:
            return None
        if denominator <= 0:
            return None
        rate = numerator / denominator
    else:
        try:
            rate = float(text)
        except ValueError:
            return None
    return rate if rate > 0 else None


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


_BLACK_EVENT_RE = re.compile(r"black_start:[\d.]+")
_FREEZE_EVENT_RE = re.compile(r"freeze_start:[\d.]+")


class FfprobeVideoProbe:
    """Real Q1 probe built on ffprobe + ffmpeg (blackdetect/freezedetect).

    Missing tools, missing files and command failures become structured
    ``VideoProbeError`` entries so Q1 records ``unsure`` instead of passing or
    blocking. All commands use argv lists with a timeout; the probe never
    writes files and refuses paths outside ``allowed_root`` when configured.
    """

    def __init__(
        self,
        *,
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
        timeout_sec: float = 60.0,
        allowed_root: str | os.PathLike[str] | None = None,
        detect_faults: bool = True,
        runner: Any = None,
    ) -> None:
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.timeout_sec = float(timeout_sec)
        self.allowed_root = str(allowed_root) if allowed_root is not None else None
        self.detect_faults = bool(detect_faults)
        self._runner = runner

    def _error(self, code: str, message: str) -> VideoMeasurements:
        return VideoMeasurements(
            path="",
            errors=(VideoProbeError(code, message[:500]),),
        )

    def _resolve_path(self, path: str) -> tuple[str | None, VideoMeasurements | None]:
        text = str(path or "").strip()
        if not text:
            return None, VideoMeasurements(
                path="",
                errors=(VideoProbeError("invalid_path", "video path is empty"),),
            )
        if self.allowed_root is not None:
            within = path_within_root(text, self.allowed_root)
            if within is None:
                return None, VideoMeasurements(
                    path=text,
                    errors=(
                        VideoProbeError(
                            "path_outside_sandbox",
                            "video path is outside the configured data root",
                        ),
                    ),
                )
            target = within
        else:
            target = Path(text).expanduser().resolve()
        if not target.is_file():
            return None, VideoMeasurements(
                path=str(target),
                errors=(
                    VideoProbeError("file_not_found", f"video file not found: {target}"),
                ),
            )
        return str(target), None

    def probe(self, path: str) -> VideoMeasurements:
        resolved, failure = self._resolve_path(path)
        if failure is not None:
            return failure
        assert resolved is not None

        errors: list[VideoProbeError] = []
        ffprobe = self.ffprobe or find_binary("ffprobe", env_var="TELA_FFPROBE")
        ffmpeg = self.ffmpeg or find_binary("ffmpeg", env_var="TELA_FFMPEG")
        if not ffprobe:
            errors.append(
                VideoProbeError(
                    "probe_unavailable",
                    "ffprobe executable not found (set TELA_FFPROBE or install ffmpeg under <TELA_WORKBENCH_ROOT>/tools)",
                )
            )
            return VideoMeasurements(path=resolved, errors=tuple(errors))

        argv = [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            resolved,
        ]
        code, stdout, stderr, error_code = run_command(
            argv, timeout=self.timeout_sec, runner=self._runner
        )
        if error_code is not None:
            errors.append(
                VideoProbeError(
                    "probe_unavailable" if error_code.endswith("_missing") else error_code,
                    f"ffprobe failed: {error_code}",
                )
            )
            return VideoMeasurements(path=resolved, errors=tuple(errors))
        if code != 0:
            errors.append(
                VideoProbeError(
                    "decode_failed",
                    f"ffprobe exited with {code}: {stderr.strip()[-300:]}",
                )
            )
            return VideoMeasurements(path=resolved, decodable=False, errors=tuple(errors))

        try:
            payload = json.loads(stdout or "{}")
        except ValueError as exc:
            errors.append(VideoProbeError("ffprobe_parse_error", f"invalid ffprobe JSON: {exc}"))
            return VideoMeasurements(path=resolved, errors=tuple(errors))

        streams = payload.get("streams") or []
        format_doc = payload.get("format") or {}
        video_stream = next(
            (stream for stream in streams if stream.get("codec_type") == "video"), None
        )
        audio_streams = [
            stream for stream in streams if stream.get("codec_type") == "audio"
        ]
        if video_stream is None:
            errors.append(VideoProbeError("no_video_stream", "no video stream found"))

        width = _parse_int((video_stream or {}).get("width"))
        height = _parse_int((video_stream or {}).get("height"))
        fps = _parse_rate((video_stream or {}).get("avg_frame_rate")) or _parse_rate(
            (video_stream or {}).get("r_frame_rate")
        )
        duration = _parse_float(format_doc.get("duration"))
        if duration is None and video_stream is not None:
            duration = _parse_float(video_stream.get("duration"))
        frame_count = _parse_int((video_stream or {}).get("nb_frames"))
        if frame_count is None and duration is not None and fps is not None:
            estimated = round(duration * fps)
            if estimated > 0:
                frame_count = estimated

        black_frames: int | None = None
        frozen_frames: int | None = None
        if self.detect_faults and ffmpeg and video_stream is not None:
            filter_arg = (
                "blackdetect=d=0.0:pix_th=0.10,"
                "freezedetect=n=0.003:d=0.5"
            )
            ff_argv = [
                ffmpeg,
                "-hide_banner",
                "-nostats",
                "-i",
                resolved,
                "-an",
                "-vf",
                filter_arg,
                "-f",
                "null",
                os.devnull,
            ]
            ff_code, _ff_out, ff_err, ff_error_code = run_command(
                ff_argv, timeout=self.timeout_sec, runner=self._runner
            )
            if ff_error_code is None and ff_code == 0:
                black_frames = len(_BLACK_EVENT_RE.findall(ff_err))
                frozen_frames = len(_FREEZE_EVENT_RE.findall(ff_err))
            elif ff_error_code is not None:
                errors.append(
                    VideoProbeError(
                        "fault_detection_unavailable",
                        f"ffmpeg fault detection failed: {ff_error_code}",
                    )
                )
            else:
                errors.append(
                    VideoProbeError(
                        "fault_detection_failed",
                        f"ffmpeg exited with {ff_code}",
                    )
                )
        elif self.detect_faults and not ffmpeg:
            errors.append(
                VideoProbeError(
                    "fault_detection_unavailable",
                    "ffmpeg executable not found; black/frozen frames unmeasured",
                )
            )

        return VideoMeasurements(
            path=resolved,
            decodable=bool(video_stream is not None),
            width=width,
            height=height,
            frame_count=frame_count,
            duration_sec=duration,
            fps=fps,
            has_audio_stream=bool(audio_streams),
            black_frames=black_frames,
            frozen_frames=frozen_frames,
            errors=tuple(errors),
        )


FfmpegVideoProbe = FfprobeVideoProbe


@dataclass(frozen=True)
class Q1Config:
    width: int = 1376
    height: int = 768
    frame_count: int = 294
    duration_sec: float = 12.25
    duration_tolerance_sec: float = 0.05
    require_audio: bool = True
    max_black_frames: int = 0
    max_frozen_frames: int = 0


def _item(
    name: str,
    status: CheckStatus,
    *,
    measured: Any,
    threshold: Any,
    message: str,
) -> CheckItem:
    return CheckItem(
        name=name,
        status=status,
        measured=measured,
        threshold=threshold,
        message=message,
    )


def check_video_q1(
    path: str,
    *,
    probe: VideoProbe | None = None,
    config: Q1Config | None = None,
) -> GateCheckReport:
    """Run Q1 video technical checks with an injectable probe."""

    cfg = config or Q1Config()
    actual_probe: VideoProbe = probe if probe is not None else UnavailableVideoProbe()
    try:
        measurements = actual_probe.probe(path)
    except Exception as exc:  # probe bug becomes structured unsure errors
        measurements = VideoMeasurements(
            path=str(path),
            errors=(
                VideoProbeError("probe_exception", f"{type(exc).__name__}: {exc}"),
            ),
        )
    if not isinstance(measurements, VideoMeasurements):
        raise ValueError(
            "probe.probe(path) must return VideoMeasurements, got "
            f"{type(measurements).__name__}"
        )

    error_codes = ", ".join(error.code for error in measurements.errors)
    suffix = f" (probe errors: {error_codes})" if error_codes else ""
    checks: list[CheckItem] = []

    # 1) Decodable.
    if measurements.decodable is None:
        status = CheckStatus.UNSURE
        message = f"decodability unavailable{suffix}"
    elif measurements.decodable:
        status = CheckStatus.PASS
        message = "file decodes successfully"
    else:
        status = CheckStatus.FAIL
        message = f"file is not decodable{suffix}"
    checks.append(
        _item(
            "decodable",
            status,
            measured=measurements.decodable,
            threshold=True,
            message=message,
        )
    )

    # 2) Resolution.
    resolution_threshold = {"width": cfg.width, "height": cfg.height}
    measured_resolution = {
        "width": measurements.width,
        "height": measurements.height,
    }
    if measurements.width is None or measurements.height is None:
        checks.append(
            _item(
                "resolution",
                CheckStatus.UNSURE,
                measured=measured_resolution,
                threshold=resolution_threshold,
                message=f"resolution unavailable{suffix}",
            )
        )
    elif measurements.width == cfg.width and measurements.height == cfg.height:
        checks.append(
            _item(
                "resolution",
                CheckStatus.PASS,
                measured=measured_resolution,
                threshold=resolution_threshold,
                message=f"resolution {cfg.width}x{cfg.height} matches",
            )
        )
    else:
        checks.append(
            _item(
                "resolution",
                CheckStatus.FAIL,
                measured=measured_resolution,
                threshold=resolution_threshold,
                message=(
                    f"resolution {measurements.width}x{measurements.height} != "
                    f"{cfg.width}x{cfg.height}"
                ),
            )
        )

    # 3) Frame count (294 by default).
    frame_threshold = {"frame_count": cfg.frame_count}
    if measurements.frame_count is None:
        checks.append(
            _item(
                "frame_count",
                CheckStatus.UNSURE,
                measured=None,
                threshold=frame_threshold,
                message=f"frame count unavailable{suffix}",
            )
        )
    elif measurements.frame_count == cfg.frame_count:
        checks.append(
            _item(
                "frame_count",
                CheckStatus.PASS,
                measured=measurements.frame_count,
                threshold=frame_threshold,
                message=f"frame count {cfg.frame_count} matches",
            )
        )
    else:
        checks.append(
            _item(
                "frame_count",
                CheckStatus.FAIL,
                measured=measurements.frame_count,
                threshold=frame_threshold,
                message=(
                    f"frame count {measurements.frame_count} != {cfg.frame_count}"
                ),
            )
        )

    # 4) Duration (12.25 s by default).
    duration_threshold = {
        "seconds": cfg.duration_sec,
        "tolerance_sec": cfg.duration_tolerance_sec,
    }
    if measurements.duration_sec is None:
        checks.append(
            _item(
                "duration",
                CheckStatus.UNSURE,
                measured=None,
                threshold=duration_threshold,
                message=f"duration unavailable{suffix}",
            )
        )
    elif abs(measurements.duration_sec - cfg.duration_sec) <= cfg.duration_tolerance_sec:
        checks.append(
            _item(
                "duration",
                CheckStatus.PASS,
                measured=measurements.duration_sec,
                threshold=duration_threshold,
                message=f"duration {measurements.duration_sec:.3f}s matches {cfg.duration_sec:g}s",
            )
        )
    else:
        checks.append(
            _item(
                "duration",
                CheckStatus.FAIL,
                measured=measurements.duration_sec,
                threshold=duration_threshold,
                message=(
                    f"duration {measurements.duration_sec:.3f}s != {cfg.duration_sec:g}s"
                ),
            )
        )

    # 5) Audio stream present.
    audio_threshold = {"require_audio": cfg.require_audio}
    if not cfg.require_audio:
        checks.append(
            _item(
                "audio_stream",
                CheckStatus.PASS,
                measured=measurements.has_audio_stream,
                threshold=audio_threshold,
                message="audio stream not required by configuration",
            )
        )
    elif measurements.has_audio_stream is None:
        checks.append(
            _item(
                "audio_stream",
                CheckStatus.UNSURE,
                measured=None,
                threshold=audio_threshold,
                message=f"audio stream availability unknown{suffix}",
            )
        )
    elif measurements.has_audio_stream:
        checks.append(
            _item(
                "audio_stream",
                CheckStatus.PASS,
                measured=True,
                threshold=audio_threshold,
                message="audio stream present",
            )
        )
    else:
        checks.append(
            _item(
                "audio_stream",
                CheckStatus.FAIL,
                measured=False,
                threshold=audio_threshold,
                message="audio stream missing",
            )
        )

    # 6) Black frames.
    black_threshold = {"max_black_frames": cfg.max_black_frames}
    if measurements.black_frames is None:
        checks.append(
            _item(
                "black_frames",
                CheckStatus.UNSURE,
                measured=None,
                threshold=black_threshold,
                message=f"black frame count unavailable{suffix}",
            )
        )
    elif measurements.black_frames <= cfg.max_black_frames:
        checks.append(
            _item(
                "black_frames",
                CheckStatus.PASS,
                measured=measurements.black_frames,
                threshold=black_threshold,
                message="no black frames detected",
            )
        )
    else:
        checks.append(
            _item(
                "black_frames",
                CheckStatus.FAIL,
                measured=measurements.black_frames,
                threshold=black_threshold,
                message=f"{measurements.black_frames} black frame(s) detected",
            )
        )

    # 7) Frozen frames.
    frozen_threshold = {"max_frozen_frames": cfg.max_frozen_frames}
    if measurements.frozen_frames is None:
        checks.append(
            _item(
                "frozen_frames",
                CheckStatus.UNSURE,
                measured=None,
                threshold=frozen_threshold,
                message=f"frozen frame count unavailable{suffix}",
            )
        )
    elif measurements.frozen_frames <= cfg.max_frozen_frames:
        checks.append(
            _item(
                "frozen_frames",
                CheckStatus.PASS,
                measured=measurements.frozen_frames,
                threshold=frozen_threshold,
                message="no frozen frames detected",
            )
        )
    else:
        checks.append(
            _item(
                "frozen_frames",
                CheckStatus.FAIL,
                measured=measurements.frozen_frames,
                threshold=frozen_threshold,
                message=f"{measurements.frozen_frames} frozen frame(s) detected",
            )
        )

    # 8) Probe health.
    if measurements.errors:
        checks.append(
            _item(
                "probe_health",
                CheckStatus.UNSURE,
                measured=[error.code for error in measurements.errors],
                threshold="no probe errors",
                message="; ".join(
                    f"{error.code}: {error.message}" for error in measurements.errors
                )[:500],
            )
        )
    else:
        checks.append(
            _item(
                "probe_health",
                CheckStatus.PASS,
                measured=[],
                threshold="no probe errors",
                message="probe completed without errors",
            )
        )

    verdict = verdict_from_checks(checks)
    return GateCheckReport(
        gate=ReviewGate.Q1,
        verdict=verdict,
        passed=verdict is ReviewVerdict.PASS,
        blocked=False,
        needs_human_review=False,
        checks=checks,
        evidence={
            "path": str(path),
            "measurements": measurements.to_dict(),
            "config": asdict(cfg),
        },
    )


def run_q1_check(
    database,
    subject_type: SubjectType | str,
    subject_id: str,
    path: str | None = None,
    *,
    probe: VideoProbe | None = None,
    config: Q1Config | None = None,
    record: bool = True,
) -> GateCheckReport:
    """Run Q1 against a render/first-frame subject and record the review row."""

    migrations.ensure_schema(database)
    if record:
        context = database.write()
    else:
        context = database.connect()
    with context as db:
        ctx = repository.resolve_subject(db, subject_type, subject_id)
        target_path = path or ctx.path
        if not target_path:
            raise Error("invalid_input", 422, field="path", message="no video path to probe")
        report = check_video_q1(target_path, probe=probe, config=config)
        report.subject_type = ctx.subject_type
        report.subject_id = ctx.subject_id
        report.expected_version = ctx.expected_version
        if record:
            stored = repository.record_auto_review(
                db,
                subject_type=ctx.subject_type,
                subject_id=ctx.subject_id,
                expected_version=ctx.expected_version,
                gate=ReviewGate.Q1,
                checks=report.checks,
                verdict=report.verdict,
                evidence=report.evidence,
                needs_human_review=report.needs_human_review,
                blocked=False,
                reviewer="auto:q1",
            )
            report.review_id = stored.id
        return report
