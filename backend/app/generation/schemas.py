"""Request/response schemas for the W2 generation, engine and provider API."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.models import Text

ShotRenderType = Literal["first_frame", "video"]
FreeRenderType = Literal["first_frame", "video"]
JobStatus = Literal["queued", "running", "succeeded", "failed", "parked", "cancelled"]


class LoraSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    weight: float = Field(default=1.0, ge=-10.0, le=10.0)


class GpuSpec(BaseModel):
    """GPU lease declaration for a generation job (v4.7 gpu_lease contract)."""

    model_config = ConfigDict(extra="forbid")
    vram_mb: int | None = Field(default=None, gt=0, le=1_048_576)
    mode: Literal["shared", "exclusive"] = "shared"
    preemptible: bool = False
    # When true a denied admission returns 409 gpu_busy instead of queueing.
    require_immediate: bool = False


class _RenderBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(default="mock", max_length=64)
    prompt: str | None = Field(default=None, max_length=16000)
    seed: int | None = Field(default=None, ge=0, lt=2**63)
    frames: int | None = Field(default=None, gt=0, le=4096)
    fps: float | None = Field(default=None, gt=0, le=240)
    checkpoint: str | None = Field(default=None, max_length=256)
    preset: str | None = Field(default=None, max_length=256)
    lora: list[LoraSpec] = Field(default_factory=list, max_length=32)
    sampling: dict[str, Any] = Field(default_factory=dict)
    refs: list[str] = Field(default_factory=list, max_length=16)
    audio: Literal["generate", "none", "path"] | None = None
    audio_path: str | None = Field(default=None, max_length=1024)
    # Prompt provenance recorded in the render sidecar (not used for engine calls).
    provider: str | None = Field(default=None, max_length=128)
    model: str | None = Field(default=None, max_length=256)
    priority: int = Field(default=0, ge=-100, le=1000)
    gpu: GpuSpec | None = None

    @field_validator("prompt")
    @classmethod
    def _clean_prompt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("prompt must not be empty")
        return value

    @field_validator("sampling")
    @classmethod
    def _limit_sampling(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 64:
            raise ValueError("sampling preset is too large")
        return value


class ShotRenderRequest(_RenderBase):
    type: ShotRenderType = "video"


class RetakeRequest(_RenderBase):
    engine: str | None = Field(default=None, max_length=64)
    type: ShotRenderType | None = None
    base_render_id: str | None = Field(default=None, max_length=64)


class FreeRenderRequest(_RenderBase):
    type: FreeRenderType = "video"
    prompt: Text = Field(max_length=16000)


class JobCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int | None = Field(default=None, ge=1)


class JobPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: int | None = Field(default=None, ge=-100, le=1000)
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _require_change(self) -> JobPatchRequest:
        if self.priority is None:
            raise ValueError("priority is required")
        return self


class PriceSpec(BaseModel):
    """Microcredits per input token, output token, second and call."""

    model_config = ConfigDict(extra="forbid")
    input_token: int = Field(default=0, ge=0)
    output_token: int = Field(default=0, ge=0)
    second: int = Field(default=0, ge=0)
    call: int = Field(default=0, ge=0)


class BudgetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    per_episode: int | None = Field(default=None, ge=0)
    per_day: int | None = Field(default=None, ge=0)
    per_call: int | None = Field(default=None, ge=0)


class RouteTargetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Text = Field(max_length=128)
    model: Text = Field(max_length=256)
    snapshot: str | None = Field(default=None, max_length=256)
    price: PriceSpec | None = None


class RouteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targets: list[RouteTargetSpec] = Field(min_length=1, max_length=16)
    local_only: bool = False
    budget: BudgetSpec = Field(default_factory=BudgetSpec)
    timeout: float | None = Field(default=None, gt=0, le=3600)
    expected_version: int | None = Field(default=None, ge=0)


class ModelRoutePatch(RouteBody):
    task: Text = Field(max_length=128)
