"""Expected-spec schema, check results and shared timecode helpers."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import config


class QAStatus(str, Enum):
    PASS = config.STATUS_PASS
    FAIL = config.STATUS_FAIL
    WARN = config.STATUS_WARN
    SKIP = config.STATUS_SKIP


class QAError(RuntimeError):
    """User-facing QA error (bad input, missing tool, malformed spec)."""


def format_timecode(seconds: float | None) -> str | None:
    """Format seconds as ``HH:MM:SS.mmm``; ``None`` passes through."""

    if seconds is None:
        return None
    value = max(0.0, float(seconds))
    total_ms = round(value * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _validated_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"{name} must be finite")
    return number


class Thresholds(BaseModel):
    """All configurable acceptance thresholds (defaults from ``config.py``)."""

    model_config = ConfigDict(extra="forbid")

    duration_tolerance_sec: float = Field(default=config.DEFAULT_THRESHOLDS["duration_tolerance_sec"], ge=0)
    frame_count_tolerance: int = Field(default=config.DEFAULT_THRESHOLDS["frame_count_tolerance"], ge=0)
    fps_tolerance: float = Field(default=config.DEFAULT_THRESHOLDS["fps_tolerance"], ge=0)
    frame_timing_gap_ratio: float = Field(default=config.DEFAULT_THRESHOLDS["frame_timing_gap_ratio"], gt=1)
    max_frame_timing_anomalies: int = Field(default=config.DEFAULT_THRESHOLDS["max_frame_timing_anomalies"], ge=0)
    cut_tolerance_frames: float = Field(default=config.DEFAULT_THRESHOLDS["cut_tolerance_frames"], ge=0)
    cut_tolerance_sec: float | None = Field(default=config.DEFAULT_THRESHOLDS["cut_tolerance_sec"], ge=0)
    scdet_threshold: float = Field(default=config.DEFAULT_THRESHOLDS["scdet_threshold"], gt=0)
    scdet_low_threshold: float = Field(default=config.DEFAULT_THRESHOLDS["scdet_low_threshold"], gt=0)
    cut_confirm_ssim_drop: float = Field(
        default=config.DEFAULT_THRESHOLDS["cut_confirm_ssim_drop"], ge=0, le=1
    )
    cut_confirm_frame_diff: float = Field(
        default=config.DEFAULT_THRESHOLDS["cut_confirm_frame_diff"], ge=0, le=1
    )
    cut_confirm_local_ratio: float = Field(
        default=config.DEFAULT_THRESHOLDS["cut_confirm_local_ratio"], gt=0
    )
    scenedetect_threshold: float = Field(default=config.DEFAULT_THRESHOLDS["scenedetect_threshold"], gt=0)
    frame_diff_threshold: float = Field(default=config.DEFAULT_THRESHOLDS["frame_diff_threshold"], gt=0, le=1)
    frame_diff_low_threshold: float = Field(
        default=config.DEFAULT_THRESHOLDS["frame_diff_low_threshold"], gt=0, le=1
    )
    loudness_target_lufs: float = Field(default=config.DEFAULT_THRESHOLDS["loudness_target_lufs"])
    loudness_tolerance_lu: float = Field(default=config.DEFAULT_THRESHOLDS["loudness_tolerance_lu"], ge=0)
    true_peak_max_db: float = Field(default=config.DEFAULT_THRESHOLDS["true_peak_max_db"])
    black_min_duration_sec: float = Field(default=config.DEFAULT_THRESHOLDS["black_min_duration_sec"], gt=0)
    black_pixel_threshold: float = Field(default=config.DEFAULT_THRESHOLDS["black_pixel_threshold"], gt=0, le=1)
    freeze_min_duration_sec: float = Field(default=config.DEFAULT_THRESHOLDS["freeze_min_duration_sec"], gt=0)
    freeze_noise: float = Field(default=config.DEFAULT_THRESHOLDS["freeze_noise"], ge=0)
    silence_min_duration_sec: float = Field(default=config.DEFAULT_THRESHOLDS["silence_min_duration_sec"], gt=0)
    silence_noise_db: float = Field(default=config.DEFAULT_THRESHOLDS["silence_noise_db"])
    hard_fail_black: bool = Field(default=config.DEFAULT_THRESHOLDS["hard_fail_black"])
    hard_fail_freeze: bool = Field(default=config.DEFAULT_THRESHOLDS["hard_fail_freeze"])
    hard_fail_silence: bool = Field(default=config.DEFAULT_THRESHOLDS["hard_fail_silence"])
    subtitle_tolerance_sec: float = Field(default=config.DEFAULT_THRESHOLDS["subtitle_tolerance_sec"], ge=0)
    subtitle_similarity_threshold: float = Field(default=config.DEFAULT_THRESHOLDS["subtitle_similarity_threshold"], ge=0, le=1)
    audio_event_tolerance_sec: float = Field(default=config.DEFAULT_THRESHOLDS["audio_event_tolerance_sec"], ge=0)
    hard_fail_audio_events: bool = Field(default=config.DEFAULT_THRESHOLDS["hard_fail_audio_events"])
    audio_sync_tolerance_sec: float = Field(default=config.DEFAULT_THRESHOLDS["audio_sync_tolerance_sec"], ge=0)
    audio_sync_window_sec: float = Field(default=config.DEFAULT_THRESHOLDS["audio_sync_window_sec"], gt=0)
    dialogue_similarity_threshold: float = Field(default=config.DEFAULT_THRESHOLDS["dialogue_similarity_threshold"], ge=0, le=1)
    dialogue_offset_tolerance_sec: float = Field(default=config.DEFAULT_THRESHOLDS["dialogue_offset_tolerance_sec"], ge=0)
    hard_fail_asr: bool = Field(default=config.DEFAULT_THRESHOLDS["hard_fail_asr"])
    vmaf_regression_tolerance: float = Field(default=config.DEFAULT_THRESHOLDS["vmaf_regression_tolerance"], ge=0)
    psnr_regression_tolerance_db: float = Field(default=config.DEFAULT_THRESHOLDS["psnr_regression_tolerance_db"], ge=0)
    loudness_regression_tolerance_lu: float = Field(default=config.DEFAULT_THRESHOLDS["loudness_regression_tolerance_lu"], ge=0)
    true_peak_regression_tolerance_db: float = Field(default=config.DEFAULT_THRESHOLDS["true_peak_regression_tolerance_db"], ge=0)
    duration_regression_tolerance_sec: float = Field(default=config.DEFAULT_THRESHOLDS["duration_regression_tolerance_sec"], ge=0)
    frame_count_regression_tolerance: int = Field(default=config.DEFAULT_THRESHOLDS["frame_count_regression_tolerance"], ge=0)
    cut_count_regression_tolerance: int = Field(default=config.DEFAULT_THRESHOLDS["cut_count_regression_tolerance"], ge=0)
    baseline_min_vmaf: float = Field(default=config.DEFAULT_THRESHOLDS["baseline_min_vmaf"], ge=0, le=100)
    baseline_min_psnr_db: float = Field(default=config.DEFAULT_THRESHOLDS["baseline_min_psnr_db"], ge=0)
    baseline_fail_on_regression: bool = Field(default=config.DEFAULT_THRESHOLDS["baseline_fail_on_regression"])
    max_metric_segments: int = Field(default=config.DEFAULT_THRESHOLDS["max_metric_segments"], ge=1)
    vlm_min_score: float = Field(default=config.DEFAULT_THRESHOLDS["vlm_min_score"], ge=1, le=5)

    @field_validator("cut_tolerance_sec", mode="before")
    @classmethod
    def _cut_tolerance_none(cls, value: Any) -> Any:
        return None if value in (None, "") else _validated_number(value, "cut_tolerance_sec")


class VideoExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container: str | None = None
    codec: str | None = None
    width: int | None = Field(default=None, ge=1)
    height: int | None = Field(default=None, ge=1)
    fps: float | None = Field(default=None, gt=0)
    frame_count: int | None = Field(default=None, ge=1, le=config.MAX_SANE_FRAME_COUNT)
    has_audio: bool = True
    audio_codec: str | None = None
    audio_sample_rate: int | None = Field(default=None, ge=1)
    audio_channels: int | None = Field(default=None, ge=1)


class ShotSpec(BaseModel):
    """One cut segment.  ``transition`` describes the transition OUT of this shot."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    transition: str = "cut"
    transition_sec: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_range(self) -> ShotSpec:
        if self.end_sec <= self.start_sec:
            raise ValueError("shot end_sec must be greater than start_sec")
        return self


class CutSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time_sec: float = Field(ge=0)
    transition: str = "cut"
    tolerance_sec: float | None = Field(default=None, ge=0)
    id: str | None = None


class SubtitleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    text: str

    @model_validator(mode="after")
    def _check_range(self) -> SubtitleSpec:
        if self.end_sec <= self.start_sec:
            raise ValueError("subtitle end_sec must be greater than start_sec")
        return self


class AudioEventSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    kind: Literal["dialogue", "voice", "music", "sfx", "ambient", "other"] = "other"
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    text: str | None = None
    onset_sec: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_range(self) -> AudioEventSpec:
        if self.end_sec <= self.start_sec:
            raise ValueError("audio event end_sec must be greater than start_sec")
        return self


class DialogueLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)
    text: str

    @model_validator(mode="after")
    def _check_range(self) -> DialogueLine:
        if self.end_sec <= self.start_sec:
            raise ValueError("dialogue end_sec must be greater than start_sec")
        return self


class TimeRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_sec: float = Field(ge=0)
    end_sec: float = Field(gt=0)

    @model_validator(mode="after")
    def _check_range(self) -> TimeRange:
        if self.end_sec <= self.start_sec:
            raise ValueError("range end_sec must be greater than start_sec")
        return self


class ExpectedSpec(BaseModel):
    """Generic minimal expected-spec schema (JSON/YAML)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    name: str | None = None
    duration_sec: float | None = Field(default=None, gt=0)
    video: VideoExpectation = Field(default_factory=VideoExpectation)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    shots: list[ShotSpec] = Field(default_factory=list)
    cuts: list[CutSpec] | None = None
    subtitles: list[SubtitleSpec] = Field(default_factory=list)
    audio_events: list[AudioEventSpec] = Field(default_factory=list)
    dialogue: list[DialogueLine] = Field(default_factory=list)
    # Expected subtitle cues may be inline (``subtitles``) or read from this
    # planned/script subtitle file when inline cues are absent.
    subtitles_file: str | None = None
    # Observed sidecar subtitle file from the delivered package (actual source);
    # never mixed with the expected file above.
    observed_subtitles_file: str | None = None
    # Adapter-reported expected subtitle source problem (for example a
    # delivery manifest that declares an SRT but has no usable path).
    subtitles_file_error: str | None = None
    subtitles_mode: Literal["auto", "embedded", "sidecar", "burned_in", "none"] = "auto"
    allowed_black_ranges: list[TimeRange] = Field(default_factory=list)
    allowed_silence_ranges: list[TimeRange] = Field(default_factory=list)

    @field_validator("schema_version")
    @classmethod
    def _schema_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("unsupported expected spec schema_version (expected 1)")
        return value

    def resolved_duration_sec(self) -> float | None:
        if self.duration_sec is not None:
            return float(self.duration_sec)
        if self.shots:
            return max(float(shot.end_sec) for shot in self.shots)
        if self.video.frame_count and self.video.fps:
            return self.video.frame_count / self.video.fps
        return None

    def sorted_shots(self) -> list[ShotSpec]:
        return sorted(self.shots, key=lambda shot: (shot.start_sec, shot.end_sec))

    def expected_cut_specs(self) -> list[CutSpec]:
        """Explicit cuts, or hard-cut boundaries derived from shots."""

        if self.cuts is not None:
            return sorted(self.cuts, key=lambda cut: cut.time_sec)
        shots = self.sorted_shots()
        derived: list[CutSpec] = []
        for index, shot in enumerate(shots):
            if index == len(shots) - 1:
                break
            next_shot = shots[index + 1]
            boundary = shot.end_sec
            if abs(next_shot.start_sec - shot.end_sec) > 1e-6:
                boundary = next_shot.start_sec
            derived.append(
                CutSpec(
                    id=f"cut_{index + 1}",
                    time_sec=max(0.0, float(boundary)),
                    transition=shot.transition,
                    tolerance_sec=None,
                )
            )
        return derived

    def dialogue_lines(self) -> list[DialogueLine]:
        """Dialogue lines for ASR: explicit ``dialogue``, texted voice events, or subtitles."""

        if self.dialogue:
            return sorted(self.dialogue, key=lambda line: (line.start_sec, line.end_sec))
        events = [
            AudioEventSpec(
                id=event.id,
                kind=event.kind,
                start_sec=event.start_sec,
                end_sec=event.end_sec,
                text=event.text,
                onset_sec=event.onset_sec,
            )
            for event in self.audio_events
            if event.kind in ("dialogue", "voice") and event.text
        ]
        if events:
            return [
                DialogueLine(
                    id=event.id,
                    start_sec=event.start_sec,
                    end_sec=event.end_sec,
                    text=event.text or "",
                )
                for event in sorted(events, key=lambda item: (item.start_sec, item.end_sec))
            ]
        if self.subtitles:
            return [
                DialogueLine(
                    id=sub.id,
                    start_sec=sub.start_sec,
                    end_sec=sub.end_sec,
                    text=sub.text,
                )
                for sub in sorted(self.subtitles, key=lambda item: (item.start_sec, item.end_sec))
            ]
        return []

    def voice_events(self) -> list[AudioEventSpec]:
        """Dialogue/voice events used for coarse A/V sync checks."""

        explicit = [event for event in self.audio_events if event.kind in ("dialogue", "voice")]
        if self.dialogue:
            existing = {(round(event.start_sec, 3), round(event.end_sec, 3)) for event in explicit}
            for line in self.dialogue:
                key = (round(line.start_sec, 3), round(line.end_sec, 3))
                if key not in existing:
                    explicit.append(
                        AudioEventSpec(
                            id=line.id,
                            kind="dialogue",
                            start_sec=line.start_sec,
                            end_sec=line.end_sec,
                            text=line.text,
                        )
                    )
        return sorted(explicit, key=lambda event: (event.start_sec, event.end_sec))


class CheckResult(BaseModel):
    """One PASS/FAIL/WARN/SKIP row in the QA report."""

    model_config = ConfigDict(extra="forbid")

    id: str
    layer: str
    name: str
    status: QAStatus
    hard_fail: bool = False
    expected: Any = None
    actual: Any = None
    tolerance: Any = None
    message: str = ""
    start_sec: float | None = None
    end_sec: float | None = None
    timecode: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def make_check(
    check_id: str,
    layer: str,
    name: str,
    status: QAStatus,
    *,
    expected: Any = None,
    actual: Any = None,
    tolerance: Any = None,
    message: str = "",
    start_sec: float | None = None,
    end_sec: float | None = None,
    hard_fail: bool = False,
    details: dict[str, Any] | None = None,
) -> CheckResult:
    if status is not QAStatus.FAIL:
        hard_fail = False
    if start_sec is not None and end_sec is not None:
        timecode = f"{format_timecode(start_sec)} - {format_timecode(end_sec)}"
    else:
        timecode = format_timecode(start_sec) if start_sec is not None else None
    return CheckResult(
        id=check_id,
        layer=layer,
        name=name,
        status=status,
        hard_fail=hard_fail,
        expected=expected,
        actual=actual,
        tolerance=tolerance,
        message=message,
        start_sec=start_sec,
        end_sec=end_sec,
        timecode=timecode,
        details=dict(details or {}),
    )
