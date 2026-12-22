"""Retime subtitle cues to match synthesized (TTS) line durations.

After translation/dubbing every line may be longer or shorter than the original
sentence window.  This module keeps the subtitle timeline length unchanged
(``total_duration_sec``) while redistributing cue start/end times according to
the actual audio durations:

1. every cue gets its measured TTS duration (or falls back to the original cue
   length when no measurement is available);
2. if the new speech total exceeds the available timeline the durations are
   scaled down proportionally so the total length is preserved;
3. remaining free time is distributed across the lead-in / inter-cue / tail
   gaps proportionally to the original gap layout;
4. optionally, Whisper/ASR segments with matching text override the computed
   timings (clamped to the timeline and kept non-overlapping).

The module is pure (no subprocesses/IO) so it can be unit-tested with fake
durations and fake transcripts.
"""

from __future__ import annotations

import copy
import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from .timeline import SubtitleCue

MIN_CUE_SEC = 0.02


class SubtitleRetimeError(ValueError):
    """Invalid retiming input."""


@dataclass(frozen=True)
class RetimedCue:
    cue: SubtitleCue
    original_start_sec: float
    original_end_sec: float
    target_duration_sec: float
    applied_duration_sec: float
    aligned: str = "tts"  # "tts" | "whisper" | "original"

    def to_dict(self) -> dict[str, Any]:
        payload = self.cue.to_dict()
        payload.update(
            {
                "original_start_sec": round(self.original_start_sec, 6),
                "original_end_sec": round(self.original_end_sec, 6),
                "target_duration_sec": round(self.target_duration_sec, 6),
                "applied_duration_sec": round(self.applied_duration_sec, 6),
                "aligned": self.aligned,
            }
        )
        return payload


@dataclass
class RetimeResult:
    cues: tuple[SubtitleCue, ...]
    total_duration_sec: float
    original_total_duration_sec: float
    speech_before_sec: float
    speech_after_sec: float
    gap_total_sec: float
    duration_scale: float
    whisper_matched: int
    mode: str = "tts"
    duration_source: str = "tts"
    entries: tuple[RetimedCue, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "duration_source": self.duration_source,
            "total_duration_sec": round(self.total_duration_sec, 6),
            "original_total_duration_sec": round(self.original_total_duration_sec, 6),
            "speech_before_sec": round(self.speech_before_sec, 6),
            "speech_after_sec": round(self.speech_after_sec, 6),
            "gap_total_sec": round(self.gap_total_sec, 6),
            "duration_scale": round(self.duration_scale, 6),
            "whisper_matched": int(self.whisper_matched),
            "cue_count": len(self.cues),
            "cues": [entry.to_dict() for entry in self.entries],
        }


