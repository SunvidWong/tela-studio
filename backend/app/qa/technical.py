"""Layer 1: deterministic technical acceptance checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, NamedTuple

from . import config, ffmpeg
from .models import (
    CheckResult,
    ExpectedSpec,
    QAStatus,
    Thresholds,
    make_check,
)

_CODEC_ALIASES: dict[str, frozenset[str]] = {
    "h264": frozenset({"h264", "avc", "avc1", "x264"}),
    "avc": frozenset({"h264", "avc", "avc1"}),
    "h265": frozenset({"hevc", "h265", "hvc1", "hev1"}),
    "hevc": frozenset({"hevc", "h265", "hvc1", "hev1"}),
    "av1": frozenset({"av1", "libaom-av1", "svtav1"}),
    "aac": frozenset({"aac", "mp4a"}),
    "mp3": frozenset({"mp3"}),
    "opus": frozenset({"opus"}),
}
_CONTAINER_ALIASES: dict[str, frozenset[str]] = {
    "mp4": frozenset({"mp4", "mov", "m4a", "3gp", "3g2", "mj2"}),
    "mov": frozenset({"mov", "mp4", "m4a", "3gp", "3g2", "mj2"}),
    "m4v": frozenset({"mp4", "mov", "m4a", "3gp", "3g2", "mj2"}),
    "mkv": frozenset({"matroska"}),
    "webm": frozenset({"webm", "matroska"}),
    "matroska": frozenset({"matroska"}),
    "ts": frozenset({"mpegts"}),
    "avi": frozenset({"avi"}),
}
_MP4_BRANDS: frozenset[str] = frozenset(
    {
        "isom",
        "iso2",
        "iso3",
        "iso4",
        "iso5",
        "iso6",
        "mp41",
        "mp42",
        "avc1",
        "m4v",
        "m4v ",
        "m4a",
        "m4b",
        "f4v",
        "f4v ",
        "dash",
        "msdh",
        "msix",
        "3gp4",
        "3gp5",
        "3gp6",
        "3gp7",
    }
)


@dataclass
class TechnicalMeasurements:
    media: ffmpeg.MediaInfo
    frame_times: list[float] = field(default_factory=list)
    frame_count: int | None = None
    timing_anomalies: list[dict[str, Any]] = field(default_factory=list)
    black_segments: list[dict[str, Any]] = field(default_factory=list)
    freeze_segments: list[dict[str, Any]] = field(default_factory=list)
    silence_segments: list[dict[str, Any]] = field(default_factory=list)
    loudness: dict[str, Any] | None = None
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def duration_sec(self) -> float | None:
        candidates = [self.media.duration_sec]
        if self.media.video is not None:
            candidates.append(self.media.video.duration_sec)
        if self.media.audio is not None:
            candidates.append(self.media.audio.duration_sec)
        for candidate in candidates:
            if isinstance(candidate, (int, float)) and candidate > 0:
                return float(candidate)
        if self.frame_times:
            ordered = sorted(self.frame_times)
            period: float | None = None
            fps = self.media.video.fps if self.media.video else None
            if fps and fps > 0:
                period = 1.0 / fps
            elif len(ordered) >= 2:
                deltas = [
                    ordered[index] - ordered[index - 1]
                    for index in range(1, len(ordered))
                    if ordered[index] - ordered[index - 1] > 0
                ]
                if deltas:
                    deltas.sort()
                    period = deltas[len(deltas) // 2]
            if period is None or period <= 0:
                return None
            estimated = (ordered[-1] + period) - ordered[0]
            if estimated > 0:
                return estimated
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "duration_sec": self.duration_sec,
            "frame_count": self.frame_count,
            "timing_anomaly_count": len(self.timing_anomalies),
            "black_segments": list(self.black_segments),
            "freeze_segments": list(self.freeze_segments),
            "silence_segments": list(self.silence_segments),
            "loudness": self.loudness,
            "errors": dict(self.errors),
        }


def _codec_matches(expected: str, actual: str | None) -> bool:
    if actual is None:
        return False
    left = expected.strip().lower()
    right = actual.strip().lower()
    if left == right:
        return True
    aliases = _CODEC_ALIASES.get(left)
    if aliases and right in aliases:
        return True
    if left.startswith("pcm") and right.startswith("pcm"):
        return True
    return False


def _container_matches(expected: str, media: ffmpeg.MediaInfo) -> bool:
    key = expected.strip().lower().lstrip(".")
    family = _container_family(media)
    if key in ("mp4", "mov", "m4v", "quicktime"):
        return family == "mov_mp4"
    if key in ("mkv", "matroska", "webm"):
        return family == "matroska"
    if key in ("ts", "mpegts"):
        return family == "mpegts"
    if key == "avi":
        return family == "avi"
    names = {name.lower() for name in media.container_names}
    if key in names:
        return True
    aliases = _CONTAINER_ALIASES.get(key)
    return bool(aliases and names & aliases)


def _container_family(media: ffmpeg.MediaInfo) -> str:
    names = {name.lower() for name in media.container_names}
    if media.ebml_doc_type in ("webm", "matroska") or "matroska" in names:
        return "matroska"
    if names & _CONTAINER_ALIASES["mp4"]:
        return "mov_mp4"
    if "mpegts" in names:
        return "mpegts"
    if "avi" in names:
        return "avi"
    return "unknown"


def _iso_bmff_format(media: ffmpeg.MediaInfo) -> str | None:
    brand = (media.major_brand or "").strip().lower()
    if not brand:
        return None
    if brand == "qt" or brand.startswith("qt"):
        return "mov"
    if brand in _MP4_BRANDS or brand.startswith(
        ("mp4", "iso", "avc", "m4v", "f4v", "dash", "msdh", "msix", "3gp", "3g2", "m4a")
    ):
        return "mp4"
    return None


def _evaluate_container(expected: str, media: ffmpeg.MediaInfo) -> dict[str, Any]:
    key = expected.strip().lower().lstrip(".")
    family = _container_family(media)
    brand = media.major_brand
    doc_type = media.ebml_doc_type
    if key in ("mp4", "mov", "m4v", "quicktime"):
        norm = "mov" if key in ("mov", "quicktime") else "mp4"
        if family != "mov_mp4":
            return {
                "status": QAStatus.FAIL,
                "match_level": "mismatch",
                "message": f"expected container {key}, got {media.format_name or 'unknown'}",
            }
        actual = _iso_bmff_format(media)
        if actual is None:
            return {
                "status": QAStatus.WARN,
                "match_level": "family_only",
                "message": (
                    "container matches mov/mp4 family only; exact "
                    f"{norm} format could not be verified (major_brand unavailable)"
                ),
            }
        if actual == norm:
            return {
                "status": QAStatus.PASS,
                "match_level": "exact",
                "message": f"container matches {norm} (major_brand {brand})",
            }
        if actual == "mov":
            return {
                "status": QAStatus.FAIL,
                "match_level": "mismatch",
                "message": f"expected {norm}, got QuickTime MOV (major_brand {brand})",
            }
        return {
            "status": QAStatus.FAIL,
            "match_level": "mismatch",
            "message": f"expected {norm}, got MP4/ISO-BMFF (major_brand {brand})",
        }
    if key in ("mkv", "matroska", "webm"):
        norm = "webm" if key == "webm" else "mkv"
        if family != "matroska":
            return {
                "status": QAStatus.FAIL,
                "match_level": "mismatch",
                "message": f"expected container {key}, got {media.format_name or 'unknown'}",
            }
        if doc_type is None:
            return {
                "status": QAStatus.WARN,
                "match_level": "family_only",
                "message": (
                    "container matches matroska/webm family only; exact "
                    f"{norm} format could not be verified (EBML DocType unavailable)"
                ),
            }
        expected_doc = "webm" if norm == "webm" else "matroska"
        if doc_type == expected_doc:
            return {
                "status": QAStatus.PASS,
                "match_level": "exact",
                "message": f"container matches {norm} (EBML DocType {doc_type})",
            }
        return {
            "status": QAStatus.FAIL,
            "match_level": "mismatch",
            "message": f"expected {norm}, got EBML DocType {doc_type}",
        }
    passed = _container_matches(expected, media)
    return {
        "status": QAStatus.PASS if passed else QAStatus.FAIL,
        "match_level": "exact" if passed else "mismatch",
        "message": (
            f"container matches {expected}"
            if passed
            else f"expected container {expected}, got {media.format_name or 'unknown'}"
        ),
    }


class AllowedRangeResult(NamedTuple):
    """Outcome of subtracting ``allowed_*_ranges`` from detected segments."""

    segments: list[dict[str, Any]]
    skipped: int
    trimmed: int

    def as_actual(self) -> dict[str, int]:
        return {"allowed_skipped": self.skipped, "allowed_trimmed": self.trimmed}

    def note(self) -> str:
        parts: list[str] = []
        if self.skipped:
            parts.append(f"{self.skipped} allowed skipped")
        if self.trimmed:
            parts.append(f"{self.trimmed} allowed trimmed")
        return f" ({', '.join(parts)})" if parts else ""


def _merge_allowed_ranges(allowed: list[Any]) -> list[tuple[float, float]]:
    """Normalise spec time ranges into sorted, non-overlapping windows."""
    windows: list[tuple[float, float]] = []
    for entry in allowed:
        start = float(entry.start_sec)
        end = float(entry.end_sec)
        if end <= start:
            continue
        windows.append((start, end))
    windows.sort()
    merged: list[tuple[float, float]] = []
    for start, end in windows:
        if merged and start <= merged[-1][1] + 1e-6:
            previous_start, previous_end = merged[-1]
            merged[-1] = (previous_start, max(previous_end, end))
            continue
        merged.append((start, end))
    return merged


def _subtract_allowed(
    segment: dict[str, Any], windows: list[tuple[float, float]]
) -> list[dict[str, Any]]:
    """Return the parts of ``segment`` that no allowed window covers."""
    pieces = [(float(segment["start_sec"]), float(segment["end_sec"]))]
    for window_start, window_end in windows:
        next_pieces: list[tuple[float, float]] = []
        for start, end in pieces:
            if window_end <= start + 1e-6 or window_start >= end - 1e-6:
                next_pieces.append((start, end))
                continue
            if start < window_start - 1e-6:
                next_pieces.append((start, min(end, window_start)))
            if end > window_end + 1e-6:
                next_pieces.append((max(start, window_end), end))
        pieces = next_pieces
        if not pieces:
            break
    residual: list[dict[str, Any]] = []
    for start, end in pieces:
        if end - start <= 1e-6:
            continue
        piece = dict(segment)
        piece["start_sec"] = round(start, 6)
        piece["end_sec"] = round(end, 6)
        piece["duration_sec"] = round(end - start, 6)
        residual.append(piece)
    return residual


def _apply_allowed_ranges(
    segments: list[dict[str, Any]],
    allowed: list[Any],
    *,
    min_duration_sec: float | None = None,
) -> AllowedRangeResult:
    """Exempt detected segments that a spec declares acceptable.

    A segment fully inside an allowed window is dropped.  A segment that only
    partially overlaps one is *trimmed* to the parts outside the window, and
    each remaining part is re-tested against ``min_duration_sec`` — a tail
    silence that reaches 0.1 s past a declared window is no longer reported as
    a 1.1 s silent segment.  Without declared ranges nothing changes.
    """
    if not allowed:
        return AllowedRangeResult(list(segments), 0, 0)
    windows = _merge_allowed_ranges(allowed)
    if not windows:
        return AllowedRangeResult(list(segments), 0, 0)
    floor = float(min_duration_sec) if min_duration_sec is not None else None
    remaining: list[dict[str, Any]] = []
    skipped = 0
    trimmed = 0
    for segment in segments:
        residual = _subtract_allowed(segment, windows)
        if floor is not None:
            residual = [piece for piece in residual if piece["duration_sec"] >= floor - 1e-6]
        if not residual:
            skipped += 1
            continue
        if len(residual) != 1 or abs(residual[0]["duration_sec"] - float(segment["duration_sec"])) > 1e-6:
            trimmed += 1
        remaining.extend(residual)
    remaining.sort(key=lambda item: item["start_sec"])
    return AllowedRangeResult(remaining, skipped, trimmed)


def _analyze_frame_timing(
    times: list[float], fps: float, thresholds: Thresholds
) -> list[dict[str, Any]]:
    if len(times) < 2 or fps <= 0:
        return []
    period = 1.0 / fps
    anomalies: list[dict[str, Any]] = []
    ordered = sorted(times)
    for index in range(1, len(ordered)):
        delta = ordered[index] - ordered[index - 1]
        gap_ratio = delta / period if period > 0 else 0.0
        kind: str | None = None
        if delta <= 1e-6:
            kind = "duplicate_or_non_increasing"
        elif delta > period * thresholds.frame_timing_gap_ratio:
            kind = "gap"
        elif delta < period * 0.5:
            kind = "short_interval"
        if kind:
            anomalies.append(
                {
                    "frame_index": index,
                    "time_sec": round(ordered[index], 6),
                    "delta_sec": round(delta, 6),
                    "gap_frames": round(gap_ratio, 3),
                    "type": kind,
                }
            )
    return anomalies


def run_technical(
    spec: ExpectedSpec,
    thresholds: Thresholds,
    tooling: ffmpeg.Tooling,
    media: ffmpeg.MediaInfo,
    *,
    video_path: str,
) -> tuple[list[CheckResult], TechnicalMeasurements]:
    checks: list[CheckResult] = []
    measurements = TechnicalMeasurements(media=media)
    video = media.video
    audio = media.audio
    layer = config.LAYER_TECHNICAL

    # 1. container -----------------------------------------------------------
    expected_container = spec.video.container
    if expected_container:
        evaluation = _evaluate_container(expected_container, media)
        status = evaluation["status"]
        checks.append(
            make_check(
                "container",
                layer,
                "Container format",
                status,
                expected={"container": expected_container},
                actual={
                    "format_name": media.format_name,
                    "containers": list(media.container_names),
                    "major_brand": media.major_brand,
                    "compatible_brands": media.compatible_brands,
                    "ebml_doc_type": media.ebml_doc_type,
                    "match_level": evaluation["match_level"],
                },
                message=evaluation["message"],
                hard_fail=status is QAStatus.FAIL,
                details={"match_level": evaluation["match_level"]},
            )
        )
    else:
        checks.append(
            make_check(
                "container",
                layer,
                "Container format",
                QAStatus.PASS,
                expected={"container": None},
                actual={
                    "format_name": media.format_name,
                    "containers": list(media.container_names),
                    "major_brand": media.major_brand,
                    "compatible_brands": media.compatible_brands,
                    "ebml_doc_type": media.ebml_doc_type,
                },
                message=f"no expected container; actual {media.format_name}",
            )
        )

    # 2. video stream / codec -------------------------------------------------
    if video is None:
        checks.append(
            make_check(
                "video_stream",
                layer,
                "Video stream & codec",
                QAStatus.FAIL,
                expected={"present": True, "codec": spec.video.codec},
                actual={"present": False},
                message="no video stream detected",
                hard_fail=True,
            )
        )
        for check_id, title in (
            ("resolution", "Resolution"),
            ("fps", "Frame rate"),
            ("frame_count", "Frame count"),
            ("frame_timing", "Frame timing"),
            ("black_frames", "Black frames"),
            ("freeze_frames", "Frozen frames"),
        ):
            checks.append(
                make_check(
                    check_id,
                    layer,
                    title,
                    QAStatus.SKIP,
                    message="no video stream",
                )
            )
    else:
        codec_ok = True
        if spec.video.codec:
            codec_ok = _codec_matches(spec.video.codec, video.codec_name)
        checks.append(
            make_check(
                "video_stream",
                layer,
                "Video stream & codec",
                QAStatus.PASS if codec_ok else QAStatus.FAIL,
                expected={"present": True, "codec": spec.video.codec},
                actual={
                    "present": True,
                    "codec": video.codec_name,
                    "pix_fmt": video.pix_fmt,
                    "bit_rate": video.bit_rate,
                },
                message=(
                    "video stream present"
                    if not spec.video.codec
                    else (
                        f"codec matches {spec.video.codec}"
                        if codec_ok
                        else f"expected video codec {spec.video.codec}, got {video.codec_name}"
                    )
                ),
                hard_fail=not codec_ok,
            )
        )

        # 3. resolution ------------------------------------------------------
        resolution_ok = True
        if spec.video.width is not None and video.width != spec.video.width:
            resolution_ok = False
        if spec.video.height is not None and video.height != spec.video.height:
            resolution_ok = False
        checks.append(
            make_check(
                "resolution",
                layer,
                "Resolution",
                QAStatus.PASS if resolution_ok else QAStatus.FAIL,
                expected={"width": spec.video.width, "height": spec.video.height},
                actual={"width": video.width, "height": video.height},
                tolerance="exact",
                message=(
                    f"resolution {video.width}x{video.height}"
                    if resolution_ok
                    else f"expected {spec.video.width}x{spec.video.height}, got {video.width}x{video.height}"
                ),
                hard_fail=not resolution_ok,
            )
        )

        # 4. fps -------------------------------------------------------------
        actual_fps = video.fps
        if actual_fps is None:
            checks.append(
                make_check(
                    "fps",
                    layer,
                    "Frame rate",
                    QAStatus.FAIL,
                    expected={"fps": spec.video.fps},
                    actual={"fps": None},
                    message="could not determine video frame rate",
                    hard_fail=True,
                )
            )
        elif spec.video.fps is None:
            checks.append(
                make_check(
                    "fps",
                    layer,
                    "Frame rate",
                    QAStatus.PASS,
                    expected={"fps": None},
                    actual={"fps": round(actual_fps, 4)},
                    message=f"no expected fps; actual {actual_fps:.3f}",
                )
            )
        else:
            fps_ok = abs(actual_fps - spec.video.fps) <= thresholds.fps_tolerance
            checks.append(
                make_check(
                    "fps",
                    layer,
                    "Frame rate",
                    QAStatus.PASS if fps_ok else QAStatus.FAIL,
                    expected={"fps": spec.video.fps},
                    actual={"fps": round(actual_fps, 4)},
                    tolerance=thresholds.fps_tolerance,
                    message=(
                        f"fps matches {spec.video.fps}"
                        if fps_ok
                        else f"expected {spec.video.fps} fps, got {actual_fps:.3f}"
                    ),
                    hard_fail=not fps_ok,
                )
            )
        effective_fps = actual_fps or spec.video.fps or 0.0

        # Frame timestamps (used by frame count + timing checks)
        times, timing_error = ffmpeg.frame_times(tooling, video_path, stream_index=video.index)
        timing_error_kind = ffmpeg.error_kind(timing_error) if timing_error else None
        if timing_error:
            measurements.errors["frame_times"] = timing_error
        measurements.frame_times = times
        no_timestamp_frames: int | None = None
        frame_count_query_error: str | None = None
        if not timing_error and not times:
            counted, count_error = ffmpeg.count_video_frames(
                tooling, video_path, stream_index=video.index
            )
            if count_error:
                frame_count_query_error = count_error
                measurements.errors["frame_count"] = count_error
            elif counted is not None and counted > 0:
                no_timestamp_frames = counted
        measured_frames = (
            None
            if timing_error
            else (len(times) if times else no_timestamp_frames)
        )
        measurements.frame_count = measured_frames
        if times:
            frame_count_source = "decoded"
        elif no_timestamp_frames is not None:
            frame_count_source = "decoded_no_timestamps"
        else:
            frame_count_source = None
        if not timing_error and not times:
            if no_timestamp_frames is not None:
                measurements.errors["frame_times"] = (
                    "frame timestamps missing; frame count obtained by decoding"
                )
            elif frame_count_query_error:
                measurements.errors["frame_times"] = (
                    f"frame timestamps missing; {ffmpeg.error_message(frame_count_query_error)}"
                )
            else:
                measurements.errors["frame_times"] = "no decodable video frames"
        if times and effective_fps > 0:
            measurements.timing_anomalies = _analyze_frame_timing(times, effective_fps, thresholds)

        # 5. frame count -----------------------------------------------------
        expected_frames = spec.video.frame_count
        expected_duration = spec.resolved_duration_sec()
        if expected_frames is None and expected_duration is not None and effective_fps > 0:
            expected_frames = round(expected_duration * effective_fps)
        if timing_error and timing_error_kind == "failed":
            error_text = ffmpeg.error_message(timing_error)
            checks.append(
                make_check(
                    "frame_count",
                    layer,
                    "Frame count",
                    QAStatus.FAIL,
                    expected={"frame_count": expected_frames},
                    actual={
                        "frame_count": None,
                        "declared_nb_frames": video.nb_frames,
                        "error": error_text,
                        "error_kind": timing_error_kind,
                    },
                    message=(
                        f"frame count measurement failed: {error_text}; "
                        f"declared nb_frames {video.nb_frames} is diagnostic only, not accepted as measured"
                    ),
                    hard_fail=True,
                    details={
                        "declared_nb_frames": video.nb_frames,
                        "error_kind": timing_error_kind,
                    },
                )
            )
        elif timing_error:
            error_text = ffmpeg.error_message(timing_error)
            checks.append(
                make_check(
                    "frame_count",
                    layer,
                    "Frame count",
                    QAStatus.WARN,
                    expected={"frame_count": expected_frames},
                    actual={
                        "frame_count": None,
                        "declared_nb_frames": video.nb_frames,
                        "error": error_text,
                        "error_kind": timing_error_kind,
                    },
                    message=(
                        f"frame count measurement unavailable: {error_text}; "
                        f"declared nb_frames {video.nb_frames} not verified"
                    ),
                    details={
                        "declared_nb_frames": video.nb_frames,
                        "error_kind": timing_error_kind,
                        "optional": True,
                    },
                )
            )
        elif not times and no_timestamp_frames is None and frame_count_query_error:
            count_failed = ffmpeg.error_kind(frame_count_query_error) == "failed"
            count_message = ffmpeg.error_message(frame_count_query_error)
            checks.append(
                make_check(
                    "frame_count",
                    layer,
                    "Frame count",
                    QAStatus.FAIL if count_failed else QAStatus.WARN,
                    expected={"frame_count": expected_frames},
                    actual={
                        "frame_count": None,
                        "declared_nb_frames": video.nb_frames,
                        "error": count_message,
                        "error_kind": ffmpeg.error_kind(frame_count_query_error),
                    },
                    message=(
                        f"frame count query {'failed' if count_failed else 'unavailable'}: {count_message}; "
                        f"declared nb_frames {video.nb_frames} is diagnostic only"
                    ),
                    hard_fail=count_failed,
                    details={
                        "declared_nb_frames": video.nb_frames,
                        "error_kind": ffmpeg.error_kind(frame_count_query_error),
                    },
                )
            )
        elif not times and no_timestamp_frames is None:
            checks.append(
                make_check(
                    "frame_count",
                    layer,
                    "Frame count",
                    QAStatus.FAIL,
                    expected={"frame_count": expected_frames},
                    actual={
                        "frame_count": None,
                        "declared_nb_frames": video.nb_frames,
                        "error": "no decodable video frames",
                    },
                    message=(
                        f"no decodable video frames; declared nb_frames {video.nb_frames} "
                        "is diagnostic only, not accepted as measured"
                    ),
                    hard_fail=True,
                    details={
                        "declared_nb_frames": video.nb_frames,
                        "error": "no decodable video frames",
                    },
                )
            )
        elif measured_frames is None:
            checks.append(
                make_check(
                    "frame_count",
                    layer,
                    "Frame count",
                    QAStatus.SKIP,
                    expected={"frame_count": expected_frames},
                    actual={"frame_count": None},
                    message="frame count unavailable from ffprobe",
                )
            )
        elif expected_frames is None:
            checks.append(
                make_check(
                    "frame_count",
                    layer,
                    "Frame count",
                    QAStatus.PASS,
                    expected={"frame_count": None},
                    actual={
                        "frame_count": measured_frames,
                        "declared_nb_frames": video.nb_frames,
                        "source": frame_count_source,
                    },
                    message=f"no expected frame count; actual {measured_frames}",
                    details={
                        "declared_nb_frames": video.nb_frames,
                        "source": frame_count_source,
                    },
                )
            )
        else:
            delta = measured_frames - expected_frames
            count_ok = abs(delta) <= thresholds.frame_count_tolerance
            checks.append(
                make_check(
                    "frame_count",
                    layer,
                    "Frame count",
                    QAStatus.PASS if count_ok else QAStatus.FAIL,
                    expected={"frame_count": expected_frames},
                    actual={
                        "frame_count": measured_frames,
                        "declared_nb_frames": video.nb_frames,
                        "delta": delta,
                        "source": frame_count_source,
                    },
                    tolerance=thresholds.frame_count_tolerance,
                    message=(
                        f"frame count matches {expected_frames}"
                        + (
                            " (decoded without container timestamps)"
                            if frame_count_source == "decoded_no_timestamps"
                            else ""
                        )
                        if count_ok
                        else f"expected {expected_frames} frames, got {measured_frames} (delta {delta:+d})"
                    ),
                    hard_fail=not count_ok,
                    details={
                        "declared_nb_frames": video.nb_frames,
                        "source": frame_count_source,
                    },
                )
            )

        # 6. frame timing ----------------------------------------------------
        if timing_error:
            failed = timing_error_kind == "failed"
            error_text = ffmpeg.error_message(timing_error)
            checks.append(
                make_check(
                    "frame_timing",
                    layer,
                    "Frame timing",
                    QAStatus.FAIL if failed else QAStatus.WARN,
                    expected={"max_anomalies": thresholds.max_frame_timing_anomalies},
                    actual={
                        "error": error_text,
                        "error_kind": timing_error_kind,
                        "declared_nb_frames": video.nb_frames,
                    },
                    message=(
                        f"frame timing measurement failed: {error_text}"
                        if failed
                        else f"frame timestamps unavailable: {error_text}"
                    ),
                    hard_fail=failed,
                    details={"optional": not failed, "error_kind": timing_error_kind},
                )
            )
        elif not times and no_timestamp_frames is not None:
            checks.append(
                make_check(
                    "frame_timing",
                    layer,
                    "Frame timing",
                    QAStatus.WARN,
                    expected={"max_anomalies": thresholds.max_frame_timing_anomalies},
                    actual={
                        "frames": no_timestamp_frames,
                        "timestamps_available": False,
                        "declared_nb_frames": video.nb_frames,
                    },
                    message=(
                        f"frame timestamps unavailable ({no_timestamp_frames} frames decoded without PTS); "
                        "timing cannot be verified"
                    ),
                    details={
                        "timestamps_available": False,
                        "decoded_frames": no_timestamp_frames,
                        "optional": True,
                    },
                )
            )
        elif not times and frame_count_query_error:
            checks.append(
                make_check(
                    "frame_timing",
                    layer,
                    "Frame timing",
                    QAStatus.WARN,
                    expected={"max_anomalies": thresholds.max_frame_timing_anomalies},
                    actual={
                        "timestamps_available": False,
                        "error": ffmpeg.error_message(frame_count_query_error),
                    },
                    message=(
                        "frame timestamps unavailable and frame count query failed: "
                        f"{ffmpeg.error_message(frame_count_query_error)}"
                    ),
                    details={"optional": True, "timestamps_available": False},
                )
            )
        elif not times:
            checks.append(
                make_check(
                    "frame_timing",
                    layer,
                    "Frame timing",
                    QAStatus.FAIL,
                    expected={"max_anomalies": thresholds.max_frame_timing_anomalies},
                    actual={"frames": 0, "declared_nb_frames": video.nb_frames},
                    message="no decodable video frames; cannot analyse frame timing",
                    hard_fail=True,
                    details={"declared_nb_frames": video.nb_frames},
                )
            )
        elif len(times) < 2:
            checks.append(
                make_check(
                    "frame_timing",
                    layer,
                    "Frame timing",
                    QAStatus.SKIP,
                    expected={"max_anomalies": thresholds.max_frame_timing_anomalies},
                    actual={"frames": len(times)},
                    message="not enough frames to analyse timing",
                )
            )
        else:
            anomalies = measurements.timing_anomalies
            timing_ok = len(anomalies) <= thresholds.max_frame_timing_anomalies
            first = anomalies[0] if anomalies else None
            checks.append(
                make_check(
                    "frame_timing",
                    layer,
                    "Frame timing",
                    QAStatus.PASS if timing_ok else QAStatus.FAIL,
                    expected={
                        "max_anomalies": thresholds.max_frame_timing_anomalies,
                        "frame_period_sec": round(1.0 / effective_fps, 6) if effective_fps else None,
                        "gap_ratio": thresholds.frame_timing_gap_ratio,
                    },
                    actual={
                        "frame_count": len(times),
                        "anomalies": len(anomalies),
                        "first_anomaly": first,
                    },
                    message=(
                        f"frame timing regular ({len(times)} frames)"
                        if timing_ok
                        else f"{len(anomalies)} frame timing anomaly/anomalies detected"
                    ),
                    start_sec=first["time_sec"] if first else None,
                    hard_fail=not timing_ok,
                    details={"anomalies": anomalies[:50]},
                )
            )

        # 7. black frames ----------------------------------------------------
        black_segments, black_error = ([], None)
        if video is not None:
            black_segments, black_error = ffmpeg.detect_black(
                tooling,
                video_path,
                min_duration_sec=thresholds.black_min_duration_sec,
                pixel_threshold=thresholds.black_pixel_threshold,
                video_stream_index=video.index,
                duration_sec=measurements.duration_sec,
            )
        if black_error:
            measurements.errors["blackdetect"] = black_error
            error_kind = ffmpeg.error_kind(black_error)
            required_failure = error_kind == "failed"
            checks.append(
                make_check(
                    "black_frames",
                    layer,
                    "Black frames",
                    QAStatus.FAIL if required_failure else QAStatus.WARN,
                    expected={"max_segments": 0},
                    actual={"error": ffmpeg.error_message(black_error), "error_kind": error_kind},
                    message=(
                        f"blackdetect failed: {ffmpeg.error_message(black_error)}"
                        if required_failure
                        else f"blackdetect unavailable: {ffmpeg.error_message(black_error)}"
                    ),
                    hard_fail=required_failure,
                    details={"optional": not required_failure, "error_kind": error_kind},
                )
            )
        else:
            allowed_black = _apply_allowed_ranges(
                black_segments,
                spec.allowed_black_ranges,
                min_duration_sec=thresholds.black_min_duration_sec,
            )
            black_segments = allowed_black.segments
            measurements.black_segments = black_segments
            if not black_segments:
                checks.append(
                    make_check(
                        "black_frames",
                        layer,
                        "Black frames",
                        QAStatus.PASS,
                        expected={"max_segments": 0, "min_duration_sec": thresholds.black_min_duration_sec},
                        actual={"segments": [], **allowed_black.as_actual()},
                        tolerance={"min_duration_sec": thresholds.black_min_duration_sec},
                        message="no black segments detected" + allowed_black.note(),
                    )
                )
            else:
                first = black_segments[0]
                status = QAStatus.FAIL if thresholds.hard_fail_black else QAStatus.WARN
                checks.append(
                    make_check(
                        "black_frames",
                        layer,
                        "Black frames",
                        status,
                        expected={"max_segments": 0, "min_duration_sec": thresholds.black_min_duration_sec},
                        actual={
                            "segments": black_segments,
                            "total_duration_sec": round(sum(seg["duration_sec"] for seg in black_segments), 3),
                            **allowed_black.as_actual(),
                        },
                        tolerance={"min_duration_sec": thresholds.black_min_duration_sec},
                        message=f"{len(black_segments)} black segment(s) detected (total "
                        f"{sum(seg['duration_sec'] for seg in black_segments):.2f}s)" + allowed_black.note(),
                        start_sec=first["start_sec"],
                        end_sec=first["end_sec"],
                        hard_fail=status is QAStatus.FAIL,
                    )
                )

        # 8. frozen frames ---------------------------------------------------
        freeze_segments, freeze_error = ffmpeg.detect_freeze(
            tooling,
            video_path,
            min_duration_sec=thresholds.freeze_min_duration_sec,
            noise=thresholds.freeze_noise,
            video_stream_index=video.index,
            duration_sec=measurements.duration_sec,
        )
        if freeze_error:
            measurements.errors["freezedetect"] = freeze_error
            error_kind = ffmpeg.error_kind(freeze_error)
            required_failure = error_kind == "failed"
            checks.append(
                make_check(
                    "freeze_frames",
                    layer,
                    "Frozen frames",
                    QAStatus.FAIL if required_failure else QAStatus.WARN,
                    expected={"max_segments": 0},
                    actual={"error": ffmpeg.error_message(freeze_error), "error_kind": error_kind},
                    message=(
                        f"freezedetect failed: {ffmpeg.error_message(freeze_error)}"
                        if required_failure
                        else f"freezedetect unavailable: {ffmpeg.error_message(freeze_error)}"
                    ),
                    hard_fail=required_failure,
                    details={"optional": not required_failure, "error_kind": error_kind},
                )
            )
        else:
            measurements.freeze_segments = freeze_segments
            if not freeze_segments:
                checks.append(
                    make_check(
                        "freeze_frames",
                        layer,
                        "Frozen frames",
                        QAStatus.PASS,
                        expected={"max_segments": 0, "min_duration_sec": thresholds.freeze_min_duration_sec},
                        actual={"segments": []},
                        tolerance={"min_duration_sec": thresholds.freeze_min_duration_sec},
                        message="no frozen segments detected",
                    )
                )
            else:
                first = freeze_segments[0]
                status = QAStatus.FAIL if thresholds.hard_fail_freeze else QAStatus.WARN
                checks.append(
                    make_check(
                        "freeze_frames",
                        layer,
                        "Frozen frames",
                        status,
                        expected={"max_segments": 0, "min_duration_sec": thresholds.freeze_min_duration_sec},
                        actual={
                            "segments": freeze_segments,
                            "total_duration_sec": round(sum(seg["duration_sec"] for seg in freeze_segments), 3),
                        },
                        tolerance={"min_duration_sec": thresholds.freeze_min_duration_sec},
                        message=f"{len(freeze_segments)} frozen segment(s) detected",
                        start_sec=first["start_sec"],
                        end_sec=first["end_sec"],
                        hard_fail=status is QAStatus.FAIL,
                    )
                )

    # Duration (container / frame based) --------------------------------------
    expected_duration = spec.resolved_duration_sec()
    actual_duration = measurements.duration_sec
    if actual_duration is None:
        checks.append(
            make_check(
                "duration",
                layer,
                "Duration",
                QAStatus.FAIL,
                expected={"duration_sec": expected_duration},
                actual={"duration_sec": None},
                tolerance={"tolerance_sec": thresholds.duration_tolerance_sec},
                message=(
                    "invalid or unavailable media duration (container and stream durations are missing/zero "
                    "and no usable frame timestamps are available)"
                ),
                hard_fail=True,
            )
        )
    elif expected_duration is None:
        checks.append(
            make_check(
                "duration",
                layer,
                "Duration",
                QAStatus.SKIP,
                expected={"duration_sec": None},
                actual={"duration_sec": actual_duration},
                message="no expected duration in spec",
            )
        )
    else:
        delta = actual_duration - expected_duration
        duration_ok = abs(delta) <= thresholds.duration_tolerance_sec
        checks.append(
            make_check(
                "duration",
                layer,
                "Duration",
                QAStatus.PASS if duration_ok else QAStatus.FAIL,
                expected={"duration_sec": expected_duration},
                actual={"duration_sec": round(actual_duration, 6), "delta_sec": round(delta, 6)},
                tolerance={"tolerance_sec": thresholds.duration_tolerance_sec},
                message=(
                    f"duration {actual_duration:.3f}s within ±{thresholds.duration_tolerance_sec:.3f}s "
                    f"of {expected_duration:.3f}s"
                    if duration_ok
                    else f"duration {actual_duration:.3f}s differs from {expected_duration:.3f}s "
                    f"by {delta:+.3f}s (tolerance ±{thresholds.duration_tolerance_sec:.3f}s)"
                ),
                start_sec=0.0,
                end_sec=actual_duration,
                hard_fail=not duration_ok,
            )
        )

    # Audio checks -----------------------------------------------------------
    expected_audio = spec.video.has_audio
    audio_ok = True
    audio_message = ""
    if expected_audio and audio is None:
        audio_ok = False
        audio_message = "expected an audio stream, but none was found"
    elif not expected_audio and audio is not None:
        audio_ok = False
        audio_message = "expected no audio stream, but an audio stream is present"
    checks.append(
        make_check(
            "audio_stream",
            layer,
            "Audio stream",
            QAStatus.PASS if audio_ok else QAStatus.FAIL,
            expected={
                "has_audio": expected_audio,
                "audio_codec": spec.video.audio_codec,
                "sample_rate": spec.video.audio_sample_rate,
                "channels": spec.video.audio_channels,
            },
            actual={
                "has_audio": audio is not None,
                "audio_codec": audio.codec_name if audio else None,
                "sample_rate": audio.sample_rate if audio else None,
                "channels": audio.channels if audio else None,
                "channel_layout": audio.channel_layout if audio else None,
            },
            message=audio_message if not audio_ok else f"audio stream present ({audio.codec_name if audio else 'none'})",
            hard_fail=not audio_ok,
        )
    )

    if audio is not None and expected_audio:
        subproblems: list[str] = []
        if spec.video.audio_codec and not _codec_matches(spec.video.audio_codec, audio.codec_name):
            subproblems.append(f"expected audio codec {spec.video.audio_codec}, got {audio.codec_name}")
        if spec.video.audio_sample_rate is not None and audio.sample_rate != spec.video.audio_sample_rate:
            subproblems.append(f"expected sample rate {spec.video.audio_sample_rate}, got {audio.sample_rate}")
        if spec.video.audio_channels is not None and audio.channels != spec.video.audio_channels:
            subproblems.append(f"expected {spec.video.audio_channels} channel(s), got {audio.channels}")
        if subproblems:
            # Amend the audio stream check to FAIL with the sub-problem details.
            checks[-1] = checks[-1].model_copy(
                update={
                    "status": QAStatus.FAIL,
                    "hard_fail": True,
                    "message": "; ".join(subproblems),
                }
            )

    # 9. silence -------------------------------------------------------------
    if audio is None:
        checks.append(
            make_check(
                "silence",
                layer,
                "Silent segments",
                QAStatus.SKIP,
                message="no audio stream",
            )
        )
    else:
        silence_segments, silence_error = ffmpeg.detect_silence(
            tooling,
            video_path,
            noise_db=thresholds.silence_noise_db,
            min_duration_sec=thresholds.silence_min_duration_sec,
            duration_sec=measurements.duration_sec,
            audio_stream_index=audio.index,
        )
        if silence_error:
            measurements.errors["silencedetect"] = silence_error
            error_kind = ffmpeg.error_kind(silence_error)
            required_failure = error_kind == "failed"
            checks.append(
                make_check(
                    "silence",
                    layer,
                    "Silent segments",
                    QAStatus.FAIL if required_failure else QAStatus.WARN,
                    expected={"max_segments": 0},
                    actual={"error": ffmpeg.error_message(silence_error), "error_kind": error_kind},
                    message=(
                        f"silencedetect failed: {ffmpeg.error_message(silence_error)}"
                        if required_failure
                        else f"silencedetect unavailable: {ffmpeg.error_message(silence_error)}"
                    ),
                    hard_fail=required_failure,
                    details={"optional": not required_failure, "error_kind": error_kind},
                )
            )
        else:
            allowed_silence = _apply_allowed_ranges(
                silence_segments,
                spec.allowed_silence_ranges,
                min_duration_sec=thresholds.silence_min_duration_sec,
            )
            kept = allowed_silence.segments
            measurements.silence_segments = kept
            if not kept:
                checks.append(
                    make_check(
                        "silence",
                        layer,
                        "Silent segments",
                        QAStatus.PASS,
                        expected={"max_segments": 0, "min_duration_sec": thresholds.silence_min_duration_sec},
                        actual={"segments": [], **allowed_silence.as_actual()},
                        tolerance={"noise_db": thresholds.silence_noise_db},
                        message="no silent segments detected" + allowed_silence.note(),
                    )
                )
            else:
                first = kept[0]
                status = QAStatus.FAIL if thresholds.hard_fail_silence else QAStatus.WARN
                checks.append(
                    make_check(
                        "silence",
                        layer,
                        "Silent segments",
                        status,
                        expected={"max_segments": 0, "min_duration_sec": thresholds.silence_min_duration_sec},
                        actual={
                            "segments": kept,
                            "total_duration_sec": round(sum(seg["duration_sec"] for seg in kept), 3),
                            **allowed_silence.as_actual(),
                        },
                        tolerance={"noise_db": thresholds.silence_noise_db},
                        message=f"{len(kept)} silent segment(s) detected" + allowed_silence.note(),
                        start_sec=first["start_sec"],
                        end_sec=first["end_sec"],
                        hard_fail=status is QAStatus.FAIL,
                    )
                )

    # 10. loudness / true peak ----------------------------------------------
    if audio is None:
        for check_id, title in (("loudness_lufs", "Integrated loudness (LUFS)"), ("true_peak", "True peak (dBTP)")):
            checks.append(
                make_check(check_id, layer, title, QAStatus.SKIP, message="no audio stream")
            )
    else:
        loudness, loudness_error = ffmpeg.measure_loudness(
            tooling, video_path, audio_stream_index=audio.index
        )
        measurements.loudness = loudness
        if loudness_error:
            measurements.errors["loudness"] = loudness_error
        if loudness is None or loudness.get("integrated_lufs") is None:
            error_kind = ffmpeg.error_kind(loudness_error)
            required_failure = error_kind == "failed"
            checks.append(
                make_check(
                    "loudness_lufs",
                    layer,
                    "Integrated loudness (LUFS)",
                    QAStatus.FAIL if required_failure else QAStatus.WARN,
                    expected={"target_lufs": thresholds.loudness_target_lufs},
                    actual={
                        "integrated_lufs": None,
                        "error": ffmpeg.error_message(loudness_error) or "no measurement",
                        "error_kind": error_kind,
                    },
                    message=(
                        f"loudness failed: {ffmpeg.error_message(loudness_error) or 'no measurement'}"
                        if required_failure
                        else f"loudness unavailable: {ffmpeg.error_message(loudness_error) or 'no measurement'}"
                    ),
                    hard_fail=required_failure,
                    details={"optional": not required_failure, "error_kind": error_kind},
                )
            )
        else:
            actual_lufs = float(loudness["integrated_lufs"])
            delta = actual_lufs - thresholds.loudness_target_lufs
            lufs_ok = abs(delta) <= thresholds.loudness_tolerance_lu
            checks.append(
                make_check(
                    "loudness_lufs",
                    layer,
                    "Integrated loudness (LUFS)",
                    QAStatus.PASS if lufs_ok else QAStatus.FAIL,
                    expected={"target_lufs": thresholds.loudness_target_lufs},
                    actual={"integrated_lufs": actual_lufs, "loudness_range_lu": loudness.get("loudness_range_lu")},
                    tolerance={"tolerance_lu": thresholds.loudness_tolerance_lu},
                    message=(
                        f"integrated loudness {actual_lufs:.1f} LUFS within ±{thresholds.loudness_tolerance_lu:.1f} "
                        f"of {thresholds.loudness_target_lufs:.1f} LUFS"
                        if lufs_ok
                        else f"integrated loudness {actual_lufs:.1f} LUFS outside "
                        f"{thresholds.loudness_target_lufs:.1f}±{thresholds.loudness_tolerance_lu:.1f} LUFS "
                        f"(delta {delta:+.1f})"
                    ),
                    hard_fail=not lufs_ok,
                    details={"method": loudness.get("method")},
                )
            )
        if loudness is None or loudness.get("true_peak_db") is None:
            error_kind = ffmpeg.error_kind(loudness_error)
            required_failure = error_kind == "failed"
            checks.append(
                make_check(
                    "true_peak",
                    layer,
                    "True peak (dBTP)",
                    QAStatus.FAIL if required_failure else QAStatus.WARN,
                    expected={"max_true_peak_db": thresholds.true_peak_max_db},
                    actual={
                        "true_peak_db": None,
                        "error": ffmpeg.error_message(loudness_error) or "no measurement",
                        "error_kind": error_kind,
                    },
                    message=(
                        f"true peak failed: {ffmpeg.error_message(loudness_error) or 'no measurement'}"
                        if required_failure
                        else f"true peak unavailable: {ffmpeg.error_message(loudness_error) or 'no measurement'}"
                    ),
                    hard_fail=required_failure,
                    details={"optional": not required_failure, "error_kind": error_kind},
                )
            )
        else:
            actual_peak = float(loudness["true_peak_db"])
            peak_ok = actual_peak <= thresholds.true_peak_max_db
            checks.append(
                make_check(
                    "true_peak",
                    layer,
                    "True peak (dBTP)",
                    QAStatus.PASS if peak_ok else QAStatus.FAIL,
                    expected={"max_true_peak_db": thresholds.true_peak_max_db},
                    actual={"true_peak_db": actual_peak},
                    tolerance={"max_db": thresholds.true_peak_max_db},
                    message=(
                        f"true peak {actual_peak:.1f} dBTP <= {thresholds.true_peak_max_db:.1f} dBTP"
                        if peak_ok
                        else f"true peak {actual_peak:.1f} dBTP exceeds {thresholds.true_peak_max_db:.1f} dBTP"
                    ),
                    hard_fail=not peak_ok,
                )
            )

    return checks, measurements
