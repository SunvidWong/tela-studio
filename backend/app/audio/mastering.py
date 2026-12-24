"""Post-render audio loudness mastering for exported MP4 files.

Tela's H3 engine emits native audio at a low level (a 10 s test clip
measured ``-31.8 LUFS`` integrated / ``-13.2 dBTP`` true peak).  The workbench
therefore masters every exported video render to the project acceptance
target before the render job is marked succeeded:

* integrated loudness **-16 LUFS ±1 LU**
* true peak **≤ -1 dBTP** (a small encoder headroom margin is applied to the
  loudnorm target so AAC re-encoding cannot overshoot the ceiling)
* video stream is copied (``-c:v copy``), audio is re-encoded; duration and
  frame count are verified to be unchanged before the file is atomically
  replaced.

Implementation notes
--------------------
* Two-pass EBU R128 ``loudnorm`` (pass 1 analysis with ``print_format=json``,
  pass 2 apply with the measured values and ``linear=true``).
* Closed-loop target lock: a linear pass can land 0.4-0.9 LU off the target
  (loudnorm and ``ebur128`` gate 32 kHz dynamic material differently).  When
  the measured result is compliant (±tolerance) but still more than
  ``target_lock_lu`` (default 0.5 LU) from the target, a corrective pass
  re-runs loudnorm with the target shifted by the measured delta; the final
  attempt falls back to dynamic normalization when needed.  Every pass is
  recorded in ``attempt_history`` alongside the final value.
* Optional **upward compression** (``upward_compression``, default off): one
  ``compand`` stage in front of the loudnorm measurement/apply chain that lifts
  the inter-sentence / tail noise floor without touching the loud parts.  H3
  renders whose bed sits 2-5 dB under the QA ``silencedetect`` gate
  (-40 dBFS) report ``L1/silence`` warnings even though audio is present; the
  EP003 s3 diagnosis measured 7/7 seeds going from 1-4 silent segments to 0
  with this stage, staying at -16 +/- 1 LUFS and <= -3.4 dBTP.  Because the
  stage sits *before* the pass-1 analysis, the existing measure -> linear gain
  -> true-peak ceiling logic still computes the per-clip gain.  Keep it off for
  material that already passes: boosting the floor also boosts hiss.
* Near-silent inputs (≤ ``near_silence_lufs``, default -60 LUFS) and very short
  clips (< ``min_duration_sec``, default 0.5 s) are left untouched so the
  noise floor is never boosted.  ``audio=none`` renders never reach this
  module.
* Any tool failure / verification failure leaves the original file untouched.
* All subprocess calls use argv lists (never ``shell=True``), a timeout, and
  the core C:-guard environment when ``data_root`` is provided.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_UPWARD_COMPRESSION_POINTS",
    "AudioMasteringResult",
    "AudioMasteringSettings",
    "LoudnessMetrics",
    "MediaProbe",
    "build_ebur128_measure_command",
    "build_loudnorm_apply_command",
    "build_loudnorm_measure_command",
    "master_media_loudness",
    "parse_compand_points",
    "parse_ebur128_summary",
    "parse_loudnorm_json",
    "parse_loudnorm_normalization_type",
    "probe_media",
    "resolve_binary",
]

# Environment variables (documented in backend/app/generation/README.md).
ENV_ENABLED = "TELA_AUDIO_MASTERING"
ENV_TARGET_LUFS = "TELA_AUDIO_TARGET_LUFS"
ENV_TRUE_PEAK_DB = "TELA_AUDIO_TRUE_PEAK_DB"
ENV_LRA = "TELA_AUDIO_LRA"
ENV_TOLERANCE_LU = "TELA_AUDIO_TOLERANCE_LU"
ENV_TRUE_PEAK_MARGIN_DB = "TELA_AUDIO_TRUE_PEAK_MARGIN_DB"
ENV_NEAR_SILENCE_LUFS = "TELA_AUDIO_SILENCE_SKIP_LUFS"
ENV_MAX_GAIN_DB = "TELA_AUDIO_MAX_GAIN_DB"
ENV_MIN_DURATION_SEC = "TELA_AUDIO_MIN_DURATION_SEC"
ENV_TIMEOUT_SEC = "TELA_AUDIO_MASTER_TIMEOUT_SEC"
ENV_TOTAL_TIMEOUT_SEC = "TELA_AUDIO_MASTER_TOTAL_TIMEOUT_SEC"
ENV_TARGET_LOCK_LU = "TELA_AUDIO_TARGET_LOCK_LU"
ENV_DYNAMIC_FALLBACK = "TELA_AUDIO_DYNAMIC_FALLBACK"
ENV_UPWARD_COMPRESSION = "TELA_AUDIO_UPWARD_COMPRESSION"
ENV_UPWARD_COMPRESSION_POINTS = "TELA_AUDIO_UPWARD_COMPRESSION_POINTS"
ENV_UPWARD_COMPRESSION_ATTACK_SEC = "TELA_AUDIO_UPWARD_COMPRESSION_ATTACK_SEC"
ENV_UPWARD_COMPRESSION_DECAY_SEC = "TELA_AUDIO_UPWARD_COMPRESSION_DECAY_SEC"
ENV_UPWARD_COMPRESSION_SOFT_KNEE_DB = "TELA_AUDIO_UPWARD_COMPRESSION_SOFT_KNEE_DB"

# Transfer curve validated on the EP003 s3 seeds (see
# local eval notes 5.2): inter-sentence beds around
# -55..-40 dBFS are lifted by 15/8 dB, -20 dBFS and above are left alone.
DEFAULT_UPWARD_COMPRESSION_POINTS = "-90/-74|-55/-40|-40/-32|-20/-18|0/0"

_NUM = r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|-?(?:inf|infinity)"
_LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)
_EBU_I_RE = re.compile(rf"Integrated loudness:\s*\n\s*I:\s*({_NUM})\s+LUFS")
_EBU_LRA_RE = re.compile(rf"Loudness range:\s*\n\s*LRA:\s*({_NUM})\s+LU")
_EBU_TP_RE = re.compile(rf"True peak:\s*\n\s*Peak:\s*({_NUM})\s+dBFS")
_LOUDNORM_TYPE_RE = re.compile(r"Normalization Type:\s*([A-Za-z]+)")
_COMPAND_POINTS_RE = re.compile(r"-?\d+(?:\.\d+)?/-?\d+(?:\.\d+)?(?:\|-?\d+(?:\.\d+)?/-?\d+(?:\.\d+)?)+")


class MasteringError(ValueError):
    """Invalid mastering configuration or command input."""


def _fmt(value: float) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MasteringError(f"expected a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise MasteringError(f"non-finite number {value!r} is not allowed")
    if number == 0.0:
        return "0"
    text = f"{number:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().strip('"').strip("'")
        if not text:
            return None
        lowered = text.lower().lstrip("+")
        if lowered in ("inf", "infinity", "-inf", "-infinity"):
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        return None
    return number if math.isfinite(number) else None


def _finite_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number


def _fraction(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value)
    try:
        if "/" in text:
            num, den = text.split("/", 1)
            denominator = float(den)
            if denominator == 0:
                return None
            number = float(num) / denominator
        else:
            number = float(text)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _env_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "disabled")


def _env_float(
    env: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    value = _finite_float(raw)
    if value is None:
        return default
    if minimum is not None and value < minimum:
        return default
    if maximum is not None and value > maximum:
        return default
    return value


def parse_compand_points(value: Any) -> tuple[tuple[float, float], ...]:
    """Validate a ``compand`` transfer curve and return its ``(in_db, out_db)`` points.

    The string is interpolated into an ffmpeg filter argument, so only the exact
    ``<in>/<out>|<in>/<out>|...`` grammar is accepted: no filter separators
    (``,`` / ``:`` / ``[``), no shell metacharacters, no whitespace tricks.
    Input levels must be strictly increasing and every level must be a finite
    dBFS value within ``[-120, 0]``.
    """
    if not isinstance(value, str) or not value.strip():
        raise MasteringError("compand points must be a non-empty string")
    text = value.strip()
    if not _COMPAND_POINTS_RE.fullmatch(text):
        raise MasteringError(
            "compand points must look like '-90/-74|-55/-40|0/0' (dB pairs separated by '|')"
        )
    points: list[tuple[float, float]] = []
    for pair in text.split("|"):
        raw_in, raw_out = pair.split("/", 1)
        level_in = _finite_float(raw_in)
        level_out = _finite_float(raw_out)
        if level_in is None or level_out is None:
            raise MasteringError(f"compand point {pair!r} is not a finite dB pair")
        if not (-120.0 <= level_in <= 0.0) or not (-120.0 <= level_out <= 0.0):
            raise MasteringError(f"compand point {pair!r} is outside [-120, 0] dB")
        points.append((level_in, level_out))
    if len(points) < 2:
        raise MasteringError("compand points need at least two levels")
    for previous, current in pairwise(points):
        if current[0] <= previous[0]:
            raise MasteringError("compand point input levels must strictly increase")
    return tuple(points)


def _env_points(env: Mapping[str, str], name: str, default: str) -> str:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        parse_compand_points(raw)
    except MasteringError:
        return default
    return raw.strip()


# ---------------------------------------------------------------------------
# Settings / results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AudioMasteringSettings:
    """Loudness mastering configuration (project default: -16 LUFS / -1 dBTP)."""

    enabled: bool = True
    target_lufs: float = -16.0
    true_peak_db: float = -1.0
    lra: float = 11.0
    tolerance_lu: float = 1.0
    true_peak_margin_db: float = 0.5
    near_silence_lufs: float = -60.0
    max_gain_db: float = 30.0
    min_duration_sec: float = 0.5
    duration_tolerance_sec: float = 0.1
    timeout_sec: float = 120.0
    total_timeout_sec: float = 300.0
    max_attempts: int = 3
    target_lock_lu: float = 0.5
    dynamic_fallback: bool = True
    # Optional anti-silence stage: upward compression in front of loudnorm.
    upward_compression: bool = False
    upward_compression_points: str = DEFAULT_UPWARD_COMPRESSION_POINTS
    upward_compression_attack_sec: float = 0.01
    upward_compression_decay_sec: float = 0.2
    upward_compression_soft_knee_db: float = 6.0
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    ffmpeg: str | None = None
    ffprobe: str | None = None
    data_root: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise MasteringError("enabled must be a bool")
        target = _finite_float(self.target_lufs)
        if target is None or not (-70.0 <= target <= -5.0):
            raise MasteringError("target_lufs must be between -70 and -5 LUFS")
        true_peak = _finite_float(self.true_peak_db)
        if true_peak is None or not (-20.0 <= true_peak <= 0.0):
            raise MasteringError("true_peak_db must be between -20 and 0 dBTP")
        lra = _finite_float(self.lra)
        if lra is None or not (0.0 <= lra <= 50.0):
            raise MasteringError("lra must be between 0 and 50 LU")
        tolerance = _finite_float(self.tolerance_lu)
        if tolerance is None or tolerance < 0 or tolerance > 10:
            raise MasteringError("tolerance_lu must be between 0 and 10 LU")
        margin = _finite_float(self.true_peak_margin_db)
        if margin is None or not (0.0 <= margin <= 10.0):
            raise MasteringError("true_peak_margin_db must be between 0 and 10 dB")
        silence = _finite_float(self.near_silence_lufs)
        if silence is None or not (-120.0 <= silence <= -20.0):
            raise MasteringError("near_silence_lufs must be between -120 and -20 LUFS")
        if silence >= target:
            raise MasteringError("near_silence_lufs must be below target_lufs")
        max_gain = _finite_float(self.max_gain_db)
        if max_gain is None or not (0.0 <= max_gain <= 120.0):
            raise MasteringError("max_gain_db must be between 0 and 120 dB")
        minimum = _finite_float(self.min_duration_sec)
        if minimum is None or minimum < 0:
            raise MasteringError("min_duration_sec must be >= 0")
        duration_tol = _finite_float(self.duration_tolerance_sec)
        if duration_tol is None or duration_tol < 0:
            raise MasteringError("duration_tolerance_sec must be >= 0")
        timeout = _finite_float(self.timeout_sec)
        if timeout is None or timeout <= 0:
            raise MasteringError("timeout_sec must be > 0")
        total_timeout = _finite_float(self.total_timeout_sec)
        if total_timeout is None or total_timeout <= 0:
            raise MasteringError("total_timeout_sec must be > 0")
        lock = _finite_float(self.target_lock_lu)
        if lock is None or not (0.0 <= lock <= 10.0):
            raise MasteringError("target_lock_lu must be between 0 and 10 LU")
        if not isinstance(self.dynamic_fallback, bool):
            raise MasteringError("dynamic_fallback must be a bool")
        if not isinstance(self.upward_compression, bool):
            raise MasteringError("upward_compression must be a bool")
        parse_compand_points(self.upward_compression_points)
        attack = _finite_float(self.upward_compression_attack_sec)
        if attack is None or not (0.0 <= attack <= 5.0):
            raise MasteringError("upward_compression_attack_sec must be between 0 and 5 s")
        decay = _finite_float(self.upward_compression_decay_sec)
        if decay is None or not (0.0 <= decay <= 5.0):
            raise MasteringError("upward_compression_decay_sec must be between 0 and 5 s")
        knee = _finite_float(self.upward_compression_soft_knee_db)
        if knee is None or not (0.0 <= knee <= 30.0):
            raise MasteringError("upward_compression_soft_knee_db must be between 0 and 30 dB")
        if isinstance(self.max_attempts, bool) or not isinstance(self.max_attempts, int):
            raise MasteringError("max_attempts must be an integer")
        if not (1 <= self.max_attempts <= 5):
            raise MasteringError("max_attempts must be within [1, 5]")
        if not isinstance(self.audio_codec, str) or not self.audio_codec.strip():
            raise MasteringError("audio_codec must be a non-empty string")
        if not isinstance(self.audio_bitrate, str) or not self.audio_bitrate.strip():
            raise MasteringError("audio_bitrate must be a non-empty string")

    @property
    def effective_true_peak_db(self) -> float:
        """loudnorm TP target including encoder headroom margin."""
        return max(-20.0, float(self.true_peak_db) - float(self.true_peak_margin_db))

    @property
    def upward_compression_filter(self) -> str | None:
        """Return the ``compand=...`` pre-stage, or ``None`` when disabled."""
        if not self.upward_compression:
            return None
        return (
            f"compand=attacks={_fmt(self.upward_compression_attack_sec)}"
            f":decays={_fmt(self.upward_compression_decay_sec)}"
            f":points={self.upward_compression_points}"
            f":soft-knee={_fmt(self.upward_compression_soft_knee_db)}"
        )

    def upward_compression_info(self) -> dict[str, Any] | None:
        """Structured description of the pre-stage for sidecars/reports."""
        if not self.upward_compression:
            return None
        return {
            "enabled": True,
            "filter": self.upward_compression_filter,
            "points": self.upward_compression_points,
            "attack_sec": float(self.upward_compression_attack_sec),
            "decay_sec": float(self.upward_compression_decay_sec),
            "soft_knee_db": float(self.upward_compression_soft_knee_db),
        }

    def loudnorm_filter(
        self,
        *,
        measured: LoudnessMetrics | Mapping[str, Any] | None = None,
        print_format: str | None = None,
        linear: bool = True,
    ) -> str:
        """Return a ``loudnorm=...`` filter string (no leading comma)."""
        parts = [
            f"loudnorm=I={_fmt(self.target_lufs)}",
            f"TP={_fmt(self.effective_true_peak_db)}",
            f"LRA={_fmt(self.lra)}",
        ]
        if measured is not None:
            metrics = measured if isinstance(measured, LoudnessMetrics) else _metrics_from_mapping(measured)
            values = _loudnorm_measured_values(metrics)
            parts.extend(
                [
                    f"measured_I={_fmt(values['integrated_lufs'])}",
                    f"measured_TP={_fmt(values['true_peak_db'])}",
                    f"measured_LRA={_fmt(values['loudness_range_lu'])}",
                    f"measured_thresh={_fmt(values['threshold_lufs'])}",
                    f"offset={_fmt(values['target_offset_lu'])}",
                ]
            )
            parts.append("linear=true" if linear else "linear=false")
        elif not linear:
            parts.append("linear=false")
        if print_format:
            parts.append(f"print_format={print_format}")
        return ":".join(parts)

    def audio_filter_chain(
        self,
        *,
        measured: LoudnessMetrics | Mapping[str, Any] | None = None,
        print_format: str | None = None,
        linear: bool = True,
    ) -> str:
        """Full ``-af`` chain: optional upward compression, then loudnorm.

        The pre-stage deliberately sits *before* loudnorm in both the pass-1
        analysis and the pass-2 apply command, so the measured values describe
        the signal loudnorm actually receives and the existing true-peak
        ceiling keeps computing the per-clip gain.
        """
        loudnorm = self.loudnorm_filter(
            measured=measured, print_format=print_format, linear=linear
        )
        pre_stage = self.upward_compression_filter
        if pre_stage is None:
            return loudnorm
        return f"{pre_stage},{loudnorm}"

    @classmethod
    def from_env(cls, *, data_root: str | os.PathLike[str] | None = None) -> AudioMasteringSettings:
        """Build settings from ``TELA_AUDIO_*`` env vars (invalid values fall back)."""
        env = os.environ
        resolved_root = str(data_root) if data_root is not None else None
        try:
            return cls(
                enabled=_env_bool(env, ENV_ENABLED, True),
                target_lufs=_env_float(env, ENV_TARGET_LUFS, -16.0, minimum=-70.0, maximum=-5.0),
                true_peak_db=_env_float(env, ENV_TRUE_PEAK_DB, -1.0, minimum=-20.0, maximum=0.0),
                lra=_env_float(env, ENV_LRA, 11.0, minimum=0.0, maximum=50.0),
                tolerance_lu=_env_float(env, ENV_TOLERANCE_LU, 1.0, minimum=0.0, maximum=10.0),
                true_peak_margin_db=_env_float(
                    env, ENV_TRUE_PEAK_MARGIN_DB, 0.5, minimum=0.0, maximum=10.0
                ),
                near_silence_lufs=_env_float(
                    env, ENV_NEAR_SILENCE_LUFS, -60.0, minimum=-120.0, maximum=-20.0
                ),
                max_gain_db=_env_float(env, ENV_MAX_GAIN_DB, 30.0, minimum=0.0, maximum=120.0),
                min_duration_sec=_env_float(
                    env, ENV_MIN_DURATION_SEC, 0.5, minimum=0.0, maximum=3600.0
                ),
                timeout_sec=_env_float(env, ENV_TIMEOUT_SEC, 120.0, minimum=0.1, maximum=3600.0),
                total_timeout_sec=_env_float(
                    env, ENV_TOTAL_TIMEOUT_SEC, 300.0, minimum=0.1, maximum=7200.0
                ),
                target_lock_lu=_env_float(
                    env, ENV_TARGET_LOCK_LU, 0.5, minimum=0.0, maximum=10.0
                ),
                dynamic_fallback=_env_bool(env, ENV_DYNAMIC_FALLBACK, True),
                upward_compression=_env_bool(env, ENV_UPWARD_COMPRESSION, False),
                upward_compression_points=_env_points(
                    env, ENV_UPWARD_COMPRESSION_POINTS, DEFAULT_UPWARD_COMPRESSION_POINTS
                ),
                upward_compression_attack_sec=_env_float(
                    env, ENV_UPWARD_COMPRESSION_ATTACK_SEC, 0.01, minimum=0.0, maximum=5.0
                ),
                upward_compression_decay_sec=_env_float(
                    env, ENV_UPWARD_COMPRESSION_DECAY_SEC, 0.2, minimum=0.0, maximum=5.0
                ),
                upward_compression_soft_knee_db=_env_float(
                    env, ENV_UPWARD_COMPRESSION_SOFT_KNEE_DB, 6.0, minimum=0.0, maximum=30.0
                ),
                data_root=resolved_root,
            )
        except MasteringError:
            # Conflicting individual values (e.g. target -19 with silence -20)
            # must not break render completion: fall back to project defaults
            # while keeping the explicitly requested anti-silence pre-stage.
            try:
                return cls(
                    data_root=resolved_root,
                    upward_compression=_env_bool(env, ENV_UPWARD_COMPRESSION, False),
                    upward_compression_points=_env_points(
                        env, ENV_UPWARD_COMPRESSION_POINTS, DEFAULT_UPWARD_COMPRESSION_POINTS
                    ),
                )
            except MasteringError:
                return cls(data_root=resolved_root)


@dataclass(frozen=True)
class LoudnessMetrics:
    integrated_lufs: float | None = None
    true_peak_db: float | None = None
    loudness_range_lu: float | None = None
    threshold_lufs: float | None = None
    target_offset_lu: float | None = None
    normalization_type: str | None = None
    method: str | None = None

    def to_dict(self) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "integrated_lufs": self.integrated_lufs,
            "true_peak_db": self.true_peak_db,
            "loudness_range_lu": self.loudness_range_lu,
        }
        if self.threshold_lufs is not None:
            doc["threshold_lufs"] = self.threshold_lufs
        if self.target_offset_lu is not None:
            doc["target_offset_lu"] = self.target_offset_lu
        if self.normalization_type is not None:
            doc["normalization_type"] = self.normalization_type
        if self.method is not None:
            doc["method"] = self.method
        return doc


def _metrics_from_mapping(data: Mapping[str, Any]) -> LoudnessMetrics:
    return LoudnessMetrics(
        integrated_lufs=_finite_float(data.get("integrated_lufs")),
        true_peak_db=_finite_float(data.get("true_peak_db")),
        loudness_range_lu=_finite_float(data.get("loudness_range_lu")),
        threshold_lufs=_finite_float(data.get("threshold_lufs")),
        target_offset_lu=_finite_float(data.get("target_offset_lu")),
        normalization_type=data.get("normalization_type") if isinstance(data.get("normalization_type"), str) else None,
        method=data.get("method") if isinstance(data.get("method"), str) else None,
    )


def _loudnorm_measured_values(metrics: LoudnessMetrics) -> dict[str, float]:
    values = {
        "integrated_lufs": _finite_float(metrics.integrated_lufs),
        "true_peak_db": _finite_float(metrics.true_peak_db),
        "loudness_range_lu": _finite_float(metrics.loudness_range_lu),
        "threshold_lufs": _finite_float(metrics.threshold_lufs),
        "target_offset_lu": _finite_float(metrics.target_offset_lu),
    }
    missing = [key for key, value in values.items() if value is None]
    if missing:
        raise MasteringError(f"loudnorm measured values missing: {', '.join(missing)}")
    return {key: float(value) for key, value in values.items() if value is not None}


@dataclass(frozen=True)
class MediaProbe:
    ok: bool
    path: str
    error: str | None = None
    duration_sec: float | None = None
    has_video: bool = False
    has_audio: bool = False
    video_codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    frame_count: int | None = None
    audio_codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "path": self.path,
            "error": self.error,
            "duration_sec": self.duration_sec,
            "has_video": self.has_video,
            "has_audio": self.has_audio,
            "video_codec": self.video_codec,
            "width": self.width,
            "height": self.height,
            "fps": self.fps,
            "frame_count": self.frame_count,
            "audio_codec": self.audio_codec,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
        }


@dataclass(frozen=True)
class AudioMasteringResult:
    status: str
    path: str
    reason: str | None = None
    error: str | None = None
    target_lufs: float = -16.0
    true_peak_db: float = -1.0
    effective_true_peak_db: float | None = None
    tolerance_lu: float = 1.0
    before: LoudnessMetrics | None = None
    after: LoudnessMetrics | None = None
    loudnorm_input: LoudnessMetrics | None = None
    normalization_type: str | None = None
    normalization_requested: str | None = None
    final_lufs: float | None = None
    final_true_peak_db: float | None = None
    target_delta_lu: float | None = None
    target_locked: bool | None = None
    required_gain_db: float | None = None
    attempts: int = 0
    accepted_attempt: int | None = None
    candidate_fallback: bool = False
    upward_compression: Mapping[str, Any] | None = None
    attempt_history: tuple[Mapping[str, Any], ...] = ()
    method: str = "ebur128+loudnorm"
    duration_before_sec: float | None = None
    duration_after_sec: float | None = None
    frames_before: int | None = None
    frames_after: int | None = None
    sample_rate: int | None = None
    channels: int | None = None
    commands: tuple[tuple[str, ...], ...] = ()

    @property
    def normalized(self) -> bool:
        return self.status == "normalized"

    def to_dict(self) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "status": self.status,
            "method": self.method,
            "path": self.path,
            "target_lufs": self.target_lufs,
            "true_peak_db": self.true_peak_db,
            "effective_true_peak_db": self.effective_true_peak_db,
            "tolerance_lu": self.tolerance_lu,
            "attempts": self.attempts,
            "duration_before_sec": self.duration_before_sec,
            "duration_after_sec": self.duration_after_sec,
            "frames_before": self.frames_before,
            "frames_after": self.frames_after,
            "sample_rate": self.sample_rate,
            "channels": self.channels,
        }
        if self.reason is not None:
            doc["reason"] = self.reason
        if self.error is not None:
            doc["error"] = self.error
        if self.before is not None:
            doc["before"] = self.before.to_dict()
        if self.after is not None:
            doc["after"] = self.after.to_dict()
        if self.loudnorm_input is not None:
            doc["loudnorm_input"] = self.loudnorm_input.to_dict()
        if self.normalization_type is not None:
            doc["normalization_type"] = self.normalization_type
        if self.normalization_requested is not None:
            doc["normalization_requested"] = self.normalization_requested
        if self.final_lufs is not None:
            doc["final_lufs"] = self.final_lufs
        if self.final_true_peak_db is not None:
            doc["final_true_peak_db"] = self.final_true_peak_db
        if self.target_delta_lu is not None:
            doc["target_delta_lu"] = self.target_delta_lu
        if self.target_locked is not None:
            doc["target_locked"] = self.target_locked
        if self.required_gain_db is not None:
            doc["required_gain_db"] = self.required_gain_db
        if self.accepted_attempt is not None:
            doc["accepted_attempt"] = self.accepted_attempt
        if self.candidate_fallback:
            doc["candidate_fallback"] = True
        if self.upward_compression is not None:
            doc["upward_compression"] = dict(self.upward_compression)
        if self.attempt_history:
            doc["attempt_history"] = [dict(entry) for entry in self.attempt_history]
        if self.commands:
            doc["commands"] = [list(command) for command in self.commands]
        return doc


# ---------------------------------------------------------------------------
# Parsing / command builders
# ---------------------------------------------------------------------------


def parse_loudnorm_json(output: str) -> LoudnessMetrics | None:
    """Parse the last loudnorm JSON payload containing ``input_i``."""
    payload: dict[str, Any] | None = None
    for match in _LOUDNORM_JSON_RE.finditer(output or ""):
        candidate = match.group(0)
        if "input_i" not in candidate:
            continue
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict) and "input_i" in parsed:
            payload = parsed
    if payload is None:
        return None
    return LoudnessMetrics(
        integrated_lufs=_finite_float(payload.get("input_i")),
        true_peak_db=_finite_float(payload.get("input_tp")),
        loudness_range_lu=_finite_float(payload.get("input_lra")),
        threshold_lufs=_finite_float(payload.get("input_thresh")),
        target_offset_lu=_finite_float(payload.get("target_offset")),
        normalization_type=(
            payload.get("normalization_type")
            if isinstance(payload.get("normalization_type"), str)
            else None
        ),
        method="loudnorm",
    )


def parse_loudnorm_normalization_type(output: str) -> str | None:
    """Parse the actual pass-2 ``Normalization Type`` from loudnorm summary output."""
    match = _LOUDNORM_TYPE_RE.search(output or "")
    if not match:
        return None
    return match.group(1).strip().lower() or None


def parse_ebur128_summary(output: str) -> LoudnessMetrics | None:
    """Parse an ``ebur128=peak=true`` summary block."""
    text = output or ""
    summary = text.rsplit("Summary:", 1)[-1] if "Summary:" in text else text
    i_match = _EBU_I_RE.search(summary)
    lra_match = _EBU_LRA_RE.search(summary)
    tp_match = _EBU_TP_RE.search(summary)
    if not i_match and not tp_match:
        return None
    return LoudnessMetrics(
        integrated_lufs=_finite_float(i_match.group(1)) if i_match else None,
        true_peak_db=_finite_float(tp_match.group(1)) if tp_match else None,
        loudness_range_lu=_finite_float(lra_match.group(1)) if lra_match else None,
        method="ebur128",
    )


def build_loudnorm_measure_command(
    path: str | os.PathLike[str],
    settings: AudioMasteringSettings,
    *,
    ffmpeg: str = "ffmpeg",
    audio_stream: str = "0:a:0",
) -> list[str]:
    """Build the pass-1 analysis command (prints loudnorm JSON to stderr)."""
    filter_str = settings.audio_filter_chain(print_format="json")
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(path),
        "-map",
        audio_stream,
        "-vn",
        "-af",
        filter_str,
        "-f",
        "null",
        "-",
    ]


def build_ebur128_measure_command(
    path: str | os.PathLike[str],
    *,
    ffmpeg: str = "ffmpeg",
    audio_stream: str = "0:a:0",
) -> list[str]:
    """Build the verification command using ``ebur128=peak=true``."""
    return [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(path),
        "-map",
        audio_stream,
        "-vn",
        "-af",
        "ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]


def build_loudnorm_apply_command(
    input_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    settings: AudioMasteringSettings,
    measured: LoudnessMetrics | Mapping[str, Any] | None = None,
    *,
    sample_rate: int | None = None,
    duration_sec: float | None = None,
    has_video: bool = True,
    ffmpeg: str = "ffmpeg",
    output_format: str = "mp4",
    linear: bool = True,
) -> list[str]:
    """Build the pass-2 apply command (video copy + loudnorm audio encode)."""
    argv: list[str] = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(input_path),
    ]
    if has_video:
        argv.extend(["-map", "0:v:0"])
    argv.extend(["-map", "0:a:0"])
    if has_video:
        argv.extend(["-c:v", "copy"])
    argv.extend(
        [
            "-af",
            settings.audio_filter_chain(
                measured=measured if linear else None,
                print_format="summary",
                linear=linear,
            ),
            "-c:a",
            settings.audio_codec,
            "-b:a",
            settings.audio_bitrate,
        ]
    )
    if sample_rate is not None and int(sample_rate) > 0:
        argv.extend(["-ar", str(int(sample_rate))])
    argv.extend(["-map_metadata", "0"])
    # With ``use_metadata_tags`` ffmpeg otherwise writes copied brand tags as
    # duplicated freeform tags (``isom;isom``); clear them so the muxer emits
    # the canonical single values while custom tags survive.
    argv.extend(
        [
            "-metadata",
            "major_brand=",
            "-metadata",
            "minor_version=",
            "-metadata",
            "compatible_brands=",
        ]
    )
    if duration_sec is not None and math.isfinite(float(duration_sec)) and float(duration_sec) > 0:
        argv.extend(["-t", f"{float(duration_sec):.6f}"])
    if output_format:
        argv.extend(["-f", str(output_format)])
    if output_format in ("mp4", "mov"):
        argv.extend(["-movflags", "+faststart+use_metadata_tags"])
    argv.append(str(output_path))
    return argv


# ---------------------------------------------------------------------------
# Binary discovery / subprocess helpers
# ---------------------------------------------------------------------------


def resolve_binary(
    name: str,
    *,
    explicit: str | None = None,
    data_root: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve ffmpeg/ffprobe: explicit → TELA_* env → data_root tools → PATH."""
    environ = os.environ if env is None else env
    candidates: list[str] = []
    if explicit:
        candidates.append(str(explicit))
    env_name = "TELA_FFMPEG" if name == "ffmpeg" else "TELA_FFPROBE"
    raw = environ.get(env_name)
    if raw and raw.strip():
        candidates.append(raw.strip().strip('"').strip("'"))
    if data_root is not None:
        tools = Path(data_root) / "tools" / "ffmpeg" / "bin"
        suffixes = (".exe", "") if os.name == "nt" else ("", ".exe")
        for suffix in suffixes:
            candidates.append(str(tools / f"{name}{suffix}"))
        if os.name == "nt":
            legacy_root = Path(os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio")))
            legacy = legacy_root / "tools" / "ffmpeg" / "bin"
            for suffix in suffixes:
                candidates.append(str(legacy / f"{name}{suffix}"))
    candidates.append(name)
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        try:
            if path.is_file():
                return str(path)
        except OSError:
            pass
        which = shutil.which(candidate)
        if which:
            return which
    return None


@dataclass(frozen=True)
class _ProcResult:
    ok: bool
    returncode: int | None
    stdout: str
    stderr: str
    error: str | None = None
    cancelled: bool = False


def _child_env(data_root: str | os.PathLike[str] | None) -> dict[str, str]:
    if data_root is not None:
        try:
            from ..core.guards import build_env

            return build_env(data_root)
        except Exception:
            pass
    return dict(os.environ)


_CANCEL_POLL_INTERVAL = 0.05


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    """Stop a child promptly: SIGTERM/terminate, then kill after a short grace."""
    try:
        if proc.poll() is None:
            proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=0.5)
        return
    except subprocess.TimeoutExpired:
        pass
    except OSError:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except (subprocess.TimeoutExpired, OSError):
        pass


def _run(
    argv: Sequence[str],
    *,
    timeout: float,
    env: Mapping[str, str],
    cwd: str | None = None,
    cancel_requested: Callable[[], bool] | None = None,
) -> _ProcResult:
    command = [str(part) for part in argv]
    started = time.monotonic()
    deadline = started + float(timeout)
    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf8",
            errors="replace",
            env=dict(env),
            cwd=cwd,
        )
    except FileNotFoundError as exc:
        return _ProcResult(False, None, "", "", f"executable not found: {exc}")
    except OSError as exc:
        return _ProcResult(False, None, "", "", f"failed to run: {exc}")
    stdout = ""
    stderr = ""
    timed_out = False
    cancelled = False
    try:
        while True:
            if cancel_requested is not None:
                try:
                    if cancel_requested():
                        cancelled = True
                        _terminate_process(proc)
                        break
                except Exception:
                    pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _terminate_process(proc)
                break
            try:
                stdout, stderr = proc.communicate(timeout=min(_CANCEL_POLL_INTERVAL, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
        if cancelled or timed_out:
            try:
                stdout, stderr = proc.communicate(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    stdout, stderr = proc.communicate(timeout=2.0)
                except subprocess.TimeoutExpired:
                    stdout, stderr = "", ""
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
            except (subprocess.TimeoutExpired, OSError):
                pass
    stdout = stdout or ""
    stderr = stderr or ""
    if cancelled:
        return _ProcResult(
            False,
            proc.returncode,
            stdout,
            stderr,
            "cancelled while running command",
            cancelled=True,
        )
    if timed_out:
        return _ProcResult(False, None, stdout, stderr, f"timed out after {timeout}s")
    if proc.returncode != 0:
        tail = (stderr or stdout).strip()[-600:]
        return _ProcResult(False, proc.returncode, stdout, stderr, f"exited {proc.returncode}: {tail}")
    return _ProcResult(True, proc.returncode, stdout, stderr, None)


def _probe_media(
    ffprobe: str,
    path: Path,
    *,
    timeout: float,
    env: Mapping[str, str],
    cancel_requested: Callable[[], bool] | None = None,
) -> MediaProbe:
    argv = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    if cancel_requested is None:
        result = _run(argv, timeout=timeout, env=env, cwd=str(path.parent))
    else:
        result = _run(
            argv,
            timeout=timeout,
            env=env,
            cwd=str(path.parent),
            cancel_requested=cancel_requested,
        )
    if not result.ok:
        return MediaProbe(ok=False, path=str(path), error=result.error or "ffprobe failed")
    try:
        data = json.loads(result.stdout or "{}")
    except ValueError:
        return MediaProbe(ok=False, path=str(path), error="ffprobe output is not JSON")
    if not isinstance(data, dict):
        return MediaProbe(ok=False, path=str(path), error="ffprobe output is not an object")
    streams = data.get("streams") if isinstance(data.get("streams"), list) else []
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
    video_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), None
    )
    audio_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), None
    )
    duration = _finite_float(fmt.get("duration"))
    if duration is None:
        for stream in (video_stream, audio_stream):
            if isinstance(stream, dict):
                candidate = _finite_float(stream.get("duration"))
                if candidate is not None:
                    duration = candidate
                    break
    fps = None
    frame_count = None
    width = height = None
    video_codec = None
    if isinstance(video_stream, dict):
        video_codec = video_stream.get("codec_name") if isinstance(video_stream.get("codec_name"), str) else None
        width = _finite_int(video_stream.get("width"))
        height = _finite_int(video_stream.get("height"))
        fps = _fraction(video_stream.get("avg_frame_rate")) or _fraction(video_stream.get("r_frame_rate"))
        frame_count = _finite_int(video_stream.get("nb_frames"))
    audio_codec = None
    sample_rate = None
    channels = None
    if isinstance(audio_stream, dict):
        audio_codec = audio_stream.get("codec_name") if isinstance(audio_stream.get("codec_name"), str) else None
        sample_rate = _finite_int(audio_stream.get("sample_rate"))
        channels = _finite_int(audio_stream.get("channels"))
    return MediaProbe(
        ok=True,
        path=str(path),
        duration_sec=duration,
        has_video=isinstance(video_stream, dict),
        has_audio=isinstance(audio_stream, dict),
        video_codec=video_codec,
        width=width,
        height=height,
        fps=round(fps, 6) if fps is not None else None,
        frame_count=frame_count,
        audio_codec=audio_codec,
        sample_rate=sample_rate,
        channels=channels,
    )


