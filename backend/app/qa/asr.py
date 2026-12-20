"""Optional ASR alignment (faster-whisper when installed; skipped otherwise)."""

from __future__ import annotations

import importlib.util
import os
from typing import Any, Protocol, runtime_checkable

from . import config
from .models import (
    CheckResult,
    DialogueLine,
    ExpectedSpec,
    QAStatus,
    Thresholds,
    format_timecode,
    make_check,
)
from .textutil import text_similarity, word_error_rate


@runtime_checkable
class Transcriber(Protocol):
    def transcribe(self, path: str) -> list[dict[str, Any]]:
        ...


class FasterWhisperTranscriber:
    """Lazy faster-whisper adapter; importing the model only happens on use."""

    def __init__(
        self,
        model_name: str | None = None,
        *,
        device: str | None = None,
        compute_type: str | None = None,
    ):
        self.model_name = model_name or os.environ.get(config.WHISPER_MODEL_ENV) or config.WHISPER_DEFAULT_MODEL
        self.device = device
        self.compute_type = compute_type
        self._model: Any = None

    def _load_model(self) -> Any:
        if self._model is None:
            from faster_whisper import WhisperModel

            kwargs: dict[str, Any] = {}
            if self.device:
                kwargs["device"] = self.device
            if self.compute_type:
                kwargs["compute_type"] = self.compute_type
            self._model = WhisperModel(self.model_name, **kwargs)
        return self._model

    def transcribe(self, path: str) -> list[dict[str, Any]]:
        model = self._load_model()
        segments, _info = model.transcribe(path, vad_filter=True)
        results: list[dict[str, Any]] = []
        for segment in segments:
            results.append(
                {
                    "start_sec": float(getattr(segment, "start", 0.0)),
                    "end_sec": float(getattr(segment, "end", 0.0)),
                    "text": str(getattr(segment, "text", "")).strip(),
                }
            )
        return results


def resolve_transcriber(transcriber: Any = None) -> tuple[Any | None, str | None]:
    """Return an injected/installed transcriber, or ``(None, reason)``."""

    if transcriber is not None:
        return transcriber, None
    try:
        if importlib.util.find_spec("faster_whisper") is None:
            return None, "faster-whisper not installed (optional: pip install faster-whisper)"
    except (ImportError, ValueError):
        return None, "faster-whisper not available"
    return FasterWhisperTranscriber(), None


def _segment_list(raw: Any) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, dict):
            start = item.get("start_sec", item.get("start", 0.0))
            end = item.get("end_sec", item.get("end", 0.0))
            text = item.get("text", "")
        else:
            start = getattr(item, "start_sec", getattr(item, "start", 0.0))
            end = getattr(item, "end_sec", getattr(item, "end", 0.0))
            text = getattr(item, "text", "")
        try:
            start_value = float(start)
            end_value = float(end)
        except (TypeError, ValueError):
            continue
        segments.append({"start_sec": start_value, "end_sec": end_value, "text": str(text or "").strip()})
    return segments


def _better_match(
    candidate: tuple[int, float, float],
    current: tuple[int, float, float] | None,
) -> bool:
    """Order monotonic assignments: more confident matches, then closer, then similar."""

    if current is None:
        return True
    c_count, c_dist, c_neg = candidate
    u_count, u_dist, u_neg = current
    if c_count != u_count:
        return c_count > u_count
    if abs(c_dist - u_dist) > 1e-9:
        return c_dist < u_dist
    if abs(c_neg - u_neg) > 1e-9:
        return c_neg < u_neg
    return False


