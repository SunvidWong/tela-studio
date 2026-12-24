"""Timeline model and pure ffmpeg command builders for Tela Studio.

Everything in this module is pure: builders only return argv lists / filter
strings and never launch a process.  All subprocess arguments are passed as a
list (never a shell string), so paths containing spaces, Chinese characters
(e.g. an arbitrary configured workbench root) or shell metacharacters are safe as single argv items.

Security notes
--------------
* Only numeric/derived values are interpolated into ``filter_complex``; user
  supplied paths, render ids and track names never enter the filter graph.
* Output paths are validated against the allowed roots (default:
  ``TELA_WORKBENCH_ROOT`` or ``D:\\TelaStudio``) so the workbench cannot write outside that root.
  Tests and deployments on other hosts can override ``allowed_roots`` with a
  temporary directory via settings/parameters.
* Paths with control characters (NUL, CR, LF, ...) or a leading ``-`` are
  rejected before they reach ffmpeg.
"""

from __future__ import annotations

import copy
import math
import ntpath
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .contracts import AudioContractError, TrackType

# ---------------------------------------------------------------------------
# Errors / numbers
# ---------------------------------------------------------------------------


class TimelineError(ValueError):
    """Invalid timeline/edit model."""


class PathPolicyError(TimelineError):
    """Output path rejected by the path sandbox / validation rules."""