def _normalize_text(text: str) -> str:
    lowered = str(text or "").casefold()
    return "".join(ch for ch in lowered if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _coerce_duration(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _resolve_durations(
    cues: Sequence[SubtitleCue],
    durations: Mapping[int, Any] | Sequence[Any] | None,
) -> list[float | None]:
    if durations is None:
        return [None] * len(cues)
    resolved: list[float | None] = []
    if isinstance(durations, Mapping):
        for position, cue in enumerate(cues):
            raw = durations.get(cue.index, durations.get(position))
            if raw is None and isinstance(cue.meta, Mapping):
                raw = durations.get(cue.meta.get("line_index"))
            resolved.append(_coerce_duration(raw))
        return resolved
    if isinstance(durations, (str, bytes, bytearray)) or not isinstance(
        durations, Sequence
    ):
        raise SubtitleRetimeError("durations must be a sequence or mapping")
    if len(durations) != len(cues):
        raise SubtitleRetimeError(
            f"expected {len(cues)} durations, got {len(durations)}"
        )
    for raw in durations:
        resolved.append(_coerce_duration(raw))
    return resolved


def align_cues_to_segments(
    cues: Sequence[SubtitleCue],
    segments: Sequence[Mapping[str, Any]],
    *,
    total_duration_sec: float,
    match_threshold: float = 0.4,
    lookahead: int = 6,
) -> tuple[list[SubtitleCue], list[bool]]:
    """Override timings with matching ASR segments where the text agrees."""

    normalized_segments: list[tuple[float, float, str]] = []
    for segment in segments or []:
        if not isinstance(segment, Mapping):
            continue
        try:
            start = float(
                segment.get("start_sec", segment.get("start", 0.0))
            )
            end = float(segment.get("end_sec", segment.get("end", 0.0)))
        except (TypeError, ValueError):
            continue
        text = str(segment.get("text", "") or "").strip()
        if not text or end <= start:
            continue
        normalized_segments.append(
            (
                max(0.0, min(start, max(0.0, total_duration_sec))),
                max(0.0, min(end, total_duration_sec)),
                text,
            )
        )
    normalized_segments.sort(key=lambda item: (item[0], item[1]))
    if not normalized_segments:
        return list(cues), [False] * len(cues)
    matched_flags = [False] * len(cues)
    pointer = 0
    for position, cue in enumerate(cues):
        cue_norm = _normalize_text(cue.text)
        if not cue_norm:
            continue
        best_index: int | None = None
        best_score = 0.0
        upper = min(len(normalized_segments), pointer + max(1, lookahead))
        for seg_index in range(pointer, upper):
            seg_norm = _normalize_text(normalized_segments[seg_index][2])
            if not seg_norm:
                continue
            score = (
                1.0
                if seg_norm == cue_norm
                else SequenceMatcher(None, cue_norm, seg_norm).ratio()
            )
            if score > best_score:
                best_score = score
                best_index = seg_index
        if best_index is not None and best_score >= match_threshold:
            seg_start, seg_end, _text = normalized_segments[best_index]
            if seg_end - seg_start >= MIN_CUE_SEC:
                meta = copy.deepcopy(dict(cue.meta))
                meta["aligned"] = "whisper"
                meta["whisper_similarity"] = round(best_score, 4)
                cues_list = list(cues)
                cues_list[position] = SubtitleCue(
                    index=cue.index,
                    start_sec=seg_start,
                    end_sec=seg_end,
                    text=cue.text,
                    segment_id=cue.segment_id,
                    speaker=cue.speaker,
                    meta=meta,
                )
                cues = tuple(cues_list)
                matched_flags[position] = True
                pointer = best_index + 1
    return list(cues), matched_flags


def retime_cues_to_durations(
    cues: Sequence[SubtitleCue],
    durations: Mapping[int, Any] | Sequence[Any] | None,
    *,
    total_duration_sec: float | None = None,
    min_cue_sec: float = 0.12,
    duration_padding_sec: float = 0.0,
    segments: Sequence[Mapping[str, Any]] | None = None,
    match_threshold: float = 0.4,
    whisper_lookahead: int = 6,
    fallback_to_original: bool = True,
) -> RetimeResult:
    """Retime cues onto a fixed-length timeline using per-cue audio durations."""

    if not isinstance(min_cue_sec, (int, float)) or isinstance(min_cue_sec, bool):
        raise SubtitleRetimeError("min_cue_sec must be a number")
    if min_cue_sec < MIN_CUE_SEC:
        raise SubtitleRetimeError(f"min_cue_sec must be >= {MIN_CUE_SEC}")
    if duration_padding_sec < 0:
        raise SubtitleRetimeError("duration_padding_sec must be >= 0")
    ordered = sorted(cues, key=lambda cue: (cue.start_sec, cue.end_sec, cue.index))
    if not all(isinstance(cue, SubtitleCue) for cue in ordered):
        raise SubtitleRetimeError("cues must be SubtitleCue instances")
    original_last_end = max((cue.end_sec for cue in ordered), default=0.0)
    if total_duration_sec is None:
        total = original_last_end
    else:
        try:
            total = float(total_duration_sec)
        except (TypeError, ValueError) as exc:
            raise SubtitleRetimeError("total_duration_sec must be a number") from exc
    if total <= 0:
        raise SubtitleRetimeError("total_duration_sec must be > 0")
    original_total = total
    if not ordered:
        return RetimeResult(
            cues=(),
            total_duration_sec=total,
            original_total_duration_sec=original_total,
            speech_before_sec=0.0,
            speech_after_sec=0.0,
            gap_total_sec=total,
            duration_scale=1.0,
            whisper_matched=0,
            mode="identity",
            duration_source="none",
        )

    resolved = _resolve_durations(ordered, durations)
    original_durations = [cue.end_sec - cue.start_sec for cue in ordered]
    speech_before = sum(original_durations)
    target_durations: list[float] = []
    any_measured = False
    for position, raw in enumerate(resolved):
        if raw is None:
            if not fallback_to_original:
                raise SubtitleRetimeError(
                    f"missing duration for cue {ordered[position].index}"
                )
            target = max(original_durations[position], MIN_CUE_SEC)
        else:
            any_measured = True
            target = max(float(raw) + float(duration_padding_sec), MIN_CUE_SEC)
        target_durations.append(target)

    # Original gap layout (lead-in, inter-cue gaps, tail).
    gaps = [0.0]
    for previous, current in itertools.pairwise(ordered):
        gaps.append(max(0.0, current.start_sec - previous.end_sec))
    gaps.append(max(0.0, original_total - ordered[-1].end_sec))
    if sum(gaps) <= 1e-9:
        # No free space in the source layout: distribute slack to inter-cue gaps
        # and the tail while keeping the first cue anchored at its original start.
        gaps = [0.0] + [1.0] * len(ordered)

    speech_target = sum(target_durations)
    scale = 1.0
    if speech_target > total:
        scale = total / speech_target if speech_target > 0 else 1.0
        target_durations = [duration * scale for duration in target_durations]
        speech_target = sum(target_durations)
    effective = list(target_durations)
    # Guarantee the sum fits total duration exactly even after MIN_CUE_SEC floor.
    speech_after = sum(effective)
    if speech_after > total:
        ratio = total / speech_after if speech_after > 0 else 1.0
        effective = [max(0.0, duration * ratio) for duration in effective]
        speech_after = sum(effective)
    remaining = max(0.0, total - speech_after)
    weight_total = sum(gaps) or 1.0
    gap_alloc = [remaining * (gap / weight_total) for gap in gaps]

    entries: list[RetimedCue] = []
    cursor = gap_alloc[0]
    scheduled: list[SubtitleCue] = []
    safe_min = min(MIN_CUE_SEC, max(total / max(1, len(ordered)) * 0.5, 1e-6))
    for position, cue in enumerate(ordered):
        start = cursor
        duration = effective[position]
        end = start + duration
        if end > total:
            end = total
            start = max(0.0, end - duration)
        if end - start < safe_min:
            end = min(total, start + safe_min)
            if end - start < safe_min:
                start = max(0.0, end - safe_min)
        if end <= start:
            start = max(0.0, total - max(safe_min, 1e-6))
            end = total
        meta = copy.deepcopy(dict(cue.meta))
        meta["retimed"] = True
        meta["original_start_sec"] = round(cue.start_sec, 6)
        meta["original_end_sec"] = round(cue.end_sec, 6)
        meta["target_duration_sec"] = round(target_durations[position], 6)
        new_cue = SubtitleCue(
            index=cue.index,
            start_sec=max(0.0, start),
            end_sec=min(total, max(start + 1e-6, end)),
            text=cue.text,
            segment_id=cue.segment_id,
            speaker=cue.speaker,
            meta=meta,
        )
        scheduled.append(new_cue)
        entries.append(
            RetimedCue(
                cue=new_cue,
                original_start_sec=cue.start_sec,
                original_end_sec=cue.end_sec,
                target_duration_sec=target_durations[position],
                applied_duration_sec=new_cue.end_sec - new_cue.start_sec,
                aligned="tts" if any_measured else "original",
            )
        )
        cursor = new_cue.end_sec + gap_alloc[position + 1]

    whisper_matched = 0
    if segments:
        aligned_cues, flags = align_cues_to_segments(
            scheduled,
            segments,
            total_duration_sec=total,
            match_threshold=match_threshold,
            lookahead=whisper_lookahead,
        )
        previous_end = 0.0
        final_entries: list[RetimedCue] = []
        final_cues: list[SubtitleCue] = []
        for position, (cue, flag) in enumerate(
            zip(aligned_cues, flags, strict=False)
        ):
            orig_entry = entries[position]
            start = cue.start_sec
            end = cue.end_sec
            if flag:
                # Keep whisper timing inside the timeline and non-overlapping.
                start = max(previous_end, min(start, total))
                end = min(end, total)
                if end <= start + MIN_CUE_SEC:
                    # Fall back to scheduled timing if whisper timing collapsed.
                    flag = False
                    start = orig_entry.cue.start_sec
                    end = orig_entry.cue.end_sec
                else:
                    whisper_matched += 1
            else:
                start = max(orig_entry.cue.start_sec, previous_end)
                end = max(orig_entry.cue.end_sec, start + MIN_CUE_SEC)
                if end > total:
                    end = total
                    start = max(previous_end, min(start, max(0.0, end - MIN_CUE_SEC)))
            meta = copy.deepcopy(dict(cue.meta if flag else orig_entry.cue.meta))
            meta["aligned"] = "whisper" if flag else meta.get("aligned", "script")
            new_cue = SubtitleCue(
                index=cue.index,
                start_sec=start,
                end_sec=end,
                text=cue.text,
                segment_id=cue.segment_id or orig_entry.cue.segment_id,
                speaker=cue.speaker or orig_entry.cue.speaker,
                meta=meta,
            )
            final_cues.append(new_cue)
            final_entries.append(
                RetimedCue(
                    cue=new_cue,
                    original_start_sec=orig_entry.original_start_sec,
                    original_end_sec=orig_entry.original_end_sec,
                    target_duration_sec=orig_entry.target_duration_sec,
                    applied_duration_sec=end - start,
                    aligned=new_cue.meta.get("aligned", "tts"),
                )
            )
            previous_end = end
        scheduled = final_cues
        entries = final_entries

    mode = "whisper" if whisper_matched else "tts"
    return RetimeResult(
        cues=tuple(scheduled),
        total_duration_sec=total,
        original_total_duration_sec=original_total,
        speech_before_sec=speech_before,
        speech_after_sec=round(sum(cue.end_sec - cue.start_sec for cue in scheduled), 6),
        gap_total_sec=round(
            max(0.0, total - sum(cue.end_sec - cue.start_sec for cue in scheduled)), 6
        ),
        duration_scale=round(scale, 6),
        whisper_matched=whisper_matched,
        mode=mode,
        duration_source="tts" if any_measured else "original",
        entries=tuple(entries),
    )


def _srt_time(seconds: float) -> str:
    total_ms = max(0, round(float(seconds) * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def render_cues_srt(cues: Sequence[SubtitleCue]) -> str:
    blocks: list[str] = []
    for position, cue in enumerate(cues, start=1):
        start = _srt_time(cue.start_sec)
        end = _srt_time(cue.end_sec)
        if end == start:
            end = _srt_time(cue.start_sec + 0.001)
        text = str(cue.text).replace("\r\n", "\n").replace("\r", "\n").strip()
        blocks.append(f"{position}\n{start} --> {end}\n{text}\n")
    return "\n".join(blocks)


__all__ = [
    "MIN_CUE_SEC",
    "RetimeResult",
    "RetimedCue",
    "SubtitleRetimeError",
    "align_cues_to_segments",
    "render_cues_srt",
    "retime_cues_to_durations",
]
