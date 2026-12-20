"""Pydantic domain and API models for the Series / Script / Storyboard module."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from ..core.models import AudioPolicy

DEFAULT_RULE_SET_VERSION = "2026-11"
DEFAULT_FRAME_COUNT = 294
DEFAULT_FPS = 24.0
DEFAULT_SEGMENT_COUNT = 9
PROMPT_TRIGGER = "3dsrx"
PROMPT_FIELDS = [
    "integrated_multimodal_description",
    "overall_soundscape",
    "non_diegetic_music",
]
REQUIRED_PROMPT_SOURCE = "h3-prompt-writing"

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_WS_RE = re.compile(r"\s+")


def _clean_text(value: str) -> str:
    return _WS_RE.sub(" ", value).strip()


def _clean_list(values: list[str], *, dedupe: bool = True) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = _clean_text(str(raw))
        if not value:
            raise ValueError("list items must not be empty")
        key = value.casefold()
        if dedupe and key in seen:
            continue
        seen.add(key)
        cleaned.append(value)
    return cleaned


def validate_id(value: str, *, field: str = "id") -> str:
    if not ID_RE.match(value):
        raise ValueError(f"{field} must match {ID_RE.pattern}")
    return value


class Problem(BaseModel):
    code: str
    path: str
    message: str
    severity: Literal["error", "warning"] = "error"


class RuleSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    default_frame_count: int = Field(default=DEFAULT_FRAME_COUNT, ge=1)
    default_fps: float = Field(default=DEFAULT_FPS, gt=0, le=240)
    beats_per_segment: int = Field(default=3, ge=1, le=12)
    max_dialogue_per_segment: int = Field(default=3, ge=1)
    min_target_occurrences: int = Field(default=2, ge=1)
    dedupe_across_series: bool = True
    require_character_presence: bool = True
    required_skill_version: str = DEFAULT_RULE_SET_VERSION
    banned_terms: dict[str, list[str]] = Field(default_factory=dict)


class Beat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: int = Field(ge=1)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(ge=0)
    characters: list[str] = Field(default_factory=list)
    action_camera_zh: str = ""
    dialogue_en: str = ""
    speaker: str | None = None
    translation_zh: str = ""
    # Optional redundant pointer; when present it must match the parent segment.
    shot_id: str | None = None

    @field_validator("characters")
    @classmethod
    def validate_characters(cls, value: list[str]) -> list[str]:
        return _clean_list(value)

    @field_validator("action_camera_zh", "dialogue_en", "translation_zh")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        return _clean_text(value)

    @field_validator("speaker")
    @classmethod
    def normalize_speaker(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("shot_id")
    @classmethod
    def validate_shot_id(cls, value: str | None) -> str | None:
        return None if value is None else validate_id(value, field="shot_id")


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shot_id: str
    order: int = Field(ge=1)
    beats: list[Beat] = Field(default_factory=list)

    @field_validator("shot_id")
    @classmethod
    def validate_shot_id(cls, value: str) -> str:
        return validate_id(value, field="shot_id")


class Storyboard(BaseModel):
    """Episode-level script: one segment per shot, each with ordered beats."""

    model_config = ConfigDict(extra="forbid")

    target_sentences: list[str] = Field(default_factory=list, max_length=64)
    segments: list[Segment] = Field(default_factory=list, max_length=256)

    @field_validator("target_sentences")
    @classmethod
    def validate_targets(cls, value: list[str]) -> list[str]:
        return _clean_list(value, dedupe=False)


class SeriesCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    aspect: Literal["16:9", "9:16"] | None = None
    frame_count: int = Field(default=DEFAULT_FRAME_COUNT, ge=1, le=10000)
    fps: float = Field(default=DEFAULT_FPS, gt=0, le=240)
    audio_policy: AudioPolicy = AudioPolicy.NATIVE
    style_lora: str | None = Field(default=None, max_length=200)
    rule_set_version: str = DEFAULT_RULE_SET_VERSION
    sampling_preset: str = Field(default="standard", min_length=1, max_length=64)
    segment_count: int = Field(default=DEFAULT_SEGMENT_COUNT, ge=1, le=64)
    characters: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str | None) -> str | None:
        return None if value is None else validate_id(value)

    @field_validator("characters")
    @classmethod
    def validate_characters(cls, value: list[str]) -> list[str]:
        return _clean_list(value)

    @field_validator("style_lora")
    @classmethod
    def clean_style_lora(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_text(value) or None


class SeriesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    aspect: Literal["16:9", "9:16"] | None = None
    frame_count: int | None = Field(default=None, ge=1, le=10000)
    fps: float | None = Field(default=None, gt=0, le=240)
    audio_policy: AudioPolicy | None = None
    style_lora: str | None = Field(default=None, max_length=200)
    rule_set_version: str | None = None
    sampling_preset: str | None = Field(default=None, min_length=1, max_length=64)
    segment_count: int | None = Field(default=None, ge=1, le=64)
    characters: list[str] | None = Field(default=None, max_length=64)

    @field_validator("characters")
    @classmethod
    def validate_characters(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _clean_list(value)

    @field_validator("style_lora")
    @classmethod
    def clean_style_lora(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_text(value) or None


class AudioPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    audio_policy: AudioPolicy


class SeriesOut(BaseModel):
    id: str
    name: str | None = None
    width: int
    height: int
    aspect: str
    frame_count: int
    fps: float
    duration_seconds: float
    audio_policy: AudioPolicy
    style_lora: str | None = None
    rule_set_version: str
    sampling_preset: str
    segment_count: int
    characters: list[str]
    version: int
    created_at: str | None = None
    updated_at: str | None = None


class EpisodeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    number: int | None = Field(default=None, ge=1, le=9999)
    title: str | None = Field(default=None, max_length=200)
    target_sentences: list[str] = Field(default_factory=list, max_length=64)
    segment_count: int | None = Field(default=None, ge=1, le=64)
    priority: int = Field(default=0, ge=0, le=100)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str | None) -> str | None:
        return None if value is None else validate_id(value)

    @field_validator("target_sentences")
    @classmethod
    def validate_targets(cls, value: list[str]) -> list[str]:
        return _clean_list(value, dedupe=False)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_text(value) or None


class ShotOut(BaseModel):
    id: str
    episode_id: str
    position: int | None = None
    mode: str = "I2VA"
    status: str | None = None
    characters: list[str] = Field(default_factory=list)
    storyboard: Segment | None = None


class EpisodeSummary(BaseModel):
    id: str
    series_id: str
    number: int | None = None
    title: str | None = None
    status: str | None = None
    priority: int = 0
    target_sentences: list[str] = Field(default_factory=list)
    current_script_version: int = 0
    created_at: str | None = None


class EpisodeOut(EpisodeSummary):
    shots: list[ShotOut] = Field(default_factory=list)


class ValidationResult(BaseModel):
    valid: bool
    problems: list[Problem] = Field(default_factory=list)
    rule_set_version: str
    frame_count: int
    fps: float
    duration_seconds: float
    error_count: int = 0
    warning_count: int = 0


class ScriptWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    source: Literal["manual", "generated", "imported"] = "manual"
    script: Storyboard


class ScriptValidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script: Storyboard
    rule_set_version: str | None = None


class ScriptVersionOut(BaseModel):
    episode_id: str
    version: int
    source: str
    script: Storyboard
    validation: ValidationResult | None = None
    generator: str | None = None
    model: str | None = None
    author_agent: str | None = None
    created_at: str | None = None


class ScriptVersionSummary(BaseModel):
    episode_id: str
    version: int
    source: str
    valid: bool
    target_sentences: list[str] = Field(default_factory=list)
    segment_count: int = 0
    generator: str | None = None
    model: str | None = None
    author_agent: str | None = None
    created_at: str | None = None


class ShotBrief(BaseModel):
    shot_id: str
    position: int = Field(ge=1)


class GenerationRequest(BaseModel):
    series_id: str = ""
    episode_id: str = ""
    outline: str = ""
    target_sentences: list[str] = Field(default_factory=list)
    characters: list[str] = Field(default_factory=list)
    scenes: list[str] = Field(default_factory=list)
    shots: list[ShotBrief] = Field(default_factory=list)
    frame_count: int = Field(default=DEFAULT_FRAME_COUNT, ge=1)
    fps: float = Field(default=DEFAULT_FPS, gt=0)
    beats_per_segment: int = Field(default=3, ge=1, le=12)
    min_target_occurrences: int = Field(default=2, ge=1)


class GenerateScriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    outline: str = Field(default="", max_length=4000)
    target_sentences: list[str] = Field(min_length=1, max_length=32)
    characters: list[str] | None = Field(default=None, max_length=64)
    scenes: list[str] = Field(default_factory=list, max_length=16)

    @field_validator("target_sentences")
    @classmethod
    def validate_targets(cls, value: list[str]) -> list[str]:
        return _clean_list(value, dedupe=False)

    @field_validator("characters")
    @classmethod
    def validate_characters(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _clean_list(value)

    @field_validator("scenes")
    @classmethod
    def validate_scenes(cls, value: list[str]) -> list[str]:
        return _clean_list(value)

    @field_validator("outline")
    @classmethod
    def clean_outline(cls, value: str) -> str:
        return _clean_text(value)


class GenerateAttempt(BaseModel):
    attempt: int
    ok: bool
    problem_codes: list[str] = Field(default_factory=list)


class GenerateAccepted(ScriptVersionOut):
    status: Literal["accepted"] = "accepted"
    attempts: list[GenerateAttempt] = Field(default_factory=list)


class PromptTaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["video", "first_frame"] = "video"
    shot_ids: list[str] | None = Field(default=None, min_length=1, max_length=256)
    expected_script_version: int | None = Field(default=None, ge=0)
    # Opt-in long-video windowing (P1-2).  Defaults keep the single-prompt
    # work order byte-for-byte unchanged; when enabled and the timeline
    # exceeds the single-generation limit the work order carries a
    # ``windowing`` block with per-window prompts and the contract report.
    windowed: bool = False
    window_frames: int | None = Field(default=None, ge=1, le=14404)
    window_overlap_frames: int = Field(default=39, ge=1, le=14404)
    vram_gb: float | None = Field(default=None, gt=0, le=1000)

    @field_validator("shot_ids")
    @classmethod
    def validate_shot_ids(
        cls, value: list[str] | None
    ) -> list[str] | None:
        if value is None:
            return None
        cleaned = _clean_list(value, dedupe=False)
        return [validate_id(item, field="shot_id") for item in cleaned]


class WindowPlanRequest(BaseModel):
    """Body for ``POST /api/v1/pipeline/window-plan`` (P1-2 pre-check)."""

    model_config = ConfigDict(extra="forbid")

    total_frames: int = Field(ge=1, le=14404)
    fps: float = Field(default=24.0, gt=0, le=240)
    window_frames: int | None = Field(default=None, ge=1, le=14404)
    overlap_frames: int = Field(default=39, ge=1, le=14404)
    vram_gb: float | None = Field(default=None, gt=0, le=1000)
    windowed: bool = True
    prompt: str | None = Field(default=None, max_length=200000)
    beats: list[Beat] | None = Field(default=None, max_length=256)
    segments: list[str] | None = Field(default=None, max_length=256)
    source_prompt: str | None = Field(default=None, max_length=200000)
    prompt_schema: str | None = Field(
        default=None,
        max_length=64,
        validation_alias=AliasChoices("prompt_schema", "schema"),
    )
    continuation_style: Literal["zh", "en"] = "zh"
    include_template: bool = False


class PromptTaskOut(BaseModel):
    id: str
    shot_id: str
    episode_id: str
    type: str
    status: str
    expected_version: int
    prompt: str | None = None
    source: str | None = None
    skill_version: str | None = None
    nonce: str | None = None
    signature: str | None = None
    author_agent: str | None = None
    provider: str | None = None
    model: str | None = None
    request_id: str | None = None
    validation: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None
    lease_expires_at: float | None = None
    created_at: str | None = None


class PromptTaskCreateResponse(BaseModel):
    episode_id: str
    script_version: int
    type: str
    count: int
    tasks: list[PromptTaskOut] = Field(default_factory=list)


class PromptTaskListResponse(BaseModel):
    episode_id: str
    count: int
    tasks: list[PromptTaskOut] = Field(default_factory=list)


class DiffChange(BaseModel):
    path: str
    op: Literal["add", "remove", "replace"]
    before: Any = None
    after: Any = None


class DiffResponse(BaseModel):
    episode_id: str
    from_version: int
    to_version: int
    identical: bool
    changes: list[DiffChange] = Field(default_factory=list)