def _match_rows(
    lines: list[DialogueLine],
    segments: list[dict[str, Any]],
    thresholds: Thresholds,
) -> dict[int, int]:
    """Return the best monotonic (time-ordered) line -> segment assignment.

    Every dialogue line is considered in expected-time order and every segment
    in actual-time order.  The assignment maximises the number of confident
    matches, then minimises the summed start-time distance, then prefers higher
    similarity.  Restricting matches to a non-crossing order prevents a
    globally shifted transcript with similar neighbouring lines from picking
    the wrong line (a transcript shifted earlier by more than half the
    sentence gap still has a lower total distance in the monotonic order).
    """

    if not lines or not segments:
        return {}
    threshold = thresholds.dialogue_similarity_threshold
    line_order = sorted(
        range(len(lines)),
        key=lambda i: (lines[i].start_sec, lines[i].end_sec, i),
    )
    seg_order = sorted(
        range(len(segments)),
        key=lambda j: (
            float(segments[j]["start_sec"]),
            float(segments[j]["end_sec"]),
            j,
        ),
    )
    n_lines = len(lines)
    n_segments = len(segments)
    similarity: list[list[float]] = [[0.0] * n_segments for _ in range(n_lines)]
    distances: list[list[float]] = [[0.0] * n_segments for _ in range(n_lines)]
    for li, line in enumerate(lines):
        for sj, segment in enumerate(segments):
            similarity[li][sj] = text_similarity(line.text, segment["text"])
            distances[li][sj] = abs(float(segment["start_sec"]) - line.start_sec)

    # dp[i][j] is the best (count, distance_sum, neg_similarity_sum) using the
    # first i lines (in time order) and first j segments (in time order).
    zero: tuple[int, float, float] = (0, 0.0, 0.0)
    dp: list[list[tuple[int, float, float]]] = [
        [zero] * (n_segments + 1) for _ in range(n_lines + 1)
    ]
    back: list[list[str]] = [[""] * (n_segments + 1) for _ in range(n_lines + 1)]
    for j in range(1, n_segments + 1):
        back[0][j] = "seg"
    for i in range(1, n_lines + 1):
        back[i][0] = "line"
        li = line_order[i - 1]
        for j in range(1, n_segments + 1):
            sj = seg_order[j - 1]
            best = dp[i - 1][j]
            action = "line"
            skip_segment = dp[i][j - 1]
            if _better_match(skip_segment, best):
                best = skip_segment
                action = "seg"
            score = similarity[li][sj]
            if score >= threshold:
                prev = dp[i - 1][j - 1]
                matched = (
                    prev[0] + 1,
                    prev[1] + distances[li][sj],
                    prev[2] - score,
                )
                if _better_match(matched, best):
                    best = matched
                    action = "match"
            dp[i][j] = best
            back[i][j] = action

    assignments: dict[int, int] = {}
    i, j = n_lines, n_segments
    while i > 0 and j > 0:
        action = back[i][j]
        if action == "match":
            assignments[line_order[i - 1]] = seg_order[j - 1]
            i -= 1
            j -= 1
        elif action == "line":
            i -= 1
        else:
            j -= 1
    return assignments


