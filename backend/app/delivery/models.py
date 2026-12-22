"""Pydantic request models for the Delivery API (cuts/tracks/assemble/subtitles/deliver)."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    field_validator,
    model_validator,
)

TrackTypeName = Literal["native", "dialogue", "music", "sfx"]
_RESOLVE_NAME_RE = re.compile(r"^[\w .\-()]+$")
_RENDER_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._\-+()/]{0,63}$")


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


class BookendInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["intro", "outro"]
    path: str
    duration_sec: float = Field(gt=0)
    has_audio: bool = True
    fade_in_sec: float = Field(default=0.0, ge=0)
    fade_out_sec: float = Field(default=0.0, ge=0)


class TransitionInput(BaseModel):
    """Transition on the boundary after clip N (aligned with ``transitions``)."""

    model_config = ConfigDict(extra="ignore")

    type: str = Field(default="fade", min_length=1, max_length=32)
    duration_frames: int = Field(default=12, ge=0, le=10000)

    def to_timeline_dict(self) -> dict[str, Any]:
        return {"type": self.type.strip().lower(), "duration_frames": self.duration_frames}


class OverlayInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["watermark", "pip"] = "watermark"
    path: str = Field(min_length=1, max_length=1024)
    position: Literal[
        "top_left", "top_right", "bottom_left", "bottom_right", "center"
    ] = "top_right"
    width_pct: float = Field(default=0.12, ge=0.01, le=1.0)
    margin_px: int = Field(default=24, ge=0, le=4096)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    start_sec: float = Field(default=0.0, ge=0.0)
    end_sec: float | None = Field(default=None, gt=0.0)
    x_px: int | None = Field(default=None, ge=0)
    y_px: int | None = Field(default=None, ge=0)

    def to_timeline_dict(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class StabilizeInput(BaseModel):
    """Two-pass vid.stab stabilisation parameters (optionally configurable)."""

    model_config = ConfigDict(extra="ignore")

    shakiness: int = Field(default=5, ge=1, le=10)
    accuracy: int = Field(default=15, ge=1, le=15)
    stepsize: int = Field(default=6, ge=1, le=32)
    mincontrast: float = Field(default=0.25, ge=0.0, le=1.0)
    smoothing: int = Field(default=10, ge=0, le=100)
    optzoom: int = Field(default=1, ge=0, le=2)
    zoom: int = Field(default=0, ge=-100, le=100)
    crop: Literal["keep", "black"] = "keep"
    maxshift: int | None = Field(default=None, ge=1, le=4096)
    maxangle: float | None = Field(default=None, ge=0.0, le=10.0)
    interpol: Literal["bilinear", "bicubic"] = "bilinear"

    def to_timeline_dict(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class LutInput(BaseModel):
    """3D LUT (``.cube``) look applied with ffmpeg ``lut3d``."""

    model_config = ConfigDict(extra="ignore")

    path: str = Field(min_length=1, max_length=1024)
    interp: Literal["nearest", "trilinear", "tetrahedral", "pyramid", "prism"] = (
        "tetrahedral"
    )
    intensity: float = Field(default=1.0, gt=0.0, le=1.0)

    def to_timeline_dict(self) -> dict[str, Any]:
        return self.model_dump()


class VideoEffectsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sharpen: float = Field(default=0.0, ge=0.0, le=1.5)
    brightness: float = Field(default=0.0, ge=-1.0, le=1.0)
    contrast: float = Field(default=1.0, ge=0.1, le=3.0)
    saturation: float = Field(default=1.0, ge=0.0, le=3.0)
    gamma: float = Field(default=1.0, ge=0.1, le=10.0)
    stabilize: StabilizeInput | None = None
    lut: LutInput | None = None

    def to_timeline_dict(self) -> dict[str, Any]:
        return self.model_dump()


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
    speed: float = Field(default=1.0, ge=0.25, le=4.0)
    preserve_pitch: bool = True
    # Per-clip finishing effects and overlays (applied only to this clip).
    video_effects: VideoEffectsInput | None = None
    overlays: list[OverlayInput] | None = None

    @field_validator("render_id", mode="before")
    @classmethod
    def _clean_render_id(cls, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("render_id must be a non-empty string")
        return value.strip()

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(exclude_none=True)
        if data.get("overlays") == []:
            data.pop("overlays")
        return data


class CutCreateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    render_ids: list[str] = Field(default_factory=list)
    tracks: list[TrackInput] | None = None
    clips: list[ClipEdit] | None = None
    trim: list[ClipEdit] | None = None
    intro: BookendInput | None = None
    outro: BookendInput | None = None
    transitions: list[TransitionInput] | None = None
    overlays: list[OverlayInput] | None = None
    video_effects: VideoEffectsInput | None = None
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
    transitions: list[TransitionInput] | None = None
    overlays: list[OverlayInput] | None = None
    video_effects: VideoEffectsInput | None = None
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
    # Delivery/export format template (``default``/``1080p``/``4k``/``9:16``
    # or aliases).  ``None`` keeps the source/series resolution unchanged.
    template: str | None = Field(default=None, max_length=64)
    # Optional output fps override applied with the template transform.
    fps: float | None = Field(default=None, gt=0, le=240)
    # Optional fit override (``auto`` aspect-aware / ``pad`` letterbox /
    # ``crop`` fill / ``stretch``).
    fit: Literal["auto", "pad", "crop", "stretch"] | None = None
    # Deliver-time Resolve Bridge auto-trigger override: ``None`` follows
    # ``Settings.resolve_bridge_auto_on_deliver`` /
    # ``TELA_RESOLVE_BRIDGE_AUTO_ON_DELIVER``; ``true``/``false`` forces it for
    # this delivery.  Failures never block or fail the delivery response.
    auto_resolve_bridge: bool | None = None


class ResolveBridgeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    cut_id: str | None = None
    format: Literal["fcpxml", "edl"] = "fcpxml"
    force: bool = False
    project_name: str | None = Field(default=None, max_length=120)
    timeline_name: str | None = Field(default=None, max_length=120)
    include_subtitles: bool = True
    srt_path: str | None = Field(default=None, max_length=1024)
    include_subtitle_track: bool = False
    launch_nogui: bool = False
    launch_gui: bool = False
    stop_resolve: bool = False
    delete_project: bool = False
    render: bool = False
    render_output: str | None = Field(default=None, max_length=1024)
    render_format: str | None = Field(default=None, max_length=32)
    render_codec: str | None = Field(default=None, max_length=64)
    render_mode: Literal["single", "individual"] = "single"
    render_subtitle_format: Literal[
        "BurnIn", "EmbeddedCaptions", "SeparateFile"
    ] | None = None
    render_timeout: float | None = Field(default=None, ge=1, le=1800)

    @field_validator("project_name", "timeline_name")
    @classmethod
    def _clean_resolve_name(cls, value):
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        if len(text) > 120 or text.startswith("-") or not _RESOLVE_NAME_RE.fullmatch(text):
            raise ValueError(
                "name must be <=120 chars using letters/digits/underscore/space/.-()/CJK, not starting with '-'"
            )
        return text

    @field_validator("render_output")
    @classmethod
    def _clean_render_output(cls, value):
        if value is None:
            return None
        raw = str(value)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError("render_output must not contain control characters")
        text = raw.strip()
        if not text:
            return None
        return text

    @field_validator("render_format", "render_codec")
    @classmethod
    def _clean_render_token(cls, value):
        if value is None:
            return None
        raw = str(value)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError(
                "render_format/render_codec must not contain control characters"
            )
        text = raw.strip()
        if not text:
            return None
        if text.startswith("-") or not _RENDER_TOKEN_RE.fullmatch(text):
            raise ValueError(
                "render_format/render_codec must start with a letter or digit "
                "and only contain letters/digits/space/._-+()/ (no leading '-')"
            )
        return text

    @model_validator(mode="after")
    def _launch_mode_exclusive(self):
        if self.launch_nogui and self.launch_gui:
            raise ValueError(
                "launch_nogui and launch_gui are mutually exclusive; pick one launch mode"
            )
        return self