def probe_media(
    path: str | os.PathLike[str],
    *,
    ffprobe: str | None = None,
    data_root: str | os.PathLike[str] | None = None,
    timeout_sec: float = 30.0,
) -> MediaProbe:
    """Probe a media file with ffprobe (returns ``ok=False`` on failure)."""
    raw = str(path)
    target = Path(raw)
    if not target.is_file():
        return MediaProbe(ok=False, path=raw, error="file not found")
    if timeout_sec <= 0:
        return MediaProbe(ok=False, path=raw, error="timeout_sec must be > 0")
    binary = resolve_binary("ffprobe", explicit=ffprobe, data_root=data_root)
    if binary is None:
        return MediaProbe(ok=False, path=raw, error="ffprobe unavailable")
    env = _child_env(data_root)
    return _probe_media(binary, target, timeout=timeout_sec, env=env)


# ---------------------------------------------------------------------------
# Mastering pipeline
# ---------------------------------------------------------------------------


def _looks_like_iso_bmff(path: Path) -> bool:
    try:
        with open(path, "rb") as handle:
            head = handle.read(64)
    except OSError:
        return False
    if len(head) < 8:
        return False
    return any(token in head for token in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip"))


def _is_allowed_path(path: Path, allowed_roots: Sequence[str | os.PathLike[str]] | None) -> bool:
    if allowed_roots is None:
        return True
    try:
        resolved = path.resolve()
        roots = [Path(root).expanduser().resolve() for root in allowed_roots]
    except OSError:
        return False
    return any(resolved == root or resolved.is_relative_to(root) for root in roots)


def _compliant(metrics: LoudnessMetrics | None, settings: AudioMasteringSettings) -> bool:
    if metrics is None:
        return False
    lufs = _finite_float(metrics.integrated_lufs)
    peak = _finite_float(metrics.true_peak_db)
    if lufs is None or peak is None:
        return False
    return (
        abs(lufs - settings.target_lufs) <= settings.tolerance_lu + 1e-6
        and peak <= settings.true_peak_db + 1e-6
    )


def _measure_ebur128(
    ffmpeg: str,
    path: Path,
    *,
    settings: AudioMasteringSettings,
    env: Mapping[str, str],
    timeout_sec: float | None = None,
    cancel_requested: Callable[[], bool] | None = None,
) -> tuple[LoudnessMetrics | None, str | None, list[str]]:
    command = build_ebur128_measure_command(path, ffmpeg=ffmpeg)
    timeout = settings.timeout_sec if timeout_sec is None else max(0.001, float(timeout_sec))
    if cancel_requested is None:
        result = _run(command, timeout=timeout, env=env, cwd=str(path.parent))
    else:
        result = _run(
            command,
            timeout=timeout,
            env=env,
            cwd=str(path.parent),
            cancel_requested=cancel_requested,
        )
    if not result.ok:
        return None, result.error or "ebur128 measurement failed", command
    metrics = parse_ebur128_summary(result.stderr)
    if metrics is None or metrics.integrated_lufs is None:
        return None, "ebur128 summary was not parseable", command
    return metrics, None, command


def _verify_output(
    before: MediaProbe,
    after: MediaProbe,
    settings: AudioMasteringSettings,
) -> str | None:
    if not after.ok:
        return f"output probe failed: {after.error or 'unknown error'}"
    if not after.has_audio:
        return "output has no audio stream"
    if before.has_video and not after.has_video:
        return "output video stream missing"
    if before.duration_sec is not None and after.duration_sec is not None:
        if abs(after.duration_sec - before.duration_sec) > settings.duration_tolerance_sec + 1e-6:
            return (
                f"duration changed from {before.duration_sec:.3f}s to "
                f"{after.duration_sec:.3f}s"
            )
    if (
        before.frame_count is not None
        and after.frame_count is not None
        and before.frame_count != after.frame_count
    ):
        return f"frame count changed from {before.frame_count} to {after.frame_count}"
    if before.video_codec and after.video_codec and before.video_codec != after.video_codec:
        return f"video codec changed from {before.video_codec} to {after.video_codec}"
    return None


def _base_result(settings: AudioMasteringSettings, path: str) -> AudioMasteringResult:
    return AudioMasteringResult(
        status="skipped",
        path=path,
        target_lufs=settings.target_lufs,
        true_peak_db=settings.true_peak_db,
        effective_true_peak_db=settings.effective_true_peak_db,
        tolerance_lu=settings.tolerance_lu,
        upward_compression=settings.upward_compression_info(),
    )


def master_media_loudness(
    path: str | os.PathLike[str],
    *,
    settings: AudioMasteringSettings | None = None,
    allowed_roots: Sequence[str | os.PathLike[str]] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
) -> AudioMasteringResult:
    """Master the audio track of an exported MP4 to the project loudness target.

    The file is only replaced when the processed output passes duration /
    frame-count verification and hits the configured loudness / true-peak
    targets.  Otherwise the original file is left byte-for-byte untouched and a
    structured result explains why.
    """
    def is_cancelled() -> bool:
        if cancel_requested is None:
            return False
        try:
            return bool(cancel_requested())
        except Exception:
            return False

    resolved_settings = settings or AudioMasteringSettings.from_env()
    if not isinstance(resolved_settings, AudioMasteringSettings):
        raise MasteringError("settings must be AudioMasteringSettings")
    raw_path = str(path)
    base = _base_result(resolved_settings, raw_path)
    if not resolved_settings.enabled:
        return replace(base, reason="disabled")
    if is_cancelled():
        return replace(base, reason="cancelled", error="cancelled before mastering started")
    target = Path(raw_path)
    if not target.is_file():
        return replace(base, reason="file_not_found", error="file not found")
    if allowed_roots is not None and not _is_allowed_path(target, allowed_roots):
        return replace(base, reason="path_outside_allowed_roots", error="path is outside allowed roots")
    if not _looks_like_iso_bmff(target):
        return replace(base, reason="invalid_media", error="file is not a readable MP4/MOV")

    data_root = resolved_settings.data_root
    ffmpeg_bin = resolve_binary("ffmpeg", explicit=resolved_settings.ffmpeg, data_root=data_root)
    ffprobe_bin = resolve_binary("ffprobe", explicit=resolved_settings.ffprobe, data_root=data_root)
    if ffmpeg_bin is None or ffprobe_bin is None:
        return replace(
            base,
            status="error",
            reason="ffmpeg_unavailable",
            error="ffmpeg/ffprobe not found",
        )
    env = _child_env(data_root)
    deadline = time.monotonic() + float(resolved_settings.total_timeout_sec)

    def bounded_timeout() -> float | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        return min(float(resolved_settings.timeout_sec), remaining)

    commands: list[tuple[str, ...]] = []
    run_cancel = is_cancelled if cancel_requested is not None else None

    def run_command(
        argv: Sequence[str], *, timeout: float, cwd: str | None
    ) -> _ProcResult:
        if run_cancel is None:
            return _run(argv, timeout=timeout, env=env, cwd=cwd)
        return _run(
            argv, timeout=timeout, env=env, cwd=cwd, cancel_requested=run_cancel
        )

    def probe_child(path: Path, *, timeout: float) -> MediaProbe:
        if run_cancel is None:
            return _probe_media(ffprobe_bin, path, timeout=timeout, env=env)
        return _probe_media(
            ffprobe_bin, path, timeout=timeout, env=env, cancel_requested=run_cancel
        )

    def measure_ebur(
        path: Path, *, timeout: float
    ) -> tuple[LoudnessMetrics | None, str | None, list[str]]:
        if run_cancel is None:
            return _measure_ebur128(
                ffmpeg_bin,
                path,
                settings=resolved_settings,
                env=env,
                timeout_sec=timeout,
            )
        return _measure_ebur128(
            ffmpeg_bin,
            path,
            settings=resolved_settings,
            env=env,
            timeout_sec=timeout,
            cancel_requested=run_cancel,
        )

    def cancelled_result(
        *,
        after: LoudnessMetrics | None = None,
        attempts: int = 0,
        message: str = "cancelled during mastering",
    ) -> AudioMasteringResult:
        return replace(
            base,
            reason="cancelled",
            after=after,
            attempts=attempts,
            commands=tuple(commands),
            error=message,
        )

    total_timeout_error = (
        f"mastering exceeded total_timeout_sec {resolved_settings.total_timeout_sec:.1f}s"
    )
    timeout = bounded_timeout()
    if timeout is None:
        return replace(
            base,
            status="error",
            reason="mastering_timeout",
            error=total_timeout_error,
        )
    before_probe = probe_child(target, timeout=timeout)
    if is_cancelled():
        return cancelled_result(message="cancelled during pre-master probe")
    if not before_probe.ok:
        return replace(
            base,
            status="error",
            reason="invalid_media",
            error=before_probe.error or "probe failed",
            duration_before_sec=before_probe.duration_sec,
            frames_before=before_probe.frame_count,
        )
    base = replace(
        base,
        duration_before_sec=before_probe.duration_sec,
        frames_before=before_probe.frame_count,
        sample_rate=before_probe.sample_rate,
        channels=before_probe.channels,
    )
    if not before_probe.has_audio:
        return replace(base, reason="no_audio")
    duration = before_probe.duration_sec
    if duration is None or duration <= 0:
        return replace(base, reason="unknown_duration")
    if duration < resolved_settings.min_duration_sec:
        return replace(
            base,
            reason="too_short",
            error=(
                f"duration {duration:.3f}s is below min_duration_sec "
                f"{resolved_settings.min_duration_sec:.3f}s"
            ),
        )

    # Measure the original with ebur128 first: this is the exact measurement
    # method used by QA L1 and by our own post-master verification, so the
    # "already compliant" and "near silence" decisions use the same dialect.
    if is_cancelled():
        return replace(base, reason="cancelled", error="cancelled before analysis")
    timeout = bounded_timeout()
    if timeout is None:
        return replace(
            base,
            status="error",
            reason="mastering_timeout",
            error=total_timeout_error,
        )
    before_metrics, ebur_error, ebur_command = measure_ebur(target, timeout=timeout)
    commands.append(tuple(ebur_command))
    if before_metrics is None:
        if is_cancelled():
            return cancelled_result(message="cancelled during input analysis")
        return replace(
            base,
            status="error",
            reason="measure_failed",
            error=ebur_error or "ebur128 analysis failed",
            commands=tuple(commands),
        )
    before_lufs = _finite_float(before_metrics.integrated_lufs)
    required_gain = (
        resolved_settings.target_lufs - before_lufs if before_lufs is not None else None
    )
    base = replace(
        base,
        before=before_metrics,
        required_gain_db=required_gain,
    )
    if before_lufs is None:
        if (
            before_metrics.true_peak_db is None
            or before_metrics.true_peak_db <= resolved_settings.near_silence_lufs
        ):
            return replace(
                base,
                reason="near_silence",
                after=before_metrics,
                commands=tuple(commands),
                error=(
                    "input loudness is below the R128 absolute gate / at or below "
                    f"near-silence threshold {resolved_settings.near_silence_lufs:.1f} LUFS"
                ),
            )
        return replace(
            base,
            status="error",
            reason="unmeasurable",
            error="ebur128 analysis produced no integrated loudness",
            after=before_metrics,
            commands=tuple(commands),
        )
    if before_lufs <= resolved_settings.near_silence_lufs:
        return replace(
            base,
            reason="near_silence",
            after=before_metrics,
            commands=tuple(commands),
            error=(
                f"input loudness {before_lufs:.1f} LUFS is at/below "
                f"near-silence threshold {resolved_settings.near_silence_lufs:.1f} LUFS"
            ),
        )
    # An already-compliant input normally needs no work.  With the
    # anti-silence pre-stage requested the clip still has to be processed: the
    # point of that pass is the noise floor, not the integrated loudness.
    if _compliant(before_metrics, resolved_settings) and not resolved_settings.upward_compression:
        return replace(
            base,
            reason="already_compliant",
            after=before_metrics,
            commands=tuple(commands),
        )
    if required_gain is not None and required_gain > resolved_settings.max_gain_db + 1e-6:
        return replace(
            base,
            reason="gain_limit_exceeded",
            after=before_metrics,
            commands=tuple(commands),
            error=(
                f"required gain {required_gain:.1f} dB exceeds max_gain_db "
                f"{resolved_settings.max_gain_db:.1f} dB (input {before_lufs:.1f} LUFS)"
            ),
        )

    # Pass 1: loudnorm analysis supplies the measured_* values for pass 2 only.
    if is_cancelled():
        return replace(base, reason="cancelled", error="cancelled before loudnorm analysis")
    timeout = bounded_timeout()
    if timeout is None:
        return replace(
            base,
            status="error",
            reason="mastering_timeout",
            error=total_timeout_error,
            commands=tuple(commands),
        )
    measure_command = build_loudnorm_measure_command(target, resolved_settings, ffmpeg=ffmpeg_bin)
    measure_run = run_command(measure_command, timeout=timeout, cwd=str(target.parent))
    commands.append(tuple(measure_command))
    if not measure_run.ok:
        if measure_run.cancelled or is_cancelled():
            return cancelled_result(message="cancelled during loudnorm analysis")
        return replace(
            base,
            status="error",
            reason="measure_failed",
            error=measure_run.error or "loudnorm analysis failed",
            commands=tuple(commands),
        )
    loudnorm_metrics = parse_loudnorm_json(measure_run.stderr)
    if loudnorm_metrics is None:
        return replace(
            base,
            status="error",
            reason="unmeasurable",
            error="loudnorm analysis produced no integrated loudness",
            commands=tuple(commands),
        )
    loudnorm_input = replace(loudnorm_metrics, normalization_type=None)
    base = replace(base, loudnorm_input=loudnorm_input)
    if loudnorm_metrics.integrated_lufs is None:
        return replace(
            base,
            status="error",
            reason="unmeasurable",
            error="loudnorm analysis produced no integrated loudness",
            commands=tuple(commands),
        )
    if loudnorm_metrics.true_peak_db is None or loudnorm_metrics.loudness_range_lu is None:
        return replace(
            base,
            status="error",
            reason="unmeasurable",
            error="loudnorm analysis missing true peak or LRA",
            commands=tuple(commands),
        )
    try:
        _loudnorm_measured_values(loudnorm_metrics)
    except MasteringError as exc:
        return replace(
            base,
            status="error",
            reason="unmeasurable",
            error=str(exc),
            commands=tuple(commands),
        )

    lock_lu = min(
        float(resolved_settings.target_lock_lu),
        float(resolved_settings.tolerance_lu),
    )
    if resolved_settings.dynamic_fallback and resolved_settings.max_attempts >= 3:
        planned_modes = ["linear"] * (resolved_settings.max_attempts - 1) + ["dynamic"]
    else:
        planned_modes = ["linear"] * resolved_settings.max_attempts
    force_dynamic = False
    attempt_settings = resolved_settings
    last_after: LoudnessMetrics | None = None
    last_after_probe: MediaProbe | None = None
    last_normalization_type: str | None = None
    last_requested_type: str | None = None
    attempt_history: list[dict[str, Any]] = []
    candidate: dict[str, Any] | None = None
    candidate_path: Path | None = None
    attempts = 0
    temp_path: Path | None = None

    def adopt_candidate(*, attempts_run: int) -> AudioMasteringResult | None:
        """Adopt the closest compliant intermediate result after later passes failed."""
        nonlocal candidate, candidate_path
        if candidate is None or candidate_path is None or is_cancelled():
            return None
        if not candidate_path.is_file():
            candidate = None
            candidate_path = None
            return None
        os.replace(candidate_path, target)
        candidate_path = None
        history = [dict(entry) for entry in attempt_history]
        index = int(candidate["history_index"])
        if 0 <= index < len(history):
            history[index]["accepted"] = True
            history[index]["adopted_after_retries"] = True
        adopted = candidate
        candidate = None
        adopted_probe = adopted["after_probe"]
        return replace(
            base,
            status="normalized",
            after=adopted["after"],
            normalization_type=adopted["normalization_type"],
            normalization_requested=adopted["requested_mode"],
            final_lufs=adopted["lufs"],
            final_true_peak_db=adopted["peak"],
            target_delta_lu=adopted["delta_lu"],
            target_locked=adopted["target_locked"],
            attempts=attempts_run,
            accepted_attempt=adopted["attempt"],
            candidate_fallback=True,
            attempt_history=tuple(history),
            duration_after_sec=adopted_probe.duration_sec,
            frames_after=adopted_probe.frame_count,
            sample_rate=adopted_probe.sample_rate or before_probe.sample_rate,
            channels=adopted_probe.channels or before_probe.channels,
            commands=tuple(commands),
        )

    try:
        for attempt in range(1, resolved_settings.max_attempts + 1):
            attempts = attempt
            if is_cancelled():
                return replace(
                    base,
                    reason="cancelled",
                    after=last_after or before_metrics,
                    attempts=attempts - 1,
                    commands=tuple(commands),
                    error="cancelled during mastering",
                )
            timeout = bounded_timeout()
            if timeout is None:
                if is_cancelled():
                    return cancelled_result(
                        after=last_after or before_metrics,
                        attempts=max(attempts - 1, 0),
                    )
                adopted = adopt_candidate(attempts_run=max(attempts - 1, 0))
                if adopted is not None:
                    return adopted
                return replace(
                    base,
                    status="error",
                    reason="mastering_timeout",
                    error=total_timeout_error,
                    after=last_after,
                    attempts=attempts - 1,
                    commands=tuple(commands),
                )
            suffix = target.suffix or ".mp4"
            temp_path = target.with_name(
                f".{target.stem}.master-{uuid.uuid4().hex[:10]}{suffix}"
            )
            if temp_path.exists():
                temp_path.unlink()
            requested_mode = (
                "dynamic" if force_dynamic else planned_modes[attempt - 1]
            )
            linear_pass = requested_mode == "linear"
            last_requested_type = requested_mode
            apply_command = build_loudnorm_apply_command(
                target,
                temp_path,
                attempt_settings,
                loudnorm_metrics if linear_pass else None,
                sample_rate=before_probe.sample_rate or 48000,
                duration_sec=duration,
                has_video=before_probe.has_video,
                ffmpeg=ffmpeg_bin,
                output_format="mp4",
                linear=linear_pass,
            )
            commands.append(tuple(apply_command))
            apply_run = run_command(apply_command, timeout=timeout, cwd=str(target.parent))
            if not apply_run.ok:
                if apply_run.cancelled or is_cancelled():
                    return cancelled_result(
                        after=last_after or before_metrics,
                        attempts=attempts,
                    )
                adopted = adopt_candidate(attempts_run=attempts)
                if adopted is not None:
                    return adopted
                return replace(
                    base,
                    status="error",
                    reason="ffmpeg_failed",
                    error=apply_run.error or "loudnorm apply failed",
                    attempts=attempts,
                    commands=tuple(commands),
                )
            last_normalization_type = parse_loudnorm_normalization_type(apply_run.stderr)
            if is_cancelled():
                return replace(
                    base,
                    reason="cancelled",
                    after=last_after or before_metrics,
                    attempts=attempts,
                    commands=tuple(commands),
                    error="cancelled during mastering",
                )
            timeout = bounded_timeout()
            if timeout is None:
                if is_cancelled():
                    return cancelled_result(
                        after=last_after or before_metrics,
                        attempts=attempts,
                    )
                adopted = adopt_candidate(attempts_run=attempts)
                if adopted is not None:
                    return adopted
                return replace(
                    base,
                    status="error",
                    reason="mastering_timeout",
                    error=total_timeout_error,
                    after=last_after,
                    attempts=attempts,
                    commands=tuple(commands),
                )
            after_probe = probe_child(temp_path, timeout=timeout)
            if is_cancelled():
                return cancelled_result(
                    after=last_after or before_metrics,
                    attempts=attempts,
                )
            verify_error = _verify_output(before_probe, after_probe, resolved_settings)
            if verify_error is not None:
                adopted = adopt_candidate(attempts_run=attempts)
                if adopted is not None:
                    return adopted
                return replace(
                    base,
                    status="error",
                    reason="verification_failed",
                    error=verify_error,
                    attempts=attempts,
                    commands=tuple(commands),
                    duration_after_sec=after_probe.duration_sec,
                    frames_after=after_probe.frame_count,
                )
            timeout = bounded_timeout()
            if timeout is None:
                if is_cancelled():
                    return cancelled_result(
                        after=last_after or before_metrics,
                        attempts=attempts,
                    )
                adopted = adopt_candidate(attempts_run=attempts)
                if adopted is not None:
                    return adopted
                return replace(
                    base,
                    status="error",
                    reason="mastering_timeout",
                    error=total_timeout_error,
                    after=last_after,
                    attempts=attempts,
                    commands=tuple(commands),
                )
            after_metrics, measure_error, verify_command = measure_ebur(
                temp_path, timeout=timeout
            )
            commands.append(tuple(verify_command))
            if after_metrics is None:
                if is_cancelled():
                    return cancelled_result(
                        after=last_after or before_metrics,
                        attempts=attempts,
                    )
                adopted = adopt_candidate(attempts_run=attempts)
                if adopted is not None:
                    return adopted
                return replace(
                    base,
                    status="error",
                    reason="verification_measure_failed",
                    error=measure_error or "output loudness measurement failed",
                    attempts=attempts,
                    commands=tuple(commands),
                )
            after_typed = (
                replace(after_metrics, normalization_type=last_normalization_type)
                if last_normalization_type
                else after_metrics
            )
            last_after = after_typed
            last_after_probe = after_probe
            after_lufs = _finite_float(after_metrics.integrated_lufs)
            after_peak = _finite_float(after_metrics.true_peak_db)
            delta_lu = (
                resolved_settings.target_lufs - after_lufs
                if after_lufs is not None
                else None
            )
            compliant = _compliant(after_metrics, resolved_settings)
            duration_ok = (
                after_probe.duration_sec is not None
                and abs(after_probe.duration_sec - duration)
                <= resolved_settings.duration_tolerance_sec + 1e-6
            )
            target_locked = bool(
                after_lufs is not None
                and abs(after_lufs - resolved_settings.target_lufs) <= lock_lu + 1e-6
                and after_peak is not None
                and after_peak <= resolved_settings.true_peak_db + 1e-6
            )
            accept = bool(
                compliant
                and duration_ok
                and (target_locked or attempt >= resolved_settings.max_attempts)
            )
            candidate_eligible = bool(compliant and duration_ok)
            history_index = len(attempt_history)
            attempt_history.append(
                {
                    "attempt": attempt,
                    "requested_normalization_type": requested_mode,
                    "normalization_type": last_normalization_type,
                    "target_lufs": attempt_settings.target_lufs,
                    "true_peak_margin_db": attempt_settings.true_peak_margin_db,
                    "integrated_lufs": after_lufs,
                    "true_peak_db": after_peak,
                    "loudness_range_lu": _finite_float(after_metrics.loudness_range_lu),
                    "delta_lu": round(delta_lu, 4) if delta_lu is not None else None,
                    "within_tolerance": compliant,
                    "duration_ok": duration_ok,
                    "target_locked": target_locked,
                    "accepted": accept,
                }
            )
            if accept:
                if is_cancelled():
                    return replace(
                        base,
                        reason="cancelled",
                        after=last_after,
                        attempts=attempts,
                        commands=tuple(commands),
                        error="cancelled before replacing output",
                    )
                os.replace(temp_path, target)
                temp_path = None
                return replace(
                    base,
                    status="normalized",
                    after=after_typed,
                    normalization_type=last_normalization_type,
                    normalization_requested=requested_mode,
                    final_lufs=after_lufs,
                    final_true_peak_db=after_peak,
                    target_delta_lu=round(delta_lu, 4) if delta_lu is not None else None,
                    target_locked=target_locked,
                    attempts=attempts,
                    accepted_attempt=attempt,
                    candidate_fallback=False,
                    attempt_history=tuple(attempt_history),
                    duration_after_sec=after_probe.duration_sec,
                    frames_after=after_probe.frame_count,
                    sample_rate=after_probe.sample_rate or before_probe.sample_rate,
                    channels=after_probe.channels or before_probe.channels,
                    commands=tuple(commands),
                )
            if candidate_eligible:
                distance = abs(delta_lu) if delta_lu is not None else float("inf")
                if candidate is None or distance < float(candidate["distance"]) - 1e-9:
                    if candidate_path is not None and candidate_path != temp_path:
                        try:
                            candidate_path.unlink()
                        except OSError:
                            pass
                    candidate = {
                        "attempt": attempt,
                        "history_index": history_index,
                        "after": after_typed,
                        "after_probe": after_probe,
                        "normalization_type": last_normalization_type,
                        "requested_mode": requested_mode,
                        "lufs": after_lufs,
                        "peak": after_peak,
                        "delta_lu": round(delta_lu, 4) if delta_lu is not None else None,
                        "target_locked": target_locked,
                        "distance": distance,
                    }
                    candidate_path = temp_path
                    temp_path = None
                else:
                    if temp_path.exists():
                        temp_path.unlink()
                    temp_path = None
            else:
                if temp_path.exists():
                    temp_path.unlink()
                temp_path = None
            if attempt >= resolved_settings.max_attempts:
                break
            # Closed-loop correction: when the result is within tolerance but
            # more than target_lock_lu from the target (the reported linear
            # loudnorm undershoot), retry with the target shifted by the
            # measured delta; the final attempt falls back to dynamic from the
            # project target without carrying linear target shifts.
            next_mode = (
                planned_modes[attempt]
                if attempt < len(planned_modes)
                else requested_mode
            )
            if force_dynamic:
                next_mode = "dynamic"
            if last_normalization_type == "dynamic" and requested_mode == "linear":
                # loudnorm declined the linear pass on its own: keep dynamic
                # for the correction instead of asking for linear again.
                next_mode = "dynamic"
                force_dynamic = True
            next_settings = attempt_settings
            if next_mode == "dynamic" and last_normalization_type != "dynamic":
                next_settings = replace(
                    next_settings, target_lufs=resolved_settings.target_lufs
                )
            elif delta_lu is not None and abs(delta_lu) > 0.05:
                new_target = max(-70.0, min(-5.0, attempt_settings.target_lufs + delta_lu))
                if abs(new_target - attempt_settings.target_lufs) > 1e-6:
                    next_settings = replace(next_settings, target_lufs=new_target)
            if after_peak is not None and after_peak > resolved_settings.true_peak_db + 1e-6:
                excess = after_peak - resolved_settings.true_peak_db
                new_margin = min(10.0, attempt_settings.true_peak_margin_db + excess + 0.2)
                next_settings = replace(next_settings, true_peak_margin_db=new_margin)
            if next_settings == attempt_settings and next_mode == requested_mode:
                break
            attempt_settings = next_settings
        if is_cancelled():
            return cancelled_result(
                after=last_after or before_metrics,
                attempts=attempts,
            )
        adopted = adopt_candidate(attempts_run=attempts)
        if adopted is not None:
            return adopted
        last_lufs = _finite_float(last_after.integrated_lufs) if last_after else None
        last_peak = _finite_float(last_after.true_peak_db) if last_after else None
        final_delta = (
            resolved_settings.target_lufs - last_lufs if last_lufs is not None else None
        )
        final_locked = bool(
            last_lufs is not None
            and abs(last_lufs - resolved_settings.target_lufs) <= lock_lu + 1e-6
            and last_peak is not None
            and last_peak <= resolved_settings.true_peak_db + 1e-6
        )
        return replace(
            base,
            status="error",
            reason="loudness_target_not_met",
            error=(
                "output did not satisfy "
                f"{resolved_settings.target_lufs:.1f}±{resolved_settings.tolerance_lu:.1f} LUFS / "
                f"≤ {resolved_settings.true_peak_db:.1f} dBTP after {attempts} attempt(s)"
            ),
            after=last_after,
            normalization_type=last_normalization_type,
            normalization_requested=last_requested_type,
            final_lufs=last_lufs,
            final_true_peak_db=last_peak,
            target_delta_lu=round(final_delta, 4) if final_delta is not None else None,
            target_locked=final_locked,
            attempts=attempts,
            attempt_history=tuple(attempt_history),
            duration_after_sec=last_after_probe.duration_sec if last_after_probe else None,
            frames_after=last_after_probe.frame_count if last_after_probe else None,
            commands=tuple(commands),
        )
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass
        if candidate_path is not None:
            try:
                candidate_path.unlink()
            except OSError:
                pass