def _fmt(value: float) -> str:
    """Format a number for ffmpeg filter strings (locale independent)."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TimelineError(f"expected a number, got {type(value).__name__}")
    if not math.isfinite(float(value)):
        raise TimelineError(f"non-finite number {value!r} is not allowed")
    if float(value) == 0.0:
        return "0"
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        return "0"
    return text


def _require_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TimelineError(f"{name} must be a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise TimelineError(f"{name} must be finite, got {value!r}")
    return number


def _require_int(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TimelineError(f"{name} must be an integer, got {type(value).__name__}")
    if value < minimum:
        raise TimelineError(f"{name} must be >= {minimum}, got {value}")
    return value


def _check_label_text(value: Any, name: str, *, max_length: int = 256) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TimelineError(f"{name} must be a non-empty string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise TimelineError(f"{name} must not contain control characters")
    if len(value) > max_length:
        raise TimelineError(f"{name} is too long")
    return value


# ---------------------------------------------------------------------------
# Path validation / sandbox
# ---------------------------------------------------------------------------

DEFAULT_WINDOWS_ROOT = os.getenv("TELA_WORKBENCH_ROOT", r"D:\TelaStudio")
DEFAULT_OUTPUT_ROOTS: tuple[str, ...] = (DEFAULT_WINDOWS_ROOT,)

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_UNC_RE = re.compile(r"^\\\\[^\\]+\\[^\\]+")


def _is_windows_style(path: str) -> bool:
    if _WINDOWS_DRIVE_RE.match(path) or _UNC_RE.match(path):
        return True
    # A path with backslashes and no leading slash is treated as Windows.
    return "\\" in path and not path.startswith("/")


def validate_path_arg(
    path: Any,
    *,
    field_name: str = "path",
    allow_relative: bool = True,
) -> str:
    """Validate a single argv path argument.

    Shell metacharacters are allowed (argv lists never invoke a shell), but
    control characters and option-like leading dashes are rejected.
    """

    if isinstance(path, bytes):
        raise PathPolicyError(f"{field_name} must be a text string")
    if not isinstance(path, str):
        if hasattr(path, "__fspath__"):
            path = path.__fspath__()
            if isinstance(path, bytes):
                raise PathPolicyError(f"{field_name} must be a text string")
        else:
            raise PathPolicyError(
                f"{field_name} must be a path string, got {type(path).__name__}"
            )
    if not path.strip():
        raise PathPolicyError(f"{field_name} must not be empty")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        raise PathPolicyError(f"{field_name} must not contain control characters")
    if len(path) > 4096:
        raise PathPolicyError(f"{field_name} is too long")
    if path.startswith("-"):
        raise PathPolicyError(
            f"{field_name} must not start with '-' (would look like an option)"
        )
    if path.endswith(("/", "\\")):
        raise PathPolicyError(
            f"{field_name} must be a file path, not a directory: {path!r}"
        )
    if not allow_relative and not _is_absolute_path(path):
        raise PathPolicyError(f"{field_name} must be an absolute path: {path!r}")
    return path


def _is_absolute_path(path: str) -> bool:
    if _is_windows_style(path):
        return bool(_WINDOWS_DRIVE_RE.match(path)) or bool(_UNC_RE.match(path))
    return os.path.isabs(path)


def validate_binary(binary: Any, *, field_name: str = "ffmpeg") -> str:
    if not isinstance(binary, str) or not binary.strip():
        raise TimelineError(f"{field_name} binary must be a non-empty string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in binary):
        raise TimelineError(f"{field_name} binary contains control characters")
    if binary.strip().startswith("-"):
        raise TimelineError(f"{field_name} binary must not start with '-'")
    return binary


def join_path(base: str, *names: str) -> str:
    """Join paths using Windows or POSIX semantics depending on ``base``."""

    base = validate_path_arg(base, field_name="base_path")
    for name in names:
        _check_label_text(name, "path component")
        if name.startswith(("\\", "/")) or "/" in name or "\\" in name:
            raise PathPolicyError(f"path component must be a plain name: {name!r}")
    if _is_windows_style(base):
        return ntpath.join(base, *names)
    return os.path.join(base, *names)


def is_path_within_roots(path: Any, roots: Sequence[Any] | None = None) -> bool:
    """Cross-platform (Windows/POSIX) containment check for output paths."""

    try:
        text = validate_path_arg(path)
    except PathPolicyError:
        return False
    root_list = tuple(roots) if roots is not None else DEFAULT_OUTPUT_ROOTS
    if not root_list:
        return False
    if _is_windows_style(text):
        if not _is_absolute_path(text):
            return False
        normalized = ntpath.normpath(text)
        for raw_root in root_list:
            if not isinstance(raw_root, str) or not _is_windows_style(raw_root):
                continue
            root = ntpath.normpath(raw_root)
            if not _is_absolute_path(root):
                continue
            if ntpath.splitdrive(normalized)[0].lower() != ntpath.splitdrive(root)[0].lower():
                continue
            root_prefix = root.rstrip("\\/").lower() + "\\"
            if normalized.lower() == root.lower() or normalized.lower().startswith(root_prefix):
                return True
        return False
    if not os.path.isabs(text):
        return False
    normalized = os.path.normpath(text)
    for raw_root in root_list:
        if not isinstance(raw_root, str) or _is_windows_style(raw_root):
            continue
        if not os.path.isabs(raw_root):
            continue
        root = os.path.normpath(raw_root)
        try:
            if os.path.commonpath([normalized, root]) == root:
                return True
        except ValueError:
            continue
    return False


def ensure_output_path(path: Any, allowed_roots: Sequence[Any] | None = None) -> str:
    """Validate that ``path`` is a writable file path inside the allowed roots."""

    text = validate_path_arg(path, field_name="output_path", allow_relative=False)
    roots = tuple(allowed_roots) if allowed_roots is not None else DEFAULT_OUTPUT_ROOTS
    if not roots:
        raise PathPolicyError("allowed_roots must not be empty")
    normalized = ntpath.normpath(text) if _is_windows_style(text) else os.path.normpath(text)
    if normalized.endswith(("\\", "/")):
        raise PathPolicyError(f"output_path must be a file path, not a directory: {text!r}")
    if not is_path_within_roots(text, roots):
        shown_roots = ", ".join(str(root) for root in roots)
        raise PathPolicyError(
            f"output_path {text!r} is outside allowed roots ({shown_roots})"
        )
    # Reject the root directory itself.
    for raw_root in roots:
        if not isinstance(raw_root, str):
            continue
        if _is_windows_style(text):
            if _is_windows_style(raw_root) and normalized.lower() == ntpath.normpath(raw_root).lower():
                raise PathPolicyError("output_path must not be the allowed root directory")
        elif os.path.isabs(raw_root) and normalized == os.path.normpath(raw_root):
            raise PathPolicyError("output_path must not be the allowed root directory")
    return text


# ---------------------------------------------------------------------------
# Loudness / ducking settings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LoudnormSettings:
    """EBU R128 loudnorm target (default master: -16 LUFS, -1 dBTP)."""

    target_lufs: float = -16.0
    true_peak_db: float = -1.0
    lra: float = 11.0
    sample_rate: int = 48000

    def __post_init__(self) -> None:
        lufs = _require_number(self.target_lufs, "target_lufs")
        if not (-70.0 <= lufs <= -5.0):
            raise TimelineError("target_lufs must be between -70 and -5 LUFS")
        tp = _require_number(self.true_peak_db, "true_peak_db")
        if not (-20.0 <= tp <= 0.0):
            raise TimelineError("true_peak_db must be between -20 and 0 dBTP")
        lra = _require_number(self.lra, "lra")
        if not (0.0 <= lra <= 50.0):
            raise TimelineError("lra must be between 0 and 50 LU")
        rate = _require_int(self.sample_rate, "sample_rate", minimum=8000)
        if rate > 192000:
            raise TimelineError("sample_rate is unreasonably large")

    def filter_str(self, prefix: str = "") -> str:
        """Return the ``loudnorm=...`` filter string (no leading comma)."""

        return (
            f"{prefix}loudnorm=I={_fmt(self.target_lufs)}"
            f":TP={_fmt(self.true_peak_db)}:LRA={_fmt(self.lra)}"
        )

    @classmethod
    def master_default(cls) -> LoudnormSettings:
        return cls(target_lufs=-16.0, true_peak_db=-1.0, lra=11.0, sample_rate=48000)

    @classmethod
    def lane_default(cls) -> LoudnormSettings:
        # Slightly lower true peak on individual lanes leaves headroom for
        # the final -16 LUFS / <= -1 dBTP master loudnorm pass.
        return cls(target_lufs=-16.0, true_peak_db=-1.5, lra=11.0, sample_rate=48000)


@dataclass(frozen=True)
class DuckingSettings:
    """Sidechain compression of the music lane keyed by the dialogue lane."""

    enabled: bool = True
    threshold: float = 0.05
    ratio: float = 8.0
    attack_ms: float = 5.0
    release_ms: float = 250.0
    makeup: float = 1.0
    knee: float = 2.83
    level_sc: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise TimelineError("ducking.enabled must be a bool")
        threshold = _require_number(self.threshold, "ducking threshold")
        if not (0.000976563 <= threshold <= 1.0):
            raise TimelineError("ducking threshold must be within [0.000976563, 1]")
        ratio = _require_number(self.ratio, "ducking ratio")
        if not (1.0 <= ratio <= 20.0):
            raise TimelineError("ducking ratio must be within [1, 20]")
        attack = _require_number(self.attack_ms, "ducking attack_ms")
        release = _require_number(self.release_ms, "ducking release_ms")
        if not (0.01 <= attack <= 2000.0):
            raise TimelineError("ducking attack_ms must be within [0.01, 2000]")
        if not (0.01 <= release <= 9000.0):
            raise TimelineError("ducking release_ms must be within [0.01, 9000]")
        makeup = _require_number(self.makeup, "ducking makeup")
        if not (1.0 <= makeup <= 64.0):
            raise TimelineError("ducking makeup must be within [1, 64]")
        knee = _require_number(self.knee, "ducking knee")
        if not (1.0 <= knee <= 8.0):
            raise TimelineError("ducking knee must be within [1, 8]")
        level_sc = _require_number(self.level_sc, "ducking level_sc")
        if not (0.015625 <= level_sc <= 64.0):
            raise TimelineError("ducking level_sc must be within [0.015625, 64]")

    def filter_str(self) -> str:
        return (
            f"sidechaincompress=threshold={_fmt(self.threshold)}"
            f":ratio={_fmt(self.ratio)}:attack={_fmt(self.attack_ms)}"
            f":release={_fmt(self.release_ms)}:makeup={_fmt(self.makeup)}"
            f":knee={_fmt(self.knee)}:level_sc={_fmt(self.level_sc)}"
        )


# ---------------------------------------------------------------------------
# Clip / bookend / timeline models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Clip:
    """One rendered shot placed on the timeline with frame-accurate trims."""

    render_id: str
    path: str
    total_frames: int = 294
    fps: float = 24.0
    trim_head_frames: int = 0
    trim_tail_frames: int = 0
    fade_in_frames: int = 0
    fade_out_frames: int = 0
    has_audio: bool = True
    volume_db: float = 0.0
    # Basic editing effect: playback speed multiplier (0.25x..4x) and whether
    # audio pitch is preserved (``atempo``) or shifted (``asetrate``).
    speed: float = 1.0
    preserve_pitch: bool = True
    # Per-clip effects (applied to this clip only; global ``Timeline.video_effects``
    # still applies after concatenation).
    video_effects: VideoEffects | None = None
    overlays: tuple[Overlay, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "render_id", _check_label_text(self.render_id, "render_id")
        )
        object.__setattr__(
            self, "path", validate_path_arg(self.path, field_name="clip path")
        )
        total = _require_int(self.total_frames, "total_frames", minimum=1)
        fps = _require_number(self.fps, "fps")
        if fps <= 0:
            raise TimelineError("fps must be > 0")
        head = _require_int(self.trim_head_frames, "trim_head_frames")
        tail = _require_int(self.trim_tail_frames, "trim_tail_frames")
        if head + tail >= total:
            raise TimelineError("trim_head_frames + trim_tail_frames must leave at least 1 frame")
        effective = total - head - tail
        fade_in = _require_int(self.fade_in_frames, "fade_in_frames")
        fade_out = _require_int(self.fade_out_frames, "fade_out_frames")
        if fade_in + fade_out > effective:
            raise TimelineError(
                "fade_in_frames + fade_out_frames must not exceed the remaining clip frames"
            )
        if not isinstance(self.has_audio, bool):
            raise TimelineError("has_audio must be a bool")
        volume = _require_number(self.volume_db, "volume_db")
        if not (-60.0 <= volume <= 24.0):
            raise TimelineError("volume_db must be within [-60, 24] dB")
        speed = _require_number(self.speed, "speed")
        if not (0.25 <= speed <= 4.0):
            raise TimelineError("speed must be within [0.25, 4.0]")
        if abs(speed - 1.0) > 1e-9:
            output_frames = effective / speed
            if abs(output_frames - round(output_frames)) > 1e-6:
                raise TimelineError(
                    "speed change must yield a whole number of output frames "
                    f"(effective_frames={effective}, speed={speed}); adjust trims or speed"
                )
        if not isinstance(self.preserve_pitch, bool):
            raise TimelineError("preserve_pitch must be a bool")
        if self.video_effects is not None and not isinstance(
            self.video_effects, VideoEffects
        ):
            raise TimelineError("clip video_effects must be VideoEffects or None")
        if self.video_effects is not None and self.video_effects.stabilize is not None:
            raise TimelineError(
                "per-clip video_effects.stabilize is not supported; "
                "apply stabilize globally via timeline video_effects.stabilize"
            )
        raw_overlays = self.overlays
        if raw_overlays is None:
            raw_overlays = ()
        if isinstance(raw_overlays, (Overlay, str, bytes)) or not isinstance(
            raw_overlays, Iterable
        ):
            raise TimelineError("clip overlays must be a sequence of Overlay")
        overlays = tuple(raw_overlays)
        for item in overlays:
            if not isinstance(item, Overlay):
                raise TimelineError("clip overlays must be Overlay instances")
            if item.start_sec >= self.duration_sec - 1e-9:
                raise TimelineError(
                    f"clip overlay start_sec {item.start_sec}s is outside the clip "
                    f"duration {self.duration_sec:.3f}s"
                )
        object.__setattr__(self, "overlays", overlays)

    # -- derived geometry ---------------------------------------------------

    @property
    def source_start_frame(self) -> int:
        return self.trim_head_frames

    @property
    def source_end_frame(self) -> int:
        return self.total_frames - self.trim_tail_frames

    @property
    def effective_frames(self) -> int:
        return self.source_end_frame - self.source_start_frame

    @property
    def source_start_sec(self) -> float:
        return self.source_start_frame / self.fps

    @property
    def source_end_sec(self) -> float:
        return self.source_end_frame / self.fps

    @property
    def source_duration_sec(self) -> float:
        return self.total_frames / self.fps

    @property
    def duration_sec(self) -> float:
        return self.effective_frames / (self.fps * self.speed)

    @property
    def fade_in_sec(self) -> float:
        return self.fade_in_frames / (self.fps * self.speed)

    @property
    def fade_out_sec(self) -> float:
        return self.fade_out_frames / (self.fps * self.speed)

    @property
    def output_frames(self) -> int:
        return round(self.effective_frames / self.speed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "render_id": self.render_id,
            "path": self.path,
            "total_frames": self.total_frames,
            "fps": self.fps,
            "trim_head_frames": self.trim_head_frames,
            "trim_tail_frames": self.trim_tail_frames,
            "fade_in_frames": self.fade_in_frames,
            "fade_out_frames": self.fade_out_frames,
            "has_audio": self.has_audio,
            "volume_db": self.volume_db,
            "speed": self.speed,
            "preserve_pitch": self.preserve_pitch,
            "video_effects": (
                self.video_effects.to_dict() if self.video_effects else None
            ),
            "overlays": [overlay.to_dict() for overlay in self.overlays],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Clip:
        if not isinstance(data, Mapping):
            raise TimelineError("Clip.from_dict expects a mapping")
        allowed = {
            "render_id",
            "path",
            "total_frames",
            "fps",
            "trim_head_frames",
            "trim_tail_frames",
            "fade_in_frames",
            "fade_out_frames",
            "has_audio",
            "volume_db",
            "speed",
            "preserve_pitch",
            "video_effects",
            "overlays",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(
                f"unknown Clip field(s): {', '.join(sorted(unknown))}"
            )
        try:
            payload = dict(data)
            raw_effects = payload.get("video_effects")
            if raw_effects is not None and not isinstance(raw_effects, VideoEffects):
                if not isinstance(raw_effects, Mapping):
                    raise TimelineError("clip video_effects must be an object")
                payload["video_effects"] = VideoEffects.from_dict(raw_effects)
            raw_overlays = payload.get("overlays") or ()
            payload["overlays"] = tuple(
                item if isinstance(item, Overlay) else Overlay.from_dict(item)
                for item in raw_overlays
            )
            return cls(**payload)
        except TypeError as exc:
            raise TimelineError(f"invalid Clip: {exc}") from exc


@dataclass(frozen=True)
class BookendTemplate:
    """Intro/outro template placed before/after the cut clips."""

    kind: str  # "intro" | "outro"
    path: str
    duration_sec: float
    has_audio: bool = True
    fade_in_sec: float = 0.0
    fade_out_sec: float = 0.0

    def __post_init__(self) -> None:
        if self.kind not in ("intro", "outro"):
            raise TimelineError("BookendTemplate.kind must be 'intro' or 'outro'")
        object.__setattr__(self, "path", validate_path_arg(self.path, field_name="bookend path"))
        duration = _require_number(self.duration_sec, "duration_sec")
        if duration <= 0:
            raise TimelineError("bookend duration_sec must be > 0")
        fade_in = _require_number(self.fade_in_sec, "fade_in_sec")
        fade_out = _require_number(self.fade_out_sec, "fade_out_sec")
        if fade_in < 0 or fade_out < 0:
            raise TimelineError("bookend fades must be >= 0")
        if fade_in + fade_out > duration + 1e-9:
            raise TimelineError("bookend fades exceed duration_sec")
        if not isinstance(self.has_audio, bool):
            raise TimelineError("has_audio must be a bool")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "duration_sec": self.duration_sec,
            "has_audio": self.has_audio,
            "fade_in_sec": self.fade_in_sec,
            "fade_out_sec": self.fade_out_sec,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BookendTemplate:
        if not isinstance(data, Mapping):
            raise TimelineError("BookendTemplate.from_dict expects a mapping")
        allowed = {"kind", "path", "duration_sec", "has_audio", "fade_in_sec", "fade_out_sec"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(f"unknown bookend field(s): {', '.join(sorted(unknown))}")
        try:
            return cls(**data)
        except TypeError as exc:
            raise TimelineError(f"invalid BookendTemplate: {exc}") from exc


# ---------------------------------------------------------------------------
# Editing effects: transitions, overlays (watermark / PiP), video effects
# ---------------------------------------------------------------------------

# ffmpeg ``xfade`` transition names accepted by the editor.  ``fade`` is a
# crossfade; ``fadeblack`` / ``fadewhite`` dip through a colour; ``wipe*``,
# ``slide*`` and ``dissolve`` are the classic wipe variants.
XFADE_TRANSITIONS: tuple[str, ...] = (
    "fade",
    "fadeblack",
    "fadewhite",
    "wipeleft",
    "wiperight",
    "wipeup",
    "wipedown",
    "slideleft",
    "slideright",
    "dissolve",
    "smoothleft",
    "smoothright",
)

TRANSITION_ALIASES: dict[str, str] = {
    "crossfade": "fade",
    "dissolve": "dissolve",
    "fade_black": "fadeblack",
    "fade_white": "fadewhite",
    "wipe": "wipeleft",
    "wipe_left": "wipeleft",
    "wipe_right": "wiperight",
    "wipe_up": "wipeup",
    "wipe_down": "wipedown",
    "slide_left": "slideleft",
    "slide_right": "slideright",
    "slideleft": "slideleft",
    "slideright": "slideright",
}

OVERLAY_KINDS: tuple[str, ...] = ("watermark", "pip")
OVERLAY_POSITIONS: tuple[str, ...] = (
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
    "center",
)

# vid.stab option ranges (ffmpeg filters ``vidstabdetect`` / ``vidstabtransform``).
LUT_INTERPOLATIONS: tuple[str, ...] = (
    "nearest",
    "trilinear",
    "tetrahedral",
    "pyramid",
    "prism",
)
STABILIZE_CROP_MODES: tuple[str, ...] = ("keep", "black")
STABILIZE_INTERPOLATIONS: tuple[str, ...] = ("bilinear", "bicubic")


def _escape_filter_path(path: Any, *, field_name: str = "filter path") -> str:
    """Escape a path for use inside an ffmpeg filter option value.

    Mirrors :func:`app.delivery.subtitles._ffmpeg_filter_path`: backslashes
    become forward slashes (ffmpeg accepts them on every platform) and the
    filtergraph separators ``:`` / ``'`` are escaped so the path can be wrapped
    in single quotes.
    """

    text = validate_path_arg(path, field_name=field_name).replace("\\", "/")
    return text.replace(":", "\\:").replace("'", "\\'")


@dataclass(frozen=True)
class StabilizeEffect:
    """Two-pass vid.stab video stabilisation (``vidstabdetect`` + ``vidstabtransform``).

    Pass 1 analyses each main clip's trimmed source range and writes one
    ``.trf`` transform sidecar per clip into the assemble workspace; pass 2
    applies ``vidstabtransform`` inside the main concat filter chain before
    speed changes, fades and transitions.
    """

    shakiness: int = 5
    accuracy: int = 15
    stepsize: int = 6
    mincontrast: float = 0.25
    smoothing: int = 10
    optzoom: int = 1
    zoom: int = 0
    crop: str = "keep"
    maxshift: int | None = None
    maxangle: float | None = None
    interpol: str = "bilinear"

    def __post_init__(self) -> None:
        shakiness = _require_int(self.shakiness, "stabilize shakiness")
        if not (1 <= shakiness <= 10):
            raise TimelineError("stabilize shakiness must be within [1, 10]")
        accuracy = _require_int(self.accuracy, "stabilize accuracy")
        if not (1 <= accuracy <= 15):
            raise TimelineError("stabilize accuracy must be within [1, 15]")
        stepsize = _require_int(self.stepsize, "stabilize stepsize")
        if not (1 <= stepsize <= 32):
            raise TimelineError("stabilize stepsize must be within [1, 32]")
        mincontrast = _require_number(self.mincontrast, "stabilize mincontrast")
        if not (0.0 <= mincontrast <= 1.0):
            raise TimelineError("stabilize mincontrast must be within [0, 1]")
        smoothing = _require_int(self.smoothing, "stabilize smoothing")
        if not (0 <= smoothing <= 100):
            raise TimelineError("stabilize smoothing must be within [0, 100]")
        optzoom = _require_int(self.optzoom, "stabilize optzoom")
        if not (0 <= optzoom <= 2):
            raise TimelineError("stabilize optzoom must be within [0, 2]")
        zoom = _require_int(self.zoom, "stabilize zoom")
        if not (-100 <= zoom <= 100):
            raise TimelineError("stabilize zoom must be within [-100, 100]")
        if self.crop not in STABILIZE_CROP_MODES:
            raise TimelineError(
                f"stabilize crop must be one of {STABILIZE_CROP_MODES}"
            )
        if self.maxshift is not None:
            maxshift = _require_int(self.maxshift, "stabilize maxshift")
            if not (1 <= maxshift <= 4096):
                raise TimelineError("stabilize maxshift must be within [1, 4096]")
            object.__setattr__(self, "maxshift", maxshift)
        if self.maxangle is not None:
            maxangle = _require_number(self.maxangle, "stabilize maxangle")
            if not (0.0 <= maxangle <= 10.0):
                raise TimelineError("stabilize maxangle must be within [0, 10]")
            object.__setattr__(self, "maxangle", maxangle)
        if self.interpol not in STABILIZE_INTERPOLATIONS:
            raise TimelineError(
                f"stabilize interpol must be one of {STABILIZE_INTERPOLATIONS}"
            )
        object.__setattr__(self, "shakiness", shakiness)
        object.__setattr__(self, "accuracy", accuracy)
        object.__setattr__(self, "stepsize", stepsize)
        object.__setattr__(self, "mincontrast", mincontrast)
        object.__setattr__(self, "smoothing", smoothing)
        object.__setattr__(self, "optzoom", optzoom)
        object.__setattr__(self, "zoom", zoom)

    def detect_filter(self, result_path: str) -> str:
        """``vidstabdetect`` pass-1 filter writing transforms to *result_path*."""

        escaped = _escape_filter_path(result_path, field_name="stabilize result path")
        return (
            f"vidstabdetect=shakiness={self.shakiness}:accuracy={self.accuracy}"
            f":stepsize={self.stepsize}:mincontrast={_fmt(self.mincontrast)}"
            f":result='{escaped}':show=0"
        )

    def transform_filter(self, input_path: str) -> str:
        """``vidstabtransform`` pass-2 filter reading *input_path*."""

        escaped = _escape_filter_path(input_path, field_name="stabilize input path")
        parts = [
            f"input='{escaped}'",
            f"smoothing={self.smoothing}",
            f"optzoom={self.optzoom}",
            f"zoom={self.zoom}",
            f"crop={self.crop}",
            f"interpol={self.interpol}",
        ]
        if self.maxshift is not None:
            parts.append(f"maxshift={self.maxshift}")
        if self.maxangle is not None:
            parts.append(f"maxangle={_fmt(self.maxangle)}")
        return "vidstabtransform=" + ":".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "shakiness": self.shakiness,
            "accuracy": self.accuracy,
            "stepsize": self.stepsize,
            "mincontrast": self.mincontrast,
            "smoothing": self.smoothing,
            "optzoom": self.optzoom,
            "zoom": self.zoom,
            "crop": self.crop,
            "maxshift": self.maxshift,
            "maxangle": self.maxangle,
            "interpol": self.interpol,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StabilizeEffect:
        if not isinstance(data, Mapping):
            raise TimelineError("StabilizeEffect.from_dict expects a mapping")
        allowed = {
            "shakiness",
            "accuracy",
            "stepsize",
            "mincontrast",
            "smoothing",
            "optzoom",
            "zoom",
            "crop",
            "maxshift",
            "maxangle",
            "interpol",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(
                f"unknown stabilize field(s): {', '.join(sorted(unknown))}"
            )
        try:
            return cls(**data)
        except TypeError as exc:
            raise TimelineError(f"invalid stabilize effect: {exc}") from exc


@dataclass(frozen=True)
class LutEffect:
    """3D LUT (``.cube``) look applied with ffmpeg's ``lut3d`` filter."""

    path: str = ""
    interp: str = "tetrahedral"
    intensity: float = 1.0

    def __post_init__(self) -> None:
        path = validate_path_arg(self.path, field_name="lut path")
        if not path.lower().endswith(".cube"):
            raise TimelineError("lut path must point to a .cube file")
        if self.interp not in LUT_INTERPOLATIONS:
            raise TimelineError(f"lut interp must be one of {LUT_INTERPOLATIONS}")
        intensity = _require_number(self.intensity, "lut intensity")
        if not (0.0 < intensity <= 1.0):
            raise TimelineError("lut intensity must be within (0, 1]")
        object.__setattr__(self, "path", path)
        object.__setattr__(self, "intensity", intensity)

    def filter_str(self) -> str:
        escaped = _escape_filter_path(self.path, field_name="lut path")
        return f"lut3d=file='{escaped}':interp={self.interp}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "interp": self.interp,
            "intensity": self.intensity,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LutEffect:
        if not isinstance(data, Mapping):
            raise TimelineError("LutEffect.from_dict expects a mapping")
        allowed = {"path", "interp", "intensity"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(f"unknown lut field(s): {', '.join(sorted(unknown))}")
        try:
            return cls(**data)
        except TypeError as exc:
            raise TimelineError(f"invalid lut effect: {exc}") from exc


def normalize_transition_type(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TimelineError("transition type must be a non-empty string")
    key = value.strip().lower()
    key = TRANSITION_ALIASES.get(key, key)
    if key != "cut" and key not in XFADE_TRANSITIONS:
        allowed = ", ".join(("cut", *XFADE_TRANSITIONS))
        raise TimelineError(f"unknown transition type {value!r} (allowed: {allowed})")
    return key


@dataclass(frozen=True)
class Transition:
    """Transition between two consecutive main clips (not bookends).

    ``duration_frames`` is measured in timeline output frames (at timeline fps)
    and overlaps the tail of the outgoing clip with the head of the incoming
    one, so the edited timeline gets shorter by that duration.  ``cut`` is the
    default hard cut with zero overlap.
    """

    type: str = "cut"
    duration_frames: int = 0

    def __post_init__(self) -> None:
        normalized = normalize_transition_type(self.type)
        frames = _require_int(self.duration_frames, "duration_frames")
        if normalized == "cut":
            frames = 0
        elif frames < 1:
            raise TimelineError("non-cut transition requires duration_frames >= 1")
        object.__setattr__(self, "type", normalized)
        object.__setattr__(self, "duration_frames", frames)

    def duration_sec(self, fps: float) -> float:
        rate = _require_number(fps, "fps")
        if rate <= 0:
            raise TimelineError("fps must be > 0")
        return self.duration_frames / rate

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "duration_frames": self.duration_frames}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Transition:
        if not isinstance(data, Mapping):
            raise TimelineError("Transition.from_dict expects a mapping")
        allowed = {"type", "duration_frames"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(f"unknown Transition field(s): {', '.join(sorted(unknown))}")
        try:
            return cls(type=data.get("type", "cut"), duration_frames=data.get("duration_frames", 0))
        except TypeError as exc:
            raise TimelineError(f"invalid Transition: {exc}") from exc


@dataclass(frozen=True)
class Overlay:
    """Watermark image or picture-in-picture video composited over the cut."""

    kind: str = "watermark"
    path: str = ""
    position: str = "top_right"
    width_pct: float = 0.12
    margin_px: int = 24
    opacity: float = 1.0
    start_sec: float = 0.0
    end_sec: float | None = None
    x_px: int | None = None
    y_px: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in OVERLAY_KINDS:
            raise TimelineError(f"overlay kind must be one of {OVERLAY_KINDS}")
        object.__setattr__(self, "path", validate_path_arg(self.path, field_name="overlay path"))
        if self.position not in OVERLAY_POSITIONS:
            raise TimelineError(f"overlay position must be one of {OVERLAY_POSITIONS}")
        width_pct = _require_number(self.width_pct, "overlay width_pct")
        if not (0.01 <= width_pct <= 1.0):
            raise TimelineError("overlay width_pct must be within [0.01, 1]")
        margin = _require_int(self.margin_px, "overlay margin_px")
        if margin > 4096:
            raise TimelineError("overlay margin_px must be <= 4096")
        opacity = _require_number(self.opacity, "overlay opacity")
        if not (0.0 <= opacity <= 1.0):
            raise TimelineError("overlay opacity must be within [0, 1]")
        start = _require_number(self.start_sec, "overlay start_sec")
        if start < 0:
            raise TimelineError("overlay start_sec must be >= 0")
        end = None if self.end_sec is None else _require_number(self.end_sec, "overlay end_sec")
        if end is not None and end <= start:
            raise TimelineError("overlay end_sec must be > start_sec")
        for name, value in (("x_px", self.x_px), ("y_px", self.y_px)):
            if value is not None:
                _require_int(value, f"overlay {name}")
        object.__setattr__(self, "width_pct", width_pct)
        object.__setattr__(self, "margin_px", margin)
        object.__setattr__(self, "opacity", opacity)
        object.__setattr__(self, "start_sec", start)
        object.__setattr__(self, "end_sec", end)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "position": self.position,
            "width_pct": self.width_pct,
            "margin_px": self.margin_px,
            "opacity": self.opacity,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "x_px": self.x_px,
            "y_px": self.y_px,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Overlay:
        if not isinstance(data, Mapping):
            raise TimelineError("Overlay.from_dict expects a mapping")
        allowed = {
            "kind",
            "path",
            "position",
            "width_pct",
            "margin_px",
            "opacity",
            "start_sec",
            "end_sec",
            "x_px",
            "y_px",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(f"unknown Overlay field(s): {', '.join(sorted(unknown))}")
        try:
            return cls(**data)
        except TypeError as exc:
            raise TimelineError(f"invalid Overlay: {exc}") from exc


@dataclass(frozen=True)
class VideoEffects:
    """Simple, deterministic picture finishing filters applied to the cut."""

    sharpen: float = 0.0
    brightness: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0
    gamma: float = 1.0
    stabilize: StabilizeEffect | None = None
    lut: LutEffect | None = None

    def __post_init__(self) -> None:
        sharpen = _require_number(self.sharpen, "sharpen")
        if not (0.0 <= sharpen <= 1.5):
            raise TimelineError("sharpen must be within [0, 1.5]")
        brightness = _require_number(self.brightness, "brightness")
        if not (-1.0 <= brightness <= 1.0):
            raise TimelineError("brightness must be within [-1, 1]")
        contrast = _require_number(self.contrast, "contrast")
        if not (0.1 <= contrast <= 3.0):
            raise TimelineError("contrast must be within [0.1, 3]")
        saturation = _require_number(self.saturation, "saturation")
        if not (0.0 <= saturation <= 3.0):
            raise TimelineError("saturation must be within [0, 3]")
        gamma = _require_number(self.gamma, "gamma")
        if not (0.1 <= gamma <= 10.0):
            raise TimelineError("gamma must be within [0.1, 10]")
        if self.stabilize is not None and not isinstance(self.stabilize, StabilizeEffect):
            raise TimelineError("video_effects.stabilize must be a StabilizeEffect or None")
        if self.lut is not None and not isinstance(self.lut, LutEffect):
            raise TimelineError("video_effects.lut must be a LutEffect or None")
        object.__setattr__(self, "sharpen", sharpen)
        object.__setattr__(self, "brightness", brightness)
        object.__setattr__(self, "contrast", contrast)
        object.__setattr__(self, "saturation", saturation)
        object.__setattr__(self, "gamma", gamma)

    @property
    def is_noop(self) -> bool:
        return (
            self.sharpen == 0.0
            and self.brightness == 0.0
            and self.contrast == 1.0
            and self.saturation == 1.0
            and self.gamma == 1.0
            and self.stabilize is None
            and self.lut is None
        )

    def base_filter_str(self) -> str:
        """eq/unsharp finishing filters (everything except 3D LUT)."""

        filters: list[str] = []
        if (
            self.brightness != 0.0
            or self.contrast != 1.0
            or self.saturation != 1.0
            or self.gamma != 1.0
        ):
            filters.append(
                f"eq=contrast={_fmt(self.contrast)}:brightness={_fmt(self.brightness)}"
                f":saturation={_fmt(self.saturation)}:gamma={_fmt(self.gamma)}"
            )
        if self.sharpen > 0.0:
            filters.append(f"unsharp=5:5:{_fmt(self.sharpen)}:5:5:0")
        return ",".join(filters)

    def filter_str(self) -> str:
        """Linear filter chain for eq/unsharp and a full-strength LUT.

        A LUT with ``intensity < 1`` needs a split/blend branch and is handled
        by :func:`build_concat_filter` instead.
        """

        filters: list[str] = []
        base = self.base_filter_str()
        if base:
            filters.append(base)
        if self.lut is not None and self.lut.intensity >= 1.0:
            filters.append(self.lut.filter_str())
        return ",".join(filters)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sharpen": self.sharpen,
            "brightness": self.brightness,
            "contrast": self.contrast,
            "saturation": self.saturation,
            "gamma": self.gamma,
            "stabilize": self.stabilize.to_dict() if self.stabilize else None,
            "lut": self.lut.to_dict() if self.lut else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> VideoEffects:
        if not isinstance(data, Mapping):
            raise TimelineError("VideoEffects.from_dict expects a mapping")
        allowed = {
            "sharpen",
            "brightness",
            "contrast",
            "saturation",
            "gamma",
            "stabilize",
            "lut",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(f"unknown VideoEffects field(s): {', '.join(sorted(unknown))}")
        payload = dict(data)
        raw_stabilize = payload.get("stabilize")
        if raw_stabilize is not None and not isinstance(raw_stabilize, StabilizeEffect):
            if not isinstance(raw_stabilize, Mapping):
                raise TimelineError("video_effects.stabilize must be an object")
            payload["stabilize"] = StabilizeEffect.from_dict(raw_stabilize)
        raw_lut = payload.get("lut")
        if raw_lut is not None and not isinstance(raw_lut, LutEffect):
            if not isinstance(raw_lut, Mapping):
                raise TimelineError("video_effects.lut must be an object")
            payload["lut"] = LutEffect.from_dict(raw_lut)
        try:
            return cls(**payload)
        except TypeError as exc:
            raise TimelineError(f"invalid VideoEffects: {exc}") from exc


def _atempo_chain(speed: float) -> list[str]:
    """Build an ``atempo`` chain for speed in [0.25, 4] (pitch preserved)."""

    if abs(speed - 1.0) <= 1e-9:
        return []
    factors: list[float] = []
    remaining = float(speed)
    while remaining > 2.0 + 1e-9:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5 - 1e-9:
        factors.append(0.5)
        remaining /= 0.5
    if abs(remaining - 1.0) > 1e-9:
        factors.append(remaining)
    return [f"atempo={_fmt(factor)}" for factor in factors]


@dataclass(frozen=True)
class SegmentPlacement:
    """Where a clip lands on the edited timeline."""

    index: int
    render_id: str
    clip: Clip
    start_sec: float
    end_sec: float

    @property
    def duration_sec(self) -> float:
        return self.end_sec - self.start_sec

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "render_id": self.render_id,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "clip": self.clip.to_dict(),
        }


@dataclass(frozen=True)
class Timeline:
    """Ordered clip list with optional intro/outro bookends."""

    clips: tuple[Clip, ...]
    fps: float = 24.0
    intro: BookendTemplate | None = None
    outro: BookendTemplate | None = None
    transitions: tuple[Transition, ...] = ()
    overlays: tuple[Overlay, ...] = ()
    video_effects: VideoEffects | None = None

    def __post_init__(self) -> None:
        if isinstance(self.clips, (Clip, str, bytes)) or not isinstance(self.clips, Iterable):
            raise TimelineError("timeline clips must be a sequence of Clip")
        clips = tuple(self.clips)
        for clip in clips:
            if not isinstance(clip, Clip):
                raise TimelineError("timeline clips must be Clip instances")
        if not clips:
            raise TimelineError("timeline requires at least one clip")
        fps = _require_number(self.fps, "fps")
        if fps <= 0:
            raise TimelineError("fps must be > 0")
        for clip in clips:
            if abs(clip.fps - fps) > 1e-6:
                raise TimelineError(
                    f"clip {clip.render_id!r} fps {clip.fps} does not match timeline fps {fps}"
                )
        ids = [clip.render_id for clip in clips]
        if len(set(ids)) != len(ids):
            raise TimelineError("timeline clip render_id values must be unique")
        if self.intro is not None and self.intro.kind != "intro":
            raise TimelineError("timeline.intro must be a BookendTemplate with kind='intro'")
        if self.outro is not None and self.outro.kind != "outro":
            raise TimelineError("timeline.outro must be a BookendTemplate with kind='outro'")
        raw_transitions = self.transitions
        if raw_transitions is None:
            raw_transitions = ()
        if isinstance(raw_transitions, (Transition, str, bytes)) or not isinstance(
            raw_transitions, Iterable
        ):
            raise TimelineError("timeline transitions must be a sequence of Transition")
        transitions = tuple(raw_transitions)
        for item in transitions:
            if not isinstance(item, Transition):
                raise TimelineError("timeline transitions must be Transition instances")
        boundary_count = max(0, len(clips) - 1)
        if len(transitions) > boundary_count:
            raise TimelineError(
                f"timeline has {len(transitions)} transitions but only "
                f"{boundary_count} clip boundaries"
            )
        if len(transitions) < boundary_count:
            transitions = transitions + tuple(
                Transition("cut", 0) for _ in range(boundary_count - len(transitions))
            )
        for index, transition in enumerate(transitions):
            if transition.type == "cut":
                continue
            previous = clips[index]
            following = clips[index + 1]
            duration = transition.duration_sec(fps)
            if duration > previous.duration_sec + 1e-9:
                raise TimelineError(
                    f"transition {index} duration {duration}s exceeds the previous clip duration"
                )
            if duration > following.duration_sec + 1e-9:
                raise TimelineError(
                    f"transition {index} duration {duration}s exceeds the next clip duration"
                )
        # A middle clip can carry an incoming and an outgoing overlap; together
        # they must not consume more than the clip itself.
        for index, clip in enumerate(clips):
            incoming = (
                transitions[index - 1].duration_sec(fps)
                if index > 0 and transitions[index - 1].type != "cut"
                else 0.0
            )
            outgoing = (
                transitions[index].duration_sec(fps)
                if index < len(transitions) and transitions[index].type != "cut"
                else 0.0
            )
            if incoming + outgoing > clip.duration_sec + 1e-9:
                raise TimelineError(
                    f"transitions around clip {index} ({clip.render_id!r}) overlap more than "
                    "its duration"
                )
        raw_overlays = self.overlays
        if raw_overlays is None:
            raw_overlays = ()
        if isinstance(raw_overlays, (Overlay, str, bytes)) or not isinstance(
            raw_overlays, Iterable
        ):
            raise TimelineError("timeline overlays must be a sequence of Overlay")
        overlays = tuple(raw_overlays)
        for item in overlays:
            if not isinstance(item, Overlay):
                raise TimelineError("timeline overlays must be Overlay instances")
        base_duration = (
            (self.intro.duration_sec if self.intro is not None else 0.0)
            + sum(clip.duration_sec for clip in clips)
            + (self.outro.duration_sec if self.outro is not None else 0.0)
            - sum(
                transition.duration_sec(fps)
                for transition in transitions
                if transition.type != "cut"
            )
        )
        total_duration = max(0.0, base_duration)
        for item in overlays:
            if total_duration > 0 and item.start_sec >= total_duration - 1e-9:
                raise TimelineError(
                    f"overlay start_sec {item.start_sec}s is outside the timeline "
                    f"duration {total_duration:.3f}s (overlay would never show)"
                )
        if self.video_effects is not None and not isinstance(self.video_effects, VideoEffects):
            raise TimelineError("timeline video_effects must be VideoEffects or None")
        object.__setattr__(self, "clips", clips)
        object.__setattr__(self, "fps", fps)
        object.__setattr__(self, "transitions", transitions)
        object.__setattr__(self, "overlays", overlays)

    @property
    def intro_duration_sec(self) -> float:
        return self.intro.duration_sec if self.intro else 0.0

    @property
    def outro_duration_sec(self) -> float:
        return self.outro.duration_sec if self.outro else 0.0

    @property
    def total_duration_sec(self) -> float:
        base = (
            self.intro_duration_sec
            + sum(clip.duration_sec for clip in self.clips)
            + self.outro_duration_sec
        )
        overlap = sum(
            transition.duration_sec(self.fps)
            for transition in self.transitions
            if transition.type != "cut"
        )
        return max(0.0, base - overlap)

    @property
    def total_frames(self) -> int:
        frames = sum(clip.output_frames for clip in self.clips)
        frames -= sum(
            transition.duration_frames
            for transition in self.transitions
            if transition.type != "cut"
        )
        return max(0, frames)

    def placements(self) -> tuple[SegmentPlacement, ...]:
        cursor = self.intro_duration_sec
        result: list[SegmentPlacement] = []
        for index, clip in enumerate(self.clips):
            if index > 0:
                transition = self.transitions[index - 1] if index - 1 < len(self.transitions) else None
                overlap = (
                    transition.duration_sec(self.fps)
                    if transition is not None and transition.type != "cut"
                    else 0.0
                )
                start = cursor - overlap
            else:
                start = cursor
            end = start + clip.duration_sec
            result.append(
                SegmentPlacement(
                    index=index,
                    render_id=clip.render_id,
                    clip=clip,
                    start_sec=start,
                    end_sec=end,
                )
            )
            cursor = end
        return tuple(result)

    def placement_for(self, render_id: str) -> SegmentPlacement | None:
        for placement in self.placements():
            if placement.render_id == render_id:
                return placement
        return None

    def effective_overlays(self) -> tuple[Overlay, ...]:
        """Global overlays plus per-clip overlays translated to timeline seconds.

        Per-clip overlay ``start_sec`` / ``end_sec`` are relative to the clip's
        timeline placement; ``end_sec=None`` runs to the end of the clip.
        """

        if not any(clip.overlays for clip in self.clips):
            return self.overlays
        placements = {item.render_id: item for item in self.placements()}
        total_duration = self.total_duration_sec
        result = list(self.overlays)
        for clip in self.clips:
            if not clip.overlays:
                continue
            placement = placements[clip.render_id]
            clip_duration = placement.duration_sec
            for overlay in clip.overlays:
                if overlay.start_sec >= clip_duration - 1e-9:
                    raise TimelineError(
                        f"clip {clip.render_id!r} overlay start_sec "
                        f"{overlay.start_sec}s is outside the clip duration "
                        f"{clip_duration:.3f}s"
                    )
                start = placement.start_sec + overlay.start_sec
                relative_end = (
                    min(overlay.end_sec, clip_duration)
                    if overlay.end_sec is not None
                    else clip_duration
                )
                end = placement.start_sec + relative_end
                if total_duration > 0:
                    end = min(end, total_duration)
                if end <= start + 1e-9:
                    raise TimelineError(
                        f"clip {clip.render_id!r} overlay window collapses to zero "
                        f"on the timeline (start={start:.3f}s, end={end:.3f}s)"
                    )
                result.append(
                    Overlay(
                        kind=overlay.kind,
                        path=overlay.path,
                        position=overlay.position,
                        width_pct=overlay.width_pct,
                        margin_px=overlay.margin_px,
                        opacity=overlay.opacity,
                        start_sec=start,
                        end_sec=end,
                        x_px=overlay.x_px,
                        y_px=overlay.y_px,
                    )
                )
        return tuple(result)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fps": self.fps,
            "clips": [clip.to_dict() for clip in self.clips],
            "intro": self.intro.to_dict() if self.intro else None,
            "outro": self.outro.to_dict() if self.outro else None,
            "transitions": [transition.to_dict() for transition in self.transitions],
            "overlays": [overlay.to_dict() for overlay in self.overlays],
            "video_effects": self.video_effects.to_dict() if self.video_effects else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Timeline:
        if not isinstance(data, Mapping):
            raise TimelineError("Timeline.from_dict expects a mapping")
        allowed = {
            "fps",
            "clips",
            "intro",
            "outro",
            "transitions",
            "overlays",
            "video_effects",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(f"unknown Timeline field(s): {', '.join(sorted(unknown))}")
        clips = tuple(Clip.from_dict(item) for item in data.get("clips", []))
        intro = (
            BookendTemplate.from_dict(data["intro"])
            if data.get("intro")
            else None
        )
        outro = (
            BookendTemplate.from_dict(data["outro"])
            if data.get("outro")
            else None
        )
        transitions = tuple(
            Transition.from_dict(item) for item in (data.get("transitions") or [])
        )
        overlays = tuple(Overlay.from_dict(item) for item in (data.get("overlays") or []))
        effects_data = data.get("video_effects")
        video_effects = (
            VideoEffects.from_dict(effects_data) if effects_data else None
        )
        return cls(
            clips=clips,
            fps=float(data.get("fps", 24.0)),
            intro=intro,
            outro=outro,
            transitions=transitions,
            overlays=overlays,
            video_effects=video_effects,
        )


# ---------------------------------------------------------------------------
# Concat / assemble filter graph
# ---------------------------------------------------------------------------


def _fade_filters(
    *,
    duration: float,
    fade_in: float,
    fade_out: float,
    video: bool,
    audio: bool,
) -> list[str]:
    filters: list[str] = []
    if video:
        if fade_in > 0:
            filters.append(f"fade=t=in:st=0:d={_fmt(fade_in)}")
        if fade_out > 0:
            start = max(0.0, duration - fade_out)
            filters.append(f"fade=t=out:st={_fmt(start)}:d={_fmt(fade_out)}")
    if audio:
        if fade_in > 0:
            filters.append(f"afade=t=in:st=0:d={_fmt(fade_in)}")
        if fade_out > 0:
            start = max(0.0, duration - fade_out)
            filters.append(f"afade=t=out:st={_fmt(start)}:d={_fmt(fade_out)}")
    return filters


def _concat_entries(timeline: Timeline) -> list[tuple[str, Clip | BookendTemplate]]:
    entries: list[tuple[str, Clip | BookendTemplate]] = []
    if timeline.intro is not None:
        entries.append(("bookend", timeline.intro))
    for clip in timeline.clips:
        entries.append(("clip", clip))
    if timeline.outro is not None:
        entries.append(("bookend", timeline.outro))
    return entries


def _overlay_filter_chain(
    overlay: Overlay, *, duration: float, fps: float
) -> str:
    parts: list[str] = []
    if overlay.kind == "watermark":
        parts.extend(
            [
                f"trim=duration={_fmt(duration)}",
                "setpts=PTS-STARTPTS",
            ]
        )
    else:
        parts.append("setpts=PTS-STARTPTS")
        if overlay.start_sec > 0:
            parts.append(f"setpts=PTS+{_fmt(overlay.start_sec)}/TB")
    parts.append(f"format=rgba,fps={_fmt(fps)}")
    if overlay.opacity < 1.0:
        parts.append(f"colorchannelmixer=aa={_fmt(overlay.opacity)}")
    return ",".join(parts)


def _overlay_position_expr(overlay: Overlay) -> str:
    margin = overlay.margin_px
    if overlay.position == "top_left":
        x_expr = f"{margin}"
        y_expr = f"{margin}"
    elif overlay.position == "top_right":
        x_expr = f"W-w-{margin}"
        y_expr = f"{margin}"
    elif overlay.position == "bottom_left":
        x_expr = f"{margin}"
        y_expr = f"H-h-{margin}"
    elif overlay.position == "bottom_right":
        x_expr = f"W-w-{margin}"
        y_expr = f"H-h-{margin}"
    else:  # center
        x_expr = "(W-w)/2"
        y_expr = "(H-h)/2"
    if overlay.x_px is not None:
        x_expr = str(overlay.x_px)
    if overlay.y_px is not None:
        y_expr = str(overlay.y_px)
    return f"x={x_expr}:y={y_expr}"


def build_concat_filter(
    timeline: Timeline,
    *,
    sample_rate: int = 48000,
    master_loudnorm: LoudnormSettings | None = None,
    apply_loudnorm: bool = True,
    stabilize_transforms: Mapping[str, str] | None = None,
) -> str:
    """Build the ``filter_complex`` graph for ``build_ffmpeg_concat_command``."""

    if not isinstance(timeline, Timeline):
        raise TimelineError("build_concat_filter expects a Timeline")
    rate = _require_int(sample_rate, "sample_rate", minimum=8000)
    master = master_loudnorm or LoudnormSettings.master_default()
    if not isinstance(master, LoudnormSettings):
        raise TimelineError("master_loudnorm must be LoudnormSettings")
    stabilize = timeline.video_effects.stabilize if timeline.video_effects else None

    entries = _concat_entries(timeline)
    first_clip_entry = 1 if timeline.intro is not None else 0
    active_transitions: dict[int, Transition] = {}
    for boundary_index, transition in enumerate(timeline.transitions):
        if transition.type == "cut":
            continue
        # Boundary j is between entries[j] and entries[j + 1].
        active_transitions[first_clip_entry + boundary_index] = transition
    has_transitions = bool(active_transitions)
    parts: list[str] = []
    concat_inputs: list[str] = []
    entry_durations: list[float] = []
    for index, (kind, item) in enumerate(entries):
        if kind == "bookend":
            bookend = item
            assert isinstance(bookend, BookendTemplate)
            duration = bookend.duration_sec
            fades_v = _fade_filters(
                duration=duration,
                fade_in=bookend.fade_in_sec,
                fade_out=bookend.fade_out_sec,
                video=True,
                audio=False,
            )
            fades_a = _fade_filters(
                duration=duration,
                fade_in=bookend.fade_in_sec,
                fade_out=bookend.fade_out_sec,
                video=False,
                audio=True,
            )
            v_chain = [
                f"trim=start=0:end={_fmt(duration)}",
                "setpts=PTS-STARTPTS",
                f"fps={_fmt(timeline.fps)}",
            ]
            if has_transitions:
                v_chain.append("settb=AVTB")
            v_chain.extend(["format=yuv420p", *fades_v])
            parts.append(f"[{index}:v]{','.join(v_chain)}[v{index}]")
            if bookend.has_audio:
                a_chain = [
                    f"atrim=start=0:end={_fmt(duration)}",
                    "asetpts=PTS-STARTPTS",
                    f"aresample={rate}",
                    *fades_a,
                ]
                parts.append(f"[{index}:a]{','.join(a_chain)}[a{index}]")
            else:
                parts.append(
                    f"anullsrc=r={rate}:cl=stereo,atrim=start=0:end={_fmt(duration)},"
                    f"asetpts=PTS-STARTPTS[a{index}]"
                )
            entry_durations.append(duration)
        else:
            clip = item
            assert isinstance(clip, Clip)
            head = clip.source_start_frame
            end = clip.source_end_frame
            duration = clip.duration_sec
            fades_v = _fade_filters(
                duration=duration,
                fade_in=clip.fade_in_sec,
                fade_out=clip.fade_out_sec,
                video=True,
                audio=False,
            )
            fades_a = _fade_filters(
                duration=duration,
                fade_in=clip.fade_in_sec,
                fade_out=clip.fade_out_sec,
                video=False,
                audio=True,
            )
            v_chain = [
                f"trim=start_frame={head}:end_frame={end}",
                "setpts=PTS-STARTPTS",
            ]
            if stabilize is not None:
                if not stabilize_transforms or clip.render_id not in stabilize_transforms:
                    raise TimelineError(
                        "video_effects.stabilize requires a transform file path for "
                        f"clip {clip.render_id!r} (pass stabilize_transforms)"
                    )
                v_chain.append(
                    stabilize.transform_filter(str(stabilize_transforms[clip.render_id]))
                )
            if clip.speed != 1.0:
                v_chain.extend(
                    [
                        f"setpts=PTS/{_fmt(clip.speed)}",
                        f"fps={_fmt(timeline.fps)}",
                    ]
                )
            if has_transitions:
                if clip.speed == 1.0:
                    v_chain.append(f"fps={_fmt(timeline.fps)}")
                v_chain.append("settb=AVTB")
            clip_effects = clip.video_effects
            clip_effects_filter = ""
            clip_partial_lut: LutEffect | None = None
            if clip_effects is not None and not clip_effects.is_noop:
                if (
                    clip_effects.lut is not None
                    and clip_effects.lut.intensity < 1.0
                ):
                    clip_effects_filter = clip_effects.base_filter_str()
                    clip_partial_lut = clip_effects.lut
                else:
                    clip_effects_filter = clip_effects.filter_str()
            if clip_partial_lut is not None:
                pre_chain = [*v_chain, "format=yuv420p"]
                if clip_effects_filter:
                    pre_chain.append(clip_effects_filter)
                parts.append(f"[{index}:v]{','.join(pre_chain)}[vpre{index}]")
                parts.append(f"[vpre{index}]split[vl{index}a][vl{index}b]")
                parts.append(
                    f"[vl{index}b]{clip_partial_lut.filter_str()}[vl{index}lut]"
                )
                parts.append(
                    f"[vl{index}a][vl{index}lut]blend=all_mode=normal:"
                    f"all_opacity={_fmt(clip_partial_lut.intensity)}[vfx{index}]"
                )
                post_chain = [*fades_v, "format=yuv420p"]
                parts.append(
                    f"[vfx{index}]{','.join(post_chain)}[v{index}]"
                )
            else:
                if clip_effects_filter:
                    v_chain.extend(["format=yuv420p", clip_effects_filter])
                v_chain.extend([*fades_v, "format=yuv420p"])
                parts.append(f"[{index}:v]{','.join(v_chain)}[v{index}]")
            if clip.has_audio:
                a_chain = [
                    f"atrim=start={_fmt(clip.source_start_sec)}:end={_fmt(clip.source_end_sec)}",
                    "asetpts=PTS-STARTPTS",
                    f"aresample={rate}",
                ]
                if clip.speed != 1.0:
                    if clip.preserve_pitch:
                        a_chain.extend(_atempo_chain(clip.speed))
                    else:
                        shifted = round(rate * clip.speed)
                        a_chain.extend(
                            [f"asetrate={shifted}", f"aresample={rate}"]
                        )
                if clip.volume_db != 0.0:
                    a_chain.append(f"volume={_fmt(clip.volume_db)}dB")
                a_chain.extend(fades_a)
                parts.append(f"[{index}:a]{','.join(a_chain)}[a{index}]")
            else:
                parts.append(
                    f"anullsrc=r={rate}:cl=stereo,atrim=start=0:end={_fmt(duration)},"
                    f"asetpts=PTS-STARTPTS[a{index}]"
                )
            entry_durations.append(duration)
        concat_inputs.extend([f"[v{index}]", f"[a{index}]"])

    count = len(entries)
    if has_transitions:
        current_v = "[v0]"
        current_a = "[a0]"
        current_duration = entry_durations[0]
        for index in range(1, count):
            transition = active_transitions.get(index - 1)
            if transition is not None:
                duration = transition.duration_sec(timeline.fps)
                offset = max(0.0, current_duration - duration)
                parts.append(
                    f"{current_v}[v{index}]xfade=transition={transition.type}"
                    f":duration={_fmt(duration)}:offset={_fmt(offset)}[vx{index}]"
                )
                parts.append(
                    f"{current_a}[a{index}]acrossfade=d={_fmt(duration)}"
                    f":c1=tri:c2=tri[ax{index}]"
                )
                current_v = f"[vx{index}]"
                current_a = f"[ax{index}]"
                current_duration = current_duration + entry_durations[index] - duration
            else:
                parts.append(
                    f"{current_v}{current_a}[v{index}][a{index}]"
                    f"concat=n=2:v=1:a=1[vc{index}][ac{index}]"
                )
                current_v = f"[vc{index}]"
                current_a = f"[ac{index}]"
                current_duration += entry_durations[index]
        parts.append(f"{current_v}format=yuv420p[vcat]")
        parts.append(f"{current_a}anull[acat]")
    else:
        parts.append(
            f"{''.join(concat_inputs)}concat=n={count}:v=1:a=1[vcat][acat]"
        )
    effects = timeline.video_effects
    effects_filter = ""
    lut_effect: LutEffect | None = None
    if effects is not None and not effects.is_noop:
        if effects.lut is not None and effects.lut.intensity < 1.0:
            effects_filter = effects.base_filter_str()
            lut_effect = effects.lut
        else:
            effects_filter = effects.filter_str()
    overlays = timeline.effective_overlays()
    if effects_filter or overlays or lut_effect is not None:
        base_chain = "[vcat]format=yuv420p"
        if effects_filter:
            base_chain += f",{effects_filter}"
        if lut_effect is not None:
            # Partial-strength LUT: blend the LUT branch over the base branch.
            parts.append(base_chain + "[vprelut]")
            parts.append("[vprelut]split[vluta][vlutb]")
            parts.append(f"[vlutb]{lut_effect.filter_str()}[vlutlut]")
            lut_out = "[vfx]" if overlays else "[vout]"
            parts.append(
                "[vluta][vlutlut]blend=all_mode=normal:all_opacity="
                f"{_fmt(lut_effect.intensity)}{lut_out}"
            )
            prepared_overlays = overlays
        elif not overlays:
            parts.append(base_chain + "[vout]")
            prepared_overlays = ()
        else:
            parts.append(base_chain + "[vfx]")
            prepared_overlays = overlays
        if prepared_overlays:
            current_label = "[vfx]"
            total_duration = timeline.total_duration_sec
            for overlay_index, overlay in enumerate(prepared_overlays):
                input_index = count + overlay_index
                raw_chain = _overlay_filter_chain(
                    overlay, duration=total_duration, fps=timeline.fps
                )
                parts.append(
                    f"[{input_index}:v]{raw_chain}[ovraw{overlay_index}]"
                )
                parts.append(
                    f"[ovraw{overlay_index}]{current_label}"
                    f"scale2ref=w=main_w*{_fmt(overlay.width_pct)}:h=-2"
                    f"[ov{overlay_index}][baseref{overlay_index}]"
                )
                end = (
                    overlay.end_sec
                    if overlay.end_sec is not None
                    else total_duration
                )
                if total_duration > 0:
                    end = min(end, total_duration)
                out_label = (
                    "[vout]"
                    if overlay_index == len(prepared_overlays) - 1
                    else f"[vov{overlay_index}]"
                )
                parts.append(
                    f"[baseref{overlay_index}][ov{overlay_index}]overlay="
                    f"{_overlay_position_expr(overlay)}"
                    f":enable='between(t,{_fmt(overlay.start_sec)},{_fmt(end)})'"
                    f"{out_label}"
                )
                current_label = out_label
    else:
        parts.append("[vcat]format=yuv420p[vout]")
    if apply_loudnorm:
        parts.append(
            f"[acat]{master.filter_str()},aresample={rate}[aout]"
        )
    else:
        parts.append(f"[acat]aresample={rate}[aout]")
    return ";".join(parts)


def _append_audio_output_args(
    argv: list[str],
    *,
    audio_codec: str,
    audio_bitrate: str | None,
    sample_rate: int,
) -> None:
    argv.extend(["-c:a", audio_codec])
    if audio_bitrate and not audio_codec.startswith("pcm"):
        argv.extend(["-b:a", audio_bitrate])
    argv.extend(["-ar", str(sample_rate)])


def build_ffmpeg_concat_command(
    timeline: Timeline,
    output_path: str,
    *,
    allowed_roots: Sequence[str] | None = None,
    ffmpeg: str = "ffmpeg",
    video_codec: str = "libx264",
    preset: str = "medium",
    crf: int = 18,
    audio_codec: str = "aac",
    audio_bitrate: str = "192k",
    sample_rate: int = 48000,
    apply_loudnorm: bool = True,
    master_loudnorm: LoudnormSettings | None = None,
    extra_output_args: Sequence[str] = (),
    stabilize_transforms: Mapping[str, str] | None = None,
) -> list[str]:
    """Return ffmpeg argv that trims, fades, concatenates and loudnorms clips.

    Trims are frame-accurate via ``trim=start_frame`` / ``atrim``; hard cuts
    use the concat filter; short fades are per-clip ``fade`` / ``afade``.
    """

    ffmpeg_bin = validate_binary(ffmpeg)
    output = ensure_output_path(output_path, allowed_roots)
    _require_int(crf, "crf", minimum=0)
    rate = _require_int(sample_rate, "sample_rate", minimum=8000)
    if not isinstance(video_codec, str) or not video_codec.strip():
        raise TimelineError("video_codec must be a non-empty string")
    if not isinstance(preset, str) or not preset.strip():
        raise TimelineError("preset must be a non-empty string")
    filter_complex = build_concat_filter(
        timeline,
        sample_rate=rate,
        master_loudnorm=master_loudnorm,
        apply_loudnorm=apply_loudnorm,
        stabilize_transforms=stabilize_transforms,
    )
    argv: list[str] = [ffmpeg_bin, "-hide_banner", "-nostdin", "-y"]
    for _, item in _concat_entries(timeline):
        argv.extend(["-i", item.path])
    for overlay in timeline.effective_overlays():
        if overlay.kind == "watermark":
            # Loop a still image for the whole cut so ``overlay`` can enable it
            # on any time window.
            argv.extend(
                [
                    "-loop",
                    "1",
                    "-framerate",
                    _fmt(timeline.fps),
                    "-i",
                    overlay.path,
                ]
            )
        else:
            argv.extend(["-i", overlay.path])
    argv.extend(["-filter_complex", filter_complex])
    argv.extend(["-map", "[vout]", "-map", "[aout]"])
    argv.extend(
        [
            "-c:v",
            video_codec,
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
        ]
    )
    _append_audio_output_args(
        argv,
        audio_codec=audio_codec,
        audio_bitrate=audio_bitrate,
        sample_rate=rate,
    )
    argv.extend(["-movflags", "+faststart"])
    for extra in extra_output_args:
        if not isinstance(extra, str) or any(
            ord(ch) < 0x20 or ord(ch) == 0x7F for ch in extra
        ):
            raise TimelineError("extra_output_args must be clean strings")
        argv.append(extra)
    argv.append(output)
    return argv


def build_stabilize_analysis_commands(
    timeline: Timeline,
    transform_files: Mapping[str, str],
    *,
    allowed_roots: Sequence[str] | None = None,
    ffmpeg: str = "ffmpeg",
) -> list[list[str]]:
    """Pass-1 ``vidstabdetect`` commands, one per main clip.

    Each command analyses the clip's trimmed source frame range (same range
    pass 2 reads before ``vidstabtransform``) and writes a transform sidecar
    to ``transform_files[render_id]``.  All paths must resolve inside
    ``allowed_roots``; commands are deterministic argv lists (no shell).
    """

    if not isinstance(timeline, Timeline):
        raise TimelineError("build_stabilize_analysis_commands expects a Timeline")
    stabilize = timeline.video_effects.stabilize if timeline.video_effects else None
    if stabilize is None:
        return []
    ffmpeg_bin = validate_binary(ffmpeg)
    commands: list[list[str]] = []
    for clip in timeline.clips:
        target = transform_files.get(clip.render_id) if transform_files else None
        if not target:
            raise TimelineError(
                "stabilize analysis requires a transform file path for "
                f"clip {clip.render_id!r}"
            )
        ensure_output_path(
            target,
            allowed_roots if allowed_roots is not None else DEFAULT_OUTPUT_ROOTS,
        )
        source = ensure_output_path(
            clip.path,
            allowed_roots if allowed_roots is not None else DEFAULT_OUTPUT_ROOTS,
        )
        filters = ",".join(
            [
                f"trim=start_frame={clip.source_start_frame}:end_frame={clip.source_end_frame}",
                "setpts=PTS-STARTPTS",
                stabilize.detect_filter(target),
            ]
        )
        commands.append(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                source,
                "-vf",
                filters,
                "-an",
                "-sn",
                "-f",
                "null",
                "-",
            ]
        )
    return commands


# ---------------------------------------------------------------------------
# Join preview (tail 2s of previous + head 2s of next)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class JoinPreviewPlan:
    """Preview of a hard cut between two clips (prev tail 2s + next head 2s)."""

    prev_render_id: str
    next_render_id: str
    window_sec: float
    prev_tail_start_sec: float
    prev_tail_duration_sec: float
    next_head_duration_sec: float
    total_duration_sec: float
    filter_complex: str
    argv: tuple[str, ...] | None = None
    output_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "prev_render_id": self.prev_render_id,
            "next_render_id": self.next_render_id,
            "window_sec": self.window_sec,
            "prev_tail_start_sec": self.prev_tail_start_sec,
            "prev_tail_duration_sec": self.prev_tail_duration_sec,
            "next_head_duration_sec": self.next_head_duration_sec,
            "total_duration_sec": self.total_duration_sec,
            "filter_complex": self.filter_complex,
            "argv": list(self.argv) if self.argv is not None else None,
            "output_path": self.output_path,
        }

    def with_output(
        self,
        output_path: str,
        *,
        allowed_roots: Sequence[str] | None = None,
        ffmpeg: str = "ffmpeg",
        audio_codec: str = "aac",
        audio_bitrate: str = "192k",
        sample_rate: int = 48000,
    ) -> JoinPreviewPlan:
        """Return a copy of this plan with a validated output argv."""

        argv = _build_preview_argv(
            ffmpeg=ffmpeg,
            paths=self._input_paths,
            filter_complex=self.filter_complex,
            output_path=ensure_output_path(output_path, allowed_roots),
            audio_codec=audio_codec,
            audio_bitrate=audio_bitrate,
            sample_rate=sample_rate,
        )
        return JoinPreviewPlan(
            prev_render_id=self.prev_render_id,
            next_render_id=self.next_render_id,
            window_sec=self.window_sec,
            prev_tail_start_sec=self.prev_tail_start_sec,
            prev_tail_duration_sec=self.prev_tail_duration_sec,
            next_head_duration_sec=self.next_head_duration_sec,
            total_duration_sec=self.total_duration_sec,
            filter_complex=self.filter_complex,
            argv=tuple(argv),
            output_path=output_path,
            _input_paths=self._input_paths,
        )

    # stored separately to keep the public dataclass fields tidy
    _input_paths: tuple[str, ...] = field(default=(), repr=False, compare=False)


def _build_preview_argv(
    *,
    ffmpeg: str,
    paths: Sequence[str],
    filter_complex: str,
    output_path: str,
    audio_codec: str,
    audio_bitrate: str,
    sample_rate: int,
) -> list[str]:
    argv: list[str] = [validate_binary(ffmpeg), "-hide_banner", "-nostdin", "-y"]
    for path in paths:
        argv.extend(["-i", path])
    argv.extend(["-filter_complex", filter_complex])
    argv.extend(["-map", "[vout]", "-map", "[aout]"])
    argv.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"])
    _append_audio_output_args(
        argv,
        audio_codec=audio_codec,
        audio_bitrate=audio_bitrate,
        sample_rate=sample_rate,
    )
    argv.extend(["-movflags", "+faststart", output_path])
    return argv


def _preview_segment_filter(
    *,
    index: int,
    clip: Clip,
    start_sec: float,
    end_sec: float,
    fade_in_sec: float,
    fade_out_sec: float,
    sample_rate: int,
) -> list[str]:
    duration = end_sec - start_sec
    v_filters = _fade_filters(
        duration=duration, fade_in=fade_in_sec, fade_out=fade_out_sec, video=True, audio=False
    )
    a_filters = _fade_filters(
        duration=duration, fade_in=fade_in_sec, fade_out=fade_out_sec, video=False, audio=True
    )
    parts: list[str] = []
    v_chain = [
        f"trim=start={_fmt(start_sec)}:end={_fmt(end_sec)}",
        "setpts=PTS-STARTPTS",
        *v_filters,
        "format=yuv420p",
    ]
    parts.append(f"[{index}:v]{','.join(v_chain)}[v{index}]")
    if clip.has_audio:
        a_chain = [
            f"atrim=start={_fmt(start_sec)}:end={_fmt(end_sec)}",
            "asetpts=PTS-STARTPTS",
            f"aresample={sample_rate}",
            *a_filters,
        ]
        parts.append(f"[{index}:a]{','.join(a_chain)}[a{index}]")
    else:
        parts.append(
            f"anullsrc=r={sample_rate}:cl=stereo,atrim=start=0:end={_fmt(duration)},"
            f"asetpts=PTS-STARTPTS[a{index}]"
        )
    return parts


def build_join_preview(
    prev_clip: Clip,
    next_clip: Clip,
    output_path: str | None = None,
    *,
    window_sec: float = 2.0,
    allowed_roots: Sequence[str] | None = None,
    ffmpeg: str = "ffmpeg",
    sample_rate: int = 48000,
    audio_codec: str = "aac",
    audio_bitrate: str = "192k",
) -> JoinPreviewPlan:
    """Build a join preview plan: last ``window_sec`` of prev + first of next.

    Fades that belong to the cut boundary (prev fade-out / next fade-in) are
    applied clipped to the previewed window so the preview matches the final
    concat.
    """

    if not isinstance(prev_clip, Clip) or not isinstance(next_clip, Clip):
        raise TimelineError("build_join_preview expects two Clip instances")
    window = _require_number(window_sec, "window_sec")
    if window <= 0:
        raise TimelineError("window_sec must be > 0")
    rate = _require_int(sample_rate, "sample_rate", minimum=8000)

    tail_end = prev_clip.source_end_sec
    tail_start = max(prev_clip.source_start_sec, tail_end - window)
    tail_duration = tail_end - tail_start
    head_start = next_clip.source_start_sec
    head_end = min(next_clip.source_end_sec, head_start + window)
    head_duration = head_end - head_start
    if tail_duration <= 0 or head_duration <= 0:
        raise TimelineError("clips have no frames available for join preview")

    prev_fade_in = prev_clip.fade_in_sec if tail_start <= prev_clip.source_start_sec + 1e-9 else 0.0
    prev_fade_out = min(prev_clip.fade_out_sec, tail_duration)
    next_fade_in = min(next_clip.fade_in_sec, head_duration)
    next_fade_out = (
        next_clip.fade_out_sec
        if head_end >= next_clip.source_end_sec - 1e-9
        else 0.0
    )

    parts: list[str] = []
    parts.extend(
        _preview_segment_filter(
            index=0,
            clip=prev_clip,
            start_sec=tail_start,
            end_sec=tail_end,
            fade_in_sec=prev_fade_in,
            fade_out_sec=prev_fade_out,
            sample_rate=rate,
        )
    )
    parts.extend(
        _preview_segment_filter(
            index=1,
            clip=next_clip,
            start_sec=head_start,
            end_sec=head_end,
            fade_in_sec=next_fade_in,
            fade_out_sec=next_fade_out,
            sample_rate=rate,
        )
    )
    parts.append(
        "[v0][a0][v1][a1]concat=n=2:v=1:a=1[vcat][acat]"
    )
    parts.append("[vcat]format=yuv420p[vout]")
    parts.append(f"[acat]aresample={rate}[aout]")
    filter_complex = ";".join(parts)

    paths = (prev_clip.path, next_clip.path)
    argv: tuple[str, ...] | None = None
    validated_output: str | None = None
    if output_path is not None:
        validated_output = ensure_output_path(output_path, allowed_roots)
        argv = tuple(
            _build_preview_argv(
                ffmpeg=ffmpeg,
                paths=paths,
                filter_complex=filter_complex,
                output_path=validated_output,
                audio_codec=audio_codec,
                audio_bitrate=audio_bitrate,
                sample_rate=rate,
            )
        )
    return JoinPreviewPlan(
        prev_render_id=prev_clip.render_id,
        next_render_id=next_clip.render_id,
        window_sec=window,
        prev_tail_start_sec=tail_start,
        prev_tail_duration_sec=tail_duration,
        next_head_duration_sec=head_duration,
        total_duration_sec=tail_duration + head_duration,
        filter_complex=filter_complex,
        argv=argv,
        output_path=validated_output,
        _input_paths=paths,
    )


# ---------------------------------------------------------------------------
# Per-lane loudnorm stems + multi-lane mix with sidechain ducking
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AudioLaneInput:
    """Input audio lane for mixing."""

    track_type: TrackType
    path: str
    gain_db: float = 0.0
    start_sec: float = 0.0

    def __post_init__(self) -> None:
        try:
            parsed_type = TrackType.parse(self.track_type)
        except AudioContractError as exc:
            raise TimelineError(str(exc)) from exc
        object.__setattr__(self, "track_type", parsed_type)
        object.__setattr__(self, "path", validate_path_arg(self.path, field_name="lane path"))
        gain = _require_number(self.gain_db, "gain_db")
        if not (-60.0 <= gain <= 24.0):
            raise TimelineError("gain_db must be within [-60, 24] dB")
        start = _require_number(self.start_sec, "start_sec")
        if start < 0:
            raise TimelineError("start_sec must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_type": self.track_type.value,
            "path": self.path,
            "gain_db": self.gain_db,
            "start_sec": self.start_sec,
        }


def _normalize_ducking(ducking: DuckingSettings | bool | None) -> DuckingSettings:
    if ducking is None:
        return DuckingSettings(enabled=False)
    if isinstance(ducking, bool):
        return DuckingSettings(enabled=ducking)
    if isinstance(ducking, DuckingSettings):
        return ducking
    raise TimelineError("ducking must be DuckingSettings, bool or None")


def _lane_filter(
    index: int,
    lane: AudioLaneInput,
    *,
    lane_loudnorm: LoudnormSettings,
    sample_rate: int,
) -> str:
    chain = [lane_loudnorm.filter_str(), f"aresample={sample_rate}"]
    if lane.gain_db != 0.0:
        chain.append(f"volume={_fmt(lane.gain_db)}dB")
    if lane.start_sec > 0:
        delay_ms = round(lane.start_sec * 1000)
        if delay_ms > 0:
            chain.append(f"adelay=delays={delay_ms}:all=1")
    return f"[{index}:a]{','.join(chain)}[l{index}]"


def build_mix_filter(
    lanes: Sequence[AudioLaneInput],
    *,
    lane_loudnorm: LoudnormSettings | None = None,
    master_loudnorm: LoudnormSettings | None = None,
    ducking: DuckingSettings | bool | None = True,
    sample_rate: int = 48000,
    final_loudnorm: bool = True,
) -> str:
    """Build the mix filter graph.

    Pipeline order: per-lane loudnorm -> optional adelay/volume ->
    sidechaincompress (music ducked by dialogue lane) -> amix ->
    master loudnorm (-16 LUFS, TP <= -1 dBTP).
    """

    lane_list = tuple(lanes)
    if not lane_list:
        raise TimelineError("mix requires at least one lane")
    for lane in lane_list:
        if not isinstance(lane, AudioLaneInput):
            raise TimelineError("mix lanes must be AudioLaneInput instances")
    rate = _require_int(sample_rate, "sample_rate", minimum=8000)
    lane_target = lane_loudnorm or LoudnormSettings.lane_default()
    master_target = master_loudnorm or LoudnormSettings.master_default()
    if not isinstance(lane_target, LoudnormSettings):
        raise TimelineError("lane_loudnorm must be LoudnormSettings")
    if not isinstance(master_target, LoudnormSettings):
        raise TimelineError("master_loudnorm must be LoudnormSettings")
    duck = _normalize_ducking(ducking)

    dialogue_indices = [
        i for i, lane in enumerate(lane_list) if lane.track_type is TrackType.DIALOGUE
    ]
    if len(dialogue_indices) > 1:
        raise TimelineError("mix allows at most one dialogue lane (used as ducking key)")
    music_indices = [
        i for i, lane in enumerate(lane_list) if lane.track_type is TrackType.MUSIC
    ]
    dialogue_idx = dialogue_indices[0] if dialogue_indices else None

    parts = [
        _lane_filter(i, lane, lane_loudnorm=lane_target, sample_rate=rate)
        for i, lane in enumerate(lane_list)
    ]

    mix_labels: list[str] = [f"[l{i}]" for i in range(len(lane_list))]
    duck_active = duck.enabled and dialogue_idx is not None and bool(music_indices)
    if duck_active:
        assert dialogue_idx is not None
        key_count = len(music_indices)
        split_labels = ["[dlg_main]"] + [f"[dlg_key{k}]" for k in range(key_count)]
        parts.append(
            f"[l{dialogue_idx}]asplit={key_count + 1}{''.join(split_labels)}"
        )
        mix_labels[dialogue_idx] = "[dlg_main]"
        for k, music_idx in enumerate(music_indices):
            out_label = f"duck_m{music_idx}"
            parts.append(
                f"[l{music_idx}][dlg_key{k}]{duck.filter_str()}[{out_label}]"
            )
            mix_labels[music_idx] = f"[{out_label}]"

    if len(lane_list) == 1:
        parts.append(f"{mix_labels[0]}anull[mixed]")
    else:
        parts.append(
            f"{''.join(mix_labels)}amix=inputs={len(lane_list)}"
            ":duration=longest:dropout_transition=0:normalize=0[mixed]"
        )
    if final_loudnorm:
        parts.append(
            f"[mixed]{master_target.filter_str()},aresample={rate}[aout]"
        )
    else:
        parts.append(f"[mixed]aresample={rate}[aout]")
    return ";".join(parts)


def build_lane_loudnorm_command(
    lane_path: str,
    stem_path: str,
    *,
    allowed_roots: Sequence[str] | None = None,
    ffmpeg: str = "ffmpeg",
    lane_loudnorm: LoudnormSettings | None = None,
    sample_rate: int = 48000,
    gain_db: float = 0.0,
    start_sec: float = 0.0,
    audio_codec: str = "pcm_s16le",
    max_duration_sec: float | None = None,
) -> list[str]:
    """Return argv that renders one normalized stem (kept for mixing/QA)."""

    ffmpeg_bin = validate_binary(ffmpeg)
    source = validate_path_arg(lane_path, field_name="lane_path")
    stem = ensure_output_path(stem_path, allowed_roots)
    rate = _require_int(sample_rate, "sample_rate", minimum=8000)
    target = lane_loudnorm or LoudnormSettings.lane_default()
    if not isinstance(target, LoudnormSettings):
        raise TimelineError("lane_loudnorm must be LoudnormSettings")
    gain = _require_number(gain_db, "gain_db")
    start = _require_number(start_sec, "start_sec")
    if start < 0:
        raise TimelineError("start_sec must be >= 0")
    chain = [target.filter_str(), f"aresample={rate}"]
    if gain != 0.0:
        chain.append(f"volume={_fmt(gain)}dB")
    if start > 0:
        delay_ms = round(start * 1000)
        if delay_ms > 0:
            chain.append(f"adelay=delays={delay_ms}:all=1")
    argv: list[str] = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        source,
        "-af",
        ",".join(chain),
        "-vn",
        "-c:a",
        audio_codec,
        "-ar",
        str(rate),
    ]
    if max_duration_sec is not None:
        limit = _require_number(max_duration_sec, "max_duration_sec")
        if limit <= 0:
            raise TimelineError("max_duration_sec must be > 0")
        argv.extend(["-t", _fmt(limit)])
    argv.append(stem)
    return argv


def build_mix_command(
    lanes: Sequence[AudioLaneInput],
    output_path: str,
    *,
    allowed_roots: Sequence[str] | None = None,
    ffmpeg: str = "ffmpeg",
    lane_loudnorm: LoudnormSettings | None = None,
    master_loudnorm: LoudnormSettings | None = None,
    ducking: DuckingSettings | bool | None = True,
    sample_rate: int = 48000,
    audio_codec: str = "aac",
    audio_bitrate: str = "192k",
    final_loudnorm: bool = True,
    max_duration_sec: float | None = None,
    extra_output_args: Sequence[str] = (),
) -> list[str]:
    """Return ffmpeg argv for the final multi-lane mix (with stems-ready lanes)."""

    ffmpeg_bin = validate_binary(ffmpeg)
    output = ensure_output_path(output_path, allowed_roots)
    lane_list = tuple(lanes)
    if not lane_list:
        raise TimelineError("mix requires at least one lane")
    rate = _require_int(sample_rate, "sample_rate", minimum=8000)
    filter_complex = build_mix_filter(
        lane_list,
        lane_loudnorm=lane_loudnorm,
        master_loudnorm=master_loudnorm,
        ducking=ducking,
        sample_rate=rate,
        final_loudnorm=final_loudnorm,
    )
    argv: list[str] = [ffmpeg_bin, "-hide_banner", "-nostdin", "-y"]
    for lane in lane_list:
        argv.extend(["-i", lane.path])
    argv.extend(["-filter_complex", filter_complex])
    argv.extend(["-map", "[aout]", "-vn"])
    _append_audio_output_args(
        argv,
        audio_codec=audio_codec,
        audio_bitrate=audio_bitrate,
        sample_rate=rate,
    )
    if max_duration_sec is not None:
        limit = _require_number(max_duration_sec, "max_duration_sec")
        if limit <= 0:
            raise TimelineError("max_duration_sec must be > 0")
        argv.extend(["-t", _fmt(limit)])
    for extra in extra_output_args:
        if not isinstance(extra, str) or any(
            ord(ch) < 0x20 or ord(ch) == 0x7F for ch in extra
        ):
            raise TimelineError("extra_output_args must be clean strings")
        argv.append(extra)
    argv.append(output)
    return argv


# ---------------------------------------------------------------------------
# Subtitles: sentence windows from storyboard beats + retiming
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SentenceWindow:
    """Time window for one dialogue sentence derived from storyboard beats."""

    index: int
    beat_index: int
    line_index: int
    start_frame: float
    end_frame: float
    start_sec: float
    end_sec: float
    text: str | None = None
    speaker: str | None = None

    @property
    def duration_sec(self) -> float:
        return self.end_sec - self.start_sec

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "beat_index": self.beat_index,
            "line_index": self.line_index,
            "start_frame": self.start_frame,
            "end_frame": self.end_frame,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "duration_sec": self.duration_sec,
            "text": self.text,
            "speaker": self.speaker,
        }


