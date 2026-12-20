"""Layer 4: regression baseline save/compare (including per-segment VMAF/PSNR)."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config, ffmpeg
from .models import (
    CheckResult,
    ExpectedSpec,
    QAError,
    QAStatus,
    Thresholds,
    format_timecode,
    make_check,
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def file_sha256(path: str | Path) -> str | None:
    """Return the SHA-256 hex digest of a file, or ``None`` if unreadable."""

    source = Path(path)
    try:
        digest = hashlib.sha256()
        with source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _reference_record(
    reference_path: str | None,
    reference_sha256: str | None,
    reference_size_bytes: int | None,
) -> dict[str, Any] | None:
    if not reference_path:
        return None
    resolved = Path(reference_path).resolve()
    sha = reference_sha256 if reference_sha256 else file_sha256(resolved)
    size = reference_size_bytes
    if size is None:
        try:
            size = resolved.stat().st_size
        except OSError:
            size = None
    return {"path": str(resolved), "sha256": sha, "size_bytes": size}


def collect_metrics(
    *,
    media: ffmpeg.MediaInfo,
    frame_count: int | None,
    cut_count: int | None,
    loudness: dict[str, Any] | None,
    summary: dict[str, Any] | None = None,
    duration_sec: float | None = None,
) -> dict[str, Any]:
    video = media.video
    effective_duration: float | None = None
    if isinstance(duration_sec, (int, float)) and not isinstance(duration_sec, bool) and duration_sec > 0:
        effective_duration = float(duration_sec)
    elif isinstance(media.duration_sec, (int, float)) and media.duration_sec > 0:
        effective_duration = float(media.duration_sec)
    return {
        "duration_sec": round(effective_duration, 6) if effective_duration is not None else None,
        "frame_count": frame_count,
        "fps": round(video.fps, 6) if video and video.fps else None,
        "cut_count": cut_count,
        "integrated_lufs": round(float(loudness["integrated_lufs"]), 4)
        if loudness and loudness.get("integrated_lufs") is not None
        else None,
        "true_peak_db": round(float(loudness["true_peak_db"]), 4)
        if loudness and loudness.get("true_peak_db") is not None
        else None,
        "score": summary.get("score") if summary else None,
        "status": summary.get("status") if summary else None,
        "hard_failures": summary.get("hard_failure_count") if summary else None,
        "warnings": summary.get("warning_count") if summary else None,
    }


def choose_segments(
    spec: ExpectedSpec,
    detected_cuts: list[dict[str, Any]],
    duration_sec: float | None,
    *,
    max_segments: int,
) -> list[dict[str, Any]]:
    if not duration_sec or duration_sec <= 0:
        return []
    max_segments = max(1, int(max_segments))
    shots = spec.sorted_shots()
    if shots and len(shots) <= max_segments:
        segments: list[dict[str, Any]] = []
        for shot in shots:
            start = max(0.0, min(duration_sec, float(shot.start_sec)))
            end = max(0.0, min(duration_sec, float(shot.end_sec)))
            if end - start > 0.02:
                segments.append({"index": len(segments), "start_sec": start, "end_sec": end})
        if segments:
            return segments
    if shots:
        boundaries: list[float] = [0.0]
        for shot in shots:
            point = float(shot.start_sec)
            if 0.05 < point < duration_sec - 0.05:
                boundaries.append(point)
        boundaries.append(duration_sec)
    else:
        cuts = sorted(
            float(cut["time_sec"])
            for cut in detected_cuts
            if 0.05 < float(cut["time_sec"]) < duration_sec - 0.05
        )
        boundaries = [0.0]
        for point in cuts:
            if point - boundaries[-1] > 0.05:
                boundaries.append(point)
        if duration_sec - boundaries[-1] > 0.05:
            boundaries.append(duration_sec)
        else:
            boundaries[-1] = duration_sec
    if len(boundaries) - 1 > max_segments:
        step = duration_sec / max_segments
        boundaries = [index * step for index in range(max_segments)] + [duration_sec]
    segments = []
    for index in range(len(boundaries) - 1):
        start = boundaries[index]
        end = boundaries[index + 1]
        if end - start > 0.02:
            segments.append({"index": len(segments), "start_sec": round(start, 6), "end_sec": round(end, 6)})
    return segments


def save_baseline_file(
    path: str | Path,
    *,
    video_path: str,
    video_sha256: str | None,
    size_bytes: int | None,
    metrics: dict[str, Any],
    segments: list[dict[str, Any]],
    segment_metrics: list[dict[str, Any]] | None = None,
    reference_path: str | None = None,
    reference_sha256: str | None = None,
    reference_size_bytes: int | None = None,
) -> dict[str, Any]:
    target = Path(path)
    resolved_video = str(Path(video_path).resolve())
    data: dict[str, Any] = {
        "schema_version": config.BASELINE_SCHEMA_VERSION,
        "tool": {"name": config.TOOL_NAME, "version": config.TOOL_VERSION},
        "created_at": utc_now(),
        "video": {
            "path": resolved_video,
            "sha256": video_sha256,
            "size_bytes": size_bytes,
        },
        "reference": _reference_record(reference_path, reference_sha256, reference_size_bytes),
        "metrics": dict(metrics),
        "segments": list(segments),
        "segment_metrics": list(segment_metrics or []),
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf8")
    except OSError as exc:
        raise QAError(f"cannot write baseline file {target}: {exc}") from exc
    return data


def load_baseline(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    if not source.is_file():
        raise QAError(f"baseline file not found: {source}")
    try:
        data = json.loads(source.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise QAError(f"cannot read baseline file {source}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("metrics"), dict):
        raise QAError(f"invalid baseline file {source}: missing metrics object")
    version = data.get("schema_version", config.BASELINE_SCHEMA_VERSION)
    if version != config.BASELINE_SCHEMA_VERSION:
        raise QAError(f"unsupported baseline schema_version {version!r} in {source}")
    for key in ("video", "reference"):
        if key in data and data[key] is not None and not isinstance(data[key], dict):
            raise QAError(f"invalid baseline file {source}: {key} must be an object or null")
    for key in ("segments", "segment_metrics"):
        if key in data:
            value = data[key]
            if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
                raise QAError(f"invalid baseline file {source}: {key} must be a list of objects")
    metrics = data["metrics"]
    numeric_keys = ("duration_sec", "integrated_lufs", "true_peak_db", "fps", "score")
    int_keys = ("frame_count", "cut_count", "hard_failures", "warnings")
    for key in numeric_keys:
        value = metrics.get(key)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise QAError(f"invalid baseline file {source}: metric {key!r} must be a finite number")
    for key in int_keys:
        value = metrics.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise QAError(f"invalid baseline file {source}: metric {key!r} must be an integer")
    status = metrics.get("status")
    if status is not None and not isinstance(status, str):
        raise QAError(f"invalid baseline file {source}: metric 'status' must be a string")
    comparable = (
        "duration_sec",
        "frame_count",
        "cut_count",
        "integrated_lufs",
        "true_peak_db",
    )
    if not any(metrics.get(key) is not None for key in comparable):
        raise QAError(
            f"invalid baseline file {source}: no comparable metrics "
            f"(need at least one of {', '.join(comparable)})"
        )
    return data


def _regression_status(is_regression: bool, thresholds: Thresholds) -> QAStatus:
    if not is_regression:
        return QAStatus.PASS
    return QAStatus.FAIL if thresholds.baseline_fail_on_regression else QAStatus.WARN


def _scalar_check(
    check_id: str,
    name: str,
    *,
    baseline_value: Any,
    current_value: Any,
    tolerance: Any,
    delta: Any,
    is_regression: bool,
    message_pass: str,
    message_fail: str,
    thresholds: Thresholds,
    regressions: list[dict[str, Any]],
    metric_key: str,
) -> CheckResult:
    if baseline_value is None or current_value is None:
        return make_check(
            check_id,
            config.LAYER_BASELINE,
            name,
            QAStatus.SKIP,
            expected={"baseline": baseline_value},
            actual={"current": current_value},
            tolerance=tolerance,
            message="metric unavailable in baseline or current run",
        )
    status = _regression_status(is_regression, thresholds)
    message = message_fail if is_regression else message_pass
    if is_regression:
        regressions.append(
            {
                "metric": metric_key,
                "check_id": check_id,
                "baseline": baseline_value,
                "current": current_value,
                "delta": delta,
                "tolerance": tolerance,
                "status": status.value,
                "message": message,
            }
        )
    return make_check(
        check_id,
        config.LAYER_BASELINE,
        name,
        status,
        expected={"baseline": baseline_value},
        actual={"current": current_value, "delta": delta},
        tolerance=tolerance,
        message=message,
        hard_fail=status is QAStatus.FAIL,
    )


def _compare_scalar_metrics(
    baseline_metrics: dict[str, Any],
    current_metrics: dict[str, Any],
    thresholds: Thresholds,
    regressions: list[dict[str, Any]],
) -> list[CheckResult]:
    checks: list[CheckResult] = []
    b_dur = baseline_metrics.get("duration_sec")
    c_dur = current_metrics.get("duration_sec")
    dur_delta = round(float(c_dur) - float(b_dur), 4) if b_dur is not None and c_dur is not None else None
    dur_tol = thresholds.duration_regression_tolerance_sec
    checks.append(
        _scalar_check(
            "baseline_duration",
            "Baseline duration",
            baseline_value=b_dur,
            current_value=c_dur,
            tolerance=dur_tol,
            delta=dur_delta,
            is_regression=dur_delta is not None and abs(dur_delta) > dur_tol,
            message_pass=f"duration unchanged within ±{dur_tol:.3f}s (delta {dur_delta:+.4f}s)"
            if dur_delta is not None
            else "duration matches",
            message_fail=(
                f"duration regressed by {dur_delta:+.4f}s (tolerance ±{dur_tol:.3f}s)"
                if dur_delta is not None
                else "duration unavailable in baseline or current run"
            ),
            thresholds=thresholds,
            regressions=regressions,
            metric_key="duration_sec",
        )
    )
    b_frames = baseline_metrics.get("frame_count")
    c_frames = current_metrics.get("frame_count")
    frame_delta = int(c_frames) - int(b_frames) if b_frames is not None and c_frames is not None else None
    frame_tol = thresholds.frame_count_regression_tolerance
    checks.append(
        _scalar_check(
            "baseline_frame_count",
            "Baseline frame count",
            baseline_value=b_frames,
            current_value=c_frames,
            tolerance=frame_tol,
            delta=frame_delta,
            is_regression=frame_delta is not None and abs(frame_delta) > frame_tol,
            message_pass=f"frame count unchanged (delta {frame_delta:+d})" if frame_delta is not None else "frame count matches",
            message_fail=(
                f"frame count regressed by {frame_delta:+d} (tolerance ±{frame_tol})"
                if frame_delta is not None
                else "frame count unavailable in baseline or current run"
            ),
            thresholds=thresholds,
            regressions=regressions,
            metric_key="frame_count",
        )
    )
    b_cuts = baseline_metrics.get("cut_count")
    c_cuts = current_metrics.get("cut_count")
    cut_delta = int(c_cuts) - int(b_cuts) if b_cuts is not None and c_cuts is not None else None
    cut_tol = thresholds.cut_count_regression_tolerance
    checks.append(
        _scalar_check(
            "baseline_cut_count",
            "Baseline cut count",
            baseline_value=b_cuts,
            current_value=c_cuts,
            tolerance=cut_tol,
            delta=cut_delta,
            is_regression=cut_delta is not None and abs(cut_delta) > cut_tol,
            message_pass=f"cut count unchanged (delta {cut_delta:+d})" if cut_delta is not None else "cut count matches",
            message_fail=(
                f"cut count changed by {cut_delta:+d} (tolerance ±{cut_tol})"
                if cut_delta is not None
                else "cut count unavailable in baseline or current run"
            ),
            thresholds=thresholds,
            regressions=regressions,
            metric_key="cut_count",
        )
    )
    b_lufs = baseline_metrics.get("integrated_lufs")
    c_lufs = current_metrics.get("integrated_lufs")
    lufs_delta = round(float(c_lufs) - float(b_lufs), 3) if b_lufs is not None and c_lufs is not None else None
    lufs_tol = thresholds.loudness_regression_tolerance_lu
    checks.append(
        _scalar_check(
            "baseline_loudness",
            "Baseline integrated loudness",
            baseline_value=b_lufs,
            current_value=c_lufs,
            tolerance=lufs_tol,
            delta=lufs_delta,
            is_regression=lufs_delta is not None and abs(lufs_delta) > lufs_tol,
            message_pass=f"loudness unchanged within ±{lufs_tol:.1f} LU (delta {lufs_delta:+.2f} LU)"
            if lufs_delta is not None
            else "loudness matches",
            message_fail=(
                f"loudness regressed by {lufs_delta:+.2f} LU (tolerance ±{lufs_tol:.1f} LU)"
                if lufs_delta is not None
                else "loudness unavailable in baseline or current run"
            ),
            thresholds=thresholds,
            regressions=regressions,
            metric_key="integrated_lufs",
        )
    )
    b_tp = baseline_metrics.get("true_peak_db")
    c_tp = current_metrics.get("true_peak_db")
    tp_delta = round(float(c_tp) - float(b_tp), 3) if b_tp is not None and c_tp is not None else None
    tp_tol = thresholds.true_peak_regression_tolerance_db
    checks.append(
        _scalar_check(
            "baseline_true_peak",
            "Baseline true peak",
            baseline_value=b_tp,
            current_value=c_tp,
            tolerance=tp_tol,
            delta=tp_delta,
            is_regression=tp_delta is not None and tp_delta > tp_tol,
            message_pass=f"true peak unchanged (delta {tp_delta:+.2f} dB)"
            if tp_delta is not None
            else "true peak matches",
            message_fail=(
                f"true peak increased by {tp_delta:+.2f} dB (tolerance +{tp_tol:.1f} dB)"
                if tp_delta is not None
                else "true peak unavailable in baseline or current run"
            ),
            thresholds=thresholds,
            regressions=regressions,
            metric_key="true_peak_db",
        )
    )
    return checks


def _segment_baseline_map(baseline: dict[str, Any]) -> dict[int, dict[str, Any]]:
    mapping: dict[int, dict[str, Any]] = {}
    stored = baseline.get("segment_metrics")
    if isinstance(stored, list):
        for index, entry in enumerate(stored):
            if isinstance(entry, dict):
                key = int(entry.get("index", index))
                mapping[key] = entry
    segments = baseline.get("segments")
    if isinstance(segments, list):
        for index, entry in enumerate(segments):
            if not isinstance(entry, dict):
                continue
            key = int(entry.get("index", index))
            if any(metric in entry for metric in ("vmaf", "psnr_db", "psnr_infinite")):
                mapping.setdefault(key, entry)
    return mapping


def _compare_segments(
    *,
    baseline: dict[str, Any],
    baseline_path: str,
    thresholds: Thresholds,
    tooling: ffmpeg.Tooling,
    current_video_path: str,
    current_metrics: dict[str, Any],
    duration_sec: float | None,
    spec: ExpectedSpec,
    detected_cuts: list[dict[str, Any]],
    width: int | None,
    height: int | None,
    reference_path: str | None,
    regressions: list[dict[str, Any]],
) -> tuple[list[CheckResult], dict[str, Any]]:
    notes: list[str] = []
    segments_raw = baseline.get("segments")
    segments: list[dict[str, Any]] = []
    if isinstance(segments_raw, list):
        for index, entry in enumerate(segments_raw):
            if not isinstance(entry, dict):
                continue
            try:
                start = float(entry["start_sec"])
                end = float(entry["end_sec"])
            except (KeyError, TypeError, ValueError):
                continue
            if end > start:
                segments.append({"index": int(entry.get("index", index)), "start_sec": start, "end_sec": end})
    if not segments:
        segments = choose_segments(
            spec, detected_cuts, duration_sec, max_segments=thresholds.max_metric_segments
        )
        if segments:
            notes.append("baseline had no stored segment boundaries; used current cut/expected-shot segments")
    baseline_reference = baseline.get("reference")
    baseline_reference_path = (
        baseline_reference.get("path") if isinstance(baseline_reference, dict) else None
    )
    baseline_reference_sha = (
        baseline_reference.get("sha256") if isinstance(baseline_reference, dict) else None
    )
    baseline_video_info = baseline.get("video") if isinstance(baseline.get("video"), dict) else {}
    baseline_video = baseline_video_info.get("path")
    baseline_video_sha = baseline_video_info.get("sha256")
    chosen_reference: str | None = None
    reference_kind: str | None = None
    expected_reference_sha: str | None = None
    integrity_required = False
    if reference_path:
        chosen_reference = reference_path
        reference_kind = "explicit_reference"
        if isinstance(baseline_reference_path, str) and baseline_reference_path:
            integrity_required = True
            expected_reference_sha = (
                baseline_reference_sha
                if isinstance(baseline_reference_sha, str) and baseline_reference_sha
                else None
            )
            if expected_reference_sha is None:
                notes.append("baseline has no stored reference checksum; cannot verify explicit reference integrity")
        else:
            notes.append("baseline has no stored reference record; explicit reference is used for floor comparison")
    elif isinstance(baseline_reference_path, str) and baseline_reference_path:
        chosen_reference = baseline_reference_path
        reference_kind = "baseline_reference"
        integrity_required = True
        expected_reference_sha = (
            baseline_reference_sha
            if isinstance(baseline_reference_sha, str) and baseline_reference_sha
            else None
        )
        if expected_reference_sha is None:
            notes.append("baseline reference record has no sha256; cannot verify reference integrity")
    elif isinstance(baseline_video, str) and baseline_video:
        chosen_reference = baseline_video
        reference_kind = "baseline_video"
        integrity_required = True
        expected_reference_sha = (
            baseline_video_sha
            if isinstance(baseline_video_sha, str) and baseline_video_sha
            else None
        )
        if expected_reference_sha is None:
            notes.append("baseline video record has no sha256; cannot verify reference integrity")

    info: dict[str, Any] = {
        "segments": segments,
        "segment_metrics": [],
        "reference_path": chosen_reference,
        "reference_kind": reference_kind,
        "baseline_path": baseline_path,
        "notes": notes,
        "reference_integrity": {
            "status": "missing",
            "reference_path": chosen_reference,
            "reference_kind": reference_kind,
            "expected_sha256": expected_reference_sha,
            "actual_sha256": None,
            "message": "",
        },
    }
    integrity_status = "missing"
    integrity_message = ""
    actual_reference_sha: str | None = None
    if not chosen_reference:
        integrity_message = "no reference video recorded in baseline or supplied"
    elif not Path(chosen_reference).is_file():
        integrity_status = "missing"
        integrity_message = f"reference video not found: {chosen_reference}"
    else:
        actual_reference_sha = file_sha256(chosen_reference)
        info["reference_integrity"]["actual_sha256"] = actual_reference_sha
        reference_resolved = Path(chosen_reference).resolve()
        current_resolved = Path(current_video_path).resolve()
        same_path = reference_resolved == current_resolved
        current_video_sha = actual_reference_sha if same_path else file_sha256(current_video_path)
        same_content = bool(
            actual_reference_sha and current_video_sha and actual_reference_sha == current_video_sha
        )
        proof_sha = expected_reference_sha
        if proof_sha is None and not (
            isinstance(baseline_reference_path, str) and baseline_reference_path
        ):
            proof_sha = baseline_video_sha if isinstance(baseline_video_sha, str) else None
        if (
            reference_kind == "explicit_reference"
            and (same_path or same_content)
            and (not proof_sha or actual_reference_sha != proof_sha)
        ):
            integrity_status = "self_reference"
            integrity_message = (
                "refusing baseline comparison: --reference resolves to the same file/content as the "
                "current video and baseline has no matching stored checksum to prove it is the original"
            )
        elif expected_reference_sha:
            if actual_reference_sha != expected_reference_sha:
                integrity_status = "invalid"
                integrity_message = (
                    "baseline invalid: reference video content changed "
                    f"(expected sha256 {expected_reference_sha[:12]}..., "
                    f"actual {str(actual_reference_sha)[:12]}...)"
                )
            else:
                integrity_status = "ok"
                integrity_message = "reference video matches stored checksum"
        elif integrity_required:
            integrity_status = "unverified"
            integrity_message = "baseline reference checksum unavailable; cannot verify reference integrity"
        elif proof_sha and actual_reference_sha == proof_sha:
            integrity_status = "ok"
            integrity_message = "explicit reference matches stored baseline video checksum"
        else:
            integrity_status = "ok"
            integrity_message = "explicit reference supplied; baseline has no stored reference checksum to verify"
    info["reference_integrity"]["status"] = integrity_status
    info["reference_integrity"]["message"] = integrity_message
    if integrity_status in ("missing", "invalid", "unverified", "self_reference"):
        notes.append(integrity_message)

    if integrity_status == "ok":
        integrity_status_for_check = QAStatus.PASS
        integrity_hard = False
    elif integrity_status in ("invalid", "self_reference"):
        integrity_status_for_check = (
            QAStatus.FAIL if thresholds.baseline_fail_on_regression else QAStatus.WARN
        )
        integrity_hard = integrity_status_for_check is QAStatus.FAIL
    else:
        integrity_status_for_check = QAStatus.WARN
        integrity_hard = False
    if integrity_status in ("invalid", "self_reference"):
        regressions.append(
            {
                "metric": "reference_integrity",
                "check_id": "baseline_reference",
                "status": integrity_status_for_check.value,
                "reference_kind": reference_kind,
                "reference_path": chosen_reference,
                "expected_sha256": expected_reference_sha,
                "actual_sha256": actual_reference_sha,
                "message": integrity_message,
            }
        )
    integrity_check = make_check(
        "baseline_reference",
        config.LAYER_BASELINE,
        "Baseline reference integrity",
        integrity_status_for_check,
        expected={
            "reference_kind": reference_kind,
            "reference_path": chosen_reference,
            "sha256": expected_reference_sha,
        },
        actual={"reference_path": chosen_reference, "sha256": actual_reference_sha},
        message=integrity_message,
        hard_fail=integrity_hard,
        details={
            "status": integrity_status,
            "reference_kind": reference_kind,
            "integrity_required": integrity_required,
        },
    )
    if not segments:
        return [
            integrity_check,
            make_check(
                "baseline_segments",
                config.LAYER_BASELINE,
                "Baseline per-segment VMAF/PSNR",
                QAStatus.SKIP,
                message="no segments available for per-segment metrics",
                details={"notes": notes},
            ),
        ], info
    if integrity_status != "ok":
        return [
            integrity_check,
            make_check(
                "baseline_segments",
                config.LAYER_BASELINE,
                "Baseline per-segment VMAF/PSNR",
                QAStatus.SKIP,
                actual={"segments": len(segments), "reference_status": integrity_status},
                message=f"per-segment metrics skipped: {integrity_message}",
                details={"notes": notes, "reference_integrity": info["reference_integrity"]},
            ),
        ], info

    computed = ffmpeg.segment_similarity_metrics(
        tooling,
        current_video_path,
        chosen_reference,
        segments,
        width=width,
        height=height,
    )
    vmaf_unavailable = not ffmpeg.supports_filter(tooling, "libvmaf")
    psnr_unavailable = not ffmpeg.supports_filter(tooling, "psnr")
    if vmaf_unavailable:
        notes.append("libvmaf filter unavailable; VMAF skipped")
    if psnr_unavailable:
        notes.append("psnr filter unavailable; PSNR skipped")
    stored_map = _segment_baseline_map(baseline)
    rows: list[dict[str, Any]] = []
    for entry in computed:
        index = int(entry.get("index", len(rows)))
        stored = stored_map.get(index, {})
        start = float(entry["start_sec"])
        end = float(entry["end_sec"])
        row: dict[str, Any] = {
            "index": index,
            "start_sec": round(start, 4),
            "end_sec": round(end, 4),
            "timecode": f"{format_timecode(start)} - {format_timecode(end)}",
            "current_vmaf": entry.get("vmaf"),
            "baseline_vmaf": stored.get("vmaf") if isinstance(stored.get("vmaf"), (int, float)) else None,
            "vmaf_delta": None,
            "current_psnr_db": entry.get("psnr_db"),
            "current_psnr_infinite": bool(entry.get("psnr_infinite")),
            "baseline_psnr_db": stored.get("psnr_db") if isinstance(stored.get("psnr_db"), (int, float)) else None,
            "baseline_psnr_infinite": bool(stored.get("psnr_infinite")),
            "psnr_delta": None,
            "status": QAStatus.PASS.value,
            "message": "",
        }
        problems: list[str] = []
        warnings: list[str] = []
        failed_metrics: list[str] = []
        current_vmaf = entry.get("vmaf")
        baseline_vmaf = row["baseline_vmaf"]
        if current_vmaf is not None:
            if baseline_vmaf is not None:
                delta = round(float(current_vmaf) - float(baseline_vmaf), 3)
                row["vmaf_delta"] = delta
                if -delta > thresholds.vmaf_regression_tolerance:
                    problems.append(
                        f"VMAF dropped {delta:+.2f} (baseline {baseline_vmaf:.2f} -> {current_vmaf:.2f})"
                    )
            elif float(current_vmaf) < thresholds.baseline_min_vmaf:
                problems.append(
                    f"VMAF {float(current_vmaf):.2f} below minimum {thresholds.baseline_min_vmaf:.2f}"
                )
        else:
            error = entry.get("vmaf_error")
            kind = ffmpeg.error_kind(error) if error else None
            if vmaf_unavailable or kind == "unavailable":
                pass
            elif error:
                failed_metrics.append(f"VMAF failed: {ffmpeg.error_message(error)[:200]}")
        current_psnr = entry.get("psnr_db")
        current_psnr_inf = row["current_psnr_infinite"]
        baseline_psnr = row["baseline_psnr_db"]
        baseline_psnr_inf = row["baseline_psnr_infinite"]
        if current_psnr_inf or current_psnr is not None:
            if baseline_psnr is not None:
                if current_psnr_inf:
                    row["psnr_delta"] = None
                elif baseline_psnr_inf:
                    warnings.append("PSNR improved from infinite (identical) to finite")
                else:
                    delta = round(float(current_psnr) - float(baseline_psnr), 3)
                    row["psnr_delta"] = delta
                    if -delta > thresholds.psnr_regression_tolerance_db:
                        problems.append(
                            f"PSNR dropped {delta:+.2f} dB (baseline {baseline_psnr:.2f} -> {current_psnr:.2f})"
                        )
            elif baseline_psnr_inf:
                if not current_psnr_inf:
                    problems.append("PSNR dropped from infinite (identical) to finite")
            elif current_psnr is not None and float(current_psnr) < thresholds.baseline_min_psnr_db:
                problems.append(
                    f"PSNR {float(current_psnr):.2f} dB below minimum {thresholds.baseline_min_psnr_db:.2f} dB"
                )
        else:
            error = entry.get("psnr_error")
            kind = ffmpeg.error_kind(error) if error else None
            if psnr_unavailable or kind == "unavailable":
                pass
            elif error:
                failed_metrics.append(f"PSNR failed: {ffmpeg.error_message(error)[:200]}")
        computed_any = (
            current_vmaf is not None
            or current_psnr_inf
            or (current_psnr is not None and not psnr_unavailable)
        )
        if problems or failed_metrics:
            row["status"] = QAStatus.FAIL.value
            row["message"] = "; ".join(problems + failed_metrics)
            regressions.append(
                {
                    "metric": "segment_metrics",
                    "check_id": "baseline_segments",
                    "segment_index": index,
                    "start_sec": row["start_sec"],
                    "end_sec": row["end_sec"],
                    "current_vmaf": current_vmaf,
                    "baseline_vmaf": baseline_vmaf,
                    "current_psnr_db": current_psnr,
                    "baseline_psnr_db": baseline_psnr,
                    "status": QAStatus.FAIL.value,
                    "message": row["message"],
                }
            )
        elif warnings:
            row["status"] = QAStatus.WARN.value
            row["message"] = "; ".join(warnings)
        elif not computed_any:
            row["status"] = QAStatus.SKIP.value
            row["message"] = "no metric available"
        else:
            row["status"] = QAStatus.PASS.value
            skipped_notes = []
            if vmaf_unavailable:
                skipped_notes.append("VMAF skipped (libvmaf unavailable)")
            if psnr_unavailable:
                skipped_notes.append("PSNR skipped (psnr filter unavailable)")
            row["message"] = "segment metrics within tolerance" + (
                f" ({'; '.join(skipped_notes)})" if skipped_notes else ""
            )
        rows.append(row)
    info["segment_metrics"] = rows
    fails = [row for row in rows if row["status"] == QAStatus.FAIL.value]
    warns = [row for row in rows if row["status"] == QAStatus.WARN.value]
    computed_rows = [row for row in rows if row["status"] in (QAStatus.PASS.value, QAStatus.FAIL.value)]
    if fails:
        status = QAStatus.FAIL if thresholds.baseline_fail_on_regression else QAStatus.WARN
        hard_fail = thresholds.baseline_fail_on_regression
        message = f"{len(fails)} of {len(rows)} segment(s) show VMAF/PSNR degradation or metric failure"
    elif warns:
        status = QAStatus.WARN
        hard_fail = False
        message = f"{len(warns)} of {len(rows)} segment(s) had unavailable or failed metrics"
    elif not computed_rows:
        status = QAStatus.SKIP
        hard_fail = False
        message = "no segment metrics could be computed"
    else:
        status = QAStatus.PASS
        hard_fail = False
        message = f"all {len(computed_rows)} scored segment(s) within VMAF/PSNR tolerance"
    first_fail = fails[0] if fails else None
    check = make_check(
        "baseline_segments",
        config.LAYER_BASELINE,
        "Baseline per-segment VMAF/PSNR",
        status,
        expected={
            "vmaf_regression_tolerance": thresholds.vmaf_regression_tolerance,
            "psnr_regression_tolerance_db": thresholds.psnr_regression_tolerance_db,
            "min_vmaf": thresholds.baseline_min_vmaf,
            "min_psnr_db": thresholds.baseline_min_psnr_db,
            "reference_kind": reference_kind,
        },
        actual={"segments": len(rows), "failed": len(fails), "warned": len(warns)},
        tolerance={
            "vmaf": thresholds.vmaf_regression_tolerance,
            "psnr_db": thresholds.psnr_regression_tolerance_db,
        },
        message=message,
        start_sec=first_fail["start_sec"] if first_fail else None,
        end_sec=first_fail["end_sec"] if first_fail else None,
        hard_fail=hard_fail,
        details={
            "reference_path": chosen_reference,
            "vmaf_unavailable": vmaf_unavailable,
            "psnr_unavailable": psnr_unavailable,
            "notes": notes,
        },
    )
    return [integrity_check, check], info


def compare_baseline(
    baseline_path: str,
    *,
    current_video_path: str,
    current_metrics: dict[str, Any],
    thresholds: Thresholds,
    tooling: ffmpeg.Tooling,
    duration_sec: float | None,
    spec: ExpectedSpec,
    detected_cuts: list[dict[str, Any]],
    width: int | None,
    height: int | None,
    reference_path: str | None = None,
) -> tuple[list[CheckResult], dict[str, Any]]:
    baseline = load_baseline(baseline_path)
    baseline_metrics = baseline.get("metrics") or {}
    regressions: list[dict[str, Any]] = []
    checks = _compare_scalar_metrics(baseline_metrics, current_metrics, thresholds, regressions)
    segment_checks, segment_info = _compare_segments(
        baseline=baseline,
        baseline_path=str(Path(baseline_path).resolve()),
        thresholds=thresholds,
        tooling=tooling,
        current_video_path=current_video_path,
        current_metrics=current_metrics,
        duration_sec=duration_sec,
        spec=spec,
        detected_cuts=detected_cuts,
        width=width,
        height=height,
        reference_path=reference_path,
        regressions=regressions,
    )
    checks.extend(segment_checks)
    deltas: dict[str, Any] = {}
    for key in ("duration_sec", "frame_count", "cut_count", "integrated_lufs", "true_peak_db"):
        left = baseline_metrics.get(key)
        right = current_metrics.get(key)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            deltas[key] = round(float(right) - float(left), 4)
        else:
            deltas[key] = None
    info: dict[str, Any] = {
        "compared": True,
        "path": str(Path(baseline_path).resolve()),
        "baseline_created_at": baseline.get("created_at"),
        "baseline_video_path": (baseline.get("video") or {}).get("path")
        if isinstance(baseline.get("video"), dict)
        else None,
        "current_video_path": str(Path(current_video_path).resolve()),
        "metrics": {
            "baseline": baseline_metrics,
            "current": current_metrics,
            "deltas": deltas,
        },
        "regressions": regressions,
        **segment_info,
    }
    return checks, info


def build_baseline_save_payload(
    *,
    video_path: str,
    video_sha256: str | None,
    size_bytes: int | None,
    metrics: dict[str, Any],
    segments: list[dict[str, Any]],
    segment_metrics: list[dict[str, Any]] | None = None,
    reference_path: str | None = None,
    reference_sha256: str | None = None,
    reference_size_bytes: int | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": config.BASELINE_SCHEMA_VERSION,
        "tool": {"name": config.TOOL_NAME, "version": config.TOOL_VERSION},
        "created_at": utc_now(),
        "video": {
            "path": str(Path(video_path).resolve()),
            "sha256": video_sha256,
            "size_bytes": size_bytes,
        },
        "reference": _reference_record(reference_path, reference_sha256, reference_size_bytes),
        "metrics": dict(metrics),
        "segments": list(segments),
        "segment_metrics": list(segment_metrics or []),
    }


def write_baseline(path: str | Path, payload: dict[str, Any]) -> Path:
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf8")
    except OSError as exc:
        raise QAError(f"cannot write baseline file {target}: {exc}") from exc
    return target


def compute_segment_metrics_for_save(
    tooling: ffmpeg.Tooling,
    current_video_path: str,
    reference_path: str | None,
    segments: list[dict[str, Any]],
    *,
    width: int | None,
    height: int | None,
) -> list[dict[str, Any]]:
    if not reference_path or not segments or not Path(reference_path).is_file():
        return []
    return ffmpeg.segment_similarity_metrics(
        tooling, current_video_path, reference_path, segments, width=width, height=height
    )


__all__ = [
    "build_baseline_save_payload",
    "choose_segments",
    "collect_metrics",
    "compare_baseline",
    "compute_segment_metrics_for_save",
    "load_baseline",
    "save_baseline_file",
    "write_baseline",
]
