"""Pydantic request models for the Delivery API (cuts/tracks/assemble/subtitles/deliver)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator

TrackTypeName = Literal["native", "dialogue", "music", "sfx"]


def _strip(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    return value


class TrackInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: TrackTypeName | None = None
    track_type: TrackTypeName | None = None
    asset_id: str
    version: int | str
    path: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)

    @field_validator("asset_id", mode="before")
    @classmethod
    def _clean_asset_id(cls, value):
        return _strip(value)

    def to_contract(self) -> dict[str, Any]:
        track_type = self.type or self.track_type
        if track_type is None:
            raise ValueError("track requires type")
        if self.type and self.track_type and self.type != self.track_type:
            raise ValueError("type and track_type disagree")
        payload: dict[str, Any] = {
            "type": track_type,
            "asset_id": self.asset_id,
            "version": self.version,
        }
        if self.path is not None:
            payload["path"] = self.path
        if self.meta:
            payload["meta"] = self.meta
        return payload


class ClipEdit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    render_id: str
    trim_head_frames: int = Field(default=0, ge=0)
    trim_tail_frames: int = Field(default=0, ge=0)
    fade_in_frames: int = Field(default=0, ge=0)
    fade_out_frames: int = Field(default=0, ge=0)
    has_audio: bool | None = None
    volume_db: float = Field(default=0.0, ge=-60.0, le=24.0)
    total_frames: int | None = Field(default=None, ge=1)

    @field_validator("render_id", mode="before")
    @classmethod
    def _clean_render_id(cls, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("render_id must be a non-empty string")
        return value.strip()

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class BookendInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["intro", "outro"]
    path: str
    duration_sec: float = Field(gt=0)
    has_audio: bool = True
    fade_in_sec: float = Field(default=0.0, ge=0)
    fade_out_sec: float = Field(default=0.0, ge=0)


class CutCreateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    render_ids: list[str] = Field(default_factory=list)
    tracks: list[TrackInput] | None = None
    clips: list[ClipEdit] | None = None
    trim: list[ClipEdit] | None = None
    intro: BookendInput | None = None
    outro: BookendInput | None = None
    note: str | None = None


class CutPatchRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    expected_version: PositiveInt
    render_ids: list[str] | None = None
    tracks: list[TrackInput] | None = None
    clips: list[ClipEdit] | None = None
    trim: list[ClipEdit] | None = None
    intro: BookendInput | None = None
    outro: BookendInput | None = None
    note: str | None = None


class CutApproveRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    expected_version: PositiveInt
    note: str | None = None


class TracksPatchRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    expected_version: PositiveInt
    tracks: list[TrackInput]
    note: str | None = None


class ImpactRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    change_type: Literal["first_frame", "render", "track"]
    id: str | None = None
    target_id: str | None = None
    render_id: str | None = None
    shot_id: str | None = None
    asset_id: str | None = None
    track_type: TrackTypeName | None = None
    version: int | str | None = None


class AssembleRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cut_id: str | None = None
    execute: bool = False
    strict: bool = False
    retry_job_id: str | None = None
    required_tracks: list[TrackTypeName] | None = None
    priority: int = 0


class SubtitlesRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cut_id: str | None = None
    retime: bool = True
    beats: list[dict[str, Any]] | None = None
    lines: list[dict[str, Any]] | None = None
    script: dict[str, Any] | list[dict[str, Any]] | None = None
    transcript: list[dict[str, Any]] | dict[str, Any] | None = None
    language: str = "en"
    fps: float | None = Field(default=None, gt=0)
    burn_in: dict[str, Any] | bool | None = None
    orientation: Literal["landscape", "portrait"] = "landscape"
    safe_area: dict[str, Any] | None = None
    font_family: str = "Arial"
    font_size: int | None = Field(default=None, ge=8, le=200)
    highlight_color: str = "#FFFF00"
    target_sentences: list[str] | None = None
    match_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    snap_to_frame: bool = False
    audio_path: str | None = None
    include_gloss: bool = True
    max_line_chars: int = Field(default=42, ge=12, le=120)
    max_lines: int = Field(default=2, ge=1, le=4)
    whisper_language: str | None = None


class DialogueCheckRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cut_id: str | None = None
    retime: bool = True
    beats: list[dict[str, Any]] | None = None
    lines: list[dict[str, Any]] | None = None
    script: dict[str, Any] | list[dict[str, Any]] | None = None
    transcript: list[dict[str, Any]] | dict[str, Any] | None = None
    audio_path: str | None = None
    match_threshold: float = Field(default=0.6, ge=0.0, le=1.0)
    lookahead: int = Field(default=5, ge=1, le=50)
    record: bool = True
    language: str = "en"
    max_drift_sec: float = Field(default=0.75, ge=0.0, le=10.0)


class DeliverRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cut_id: str | None = None
    note: str | None = None
    # "auto": materialise the real deliverables when media + ffmpeg allow it and
    # fall back to an explicit degraded placeholder (never silently) otherwise.
    # "strict": refuse delivery (409) whenever real media cannot be produced.
    mode: Literal["auto", "strict"] = "auto"
    force_reassemble: bool = False
    burn_in: bool = True
    include_stems: bool = True