def align_dialogue(
    lines: list[DialogueLine],
    segments: list[dict[str, Any]],
    thresholds: Thresholds,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    similarity_threshold = thresholds.dialogue_similarity_threshold
    offset_tolerance = thresholds.dialogue_offset_tolerance_sec
    assignments = _match_rows(lines, segments, thresholds)
    used_segments = set(assignments.values())
    ordered_segments = sorted(
        range(len(segments)),
        key=lambda j: (
            float(segments[j]["start_sec"]),
            float(segments[j]["end_sec"]),
            j,
        ),
    )
    for index, line in enumerate(lines):
        label = line.id or f"line_{index + 1}"
        row: dict[str, Any] = {
            "id": label,
            "expected_start_sec": line.start_sec,
            "expected_end_sec": line.end_sec,
            "expected_timecode": f"{format_timecode(line.start_sec)} - {format_timecode(line.end_sec)}",
            "expected_text": line.text,
            "actual_start_sec": None,
            "actual_end_sec": None,
            "actual_timecode": None,
            "actual_text": None,
            "offset_sec": None,
            "end_offset_sec": None,
            "similarity": 0.0,
            "wer": 1.0,
            "status": QAStatus.WARN.value,
            "message": "",
        }
        matched_index = assignments.get(index)
        if matched_index is not None:
            best_segment = segments[matched_index]
            best_score = text_similarity(line.text, best_segment["text"])
        else:
            best_segment = None
            best_score = -1.0
            best_distance = float("inf")
            for seg_index in ordered_segments:
                if seg_index in used_segments:
                    continue
                segment = segments[seg_index]
                score = text_similarity(line.text, segment["text"])
                distance = abs(float(segment["start_sec"]) - line.start_sec)
                if score > best_score or (score == best_score and distance < best_distance):
                    best_score = score
                    best_segment = segment
                    best_distance = distance
            if best_segment is None:
                if segments:
                    row["message"] = "no confident match (no unused transcription segment available)"
                else:
                    row["message"] = "no speech transcription available"
                rows.append(row)
                continue
            if best_score < similarity_threshold:
                row["similarity"] = round(best_score, 4)
                row["wer"] = word_error_rate(line.text, best_segment["text"])
                row["actual_start_sec"] = best_segment["start_sec"]
                row["actual_end_sec"] = best_segment["end_sec"]
                row["actual_timecode"] = (
                    f"{format_timecode(best_segment['start_sec'])} - {format_timecode(best_segment['end_sec'])}"
                )
                row["actual_text"] = best_segment["text"]
                row["message"] = (
                    f"no confident match (best similarity {best_score:.2f} < {similarity_threshold:.2f})"
                )
                rows.append(row)
                continue
            # A confident candidate exists but keeping time order would require
            # crossing an already matched line; report it without treating it
            # as an aligned row.
            row["similarity"] = round(best_score, 4)
            row["wer"] = word_error_rate(line.text, best_segment["text"])
            row["actual_start_sec"] = best_segment["start_sec"]
            row["actual_end_sec"] = best_segment["end_sec"]
            row["actual_timecode"] = (
                f"{format_timecode(best_segment['start_sec'])} - {format_timecode(best_segment['end_sec'])}"
            )
            row["actual_text"] = best_segment["text"]
            row["message"] = (
                f"no monotonic match (best similarity {best_score:.2f} >= {similarity_threshold:.2f}; "
                "crossing alignment rejected)"
            )
            rows.append(row)
            continue
        offset = round(best_segment["start_sec"] - line.start_sec, 4)
        end_offset = round(best_segment["end_sec"] - line.end_sec, 4)
        similarity_value = round(best_score, 4)
        wer = word_error_rate(line.text, best_segment["text"])
        problems: list[str] = []
        if abs(offset) > offset_tolerance:
            problems.append(f"start offset {offset:+.3f}s exceeds ±{offset_tolerance:.3f}s")
        if abs(end_offset) > offset_tolerance:
            problems.append(f"end offset {end_offset:+.3f}s exceeds ±{offset_tolerance:.3f}s")
        row.update(
            {
                "actual_start_sec": best_segment["start_sec"],
                "actual_end_sec": best_segment["end_sec"],
                "actual_timecode": (
                    f"{format_timecode(best_segment['start_sec'])} - {format_timecode(best_segment['end_sec'])}"
                ),
                "actual_text": best_segment["text"],
                "offset_sec": offset,
                "end_offset_sec": end_offset,
                "similarity": similarity_value,
                "wer": wer,
                "status": QAStatus.WARN.value if problems else QAStatus.PASS.value,
                "message": "; ".join(problems) if problems else "dialogue aligned",
            }
        )
        rows.append(row)
    return rows

def reconcile_asr(
    spec: ExpectedSpec,
    thresholds: Thresholds,
    *,
    video_path: str,
    transcriber: Any = None,
    run_asr: bool = True,
) -> tuple[list[CheckResult], dict[str, Any]]:
    lines = spec.dialogue_lines()
    events: dict[str, Any] = {
        "status": "skipped",
        "reason": None,
        "model": None,
        "segments": [],
        "rows": [],
        "summary": {},
    }
    if not lines:
        events["reason"] = "no dialogue text in spec"
        return [
            make_check(
                "asr_alignment",
                config.LAYER_STRUCTURE,
                "ASR dialogue alignment",
                QAStatus.SKIP,
                message="no dialogue text in spec",
            )
        ], events
    if not run_asr:
        events["reason"] = "disabled by --skip-asr"
        return [
            make_check(
                "asr_alignment",
                config.LAYER_STRUCTURE,
                "ASR dialogue alignment",
                QAStatus.SKIP,
                message="ASR alignment disabled",
            )
        ], events
    resolved, reason = resolve_transcriber(transcriber)
    if resolved is None:
        events["reason"] = reason
        return [
            make_check(
                "asr_alignment",
                config.LAYER_STRUCTURE,
                "ASR dialogue alignment",
                QAStatus.SKIP,
                message=reason or "ASR unavailable",
            )
        ], events
    try:
        raw_segments = resolved.transcribe(video_path)
    except Exception as exc:  # optional dependency must never crash QA
        message = f"ASR transcription failed: {type(exc).__name__}: {str(exc)[:300]}"
        events["status"] = "error"
        events["reason"] = message
        return [
            make_check(
                "asr_alignment",
                config.LAYER_STRUCTURE,
                "ASR dialogue alignment",
                QAStatus.WARN,
                message=message,
                details={"optional": True},
            )
        ], events
    segments = _segment_list(raw_segments)
    events["status"] = "ok"
    events["model"] = getattr(resolved, "model_name", None)
    events["segments"] = segments
    rows = align_dialogue(lines, segments, thresholds)
    events["rows"] = rows
    failures = [row for row in rows if row["status"] != QAStatus.PASS.value]
    offsets = [abs(row["offset_sec"]) for row in rows if row.get("offset_sec") is not None]
    wers = [row["wer"] for row in rows if row.get("wer") is not None]
    events["summary"] = {
        "lines": len(lines),
        "aligned": len(rows) - len(failures),
        "flagged": len(failures),
        "average_wer": round(sum(wers) / len(wers), 4) if wers else None,
        "max_abs_offset_sec": round(max(offsets), 4) if offsets else None,
    }
    if failures:
        status = QAStatus.FAIL if thresholds.hard_fail_asr else QAStatus.WARN
        message = f"{len(failures)} of {len(lines)} dialogue line(s) misaligned or missing (ASR)"
    else:
        status = QAStatus.PASS
        message = f"all {len(lines)} dialogue line(s) aligned within tolerance"
    first_bad = next((row for row in rows if row["status"] != QAStatus.PASS.value), None)
    check = make_check(
        "asr_alignment",
        config.LAYER_STRUCTURE,
        "ASR dialogue alignment",
        status,
        expected={"lines": len(lines)},
        actual=events["summary"],
        tolerance={
            "similarity": thresholds.dialogue_similarity_threshold,
            "offset_sec": thresholds.dialogue_offset_tolerance_sec,
        },
        message=message,
        start_sec=first_bad["expected_start_sec"] if first_bad else None,
        end_sec=first_bad["expected_end_sec"] if first_bad else None,
        hard_fail=thresholds.hard_fail_asr and bool(failures),
        details={"optional": True, "model": events["model"]},
    )
    return [check], events
