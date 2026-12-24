"""Pydantic request/response models for prompt tooling endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

H3Mode = Literal["T2VA", "I2VA", "FL2VA", "L2VA", "R2VA", "Ref2VA"]
SlotKind = Literal[
    "character",
    "scene",
    "prop",
    "board",
    "storyboard",
    "keyframe",
    "extra",
    "start_frame",
    "end_frame",
]
CoachKind = Literal["image", "video"]


class H3ReferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: SlotKind
    name: str | None = Field(default=None, max_length=120)
    name_en: str | None = Field(default=None, max_length=120)
    lighting: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)


class H3ShotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)
    at_seconds: float | None = Field(default=None, ge=0, le=15)


class H3DialogueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=500)
    speaker: str | None = Field(default=None, max_length=60)
    voiceover: bool = False
    shot: int | None = Field(default=None, ge=1)


class H3CompileRequest(BaseModel):
    """Structured compile request (or patch when ``prompt`` is supplied)."""

    model_config = ConfigDict(extra="forbid")

    mode: H3Mode | None = None
    duration: float = Field(default=5.0, ge=4, le=15)
    aesthetic: str | None = Field(default=None, max_length=80)
    references: list[H3ReferenceIn] = Field(default_factory=list, max_length=12)
    shots: list[H3ShotIn] | None = Field(default=None, max_length=8)
    description: str | None = Field(default=None, max_length=12000)
    prompt: str | None = Field(default=None, max_length=20000)
    dialogue: list[str | H3DialogueIn] | None = None
    soundscape: str | None = Field(default=None, max_length=1000)
    music: str | None = Field(default=None, max_length=1000)
    task_types: list[str] | None = Field(default=None, max_length=6)


class H3ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=20000)
    mode: H3Mode | None = None
    duration: float | None = Field(default=None, ge=4, le=15)
    dialogue: list[str] | None = None
    images: int | None = Field(default=None, ge=0, le=64)
    audios: int | None = Field(default=None, ge=0, le=64)
    videos: int | None = Field(default=None, ge=0, le=64)
    files: int | None = Field(default=None, ge=0, le=128)
    include_risks: bool = True


class PromptCoachRequest(BaseModel):
    """Guard a prompt expansion against format-anchor loss or reasoning dumps."""

    model_config = ConfigDict(extra="forbid")

    original: str = Field(min_length=1, max_length=20000)
    candidate: str | None = Field(default=None, max_length=20000)
    kind: CoachKind = "video"
    duration: float | None = Field(default=None, ge=1, le=15)
    user_hint: str | None = Field(default=None, max_length=2000)
    include_rules: bool = False


class PromptCoachResponse(BaseModel):
    ok: bool
    anchors: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    reasoning_dump: bool = False
    break_reason: str | None = None
    needs_retry: bool = False
    feedback: str | None = None
    note: str | None = None
    rules: str | None = None


class H3CompileResponse(BaseModel):
    ok: bool
    mode: str
    prompt: str
    sections: dict[str, str] = Field(default_factory=dict)
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class H3ValidateResponse(BaseModel):
    ok: bool
    mode: str | None = None
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    needs_rebuild: bool = False
    risks: list[dict[str, Any]] = Field(default_factory=list)


class ShotQaTemplateResponse(BaseModel):
    profile: str
    checklist: list[str]
    items: list[dict[str, str]]
    system_prompt: str
    checklist_text: str


__all__ = [
    "CoachKind",
    "H3CompileRequest",
    "H3CompileResponse",
    "H3DialogueIn",
    "H3Mode",
    "H3ReferenceIn",
    "H3ShotIn",
    "H3ValidateRequest",
    "H3ValidateResponse",
    "PromptCoachRequest",
    "PromptCoachResponse",
    "ShotQaTemplateResponse",
    "SlotKind",
]
