"""Layer 2: edit-structure reconciliation (cuts, subtitles, audio, sync, ASR)."""

from __future__ import annotations

from typing import Any

from . import config, ffmpeg
from .asr import reconcile_asr
from .cuts import detect_cuts
from .models import (
    CheckResult,
    ExpectedSpec,
    QAStatus,
    Thresholds,
    format_timecode,
    make_check,
)
from .subtitles import reconcile_subtitles
from .technical import TechnicalMeasurements


def _overlap(start_a: float, end_a: float, start_b: float, end_b: float) -> float:
    return max(0.0, min(end_a, end_b) - max(start_a, start_b))


def _activity_from_silence(
    silences: list[dict[str, Any]], duration: float
) -> list[tuple[float, float]]:
    activity: list[tuple[float, float]] = []
    cursor = 0.0
    for segment in sorted(silences, key=lambda item: item["start_sec"]):
        start = max(0.0, float(segment["start_sec"]))
        end = min(duration, float(segment["end_sec"]))
        if start > cursor + 0.01:
            activity.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < duration - 0.01:
        activity.append((cursor, duration))
    return activity


def _cut_frame(cut: dict[str, Any], fps: float) -> int | None:
    frame = cut.get("frame")
    if isinstance(frame, bool):
        frame = None
    if isinstance(frame, (int, float)):
        return round(float(frame))
    if fps > 0:
        return round(float(cut["time_sec"]) * fps)
    return None


def _cut_tolerance(cut_spec: Any, thresholds: Thresholds, fps: float) -> dict[str, Any]:
    """Return the effective cut tolerance: explicit seconds or frame coordinates."""

    if cut_spec is not None and getattr(cut_spec, "tolerance_sec", None) is not None:
        seconds = float(cut_spec.tolerance_sec)
        return {"mode": "seconds", "seconds": seconds, "tolerance_sec": seconds}
    if thresholds.cut_tolerance_sec is not None:
        seconds = float(thresholds.cut_tolerance_sec)
        return {"mode": "seconds", "seconds": seconds, "tolerance_sec": seconds}
    frames = float(thresholds.cut_tolerance_frames)
    seconds = frames / fps if fps > 0 else 0.0
    return {"mode": "frames", "frames": frames, "seconds": seconds, "tolerance_sec": seconds}


