"""Subtitle parsing and expected-vs-actual timing reconciliation."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import config, ffmpeg
from .models import (
    CheckResult,
    ExpectedSpec,
    QAStatus,
    SubtitleSpec,
    Thresholds,
    format_timecode,
    make_check,
)
from .textutil import text_similarity

_SRT_TIME = r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
_SRT_RANGE_RE = re.compile(rf"^\s*{_SRT_TIME}\s*-->\s*{_SRT_TIME}")
_TAG_RE = re.compile(r"<[^>]+>")
_ASS_TIME_RE = re.compile(r"^(\d+):(\d{2}):(\d{2})[.](\d{2})$")
_ASS_OVERRIDE_RE = re.compile(r"\{[^}]*\}")


def _hms_to_seconds(hours: str, minutes: str, seconds: str, fraction: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction) / (1000 if len(fraction) == 3 else 100)


def _clean_text(text: str) -> str:
    lines = [line.strip() for line in text.replace("\r", "").split("\n")]
    return "\n".join(line for line in lines if line).strip()


def parse_srt_text(text: str) -> list[dict[str, Any]]:
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = [block for block in re.split(r"\n\s*\n", cleaned) if block.strip()]
    cues: list[dict[str, Any]] = []
    for block in blocks:
        lines = block.split("\n")
        time_index = None
        match = None
        for index, line in enumerate(lines):
            match = _SRT_RANGE_RE.match(line)
            if match:
                time_index = index
                break
        if match is None or time_index is None:
            raise ValueError("invalid SRT block (missing time line)")
        start_sec = _hms_to_seconds(*match.groups()[:4])
        end_sec = _hms_to_seconds(*match.groups()[4:8])
        body = "\n".join(lines[time_index + 1 :])
        body = _TAG_RE.sub("", body)
        cues.append(
            {
                "index": len(cues) + 1,
                "start_sec": start_sec,
                "end_sec": end_sec,
                "text": _clean_text(body),
            }
        )
    return cues


def _parse_ass_time(value: str) -> float:
    match = _ASS_TIME_RE.match(value.strip())
    if not match:
        raise ValueError(f"invalid ASS timestamp: {value!r}")
    return _hms_to_seconds(*match.groups())


def parse_ass_text(text: str) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    in_events = False
    for line in text.replace("\r\n", "\n").splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_events = stripped.lower() == "[events]"
            continue
        if not in_events or not line.startswith("Dialogue:"):
            continue
        parts = line[len("Dialogue:") :].strip().split(",", 9)
        if len(parts) != 10:
            continue
        start = _parse_ass_time(parts[1])
        end = _parse_ass_time(parts[2])
        body = _ASS_OVERRIDE_RE.sub("", parts[9]).replace("\\N", "\n").replace("\\n", "\n")
        cues.append(
            {
                "index": len(cues) + 1,
                "start_sec": start,
                "end_sec": end,
                "text": _clean_text(body),
            }
        )
    return cues


def parse_subtitle_text(text: str) -> list[dict[str, Any]]:
    if "[Script Info]" in text or "[Events]" in text:
        return parse_ass_text(text)
    return parse_srt_text(text)


def parse_subtitle_file(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    if source.suffix.lower() == ".ass":
        return parse_ass_text(text)
    return parse_subtitle_text(text)


def _subtitle_specs_from_cues(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": f"sub_{index + 1}",
            "start_sec": cue["start_sec"],
            "end_sec": cue["end_sec"],
            "text": cue["text"],
        }
        for index, cue in enumerate(cues)
    ]


def _load_subtitle_cues(path_value: str, role: str) -> tuple[list[dict[str, Any]], str | None]:
    path = Path(path_value)
    if not path.is_file():
        return [], f"{role} subtitle file not found: {path}"
    try:
        return parse_subtitle_file(path), None
    except (OSError, ValueError) as exc:
        return [], f"could not parse {role} subtitle file {path}: {exc}"


def _extract_embedded_cues(
    tooling: ffmpeg.Tooling, video_path: str, media: ffmpeg.MediaInfo
) -> tuple[list[dict[str, Any]], str | None, int | None]:
    if not media.subtitle_streams:
        return [], None, None
    stream = media.subtitle_streams[0]
    text, error = ffmpeg.extract_subtitle_stream(tooling, video_path, stream.index)
    if text is None:
        return [], f"could not extract embedded subtitle stream: {ffmpeg.error_message(error) or error}", stream.index
    try:
        return parse_subtitle_text(text), None, stream.index
    except ValueError as exc:
        return [], f"could not parse embedded subtitles: {exc}", stream.index


def _same_path(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    try:
        return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()
    except OSError:
        return Path(left) == Path(right)


def reconcile_subtitles(
    spec: ExpectedSpec,
    thresholds: Thresholds,
    *,
    tooling: ffmpeg.Tooling,
    video_path: str,
    media: ffmpeg.MediaInfo,
    subtitle_path: str | None = None,
    subtitle_mode: str | None = None,
) -> tuple[list[CheckResult], dict[str, Any]]:
    mode = (subtitle_mode or spec.subtitles_mode or "auto").lower()
    observed_path = subtitle_path or spec.observed_subtitles_file
    expected_error: str | None = None
    expected: list[SubtitleSpec] = []
    expected_source = "none"
    expected_file: str | None = None
    if spec.subtitles:
        expected = sorted(spec.subtitles, key=lambda cue: (cue.start_sec, cue.end_sec))
        expected_source = "inline"
    elif spec.subtitles_file:
        expected_file = spec.subtitles_file
        cues, error = _load_subtitle_cues(spec.subtitles_file, "expected")
        expected_source = "file"
        if error:
            expected_error = error
        elif not cues:
            expected_error = f"expected subtitle file is empty: {spec.subtitles_file}"
        else:
            expected = [
                SubtitleSpec(
                    id=f"sub_{index + 1}",
                    start_sec=cue["start_sec"],
                    end_sec=cue["end_sec"],
                    text=cue["text"],
                )
                for index, cue in enumerate(cues)
            ]
    elif spec.subtitles_file_error:
        expected_source = "file"
        expected_error = spec.subtitles_file_error
    events: dict[str, Any] = {
        "mode": mode,
        "source": "none",
        "path": None,
        "expected_source": expected_source,
        "expected_file": expected_file,
        "observed_file": observed_path,
        "expected": [cue.model_dump() for cue in expected],
        "actual": [],
        "rows": [],
        "notes": [],
        "comparison_performed": False,
        "presence_only": False,
    }
    tolerance = thresholds.subtitle_tolerance_sec
    similarity_threshold = thresholds.subtitle_similarity_threshold

    if mode == "none":
        message = "subtitles_mode is 'none'; subtitle check skipped"
        events["notes"].append(message)
        return [
            make_check(
                "subtitle_timing",
                config.LAYER_STRUCTURE,
                "Subtitle timing reconciliation",
                QAStatus.SKIP,
                expected={"cues": len(expected), "source_mode": mode},
                message=message,
            )
        ], events

    if mode == "burned_in":
        message = "burned-in subtitles cannot be verified automatically (OCR not available); manual review required"
        if expected_error:
            message = f"{message}; {expected_error}"
        events["notes"].append(message)
        return [
            make_check(
                "subtitle_timing",
                config.LAYER_STRUCTURE,
                "Subtitle timing reconciliation",
                QAStatus.WARN,
                expected={"cues": len(expected), "source_mode": mode, "expected_source": expected_source},
                actual={"cues": 0, "source": "none"},
                tolerance={"time_sec": tolerance, "similarity": similarity_threshold},
                message=message,
                details={"notes": events["notes"]},
            )
        ], events

    if expected_error:
        events["notes"].append(expected_error)
        return [
            make_check(
                "subtitle_timing",
                config.LAYER_STRUCTURE,
                "Subtitle timing reconciliation",
                QAStatus.FAIL,
                expected={"cues": 0, "source_mode": mode, "expected_source": expected_source},
                actual={"cues": 0, "source": "none", "error": expected_error},
                tolerance={"time_sec": tolerance, "similarity": similarity_threshold},
                message=f"expected subtitle source unavailable: {expected_error}",
                hard_fail=True,
                details={"notes": events["notes"]},
            )
        ], events

    actual_cues: list[dict[str, Any]] = []
    actual_source = "none"
    actual_error: str | None = None
    actual_path: str | None = None
    configured_sidecar = bool(observed_path)
    if mode == "sidecar":
        if not observed_path:
            actual_error = (
                "subtitles_mode is 'sidecar' but no observed sidecar subtitle file was provided "
                "(use --subtitles or observed_subtitles_file)"
            )
        else:
            actual_cues, actual_error = _load_subtitle_cues(observed_path, "observed sidecar")
            if actual_error is None:
                actual_source = "sidecar"
                actual_path = observed_path
    elif mode == "embedded":
        if observed_path:
            events["notes"].append("observed sidecar subtitle file ignored because subtitles_mode is 'embedded'")
        if not media.subtitle_streams:
            actual_error = "subtitles_mode is 'embedded' but the video has no embedded subtitle stream"
        else:
            actual_cues, actual_error, stream_index = _extract_embedded_cues(tooling, video_path, media)
            if actual_error is None:
                actual_source = "embedded"
                actual_path = f"embedded:{stream_index}"
    else:  # auto
        if observed_path:
            actual_cues, actual_error = _load_subtitle_cues(observed_path, "observed sidecar")
            if actual_error is None:
                actual_source = "sidecar"
                actual_path = observed_path
        elif media.subtitle_streams:
            actual_cues, actual_error, stream_index = _extract_embedded_cues(tooling, video_path, media)
            if actual_error is None:
                actual_source = "embedded"
                actual_path = f"embedded:{stream_index}"

    events["source"] = actual_source
    events["path"] = actual_path
    events["actual"] = _subtitle_specs_from_cues(actual_cues)

    if actual_source == "none":
        forced = mode in ("sidecar", "embedded") or (configured_sidecar and mode == "auto")
        if forced:
            status = QAStatus.FAIL
            hard_fail = True
            message = actual_error or "required subtitle source is unavailable"
        elif actual_error:
            status = QAStatus.WARN
            hard_fail = False
            message = f"{actual_error}; if subtitles are burned in, manual review required (OCR not available)"
        elif expected:
            status = QAStatus.WARN
            hard_fail = False
            message = (
                "no subtitle stream or sidecar file found; if subtitles are burned in, "
                "manual review required (OCR not available)"
            )
        else:
            status = QAStatus.SKIP
            hard_fail = False
            message = "no expected subtitles and no subtitle source available"
        events["notes"].append(message)
        return [
            make_check(
                "subtitle_timing",
                config.LAYER_STRUCTURE,
                "Subtitle timing reconciliation",
                status,
                expected={
                    "cues": len(expected),
                    "source_mode": mode,
                    "expected_source": expected_source,
                },
                actual={"cues": 0, "source": "none", "error": actual_error},
                tolerance={"time_sec": tolerance, "similarity": similarity_threshold},
                message=message,
                hard_fail=hard_fail,
                details={"notes": events["notes"], "source_mode": mode},
            )
        ], events

    same_source = expected_source == "file" and actual_source == "sidecar" and _same_path(
        expected_file, actual_path
    )
    if same_source:
        message = (
            "expected and observed subtitle files resolve to the same path; "
            "timing reconciliation skipped (independent expectation required)"
        )
        events["notes"].append(message)
        events["presence_only"] = True
        return [
            make_check(
                "subtitle_timing",
                config.LAYER_STRUCTURE,
                "Subtitle timing reconciliation",
                QAStatus.WARN,
                expected={"cues": len(expected), "source_mode": mode, "expected_source": expected_source},
                actual={"cues": len(actual_cues), "source": actual_source, "path": actual_path},
                tolerance={"time_sec": tolerance, "similarity": similarity_threshold},
                message=message,
                details={"notes": events["notes"], "same_source": True},
            )
        ], events

    if not expected:
        events["presence_only"] = True
        explicit_source = mode in ("sidecar", "embedded") or (
            mode == "auto" and configured_sidecar
        )
        if actual_cues:
            events["notes"].append(
                f"{actual_source} subtitle source present and parsed ({len(actual_cues)} cue(s)); "
                "no expected subtitles to reconcile"
            )
            status = QAStatus.PASS
            hard_fail = False
            message = (
                f"{actual_source} subtitle source present ({len(actual_cues)} cue(s)); "
                "no expected subtitles to reconcile"
            )
        else:
            message = f"{actual_source} subtitle source is empty (parsed 0 cues)"
            events["notes"].append(message)
            status = QAStatus.FAIL if explicit_source else QAStatus.WARN
            hard_fail = explicit_source
        return [
            make_check(
                "subtitle_timing",
                config.LAYER_STRUCTURE,
                "Subtitle timing reconciliation",
                status,
                expected={"cues": 0, "source_mode": mode, "expected_source": "none"},
                actual={"cues": len(actual_cues), "source": actual_source, "path": actual_path},
                tolerance={"time_sec": tolerance, "similarity": similarity_threshold},
                message=message,
                hard_fail=hard_fail,
                details={"notes": events["notes"], "presence_only": True},
            )
        ], events

    rows: list[dict[str, Any]] = []
    candidates = list(enumerate(actual_cues))
    used_actual: set[int] = set()
    for index, cue in enumerate(expected):
        best: tuple[float, int] | None = None
        for actual_index, actual in candidates:
            if actual_index in used_actual:
                continue
            distance = abs(actual["start_sec"] - cue.start_sec)
            if best is None or distance < best[0]:
                best = (distance, actual_index)
        label = cue.id or f"sub_{index + 1}"
        if best is None:
            rows.append(
                {
                    "id": label,
                    "expected_start_sec": cue.start_sec,
                    "expected_end_sec": cue.end_sec,
                    "expected_timecode": f"{format_timecode(cue.start_sec)} - {format_timecode(cue.end_sec)}",
                    "expected_text": cue.text,
                    "actual_start_sec": None,
                    "actual_end_sec": None,
                    "actual_timecode": None,
                    "actual_text": None,
                    "start_offset_sec": None,
                    "end_offset_sec": None,
                    "text_similarity": None,
                    "status": QAStatus.FAIL.value,
                    "message": "expected subtitle cue is missing",
                }
            )
            continue
        actual_index = best[1]
        used_actual.add(actual_index)
        actual = actual_cues[actual_index]
        start_offset = round(actual["start_sec"] - cue.start_sec, 4)
        end_offset = round(actual["end_sec"] - cue.end_sec, 4)
        similarity = text_similarity(cue.text, actual["text"])
        problems: list[str] = []
        if abs(start_offset) > tolerance:
            problems.append(f"start offset {start_offset:+.3f}s")
        if abs(end_offset) > tolerance:
            problems.append(f"end offset {end_offset:+.3f}s")
        if similarity < similarity_threshold:
            problems.append(f"text similarity {similarity:.2f} < {similarity_threshold:.2f}")
        rows.append(
            {
                "id": label,
                "expected_start_sec": cue.start_sec,
                "expected_end_sec": cue.end_sec,
                "expected_timecode": f"{format_timecode(cue.start_sec)} - {format_timecode(cue.end_sec)}",
                "expected_text": cue.text,
                "actual_start_sec": actual["start_sec"],
                "actual_end_sec": actual["end_sec"],
                "actual_timecode": f"{format_timecode(actual['start_sec'])} - {format_timecode(actual['end_sec'])}",
                "actual_text": actual["text"],
                "start_offset_sec": start_offset,
                "end_offset_sec": end_offset,
                "text_similarity": similarity,
                "status": QAStatus.FAIL.value if problems else QAStatus.PASS.value,
                "message": "; ".join(problems) if problems else "cue matches",
            }
        )
    for actual_index, actual in enumerate(actual_cues):
        if actual_index in used_actual:
            continue
        rows.append(
            {
                "id": f"extra_{actual_index + 1}",
                "expected_start_sec": None,
                "expected_end_sec": None,
                "expected_timecode": None,
                "expected_text": None,
                "actual_start_sec": actual["start_sec"],
                "actual_end_sec": actual["end_sec"],
                "actual_timecode": f"{format_timecode(actual['start_sec'])} - {format_timecode(actual['end_sec'])}",
                "actual_text": actual["text"],
                "start_offset_sec": None,
                "end_offset_sec": None,
                "text_similarity": None,
                "status": QAStatus.FAIL.value,
                "message": "unexpected extra subtitle cue",
            }
        )
    events["rows"] = rows
    events["comparison_performed"] = True
    failures = [row for row in rows if row["status"] == QAStatus.FAIL.value]
    matched = sum(1 for row in rows if row["expected_start_sec"] is not None and row["status"] == QAStatus.PASS.value)
    summary_start = failures[0].get("expected_start_sec") or failures[0].get("actual_start_sec") if failures else None
    summary_end = failures[0].get("expected_end_sec") or failures[0].get("actual_end_sec") if failures else None
    if failures:
        message = f"{len(failures)} of {len(expected)} expected subtitle cue(s) failed reconciliation"
    else:
        message = f"all {len(expected)} subtitle cue(s) match within ±{tolerance:.3f}s"
    check = make_check(
        "subtitle_timing",
        config.LAYER_STRUCTURE,
        "Subtitle timing reconciliation",
        QAStatus.FAIL if failures else QAStatus.PASS,
        expected={
            "cues": len(expected),
            "source_mode": mode,
            "expected_source": expected_source,
        },
        actual={"cues": len(actual_cues), "source": actual_source, "path": actual_path, "matched": matched},
        tolerance={"time_sec": tolerance, "similarity": similarity_threshold},
        message=message,
        start_sec=summary_start,
        end_sec=summary_end,
        hard_fail=bool(failures),
        details={
            "failures": len(failures),
            "extra": sum(1 for row in rows if row["id"].startswith("extra_")),
            "source": actual_source,
        },
    )
    return [check], events


__all__ = [
    "SubtitleSpec",
    "parse_ass_text",
    "parse_srt_text",
    "parse_subtitle_file",
    "parse_subtitle_text",
    "reconcile_subtitles",
]
