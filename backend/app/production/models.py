"""Pydantic request models for the one-click production endpoint."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

UNTIL_STAGES = (
    "validate",
    "prompts",
    "prompt_tasks",
    "prompt",
    "renders",
    "reviews",
    "cut_draft",
    "cuts",
    "cut",
    "assemble",
    "subtitles",
    "dialogue_check",
    "full",
    "all",
    "delivered",
    "awaiting_human_review",
)


class ProduceRequest(BaseModel):
    """Body for ``POST /api/v1/episodes/{episode_id}/produce``.

    ``until`` / ``review`` / ``priority`` / ``expected_script_version`` keep the
    original stub contract.  ``dry_run`` is additive: it validates and returns
    a plan/counts without side effects.  ``auto_prompt`` writes/submits H3
    prompts through the normal prompt-task contract; ``auto_vlm_shadow``
    requests a shadow-only VLM suggestion (never a verdict); ``strict`` turns a
    failed/degraded downstream stage into 409/422; ``assemble_execute`` asks
    delivery to run real ffmpeg assemble (still only on a frozen cut).
    """

    model_config = ConfigDict(extra="forbid")

    until: str | None = Field(default=None, max_length=40)
    review: str | None = Field(default=None, max_length=40)
    priority: int = Field(default=0, ge=-100, le=100)
    expected_script_version: int | None = Field(default=None, ge=0)
    dry_run: bool = False
    auto_prompt: bool = False
    auto_vlm_shadow: bool = False
    strict: bool = False
    assemble_execute: bool = False
    subtitles_retime: bool = True
    # P1-2 optional windowed prompt planning (default off = legacy behaviour).
    windowed: bool = False
    window_frames: int | None = Field(default=None, ge=1, le=14404)
    window_overlap_frames: int = Field(default=39, ge=1, le=14404)
    vram_gb: float | None = Field(default=None, gt=0, le=1024)

    @field_validator("until", "review")
    @classmethod
    def _safe_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if (
            not text
            or len(text) > 40
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
        ):
            raise ValueError("invalid value")
        return text

    @field_validator("until")
    @classmethod
    def _valid_until(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if text not in UNTIL_STAGES:
            raise ValueError("invalid until stage")
        return text


__all__ = ["UNTIL_STAGES", "ProduceRequest"]