def _reconcile_cuts(
    spec: ExpectedSpec,
    thresholds: Thresholds,
    tooling: ffmpeg.Tooling,
    media: ffmpeg.MediaInfo,
    video_path: str,
    cut_detector_mode: str,
) -> tuple[list[CheckResult], dict[str, Any], list[dict[str, Any]]]:
    checks: list[CheckResult] = []
    events: dict[str, Any] = {
        "expected": [],
        "detected": [],
        "rows": [],
        "detector": None,
        "attempts": [],
        "error": None,
        "tolerance_sec": None,
        "soft_transitions": [],
        "near_threshold": [],
    }
    if media.video is None:
        checks.append(
            make_check(
                "scene_cuts",
                config.LAYER_STRUCTURE,
                "Scene cut reconciliation",
                QAStatus.SKIP,
                message="no video stream",
            )
        )
        return checks, events, []
    fps = media.video.fps or spec.video.fps or 24.0
    default_tolerance = _cut_tolerance(None, thresholds, fps)
    tolerance = float(default_tolerance["seconds"])
    events["tolerance"] = default_tolerance
    events["tolerance_sec"] = round(tolerance, 6)
    detection = detect_cuts(
        tooling,
        video_path,
        fps,
        thresholds,
        mode=cut_detector_mode,
        video_stream_index=media.video.index,
    )
    events["detector"] = detection.detector
    events["attempts"] = detection.attempts
    events["detected"] = detection.cuts
    events["near_threshold"] = detection.near_threshold
    if detection.error:
        error_kind = detection.error_kind or ffmpeg.error_kind(detection.error) or "failed"
        error_message = ffmpeg.error_message(detection.error)
        events["error"] = error_message
        events["error_kind"] = error_kind
        expectation_known = bool(spec.cuts is not None or spec.shots)
        required_failure = error_kind == "failed" and expectation_known
        checks.append(
            make_check(
                "scene_cuts",
                config.LAYER_STRUCTURE,
                "Scene cut reconciliation",
                QAStatus.FAIL if required_failure else QAStatus.WARN,
                expected={"hard_cuts": len(spec.expected_cut_specs())},
                actual={"detected_cuts": 0, "detector": detection.detector},
                tolerance={"cut_tolerance": default_tolerance},
                message=(
                    f"cut detection failed: {error_message}"
                    if error_kind == "failed"
                    else f"cut detection unavailable: {error_message}"
                ),
                hard_fail=required_failure,
                details={
                    "attempts": detection.attempts,
                    "error_kind": error_kind,
                    "required": expectation_known,
                    "optional": not required_failure,
                },
            )
        )
        return checks, events, []

    expected_specs = spec.expected_cut_specs()
    expectation_known = bool(spec.cuts is not None or spec.shots)
    hard_expected: list[Any] = []
    soft_expected: list[Any] = []
    for cut_spec in expected_specs:
        transition = (cut_spec.transition or "").strip().lower()
        if transition in config.HARD_CUT_TRANSITIONS:
            hard_expected.append(cut_spec)
        else:
            soft_expected.append(cut_spec)
    events["expected"] = [cut_spec.model_dump() for cut_spec in expected_specs]
    events["soft_transitions"] = [
        {"id": cut_spec.id, "time_sec": cut_spec.time_sec, "transition": cut_spec.transition}
        for cut_spec in soft_expected
    ]
    detected = sorted(detection.cuts, key=lambda item: item["time_sec"])
    used_detected: set[int] = set()
    near_candidates = sorted(detection.near_threshold, key=lambda item: item["time_sec"])
    confirmed_near = [cut for cut in near_candidates if cut.get("confidence") == "confirmed"]
    unconfirmed_near = [cut for cut in near_candidates if cut.get("confidence") != "confirmed"]
    used_confirmed_near: set[int] = set()
    used_unconfirmed_near: set[int] = set()
    rows: list[dict[str, Any]] = []

    def _find_match(
        cut_spec: Any,
        candidates: list[dict[str, Any]],
        used: set[int],
        *,
        primary_cuts: list[dict[str, Any]] | None = None,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any], int | None]:
        tolerance_here = _cut_tolerance(cut_spec, thresholds, fps)
        expected_frame = round(float(cut_spec.time_sec) * fps) if fps > 0 else None
        best_index: int | None = None
        best_key: tuple[float, float] | None = None
        for index, cut in enumerate(candidates):
            if index in used:
                continue
            if primary_cuts:
                duplicate = False
                for primary in primary_cuts:
                    if tolerance_here["mode"] == "frames":
                        candidate_frame = _cut_frame(cut, fps)
                        primary_frame = _cut_frame(primary, fps)
                        if (
                            candidate_frame is not None
                            and primary_frame is not None
                            and abs(candidate_frame - primary_frame)
                            <= float(tolerance_here["frames"]) + 1e-9
                        ):
                            duplicate = True
                            break
                    elif abs(float(cut["time_sec"]) - float(primary["time_sec"])) <= (
                        float(tolerance_here["seconds"]) + 1e-9
                    ):
                        duplicate = True
                        break
                if duplicate:
                    continue
            time_distance = abs(float(cut["time_sec"]) - float(cut_spec.time_sec))
            if tolerance_here["mode"] == "frames":
                detected_frame = _cut_frame(cut, fps)
                if expected_frame is None or detected_frame is None:
                    continue
                distance = float(abs(detected_frame - expected_frame))
                limit = float(tolerance_here["frames"]) + 1e-9
                candidate_key = (distance, time_distance)
            else:
                distance = time_distance
                limit = float(tolerance_here["seconds"]) + 1e-9
                candidate_key = (distance, 0.0)
            if distance <= limit and (best_key is None or candidate_key < best_key):
                best_key = candidate_key
                best_index = index
        if best_index is None:
            return None, None, tolerance_here, expected_frame
        return best_index, candidates[best_index], tolerance_here, expected_frame

    def _match(
        cut_spec: Any,
    ) -> tuple[int | None, dict[str, Any] | None, dict[str, Any], int | None]:
        return _find_match(cut_spec, detected, used_detected)

    def _row(
        label: str,
        cut_spec: Any,
        match: dict[str, Any] | None,
        tolerance_here: dict[str, Any],
        expected_frame: int | None,
        *,
        status: str,
        message: str,
    ) -> dict[str, Any]:
        match_frame = _cut_frame(match, fps) if match else None
        offset = float(match["time_sec"]) - float(cut_spec.time_sec) if match else None
        if offset is None:
            offset_frames = None
        elif tolerance_here["mode"] == "frames" and expected_frame is not None and match_frame is not None:
            offset_frames = match_frame - expected_frame
        elif fps > 0:
            offset_frames = round(offset * fps, 2)
        else:
            offset_frames = None
        return {
            "id": label,
            "expected_sec": cut_spec.time_sec,
            "expected_timecode": format_timecode(cut_spec.time_sec),
            "expected_frame": expected_frame,
            "transition": cut_spec.transition,
            "tolerance_mode": tolerance_here["mode"],
            "tolerance_frames": tolerance_here.get("frames"),
            "tolerance_sec": round(float(tolerance_here["seconds"]), 6),
            "detected_sec": round(float(match["time_sec"]), 6) if match else None,
            "detected_timecode": format_timecode(float(match["time_sec"])) if match else None,
            "detected_frame": match_frame,
            "detected_score": match.get("score") if match else None,
            "detected_confidence": match.get("confidence") if match else None,
            "detected_near_threshold": bool(match.get("near_threshold")) if match else False,
            "detected_confirmation": match.get("confirmation") if match else None,
            "offset_sec": round(offset, 6) if offset is not None else None,
            "offset_frames": offset_frames,
            "status": status,
            "message": message,
        }

    near_rows: list[dict[str, Any]] = []
    confirmed_near_matched = 0
    for index, cut_spec in enumerate(hard_expected):
        label = cut_spec.id or f"cut_{index + 1}"
        detected_index, match, tolerance_here, expected_frame = _match(cut_spec)
        if match is not None and detected_index is not None:
            used_detected.add(detected_index)
            if tolerance_here["mode"] == "frames":
                matched_message = (
                    f"cut matched at frame {_cut_frame(match, fps)} "
                    f"(expected frame {expected_frame}, tolerance ±{float(tolerance_here['frames']):g} frame(s))"
                )
            else:
                matched_message = f"cut matched within ±{float(tolerance_here['seconds']) * 1000:.1f} ms"
            rows.append(
                _row(
                    label,
                    cut_spec,
                    match,
                    tolerance_here,
                    expected_frame,
                    status=QAStatus.PASS.value,
                    message=matched_message,
                )
            )
        else:
            near_index, near_match, _near_tol, expected_frame = _find_match(
                cut_spec, confirmed_near, used_confirmed_near, primary_cuts=detected
            )
            if near_match is not None and near_index is not None:
                used_confirmed_near.add(near_index)
                confirmed_near_matched += 1
                confirmation = near_match.get("confirmation") or {}
                score = near_match.get("score")
                score_text = f"{float(score):.3f}" if isinstance(score, (int, float)) else "n/a"
                row = _row(
                    label,
                    cut_spec,
                    near_match,
                    tolerance_here,
                    expected_frame,
                    status=QAStatus.PASS.value,
                    message=(
                        f"cut matched at frame {_cut_frame(near_match, fps)} via near-threshold "
                        f"candidate (score {score_text}, SSIM drop {confirmation.get('ssim_drop')}, "
                        f"frame diff {confirmation.get('frame_diff')}) confirmed by frame-change check"
                    ),
                )
                row["matched_via"] = "near_threshold_confirmed"
                rows.append(row)
            else:
                unconfirmed_index, unconfirmed_match, _tol, _frame = _find_match(
                    cut_spec, unconfirmed_near, used_unconfirmed_near, primary_cuts=detected
                )
                if unconfirmed_match is not None and unconfirmed_index is not None:
                    used_unconfirmed_near.add(unconfirmed_index)
                    score = unconfirmed_match.get("score")
                    score_text = f"{float(score):.3f}" if isinstance(score, (int, float)) else "n/a"
                    near_row = _row(
                        label,
                        cut_spec,
                        unconfirmed_match,
                        tolerance_here,
                        expected_frame,
                        status=QAStatus.WARN.value,
                        message=(
                            f"near-threshold cut candidate at "
                            f"{format_timecode(float(unconfirmed_match['time_sec']))} "
                            f"(score {score_text}) could not be confirmed by frame-change check; "
                            "manual review required (not reported as missing)"
                        ),
                    )
                    near_rows.append(near_row)
                    rows.append(near_row)
                else:
                    rows.append(
                        _row(
                            label,
                            cut_spec,
                            None,
                            tolerance_here,
                            expected_frame,
                            status=QAStatus.FAIL.value,
                            message="expected cut not found within tolerance",
                        )
                    )
    for index, cut_spec in enumerate(soft_expected):
        label = cut_spec.id or f"{cut_spec.transition}_{index + 1}"
        detected_index, match, tolerance_here, expected_frame = _match(cut_spec)
        if match is not None and detected_index is not None:
            used_detected.add(detected_index)
        rows.append(
            _row(
                label,
                cut_spec,
                match,
                tolerance_here,
                expected_frame,
                status=QAStatus.WARN.value,
                message=(
                    f"soft transition '{cut_spec.transition}' requires manual review "
                    "(not verified automatically)"
                ),
            )
        )
    extra_detected = [cut for index, cut in enumerate(detected) if index not in used_detected]
    if expectation_known:
        for index, cut in enumerate(extra_detected):
            rows.append(
                {
                    "id": f"extra_cut_{index + 1}",
                    "expected_sec": None,
                    "expected_timecode": None,
                    "expected_frame": None,
                    "transition": None,
                    "tolerance_mode": default_tolerance["mode"],
                    "tolerance_frames": default_tolerance.get("frames"),
                    "tolerance_sec": round(tolerance, 6),
                    "detected_sec": round(float(cut["time_sec"]), 6),
                    "detected_timecode": format_timecode(float(cut["time_sec"])),
                    "detected_frame": _cut_frame(cut, fps),
                    "detected_score": cut.get("score"),
                    "offset_sec": None,
                    "offset_frames": None,
                    "status": QAStatus.FAIL.value,
                    "message": "unexpected cut not present in expected timeline",
                }
            )
    events["rows"] = rows

    if not expectation_known:
        checks.append(
            make_check(
                "scene_cuts",
                config.LAYER_STRUCTURE,
                "Scene cut reconciliation",
                QAStatus.SKIP,
                expected={"hard_cuts": None},
                actual={"detected_cuts": len(detected), "detector": detection.detector},
                tolerance={"cut_tolerance": default_tolerance},
                message=f"no expected shots/cuts in spec; detected {len(detected)} cut(s) for information",
                details={"detected": detected[:50], "attempts": detection.attempts},
            )
        )
        return checks, events, detected

    hard_failures = [
        row
        for row in rows
        if row["status"] == QAStatus.FAIL.value and row.get("expected_sec") is not None
    ]
    extras = [
        row
        for row in rows
        if row["status"] == QAStatus.FAIL.value and row.get("expected_sec") is None
    ]
    matched = sum(
        1
        for row in rows
        if row.get("expected_sec") is not None
        and row["status"] == QAStatus.PASS.value
        and row.get("id") in {cut_spec.id or f"cut_{i + 1}" for i, cut_spec in enumerate(hard_expected)}
    )
    failures = hard_failures + extras
    first_failure = failures[0] if failures else None
    if failures:
        message = (
            f"{len(hard_failures)} expected cut(s) missing, {len(extras)} unexpected cut(s) "
            f"(detected {len(detected)}, expected {len(hard_expected)})"
        )
    elif near_rows:
        message = (
            f"{matched} of {len(hard_expected)} hard cut(s) matched; "
            f"{len(near_rows)} near-threshold cut candidate(s) require manual review"
        )
    else:
        if default_tolerance["mode"] == "frames":
            message = (
                f"all {len(hard_expected)} hard cut(s) matched within "
                f"±{float(default_tolerance['frames']):g} frame(s) ({tolerance * 1000:.1f} ms)"
            )
        else:
            message = f"all {len(hard_expected)} hard cut(s) matched within ±{tolerance * 1000:.1f} ms"
        if confirmed_near_matched:
            message += f" ({confirmed_near_matched} via confirmed near-threshold candidate(s))"
    checks.append(
        make_check(
            "scene_cuts",
            config.LAYER_STRUCTURE,
            "Scene cut reconciliation",
            QAStatus.FAIL if failures else (QAStatus.WARN if near_rows else QAStatus.PASS),
            expected={
                "hard_cuts": len(hard_expected),
                "soft_transitions": len(soft_expected),
                "tolerance_mode": default_tolerance["mode"],
            },
            actual={
                "detected_cuts": len(detected),
                "matched": matched,
                "near_threshold_matched": confirmed_near_matched,
                "near_threshold": len(near_rows),
                "detector": detection.detector,
            },
            tolerance={"cut_tolerance": default_tolerance},
            message=message,
            start_sec=first_failure.get("expected_sec") or first_failure.get("detected_sec") if first_failure else None,
            end_sec=first_failure.get("expected_sec") or first_failure.get("detected_sec") if first_failure else None,
            hard_fail=bool(failures),
            details={
                "missing": len(hard_failures),
                "extra": len(extras),
                "near_threshold_matched": confirmed_near_matched,
                "near_threshold": len(near_rows),
                "attempts": detection.attempts,
            },
        )
    )
    if soft_expected:
        first_soft = soft_expected[0]
        checks.append(
            make_check(
                "transitions",
                config.LAYER_STRUCTURE,
                "Transition verification",
                QAStatus.WARN,
                expected={"soft_transitions": len(soft_expected)},
                actual={"transitions": events["soft_transitions"]},
                message=(
                    f"{len(soft_expected)} soft transition(s) require manual review; "
                    "automatic detection verifies hard cuts only"
                ),
                start_sec=first_soft.time_sec,
                details={"transitions": events["soft_transitions"]},
            )
        )
    else:
        checks.append(
            make_check(
                "transitions",
                config.LAYER_STRUCTURE,
                "Transition verification",
                QAStatus.PASS,
                expected={"soft_transitions": 0},
                actual={"transitions": []},
                message="all expected transitions are hard cuts",
            )
        )
    return checks, events, detected


