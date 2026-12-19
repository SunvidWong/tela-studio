"""Dubbing helpers for Tela Studio (plan v4.7 module 19 / section 22).

Covers:
* fitting a TTS dubbing line into a storyboard sentence window:
  use as-is -> ±8% time-stretch (shorten only) -> LLM shorten -> human;
  never allow a line to overflow the 12.25 s shot hard limit;
* the 12.25 s per-shot hard-limit check;
* allocating multiple lines inside dialogue windows without overlap/overflow;
* the dialogue strategy (native H3 audio + Whisper check first; replace only
  after repeated failures) and tela ``--audio`` argument mapping.

The module is pure: no network, no subprocess, no file writes.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .contracts import AudioContractError, AudioPolicy
from .timeline import TimelineError, validate_path_arg

MAX_CLIP_SEC_DEFAULT = 12.25
DEFAULT_MAX_STRETCH = 0.08
MIN_RETRIES_BEFORE_REPLACE = 2
_EPS = 1e-9


class DubbingError(ValueError):
    """Invalid dubbing input."""


class FitStatus(str, Enum):
    OK = "ok"
    OK_STRETCH = "ok_stretch"
    OK_LLM_SHORTENED = "ok_llm_shortened"
    NEEDS_HUMAN = "needs_human"


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DubbingError(f"{name} must be a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise DubbingError(f"{name} must be finite, got {value!r}")
    return number


def _char_len(text: str) -> int:
    return len("".join(text.split())) or len(text)


@dataclass(frozen=True)
class ClipLimitResult:
    ok: bool
    duration_sec: float
    limit_sec: float
    overflow_sec: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "duration_sec": self.duration_sec,
            "limit_sec": self.limit_sec,
            "overflow_sec": self.overflow_sec,
        }


def check_clip_hard_limit(
    duration_sec: float, limit_sec: float = MAX_CLIP_SEC_DEFAULT
) -> ClipLimitResult:
    """Check the 12.25 s per-shot hard upper bound."""

    duration = _finite_number(duration_sec, "duration_sec")
    limit = _finite_number(limit_sec, "limit_sec")
    if duration < 0:
        raise DubbingError("duration_sec must be >= 0")
    if limit <= 0:
        raise DubbingError("limit_sec must be > 0")
    overflow = max(0.0, duration - limit)
    return ClipLimitResult(
        ok=duration <= limit + _EPS,
        duration_sec=duration,
        limit_sec=limit,
        overflow_sec=overflow,
    )


@dataclass(frozen=True)
class DubbingFitResult:
    """Decision record for fitting one dubbed line into its window."""

    text: str
    final_text: str
    image_window_sec: float
    effective_window_sec: float
    hard_limit_sec: float
    window_clamped: bool
    tts_duration_sec: float
    final_duration_sec: float
    used_stretch: bool
    used_stretch_ratio: float
    required_stretch_ratio: float
    used_llm: bool
    requires_resynthesis: bool
    status: FitStatus
    never_exceeds_clip: bool
    overflow_sec: float = 0.0
    llm_target_duration_sec: float | None = None
    notes: str = ""

    @property
    def stretch_speed_factor(self) -> float:
        """Playback speed multiplier (1/ratio) e.g. 1.05 = 5% faster."""

        if self.used_stretch_ratio <= 0:
            return 1.0
        return 1.0 / self.used_stretch_ratio

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "final_text": self.final_text,
            "image_window_sec": self.image_window_sec,
            "effective_window_sec": self.effective_window_sec,
            "hard_limit_sec": self.hard_limit_sec,
            "window_clamped": self.window_clamped,
            "tts_duration_sec": self.tts_duration_sec,
            "final_duration_sec": self.final_duration_sec,
            "used_stretch": self.used_stretch,
            "used_stretch_ratio": self.used_stretch_ratio,
            "required_stretch_ratio": self.required_stretch_ratio,
            "stretch_speed_factor": self.stretch_speed_factor,
            "used_llm": self.used_llm,
            "requires_resynthesis": self.requires_resynthesis,
            "status": self.status.value,
            "never_exceeds_clip": self.never_exceeds_clip,
            "overflow_sec": self.overflow_sec,
            "llm_target_duration_sec": self.llm_target_duration_sec,
            "notes": self.notes,
        }


def _normalize_llm_result(
    raw: Any,
    *,
    original_text: str,
    tts_duration_sec: float,
    effective_window_sec: float,
) -> tuple[str, float] | None:
    """Interpret an injected LLM shorten callback result.

    Accepted return shapes: ``None`` (no usable result), a shortened string,
    a ``(text, estimated_duration_sec)`` tuple, or a mapping with ``text`` and
    optional ``duration_sec`` / ``estimated_duration_sec``.
    """

    if raw is None:
        return None
    estimated: float | None = None
    if isinstance(raw, str):
        new_text = raw.strip()
    elif isinstance(raw, (tuple, list)) and len(raw) == 2:
        first, second = raw
        new_text = str(first).strip() if first is not None else ""
        if second is not None:
            try:
                estimated = _finite_number(second, "estimated_duration_sec")
            except DubbingError:
                estimated = None
    elif isinstance(raw, Mapping):
        text_value = raw.get("text")
        new_text = str(text_value).strip() if text_value is not None else ""
        second = raw.get("duration_sec", raw.get("estimated_duration_sec"))
        if second is not None:
            try:
                estimated = _finite_number(second, "estimated_duration_sec")
            except DubbingError:
                estimated = None
    else:
        raise DubbingError(
            "llm_shorten_fn must return str, (str, duration), mapping or None"
        )
    if not new_text:
        return None
    if estimated is not None:
        if estimated <= 0:
            return None
    else:
        ratio = _char_len(new_text) / max(1, _char_len(original_text))
        estimated = max(0.0, min(1.0, ratio)) * tts_duration_sec
        if estimated <= 0:
            return None
    shorter_text = _char_len(new_text) < _char_len(original_text)
    if not shorter_text and estimated >= tts_duration_sec - _EPS:
        return None
    return new_text, estimated


def fit_dubbing_line(
    text: str,
    image_window_sec: float,
    tts_duration_sec: float,
    llm_shorten_fn: Callable[[str, float], Any] | None = None,
    max_stretch: float = DEFAULT_MAX_STRETCH,
    *,
    hard_limit_sec: float = MAX_CLIP_SEC_DEFAULT,
) -> DubbingFitResult:
    """Fit a TTS line into its sentence window.

    Order of adaptation:
      1. TTS already fits -> use directly.
      2. TTS too long but ``tts * (1 - max_stretch)`` fits -> time-stretch
         (shorten only, at most ``max_stretch``, default 8%).
      3. Still too long -> call ``llm_shorten_fn(text, target_duration_sec)``;
         the shortened text is re-synthesized (``requires_resynthesis=True``)
         and may use the remaining 8% stretch budget.
      4. No usable LLM result (or still too long) -> ``needs_human``.

    The window is clamped to ``hard_limit_sec`` (12.25 s default) so a bad
    storyboard beat can never make a line exceed the shot hard limit.
    ``never_exceeds_clip`` is True only when ``final_duration_sec`` fits inside
    the effective window (and therefore inside the hard limit).
    """

    if not isinstance(text, str) or not text.strip():
        raise DubbingError("text must be a non-empty string")
    window_raw = _finite_number(image_window_sec, "image_window_sec")
    if window_raw <= 0:
        raise DubbingError("image_window_sec must be > 0")
    tts = _finite_number(tts_duration_sec, "tts_duration_sec")
    if tts <= 0:
        raise DubbingError("tts_duration_sec must be > 0")
    stretch_cap = _finite_number(max_stretch, "max_stretch")
    if not (0.0 <= stretch_cap < 0.5):
        raise DubbingError("max_stretch must be within [0, 0.5)")
    hard_limit = _finite_number(hard_limit_sec, "hard_limit_sec")
    if hard_limit <= 0:
        raise DubbingError("hard_limit_sec must be > 0")
    if llm_shorten_fn is not None and not callable(llm_shorten_fn):
        raise DubbingError("llm_shorten_fn must be callable or None")

    window_clamped = window_raw > hard_limit + _EPS
    effective = min(window_raw, hard_limit)
    required_ratio = effective / tts  # duration multiplier needed to fit

    base_kwargs = {
        "text": text,
        "image_window_sec": window_raw,
        "effective_window_sec": effective,
        "hard_limit_sec": hard_limit,
        "window_clamped": window_clamped,
        "tts_duration_sec": tts,
        "required_stretch_ratio": required_ratio,
    }
    clamp_note = (
        f"window {window_raw:.3f}s clamped to hard limit {hard_limit:.3f}s"
        if window_clamped
        else ""
    )

    # 1) Already fits.
    if tts <= effective + _EPS:
        return DubbingFitResult(
            final_text=text,
            final_duration_sec=tts,
            used_stretch=False,
            used_stretch_ratio=1.0,
            used_llm=False,
            requires_resynthesis=False,
            status=FitStatus.OK,
            never_exceeds_clip=tts <= hard_limit + _EPS,
            overflow_sec=0.0,
            notes=clamp_note,
            **base_kwargs,
        )

    # 2) Fits within the stretch budget (shorten only).
    min_stretched = tts * (1.0 - stretch_cap)
    if min_stretched <= effective + _EPS:
        ratio = max(effective / tts, 1.0 - stretch_cap)
        ratio = min(ratio, 1.0)
        final_duration = tts * ratio
        # Guard against epsilon overflow.
        if final_duration > effective:
            ratio = max(1.0 - stretch_cap, effective / tts)
            final_duration = min(tts * ratio, effective)
        return DubbingFitResult(
            final_text=text,
            final_duration_sec=final_duration,
            used_stretch=True,
            used_stretch_ratio=ratio,
            used_llm=False,
            requires_resynthesis=False,
            status=FitStatus.OK_STRETCH,
            never_exceeds_clip=final_duration <= effective + _EPS,
            overflow_sec=0.0,
            notes=(
                f"time-stretch {ratio:.4f} (speed x{1.0 / ratio:.4f})"
                + (f"; {clamp_note}" if clamp_note else "")
            ),
            **base_kwargs,
        )

    # 3) Needs LLM shortening (max stretch alone cannot fit).
    stretched_duration = tts * (1.0 - stretch_cap)
    if llm_shorten_fn is not None:
        target_duration = effective
        llm_error: str | None = None
        try:
            raw = llm_shorten_fn(text, target_duration)
        except Exception as exc:  # LLM/provider failure -> human fallback
            raw = None
            llm_error = f"{type(exc).__name__}: {exc}"
        parsed = _normalize_llm_result(
            raw,
            original_text=text,
            tts_duration_sec=tts,
            effective_window_sec=effective,
        )
        if parsed is not None:
            new_text, estimated = parsed
            if estimated <= effective + _EPS:
                return DubbingFitResult(
                    final_text=new_text,
                    final_duration_sec=estimated,
                    used_stretch=False,
                    used_stretch_ratio=1.0,
                    used_llm=True,
                    requires_resynthesis=True,
                    status=FitStatus.OK_LLM_SHORTENED,
                    never_exceeds_clip=estimated <= effective + _EPS,
                    overflow_sec=0.0,
                    llm_target_duration_sec=target_duration,
                    notes=(
                        "LLM shortened text; re-synthesize TTS and re-check via Q1a"
                        + (f"; {clamp_note}" if clamp_note else "")
                    ),
                    **base_kwargs,
                )
            if estimated * (1.0 - stretch_cap) <= effective + _EPS:
                ratio = max(effective / estimated, 1.0 - stretch_cap)
                ratio = min(ratio, 1.0)
                final_duration = min(estimated * ratio, effective)
                return DubbingFitResult(
                    final_text=new_text,
                    final_duration_sec=final_duration,
                    used_stretch=True,
                    used_stretch_ratio=ratio,
                    used_llm=True,
                    requires_resynthesis=True,
                    status=FitStatus.OK_LLM_SHORTENED,
                    never_exceeds_clip=final_duration <= effective + _EPS,
                    overflow_sec=0.0,
                    llm_target_duration_sec=target_duration,
                    notes=(
                        f"LLM shortened text + time-stretch {ratio:.4f}; "
                        "re-synthesize TTS and re-check via Q1a"
                        + (f"; {clamp_note}" if clamp_note else "")
                    ),
                    **base_kwargs,
                )
            # LLM text still cannot fit even with max stretch.
            best_duration = estimated * (1.0 - stretch_cap)
            return DubbingFitResult(
                final_text=new_text,
                final_duration_sec=best_duration,
                used_stretch=True,
                used_stretch_ratio=1.0 - stretch_cap,
                used_llm=True,
                requires_resynthesis=True,
                status=FitStatus.NEEDS_HUMAN,
                never_exceeds_clip=best_duration <= effective + _EPS,
                overflow_sec=max(0.0, best_duration - effective),
                llm_target_duration_sec=target_duration,
                notes=(
                    "LLM shortened text still exceeds window after max stretch; "
                    "human edit required"
                    + (f"; {clamp_note}" if clamp_note else "")
                ),
                **base_kwargs,
            )
        # Callback returned nothing usable -> human required.
        return DubbingFitResult(
            final_text=text,
            final_duration_sec=stretched_duration,
            used_stretch=True,
            used_stretch_ratio=1.0 - stretch_cap,
            used_llm=False,
            requires_resynthesis=False,
            status=FitStatus.NEEDS_HUMAN,
            never_exceeds_clip=stretched_duration <= effective + _EPS,
            overflow_sec=max(0.0, stretched_duration - effective),
            llm_target_duration_sec=target_duration,
            notes=(
                "LLM shorten returned no usable result; human edit required"
                + (f" ({llm_error})" if llm_error else "")
                + (f"; {clamp_note}" if clamp_note else "")
            ),
            **base_kwargs,
        )

    # 4) No LLM available -> mark for manual handling.
    return DubbingFitResult(
        final_text=text,
        final_duration_sec=stretched_duration,
        used_stretch=True,
        used_stretch_ratio=1.0 - stretch_cap,
        used_llm=False,
        requires_resynthesis=False,
        status=FitStatus.NEEDS_HUMAN,
        never_exceeds_clip=stretched_duration <= effective + _EPS,
        overflow_sec=max(0.0, stretched_duration - effective),
        notes=(
            "exceeds window even after max stretch and no llm_shorten_fn was "
            "provided; human edit required"
            + (f"; {clamp_note}" if clamp_note else "")
        ),
        **base_kwargs,
    )


# ---------------------------------------------------------------------------
# Multiple lines inside dialogue windows
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LineSlot:
    """Allocated time slot for one line inside a sentence window."""

    line_index: int
    window_index: int
    start_sec: float
    end_sec: float
    span_sec: float
    tts_duration_sec: float
    allocated_duration_sec: float
    needed_stretch_ratio: float
    fits_without_stretch: bool
    fits_with_stretch: bool
    overflow_sec: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "line_index": self.line_index,
            "window_index": self.window_index,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "span_sec": self.span_sec,
            "tts_duration_sec": self.tts_duration_sec,
            "allocated_duration_sec": self.allocated_duration_sec,
            "needed_stretch_ratio": self.needed_stretch_ratio,
            "fits_without_stretch": self.fits_without_stretch,
            "fits_with_stretch": self.fits_with_stretch,
            "overflow_sec": self.overflow_sec,
        }


def _normalize_windows(
    windows: Sequence[Any], hard_limit_sec: float
) -> list[tuple[float, float]]:
    parsed: list[tuple[float, float]] = []
    for i, window in enumerate(windows):
        start: Any = None
        end: Any = None
        if isinstance(window, (tuple, list)) and len(window) == 2:
            start, end = window
        elif isinstance(window, Mapping):
            start = window.get("start_sec")
            end = window.get("end_sec")
        elif hasattr(window, "start_sec") and hasattr(window, "end_sec"):
            start = window.start_sec  # SentenceWindow
            end = window.end_sec
        if start is None or end is None:
            raise DubbingError(
                f"window {i} must provide start_sec and end_sec"
            )
        s = _finite_number(start, f"window[{i}].start_sec")
        e = _finite_number(end, f"window[{i}].end_sec")
        s = max(0.0, s)
        e = min(hard_limit_sec, e)
        if e <= s + _EPS:
            continue
        parsed.append((s, e))
    parsed.sort(key=lambda item: (item[0], item[1]))
    cleaned: list[tuple[float, float]] = []
    previous_end = 0.0
    for s, e in parsed:
        s = max(s, previous_end)
        if e <= s + _EPS:
            continue
        cleaned.append((s, e))
        previous_end = e
    if not cleaned:
        raise DubbingError("no usable windows within the hard limit")
    return cleaned


def _allocate_lengths(
    durations: Sequence[float], span: float, max_stretch: float
) -> tuple[list[float], list[float]]:
    mins = [duration * (1.0 - max_stretch) for duration in durations]
    total_min = sum(mins)
    if total_min <= span + _EPS:
        alloc = mins[:]
        leftover = span - total_min
        extra = [duration - minimum for duration, minimum in zip(durations, mins, strict=False)]
        total_extra = sum(extra)
        if leftover > _EPS and total_extra > _EPS:
            if leftover >= total_extra - _EPS:
                alloc = [a + e for a, e in zip(alloc, extra, strict=False)]
            else:
                alloc = [
                    a + leftover * e / total_extra for a, e in zip(alloc, extra, strict=False)
                ]
        return alloc, mins
    alloc = [span * minimum / total_min for minimum in mins]
    return alloc, mins


def allocate_sentence_windows(
    tts_durations: Sequence[float],
    windows: Sequence[Any],
    *,
    max_stretch: float = DEFAULT_MAX_STRETCH,
    hard_limit_sec: float = MAX_CLIP_SEC_DEFAULT,
) -> list[LineSlot]:
    """Allocate several lines into non-overlapping windows.

    * When there are at least as many windows as lines, line *i* uses window
      *i*.  Extra windows stay unused.
    * When there are more lines than windows, consecutive lines are grouped
      into each window and the window is split between them: every line first
      receives its max-stretch minimum, then leftover time is shared in
      proportion to each line's remaining need.
    * Slots never overlap and never extend past ``hard_limit_sec``.
    """

    if isinstance(tts_durations, (str, bytes)) or not isinstance(tts_durations, Iterable):
        raise DubbingError("tts_durations must be a sequence of seconds")
    durations = [_finite_number(value, f"tts_durations[{i}]") for i, value in enumerate(tts_durations)]
    if not durations:
        return []
    if any(duration <= 0 for duration in durations):
        raise DubbingError("tts_durations must all be > 0")
    stretch_cap = _finite_number(max_stretch, "max_stretch")
    if not (0.0 <= stretch_cap < 0.5):
        raise DubbingError("max_stretch must be within [0, 0.5)")
    hard_limit = _finite_number(hard_limit_sec, "hard_limit_sec")
    if hard_limit <= 0:
        raise DubbingError("hard_limit_sec must be > 0")
    if isinstance(windows, (str, bytes)) or not isinstance(windows, Iterable):
        raise DubbingError("windows must be a sequence")
    cleaned = _normalize_windows(list(windows), hard_limit)

    line_count = len(durations)
    window_count = len(cleaned)
    groups: list[tuple[int, list[int]]] = []
    if line_count <= window_count:
        for i in range(line_count):
            groups.append((i, [i]))
    else:
        base, extra = divmod(line_count, window_count)
        cursor = 0
        for window_index in range(window_count):
            size = base + (1 if window_index < extra else 0)
            groups.append((window_index, list(range(cursor, cursor + size))))
            cursor += size

    slots: list[LineSlot] = []
    for window_index, line_indices in groups:
        w_start, w_end = cleaned[window_index]
        span = w_end - w_start
        group_durations = [durations[i] for i in line_indices]
        allocs, mins = _allocate_lengths(group_durations, span, stretch_cap)
        cursor_sec = w_start
        for i, alloc, minimum in zip(line_indices, allocs, mins, strict=False):
            start = cursor_sec
            end = min(cursor_sec + alloc, w_end)
            if end < start:
                end = start
            duration = durations[i]
            allocated = max(0.0, end - start)
            ratio = min(1.0, allocated / duration) if duration > 0 else 1.0
            slots.append(
                LineSlot(
                    line_index=i,
                    window_index=window_index,
                    start_sec=start,
                    end_sec=end,
                    span_sec=span,
                    tts_duration_sec=duration,
                    allocated_duration_sec=allocated,
                    needed_stretch_ratio=ratio,
                    fits_without_stretch=duration <= allocated + _EPS,
                    fits_with_stretch=minimum <= allocated + _EPS,
                    overflow_sec=max(0.0, minimum - allocated),
                )
            )
            cursor_sec = end
    return slots


# ---------------------------------------------------------------------------
# Dialogue strategy: native audio first, TTS/external dub only as fallback
# ---------------------------------------------------------------------------


def _has_whisper_issue(issues: Any) -> bool:
    if issues is None:
        return False
    if isinstance(issues, bool):
        return issues
    if isinstance(issues, str):
        return bool(issues.strip())
    if isinstance(issues, Mapping):
        for key in ("has_issues", "issues", "failures", "mismatches", "problems"):
            if key in issues:
                return _has_whisper_issue(issues[key])
        for key in ("ok", "passed", "passes"):
            if key in issues:
                return not bool(issues[key])
        status = issues.get("status")
        if isinstance(status, str):
            return status.strip().lower() in {
                "fail",
                "failed",
                "error",
                "mismatch",
                "missing",
                "extra",
                "wrong",
            }
        return len(issues) > 0
    if isinstance(issues, Iterable):
        for item in issues:
            if _has_whisper_issue(item):
                return True
        return False
    return bool(issues)


def should_replace_audio(whisper_issues: Any, retries: int) -> bool:
    """Decide whether native H3 audio must be replaced by TTS / external dub.

    Default is native-first: replacement is only allowed when the Whisper
    dialogue check found issues AND the shot has already been retried at least
    ``MIN_RETRIES_BEFORE_REPLACE`` (2) times.
    """

    if isinstance(retries, bool) or not isinstance(retries, int):
        raise DubbingError("retries must be an integer")
    if retries < MIN_RETRIES_BEFORE_REPLACE:
        return False
    return _has_whisper_issue(whisper_issues)


# ---------------------------------------------------------------------------
# tela ``--audio`` argument mapping
# ---------------------------------------------------------------------------

TELA_AUDIO_FLAG = "--audio"
# tela 0.5.20 is documented with ``--audio forced/generate/none/<path>``;
# M0 must confirm the exact syntax on the real engine.  This helper only
# produces argv tokens and never executes anything.
TELA_AUDIO_MODES = ("generate", "none", "forced")


def external_audio_arg(audio_policy: AudioPolicy | str, path: str | None = None) -> list[str]:
    """Map ``audio_policy`` to tela ``--audio`` CLI arguments.

    Mapping:
      * ``native`` -> ``--audio generate`` (keep H3 native dialogue + music).
      * ``native_music_off`` -> ``--audio generate``; the "no music"
        instruction is a prompt-level rule (``non_diegetic_music`` field),
        then a separate music lane is added in post (see plan module 18).
      * ``external_dub`` -> ``--audio <path>`` (requires a path).
      * explicit tela modes ``generate`` / ``none`` / ``forced`` are passed
        through for capability probing and special cases.
    """

    if isinstance(audio_policy, AudioPolicy):
        policy = audio_policy
    elif isinstance(audio_policy, str):
        raw_value = audio_policy.strip().lower()
        if raw_value in TELA_AUDIO_MODES:
            return [TELA_AUDIO_FLAG, raw_value]
        try:
            policy = AudioPolicy.parse(raw_value)
        except AudioContractError as exc:
            raise DubbingError(str(exc)) from exc
    else:
        raise DubbingError(
            f"audio_policy must be AudioPolicy or str, got {type(audio_policy).__name__}"
        )

    if policy is AudioPolicy.NATIVE:
        return [TELA_AUDIO_FLAG, "generate"]
    if policy is AudioPolicy.NATIVE_MUSIC_OFF:
        return [TELA_AUDIO_FLAG, "generate"]
    # external_dub
    if path is None:
        raise DubbingError("external_dub requires an audio path for --audio <path>")
    try:
        validated = validate_path_arg(path, field_name="external audio path")
    except TimelineError as exc:
        raise DubbingError(str(exc)) from exc
    return [TELA_AUDIO_FLAG, validated]