def _beat_field(beat: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(beat, Mapping) and name in beat:
            return beat[name]
        if hasattr(beat, name):
            return getattr(beat, name)
    return default


def _normalize_beat_lines(
    beat: Any, default_speaker: str | None
) -> list[tuple[str | None, str | None]]:
    lines = _beat_field(beat, "lines")
    if lines is None:
        dialogue = _beat_field(beat, "dialogue")
        if isinstance(dialogue, (list, tuple)):
            lines = dialogue
        elif dialogue is not None and _beat_field(beat, "text", "line") is None:
            # A single dialogue string.
            return [(str(dialogue), default_speaker)]
    if lines is None:
        line_count = _beat_field(beat, "line_count")
        if isinstance(line_count, int) and not isinstance(line_count, bool) and line_count > 1:
            return [(None, default_speaker) for _ in range(line_count)]
        text = _beat_field(beat, "text", "line")
        if text is None:
            # Pipeline Storyboard ``Beat`` keeps the English dialogue in
            # ``dialogue_en``.  Explicit ``lines``/``dialogue``/``text`` still
            # take precedence for backwards compatibility; an empty
            # ``dialogue_en`` means the beat is silent (no subtitle text).
            dialogue_en = _beat_field(beat, "dialogue_en")
            if dialogue_en is not None:
                cleaned = str(dialogue_en).strip()
                return [(str(dialogue_en) if cleaned else None, default_speaker)]
        return [(str(text) if text is not None else None, default_speaker)]
    if isinstance(lines, (str, bytes)) or not isinstance(lines, Sequence):
        raise TimelineError("beat lines must be a sequence")
    normalized: list[tuple[str | None, str | None]] = []
    for item in lines:
        if isinstance(item, Mapping):
            text = item.get("text")
            speaker = item.get("speaker", default_speaker)
            normalized.append((str(text) if text is not None else None, speaker))
        elif isinstance(item, str):
            normalized.append((item, default_speaker))
        else:
            raise TimelineError("beat line entries must be strings or mappings")
    if not normalized:
        raise TimelineError("beat lines must not be empty")
    return normalized


def sentence_windows(
    beats: Sequence[Any],
    fps: float = 24.0,
    *,
    max_frames: int | None = None,
) -> list[SentenceWindow]:
    """Compute per-sentence time windows from storyboard beats.

    Each beat supplies ``start_frame`` / ``end_frame`` (and optionally
    ``text``/``speaker`` or a ``lines``/``dialogue`` list).  When a beat holds
    multiple dialogue lines its window is split evenly across them.  Beats must
    be non-overlapping and ordered; windows are returned in timeline order.
    """

    frame_rate = _require_number(fps, "fps")
    if frame_rate <= 0:
        raise TimelineError("fps must be > 0")
    if isinstance(beats, (str, bytes)) or not isinstance(beats, Iterable):
        raise TimelineError("beats must be a sequence")
    beat_list = list(beats)
    if max_frames is not None:
        _require_int(max_frames, "max_frames", minimum=1)

    windows: list[SentenceWindow] = []
    sentence_index = 0
    previous_end: float | None = None
    for beat_index, beat in enumerate(beat_list):
        start_frame = _beat_field(beat, "start_frame")
        end_frame = _beat_field(beat, "end_frame")
        if start_frame is None or end_frame is None:
            raise TimelineError(
                f"beat {beat_index} requires start_frame and end_frame"
            )
        start = _require_number(start_frame, f"beat[{beat_index}].start_frame")
        end = _require_number(end_frame, f"beat[{beat_index}].end_frame")
        if start < 0:
            raise TimelineError(f"beat {beat_index} start_frame must be >= 0")
        if end <= start:
            raise TimelineError(
                f"beat {beat_index} end_frame ({end}) must be > start_frame ({start})"
            )
        if max_frames is not None and end > max_frames + 1e-9:
            raise TimelineError(
                f"beat {beat_index} end_frame {end} exceeds max_frames {max_frames}"
            )
        if previous_end is not None and start < previous_end - 1e-9:
            raise TimelineError(
                f"beat {beat_index} overlaps the previous beat "
                f"({start} < {previous_end})"
            )
        previous_end = end
        speaker = _beat_field(beat, "speaker")
        lines = _normalize_beat_lines(beat, speaker)
        line_count = len(lines)
        span = end - start
        for line_index, (text, line_speaker) in enumerate(lines):
            line_start_frame = start + span * line_index / line_count
            line_end_frame = start + span * (line_index + 1) / line_count
            windows.append(
                SentenceWindow(
                    index=sentence_index,
                    beat_index=beat_index,
                    line_index=line_index,
                    start_frame=line_start_frame,
                    end_frame=line_end_frame,
                    start_sec=line_start_frame / frame_rate,
                    end_sec=line_end_frame / frame_rate,
                    text=text,
                    speaker=line_speaker,
                )
            )
            sentence_index += 1
    return windows


@dataclass(frozen=True)
class SubtitleCue:
    """Subtitle line.

    When ``segment_id`` is set, ``start_sec`` / ``end_sec`` are measured in the
    original (untrimmed) source clip timeline of that render.  When
    ``segment_id`` is ``None`` the cue is treated as an already-final timeline
    cue (for example intro/outro captions) and passed through unchanged.
    """

    index: int
    start_sec: float
    end_sec: float
    text: str
    segment_id: str | None = None
    speaker: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_int(self.index, "cue index", minimum=0)
        start = _require_number(self.start_sec, "start_sec")
        end = _require_number(self.end_sec, "end_sec")
        if start < 0:
            raise TimelineError("cue start_sec must be >= 0")
        if end <= start:
            raise TimelineError("cue end_sec must be > start_sec")
        if not isinstance(self.text, str):
            raise TimelineError("cue text must be a string")
        if self.segment_id is not None:
            _check_label_text(self.segment_id, "segment_id")
        if self.speaker is not None and not isinstance(self.speaker, str):
            raise TimelineError("cue speaker must be a string or None")
        if not isinstance(self.meta, Mapping):
            raise TimelineError("cue meta must be a mapping")
        object.__setattr__(self, "meta", copy.deepcopy(dict(self.meta)))

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "index": self.index,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "text": self.text,
        }
        if self.segment_id is not None:
            payload["segment_id"] = self.segment_id
        if self.speaker is not None:
            payload["speaker"] = self.speaker
        if self.meta:
            payload["meta"] = copy.deepcopy(self.meta)
        return payload

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SubtitleCue:
        if not isinstance(data, Mapping):
            raise TimelineError("SubtitleCue.from_dict expects a mapping")
        allowed = {"index", "start_sec", "end_sec", "text", "segment_id", "speaker", "meta"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise TimelineError(f"unknown SubtitleCue field(s): {', '.join(sorted(unknown))}")
        try:
            return cls(**data)
        except TypeError as exc:
            raise TimelineError(f"invalid SubtitleCue: {exc}") from exc


def retime_subtitles(
    cues: Sequence[SubtitleCue],
    timeline: Timeline | Sequence[Clip],
    *,
    fps: float | None = None,
    drop_unmatched: bool = True,
    snap_to_frame: bool = False,
) -> list[SubtitleCue]:
    """Recompute subtitle times after clips are trimmed/reordered.

    Cues bound to a ``segment_id`` are mapped from source-clip time to the
    edited timeline using the trim head/tail and clip placement.  Cues falling
    completely inside trimmed regions (or in clips removed from the cut) are
    dropped; partially trimmed cues are clamped to the remaining window.
    Global cues (``segment_id is None``) are passed through.
    """

    if isinstance(timeline, Timeline):
        placements = timeline.placements()
        timeline_fps = timeline.fps
        total_duration = timeline.total_duration_sec
    else:
        if isinstance(timeline, (str, bytes)) or not isinstance(timeline, Iterable):
            raise TimelineError("timeline must be a Timeline or a sequence of Clip")
        clips = tuple(timeline)
        if not clips or not all(isinstance(clip, Clip) for clip in clips):
            raise TimelineError("clips must be a non-empty sequence of Clip")
        timeline_fps = clips[0].fps
        if fps is not None:
            timeline_fps = _require_number(fps, "fps")
        if any(abs(clip.fps - timeline_fps) > 1e-6 for clip in clips):
            raise TimelineError("all clips must share the timeline fps")
        cursor = 0.0
        built: list[SegmentPlacement] = []
        for index, clip in enumerate(clips):
            ids = [p.render_id for p in built]
            if clip.render_id in ids:
                raise TimelineError("clip render_id values must be unique")
            built.append(
                SegmentPlacement(
                    index=index,
                    render_id=clip.render_id,
                    clip=clip,
                    start_sec=cursor,
                    end_sec=cursor + clip.duration_sec,
                )
            )
            cursor += clip.duration_sec
        placements = tuple(built)
        total_duration = cursor

    frame_rate = _require_number(fps, "fps") if fps is not None else timeline_fps
    if frame_rate <= 0:
        raise TimelineError("fps must be > 0")
    placement_map = {placement.render_id: placement for placement in placements}

    result: list[SubtitleCue] = []
    for cue in cues:
        if not isinstance(cue, SubtitleCue):
            raise TimelineError("retime_subtitles expects SubtitleCue instances")
        if cue.segment_id is None:
            result.append(cue)
            continue
        placement = placement_map.get(cue.segment_id)
        if placement is None:
            if drop_unmatched:
                continue
            raise TimelineError(
                f"cue {cue.index} references segment {cue.segment_id!r} not in the cut"
            )
        clip = placement.clip
        window_start = clip.source_start_sec
        window_end = clip.source_end_sec
        overlap_start = max(cue.start_sec, window_start)
        overlap_end = min(cue.end_sec, window_end)
        if overlap_end - overlap_start <= 1e-9:
            continue  # fully trimmed away
        speed = float(getattr(clip, "speed", 1.0) or 1.0)
        new_start = placement.start_sec + (overlap_start - window_start) / speed
        new_end = placement.start_sec + (overlap_end - window_start) / speed
        if snap_to_frame:
            new_start = round(new_start * frame_rate) / frame_rate
            new_end = round(new_end * frame_rate) / frame_rate
            if new_end <= new_start:
                new_end = new_start + 1.0 / frame_rate
            if new_end > total_duration and total_duration > 0:
                new_end = total_duration
                if new_end <= new_start:
                    continue
        result.append(
            SubtitleCue(
                index=cue.index,
                start_sec=new_start,
                end_sec=new_end,
                text=cue.text,
                segment_id=cue.segment_id,
                speaker=cue.speaker,
                meta=copy.deepcopy(cue.meta),
            )
        )
    result.sort(key=lambda cue: (cue.start_sec, cue.end_sec, cue.index))
    return result
