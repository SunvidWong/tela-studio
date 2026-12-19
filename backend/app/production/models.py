"""Pydantic request models for the one-click production endpoint."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ProduceRequest(BaseModel):
    """Body for ``POST /api/v1/episodes/{episode_id}/produce``.

    ``until`` / ``review`` / ``priority`` / ``expected_script_version`` keep the
    original stub contract.  ``dry_run`` is additive: it validates and returns
    a plan/counts without creating prompt tasks, render jobs, reviews, a
    production job or events.
    """

    model_config = ConfigDict(extra="forbid")

    until: str | None = Field(default=None, max_length=40)
    review: str | None = Field(default=None, max_length=40)
    priority: int = Field(default=0, ge=-100, le=100)
    expected_script_version: int | None = Field(default=None, ge=0)
    dry_run: bool = False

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


__all__ = ["ProduceRequest"]
