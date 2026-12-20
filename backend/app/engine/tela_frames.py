"""Tela frame-count / size / VRAM / window-planning math (P1-1, P1-5).

Fact source
-----------
``REPORT.md`` (H3-tela-Studio analysis) §2 P1-1 and P1-5, §5.2 and §6:

* tela runs at a fixed 24 fps and caps a generation at 600 s.
* Legal frame counts are ``17k + 5``: 22, 39, 56, ..., 14404.  (The report's
  list starts at 22, i.e. k >= 1; k = 0 would be 5 frames and is excluded
  here.  That boundary is explicit and tested.)
* Requested durations snap *up* to the next legal frame count; the extra tail
  is trimmed later by delivery (video re-encode, audio copy).
* Image dimensions must be multiples of 32, bounded to 256..4096.
* Single-generation frame limit by total VRAM: >= 30 GB -> 651 frames,
  >= 22 GB -> 481, >= 14 GB -> 362, >= 10 GB -> 243, otherwise 141.
* Long-video windowing: window and overlap frame counts must both be
  ``17n + 5``; step = ``(window - overlap)`` rounded down to a multiple of 17
  (at least 17); the last window is aligned flush with the end of the clip
  rather than cut from the head; window presets are 141/243/362/481 with a
  fixed overlap of 39 frames.
* Optional P1-5 auto VRAM budget: reserve 1 GB for <= 8 GB VRAM, 1.5 GB for
  8..24 GB, 2 GB for >= 24 GB, floor the result to 256 MB, minimum 3072 MB.

This module is a pure-function library (no I/O, no network, no GPU).  The
implementation is original and only uses the facts/ideas above; upstream
(H3-tela-Studio) has no LICENSE and no upstream code or wording was copied.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

FPS = 24
MAX_SECONDS = 600
MAX_SEC = MAX_SECONDS  # alias matching the report's shorthand

FRAME_STEP = 17
FRAME_OFFSET = 5
# k >= 1 so the smallest legal count is 17 * 1 + 5 = 22 (REPORT.md VALID[]).
MIN_FRAMES = 22

WINDOW_OVERLAP = 39
WINDOW_PRESETS: tuple[int, ...] = (141, 243, 362, 481)
DEFAULT_WINDOW_FRAMES = WINDOW_PRESETS[-1]

SIZE_MULTIPLE = 32
MIN_SIDE = 256
MAX_SIDE = 4096

# (min_vram_gb, max_frames) in descending order (REPORT.md P1-1 singleMaxF).
SINGLE_MAX_BY_VRAM: tuple[tuple[float, int], ...] = (
    (30.0, 651),
    (22.0, 481),
    (14.0, 362),
    (10.0, 243),
    (0.0, 141),
)


def _snap_frames_unbounded(frames: int) -> int:
    k = max(1, (frames - FRAME_OFFSET + FRAME_STEP - 1) // FRAME_STEP)
    return FRAME_STEP * k + FRAME_OFFSET


# 600 s * 24 fps = 14400 -> snapped up to the legal 14404 (k = 847).
MAX_FRAMES = _snap_frames_unbounded(MAX_SECONDS * FPS)


def _require_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    return value


def _require_number(value: Any, name: str, *, positive: bool = True, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if positive and (number < 0 or (number == 0 and not allow_zero)):
        raise ValueError(f"{name} must be positive, got {value!r}")
    if not positive and number < 0:
        raise ValueError(f"{name} must not be negative, got {value!r}")
    return number


def _is_frame_rule(value: int) -> bool:
    return (value - FRAME_OFFSET) % FRAME_STEP == 0


def is_valid_frames(n: int, *, max_frames: int = MAX_FRAMES) -> bool:
    """True when *n* is a legal tela frame count ``17k + 5`` (k >= 1).

    Legal range is 22..14404 by default.  5 frames (k = 0) is deliberately
    rejected: the report's valid-frame list begins at 22.
    """
    if isinstance(n, bool) or not isinstance(n, int):
        return False
    if n < MIN_FRAMES or n > max_frames:
        return False
    return _is_frame_rule(n)


def valid_frames(max_seconds: float = MAX_SECONDS, *, fps: float = FPS) -> tuple[int, ...]:
    """Return all legal frame counts up to *max_seconds* (rounded up).

    Matching :func:`snap_seconds_to_frames`, ``max_seconds`` is rounded up to
    the next legal frame boundary; the default 600 s therefore ends at 14404.
    """
    seconds = _require_number(max_seconds, "max_seconds")
    fps_value = _require_number(fps, "fps")
    if seconds > MAX_SECONDS:
        raise ValueError(f"max_seconds must be <= {MAX_SECONDS}, got {max_seconds!r}")
    raw = math.ceil(seconds * fps_value - 1e-9)
    upper = min(MAX_FRAMES, _snap_frames_unbounded(max(1, raw)))
    return tuple(range(MIN_FRAMES, upper + 1, FRAME_STEP))


def snap_frames(frames: int) -> int:
    """Snap a frame count up to the next legal ``17k + 5`` value."""
    value = _require_int(frames, "frames")
    if value <= 0:
        raise ValueError(f"frames must be positive, got {frames!r}")
    if value > MAX_FRAMES:
        raise ValueError(f"frames must be <= {MAX_FRAMES}, got {frames!r}")
    return _snap_frames_unbounded(value)


def snap_seconds_to_frames(seconds: float, fps: float = FPS, *, max_seconds: float = MAX_SECONDS) -> int:
    """Snap a requested duration to legal frames, rounding up.

    8 s -> 192, 12.25 s -> 294, 600 s -> 14404.  Non-positive, non-finite or
    beyond the engine limit raises ``ValueError``.
    """
    seconds_value = _require_number(seconds, "seconds")
    fps_value = _require_number(fps, "fps")
    limit = _require_number(max_seconds, "max_seconds")
    if seconds_value > limit:
        raise ValueError(f"seconds must be <= {limit}, got {seconds!r}")
    raw = math.ceil(seconds_value * fps_value - 1e-9)
    return snap_frames(max(1, raw))


def is_32_multiple(value: int, multiple: int = SIZE_MULTIPLE) -> bool:
    """True when *value* is a positive integer multiple of *multiple*."""
    m = _require_int(multiple, "multiple")
    if m <= 0:
        raise ValueError(f"multiple must be positive, got {multiple!r}")
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return value > 0 and value % m == 0


def snap_dim(
    value: float,
    multiple: int = SIZE_MULTIPLE,
    min_side: int = MIN_SIDE,
    max_side: int = MAX_SIDE,
    mode: Literal["nearest", "floor", "ceil"] = "nearest",
) -> int:
    """Snap one dimension to a multiple of 32 within 256..4096.

    ``nearest`` (default) resolves ties downward: 720 -> 704, 721 -> 736;
    1280 stays 1280, 1248 stays 1248.  Values below the minimum clamp to the
    smallest legal side, values above the maximum clamp to the largest legal
    side.  Output is always a multiple of *multiple*.
    """
    if mode not in ("nearest", "floor", "ceil"):
        raise ValueError(f"mode must be 'nearest', 'floor' or 'ceil', got {mode!r}")
    m = _require_int(multiple, "multiple")
    if m <= 0 or m % 2:
        raise ValueError(f"multiple must be a positive even integer, got {multiple!r}")
    low = _require_int(min_side, "min_side")
    high = _require_int(max_side, "max_side")
    if low <= 0 or high <= 0 or low > high:
        raise ValueError(f"invalid side bounds: {low}..{high}")
    number = _require_number(value, "value")
    quotient = number / m
    if mode == "floor":
        index = math.floor(quotient)
    elif mode == "ceil":
        index = math.ceil(quotient)
    else:
        lower = math.floor(quotient)
        remainder = number - lower * m
        index = lower + 1 if remainder > m / 2 + 1e-9 else lower
    candidate = int(index * m)
    min_multiple = math.ceil(low / m) * m
    max_multiple = math.floor(high / m) * m
    if min_multiple > max_multiple:
        raise ValueError(f"no multiple of {m} within {low}..{high}")
    return int(max(min_multiple, min(max_multiple, candidate)))


def snap_size(
    width: float,
    height: float,
    multiple: int = SIZE_MULTIPLE,
    min_side: int = MIN_SIDE,
    max_side: int = MAX_SIDE,
    mode: Literal["nearest", "floor", "ceil"] = "nearest",
) -> tuple[int, int]:
    """Snap ``(width, height)`` independently (supports non-16:9 sizes).

    1280x720 -> 1280x704 (32 multiples, tie down); 1248x704 stays unchanged.
    """
    return (
        snap_dim(width, multiple=multiple, min_side=min_side, max_side=max_side, mode=mode),
        snap_dim(height, multiple=multiple, min_side=min_side, max_side=max_side, mode=mode),
    )


def single_max_frames(vram_gb: float) -> int:
    """Maximum single-generation frames for a total VRAM size in GB.

    >= 30 -> 651, >= 22 -> 481, >= 14 -> 362, >= 10 -> 243, else 141.
    Every result is a legal ``17k + 5`` frame count.
    """
    vram = _require_number(vram_gb, "vram_gb")
    for threshold, frames in SINGLE_MAX_BY_VRAM:
        if vram >= threshold:
            return frames
    return SINGLE_MAX_BY_VRAM[-1][1]  # pragma: no cover - vram > 0 hits 0.0


def needs_windowed(frames: int, vram_gb: float) -> bool:
    """True when *frames* exceeds what a single generation can hold."""
    total = _require_int(frames, "frames")
    if total <= 0:
        raise ValueError(f"frames must be positive, got {frames!r}")
    return total > single_max_frames(vram_gb)


def auto_vram_budget_mb(vram_total_mb: float, reserve_gb: float | None = None) -> int:
    """Compute the ``--vram-budget`` value in MB (REPORT.md P1-5).

    Reserve is 1 GB for <= 8 GB VRAM, 1.5 GB for 8..24 GB, 2 GB for >= 24 GB
    (boundary 24 GB uses the >= 24 rule).  The budget is floored to 256 MB
    and clamped to a 3072 MB minimum.  ``reserve_gb`` overrides the reserve.
    """
    total_mb = _require_number(vram_total_mb, "vram_total_mb")
    if reserve_gb is None:
        total_gb = total_mb / 1024.0
        if total_gb <= 8.0:
            reserve = 1.0
        elif total_gb < 24.0:
            reserve = 1.5
        else:
            reserve = 2.0
    else:
        reserve = _require_number(reserve_gb, "reserve_gb", positive=False, allow_zero=True)
    budget = total_mb - reserve * 1024.0
    floored = int(math.floor(budget / 256.0) * 256)
    return max(3072, floored)


@dataclass(frozen=True)
class WindowPlan:
    """One generation window; frame ranges are half-open ``[start, end)``."""

    index: int
    start_frame: int
    end_frame: int
    effective_start: int
    effective_end: int
    length: int
    overlap_prev: int
    overlap_next: int = 0

    @property
    def effective_length(self) -> int:
        return self.effective_end - self.effective_start

    @property
    def duration_seconds(self) -> float:
        return self.length / FPS

    @property
    def effective_duration_seconds(self) -> float:
        return self.effective_length / FPS

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["effective_length"] = self.effective_length
        return data


def plan_windows(
    total_frames: int,
    *,
    vram_gb: float | None = None,
    window_frames: int | None = None,
    overlap_frames: int = WINDOW_OVERLAP,
) -> list[WindowPlan]:
    """Plan generation windows for a long clip.

    ``total_frames``, ``window_frames`` and ``overlap_frames`` must all be
    legal ``17k + 5`` counts (22..14404).  When ``window_frames`` is omitted
    it comes from ``single_max_frames(vram_gb)`` if ``vram_gb`` is given, or
    from :data:`DEFAULT_WINDOW_FRAMES` (481) otherwise.  If both ``vram_gb``
    and ``window_frames`` are given, ``window_frames`` must not exceed the
    VRAM limit.

    Step = ``(window - overlap)`` floored to a multiple of 17 (at least 17).
    Intermediate windows start at multiples of the step; the final window is
    shifted so ``end_frame == total_frames`` (flush with the clip end).  Each
    window's ``effective_start..effective_end`` is the *new* content produced
    by that window (after the previous window's end); the effective ranges
    partition ``[0, total_frames)`` without gaps or overlaps.
    """
    total = _require_int(total_frames, "total_frames")
    if not is_valid_frames(total):
        raise ValueError(f"total_frames must be a legal 17k+5 count (22..{MAX_FRAMES}), got {total_frames!r}")
    overlap = _require_int(overlap_frames, "overlap_frames")
    if not is_valid_frames(overlap):
        raise ValueError(f"overlap_frames must be a legal 17k+5 count, got {overlap_frames!r}")

    vram_limit: int | None = None
    if vram_gb is not None:
        vram_limit = single_max_frames(vram_gb)
    if window_frames is None:
        window = vram_limit if vram_limit is not None else DEFAULT_WINDOW_FRAMES
    else:
        window = _require_int(window_frames, "window_frames")
        if not is_valid_frames(window):
            raise ValueError(f"window_frames must be a legal 17k+5 count, got {window_frames!r}")
        if vram_limit is not None and window > vram_limit:
            raise ValueError(
                f"window_frames {window} exceeds single_max_frames({vram_gb}={vram_limit})"
            )
    if overlap >= window:
        raise ValueError(f"overlap_frames ({overlap}) must be smaller than window_frames ({window})")

    if total <= window:
        return [
            WindowPlan(
                index=0,
                start_frame=0,
                end_frame=total,
                effective_start=0,
                effective_end=total,
                length=total,
                overlap_prev=0,
                overlap_next=0,
            )
        ]

    raw_step = window - overlap
    step = max(FRAME_STEP, (raw_step // FRAME_STEP) * FRAME_STEP)
    count = 1 + math.ceil((total - window) / step)
    starts: list[int] = []
    ends: list[int] = []
    for index in range(count):
        if index == count - 1:
            start = total - window
        else:
            start = index * step
        starts.append(start)
        ends.append(start + window)

    plans: list[WindowPlan] = []
    for index in range(count):
        start = starts[index]
        end = ends[index]
        if index == 0:
            effective_start = start
            overlap_prev = 0
        else:
            previous_end = ends[index - 1]
            effective_start = previous_end
            overlap_prev = previous_end - start
        overlap_next = ends[index] - starts[index + 1] if index + 1 < count else 0
        plans.append(
            WindowPlan(
                index=index,
                start_frame=start,
                end_frame=end,
                effective_start=effective_start,
                effective_end=end,
                length=end - start,
                overlap_prev=overlap_prev,
                overlap_next=overlap_next,
            )
        )
    return plans


@dataclass(frozen=True)
class TrimInfo:
    """Tail-trim information for delivery after snapping frames upward."""

    total_frames: int
    target_frames: int
    extra_frames: int
    generated_seconds: float
    target_seconds: float

    @property
    def needs_trim(self) -> bool:
        return self.extra_frames > 0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["needs_trim"] = self.needs_trim
        return data


def trim_tail_info(total_frames: int, target_frames: int) -> TrimInfo:
    """Describe how many tail frames exceed the requested target duration."""
    total = _require_int(total_frames, "total_frames")
    target = _require_int(target_frames, "target_frames")
    if total <= 0 or target <= 0:
        raise ValueError("total_frames and target_frames must be positive")
    if target > total:
        raise ValueError(f"target_frames ({target}) exceeds total_frames ({total})")
    return TrimInfo(
        total_frames=total,
        target_frames=target,
        extra_frames=total - target,
        generated_seconds=total / FPS,
        target_seconds=target / FPS,
    )


def trim_extra_frames(total_frames: int, target_frames: int) -> int:
    """Return how many tail frames to trim (``total - target``; never negative)."""
    return trim_tail_info(total_frames, target_frames).extra_frames


def validate_windows(plans: Sequence[WindowPlan], total_frames: int) -> bool:
    """Return True when *plans* cover ``[0, total_frames)`` without gaps.

    Coverage is checked both for window ranges (union) and for the effective
    new-content ranges (contiguous partition).  Useful for callers/tests.
    """
    if not plans:
        return False
    if plans[0].start_frame != 0 or plans[-1].end_frame != total_frames:
        return False
    cursor = 0
    for index, window in enumerate(plans):
        if window.index != index:
            return False
        if window.start_frame < 0 or window.end_frame > total_frames:
            return False
        if window.end_frame - window.start_frame != window.length or window.length <= 0:
            return False
        if window.effective_end != window.end_frame:
            return False
        if window.effective_start != cursor:
            return False
        if window.effective_end <= window.effective_start:
            return False
        if index == 0:
            if window.start_frame != 0 or window.overlap_prev != 0:
                return False
        else:
            previous = plans[index - 1]
            if window.start_frame <= previous.start_frame:
                return False
            if window.start_frame > previous.end_frame:
                return False
            if window.overlap_prev != previous.end_frame - window.start_frame:
                return False
        cursor = window.effective_end
    return cursor == total_frames