def _reconcile_audio_events(
    spec: ExpectedSpec,
    thresholds: Thresholds,
    tooling: ffmpeg.Tooling,
    media: ffmpeg.MediaInfo,
    video_path: str,
    duration: float | None,
) -> tuple[list[CheckResult], dict[str, Any]]:
    checks: list[CheckResult] = []
    events: dict[str, Any] = {"rows": [], "activity_segments": [], "tolerance_sec": None}
    audio_events = sorted(spec.audio_events, key=lambda event: (event.start_sec, event.end_sec))
    if not audio_events:
        checks.append(
            make_check(
                "audio_events",
                config.LAYER_STRUCTURE,
                "Audio event presence & bounds",
                QAStatus.SKIP,
                message="no expected audio events in spec",
            )
        )
        return checks, events
    if media.audio is None:
        checks.append(
            make_check(
                "audio_events",
                config.LAYER_STRUCTURE,
                "Audio event presence & bounds",
                QAStatus.SKIP,
                message="no audio stream",
            )
        )
        return checks, events
    if duration is None or duration <= 0:
        checks.append(
            make_check(
                "audio_events",
                config.LAYER_STRUCTURE,
                "Audio event presence & bounds",
                QAStatus.SKIP,
                message="media duration unavailable",
            )
        )
        return checks, events
    tolerance = thresholds.audio_event_tolerance_sec
    events["tolerance_sec"] = tolerance
    silences, error = ffmpeg.detect_silence(
        tooling,
        video_path,
        noise_db=thresholds.silence_noise_db,
        min_duration_sec=0.05,
        duration_sec=duration,
        audio_stream_index=media.audio.index if media.audio else None,
    )
    if error:
        error_kind = ffmpeg.error_kind(error)
        required_failure = error_kind == "failed" and thresholds.hard_fail_audio_events
        checks.append(
            make_check(
                "audio_events",
                config.LAYER_STRUCTURE,
                "Audio event presence & bounds",
                QAStatus.FAIL if required_failure else QAStatus.WARN,
                expected={"events": len(audio_events)},
                actual={"error": ffmpeg.error_message(error), "error_kind": error_kind},
                message=(
                    f"audio activity detection failed: {ffmpeg.error_message(error)}"
                    if error_kind == "failed"
                    else f"audio activity detection unavailable: {ffmpeg.error_message(error)}"
                ),
                hard_fail=required_failure,
                details={"optional": not required_failure, "error_kind": error_kind},
            )
        )
        return checks, events
    activity = _activity_from_silence(silences, duration)
    events["activity_segments"] = [
        {"start_sec": round(start, 4), "end_sec": round(end, 4)} for start, end in activity
    ]
    boundary_window = max(0.5, tolerance * 4)
    rows: list[dict[str, Any]] = []
    for index, event in enumerate(audio_events):
        start = max(0.0, min(duration, event.start_sec))
        end = max(0.0, min(duration, event.end_sec))
        label = event.id or f"audio_{index + 1}"
        row: dict[str, Any] = {
            "id": label,
            "kind": event.kind,
            "expected_start_sec": event.start_sec,
            "expected_end_sec": event.end_sec,
            "expected_timecode": f"{format_timecode(event.start_sec)} - {format_timecode(event.end_sec)}",
            "actual_activity_start_sec": None,
            "actual_activity_end_sec": None,
            "actual_timecode": None,
            "overlap_sec": 0.0,
            "start_offset_sec": None,
            "end_offset_sec": None,
            "start_boundary_verified": False,
            "end_boundary_verified": False,
            "status": QAStatus.WARN.value,
            "message": "",
        }
        if end <= start:
            row["message"] = "expected audio event lies outside media duration"
            row["status"] = QAStatus.FAIL.value if thresholds.hard_fail_audio_events else QAStatus.WARN.value
            rows.append(row)
            continue
        overlapping = [
            (act_start, act_end)
            for act_start, act_end in activity
            if _overlap(start, end, act_start, act_end) > 0
        ]
        overlap_total = sum(_overlap(start, end, act_start, act_end) for act_start, act_end in overlapping)
        row["overlap_sec"] = round(overlap_total, 4)
        if overlap_total <= 0.02 or not overlapping:
            row["message"] = "expected audio event interval is silent (no audio energy detected)"
            row["status"] = QAStatus.FAIL.value if thresholds.hard_fail_audio_events else QAStatus.WARN.value
            rows.append(row)
            continue
        activity_start, activity_end = max(
            overlapping, key=lambda item: _overlap(start, end, item[0], item[1])
        )
        row["actual_activity_start_sec"] = round(activity_start, 4)
        row["actual_activity_end_sec"] = round(activity_end, 4)
        row["actual_timecode"] = f"{format_timecode(activity_start)} - {format_timecode(activity_end)}"
        problems: list[str] = []
        # Start boundary
        if start <= 0.05 and activity_start <= 0.05:
            start_verified = True
            start_offset = round(activity_start - start, 4)
        elif activity_start > 0.05 and abs(activity_start - start) <= boundary_window:
            start_verified = True
            start_offset = round(activity_start - start, 4)
        else:
            start_verified = False
            start_offset = None
        if start_verified and start_offset is not None:
            row["start_boundary_verified"] = True
            row["start_offset_sec"] = start_offset
            if abs(start_offset) > tolerance:
                problems.append(f"start offset {start_offset:+.3f}s exceeds ±{tolerance:.3f}s")
        # End boundary
        if end >= duration - 0.05 and activity_end >= duration - 0.05:
            end_verified = True
            end_offset = round(activity_end - end, 4)
        elif activity_end < duration - 0.05 and abs(activity_end - end) <= boundary_window:
            end_verified = True
            end_offset = round(activity_end - end, 4)
        else:
            end_verified = False
            end_offset = None
        if end_verified and end_offset is not None:
            row["end_boundary_verified"] = True
            row["end_offset_sec"] = end_offset
            if abs(end_offset) > tolerance:
                problems.append(f"end offset {end_offset:+.3f}s exceeds ±{tolerance:.3f}s")
        unverified = []
        if not start_verified:
            unverified.append("start")
        if not end_verified:
            unverified.append("end")
        if problems:
            row["status"] = QAStatus.FAIL.value if thresholds.hard_fail_audio_events else QAStatus.WARN.value
            row["message"] = "; ".join(problems)
        else:
            row["status"] = QAStatus.PASS.value
            if unverified:
                row["message"] = (
                    "audio present; " + "/".join(unverified) + " boundary not isolatable in continuous audio"
                )
            else:
                row["message"] = "audio present; in/out boundaries within tolerance"
        rows.append(row)
    events["rows"] = rows
    failures = [row for row in rows if row["status"] == QAStatus.FAIL.value]
    warns = [row for row in rows if row["status"] == QAStatus.WARN.value]
    unverified_count = sum(
        (not row["start_boundary_verified"]) + (not row["end_boundary_verified"]) for row in rows
    )
    if failures:
        status = QAStatus.FAIL if thresholds.hard_fail_audio_events else QAStatus.WARN
        hard_fail = thresholds.hard_fail_audio_events
    elif warns:
        status = QAStatus.WARN
        hard_fail = False
    else:
        status = QAStatus.PASS
        hard_fail = False
    bad_rows = failures or warns
    first_bad = bad_rows[0] if bad_rows else None
    if failures or warns:
        message = f"{len(failures)} failed / {len(warns)} flagged of {len(rows)} expected audio event(s)"
    else:
        message = f"all {len(rows)} expected audio event(s) present"
    checks.append(
        make_check(
            "audio_events",
            config.LAYER_STRUCTURE,
            "Audio event presence & bounds",
            status,
            expected={"events": len(audio_events)},
            actual={
                "checked": len(rows),
                "silent_or_out_of_tolerance": len(failures) + len(warns),
                "unverified_boundaries": unverified_count,
            },
            tolerance={"boundary_tolerance_sec": tolerance},
            message=message,
            start_sec=first_bad["expected_start_sec"] if first_bad else None,
            end_sec=first_bad["expected_end_sec"] if first_bad else None,
            hard_fail=hard_fail,
            details={"unverified_boundaries": unverified_count},
        )
    )
    return checks, events


def _reconcile_audio_sync(
    spec: ExpectedSpec,
    thresholds: Thresholds,
    tooling: ffmpeg.Tooling,
    media: ffmpeg.MediaInfo,
    video_path: str,
    duration: float | None,
) -> tuple[list[CheckResult], dict[str, Any]]:
    checks: list[CheckResult] = []
    events: dict[str, Any] = {"rows": [], "tolerance_sec": thresholds.audio_sync_tolerance_sec}
    voice_events = spec.voice_events()
    if not voice_events:
        checks.append(
            make_check(
                "audio_sync",
                config.LAYER_STRUCTURE,
                "Coarse A/V sync (voice onset)",
                QAStatus.SKIP,
                message="no dialogue/voice events in spec",
            )
        )
        return checks, events
    if media.audio is None:
        checks.append(
            make_check(
                "audio_sync",
                config.LAYER_STRUCTURE,
                "Coarse A/V sync (voice onset)",
                QAStatus.SKIP,
                message="no audio stream",
            )
        )
        return checks, events
    if duration is None or duration <= 0:
        checks.append(
            make_check(
                "audio_sync",
                config.LAYER_STRUCTURE,
                "Coarse A/V sync (voice onset)",
                QAStatus.SKIP,
                message="media duration unavailable",
            )
        )
        return checks, events
    tolerance = thresholds.audio_sync_tolerance_sec
    half_window = thresholds.audio_sync_window_sec
    rows: list[dict[str, Any]] = []
    for index, event in enumerate(voice_events):
        expected_start = event.onset_sec if event.onset_sec is not None else event.start_sec
        label = event.id or f"voice_{index + 1}"
        row: dict[str, Any] = {
            "id": label,
            "kind": event.kind,
            "text": event.text,
            "expected_start_sec": expected_start,
            "expected_end_sec": event.end_sec,
            "expected_timecode": format_timecode(expected_start),
            "onset_sec": None,
            "onset_timecode": None,
            "offset_sec": None,
            "tolerance_sec": tolerance,
            "status": QAStatus.WARN.value,
            "message": "",
        }
        if expected_start > duration:
            row["status"] = QAStatus.FAIL.value
            row["message"] = "expected voice start lies beyond media duration"
            rows.append(row)
            continue
        window_start = max(0.0, expected_start - half_window)
        window_end = min(duration, expected_start + half_window)
        if window_end - window_start < 0.05:
            window_end = min(duration, window_start + 0.2)
        silences, error = ffmpeg.detect_silence(
            tooling,
            video_path,
            noise_db=thresholds.silence_noise_db,
            min_duration_sec=0.03,
            start_sec=window_start,
            end_sec=window_end,
            duration_sec=duration,
            audio_stream_index=media.audio.index if media.audio else None,
        )
        if error:
            error_kind = ffmpeg.error_kind(error)
            if error_kind == "failed":
                row["status"] = QAStatus.FAIL.value
                row["message"] = f"onset detection failed: {ffmpeg.error_message(error)}"
            else:
                row["message"] = f"onset detection unavailable: {ffmpeg.error_message(error)}"
            rows.append(row)
            continue
        local_activity: list[tuple[float, float]] = []
        cursor = window_start
        for segment in sorted(silences, key=lambda item: item["start_sec"]):
            seg_start = max(window_start, float(segment["start_sec"]))
            seg_end = min(window_end, float(segment["end_sec"]))
            if seg_end <= seg_start:
                continue
            if seg_start > cursor + 0.01:
                local_activity.append((cursor, seg_start))
            cursor = max(cursor, seg_end)
        if cursor < window_end - 0.01:
            local_activity.append((cursor, window_end))
        if not local_activity:
            row["status"] = QAStatus.FAIL.value
            row["message"] = "no audio activity around expected voice start"
            rows.append(row)
            continue
        candidates: list[float] = []
        first_start, _first_end = local_activity[0]
        if first_start <= window_start + 0.01 and window_start <= 0.01:
            candidates.append(window_start)
        for activity_start, _activity_end in local_activity:
            if activity_start > window_start + 0.01:
                candidates.append(activity_start)
        if not candidates:
            row["message"] = "audio is continuous around expected start; voice onset not isolatable"
            rows.append(row)
            continue
        onset = min(candidates, key=lambda value: abs(value - expected_start))
        offset = round(onset - expected_start, 4)
        row["onset_sec"] = round(onset, 4)
        row["onset_timecode"] = format_timecode(onset)
        row["offset_sec"] = offset
        if abs(offset) <= tolerance:
            row["status"] = QAStatus.PASS.value
            row["message"] = f"audio onset within ±{tolerance:.3f}s of expected voice start"
        else:
            row["status"] = QAStatus.FAIL.value
            row["message"] = f"audio onset offset {offset:+.3f}s exceeds ±{tolerance:.3f}s"
        rows.append(row)
    events["rows"] = rows
    failures = [row for row in rows if row["status"] == QAStatus.FAIL.value]
    warns = [row for row in rows if row["status"] == QAStatus.WARN.value]
    offsets = [abs(row["offset_sec"]) for row in rows if row.get("offset_sec") is not None]
    if failures:
        status = QAStatus.FAIL
        hard_fail = True
        message = f"{len(failures)} of {len(rows)} voice onset(s) outside ±{tolerance:.3f}s"
    elif warns:
        status = QAStatus.WARN
        hard_fail = False
        message = f"{len(warns)} of {len(rows)} voice onset(s) could not be isolated"
    else:
        status = QAStatus.PASS
        hard_fail = False
        message = f"all {len(rows)} voice onset(s) within ±{tolerance:.3f}s"
    bad = failures or warns
    first_bad = bad[0] if bad else None
    checks.append(
        make_check(
            "audio_sync",
            config.LAYER_STRUCTURE,
            "Coarse A/V sync (voice onset)",
            status,
            expected={"voice_events": len(voice_events), "tolerance_sec": tolerance},
            actual={
                "checked": len(rows),
                "max_abs_offset_sec": round(max(offsets), 4) if offsets else None,
                "flagged": len(failures) + len(warns),
            },
            tolerance={"audio_sync_tolerance_sec": tolerance, "window_sec": half_window},
            message=message,
            start_sec=first_bad["expected_start_sec"] if first_bad else None,
            end_sec=first_bad["expected_end_sec"] if first_bad else None,
            hard_fail=hard_fail,
        )
    )
    return checks, events


def run_structure(
    spec: ExpectedSpec,
    thresholds: Thresholds,
    tooling: ffmpeg.Tooling,
    media: ffmpeg.MediaInfo,
    measurements: TechnicalMeasurements,
    *,
    video_path: str,
    cut_detector_mode: str = "auto",
    subtitle_path: str | None = None,
    subtitle_mode: str | None = None,
    transcriber: Any = None,
    run_asr: bool = True,
) -> tuple[list[CheckResult], dict[str, Any], list[dict[str, Any]]]:
    checks: list[CheckResult] = []
    events: dict[str, Any] = {}
    duration = measurements.duration_sec

    cut_checks, cut_events, detected_cuts = _reconcile_cuts(
        spec, thresholds, tooling, media, video_path, cut_detector_mode
    )
    checks.extend(cut_checks)
    events["cuts"] = cut_events

    subtitle_checks, subtitle_events = reconcile_subtitles(
        spec,
        thresholds,
        tooling=tooling,
        video_path=video_path,
        media=media,
        subtitle_path=subtitle_path,
        subtitle_mode=subtitle_mode,
    )
    checks.extend(subtitle_checks)
    events["subtitles"] = subtitle_events

    audio_checks, audio_events = _reconcile_audio_events(
        spec, thresholds, tooling, media, video_path, duration
    )
    checks.extend(audio_checks)
    events["audio_events"] = audio_events

    sync_checks, sync_events = _reconcile_audio_sync(
        spec, thresholds, tooling, media, video_path, duration
    )
    checks.extend(sync_checks)
    events["audio_sync"] = sync_events

    if media.audio is None:
        asr_check = make_check(
            "asr_alignment",
            config.LAYER_STRUCTURE,
            "ASR dialogue alignment",
            QAStatus.SKIP,
            message="no audio stream",
        )
        asr_events: dict[str, Any] = {"status": "skipped", "reason": "no audio stream", "rows": []}
        checks.append(asr_check)
    else:
        asr_checks, asr_events = reconcile_asr(
            spec,
            thresholds,
            video_path=video_path,
            transcriber=transcriber,
            run_asr=run_asr,
        )
        checks.extend(asr_checks)
    events["asr"] = asr_events
    return checks, events, detected_cuts
