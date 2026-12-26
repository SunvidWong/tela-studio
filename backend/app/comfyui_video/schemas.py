"""Request schemas for the ComfyUI video generation API (SingularityV3)."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

VideoMaxSeed = 2**32 - 1
MAX_SEGMENTS = 8
MAX_PROMPT_CHARS = 40000

NameText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)]


class VideoGenerateRequest(BaseModel):
    """Parameters for ``POST /api/v1/comfyui-video/jobs``."""

    model_config = ConfigDict(extra="forbid")

    template: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = (
        "singularityv3"
    )
    prompt: Annotated[str, StringConstraints(max_length=MAX_PROMPT_CHARS)] | None = Field(
        default=None,
        description="Prompt applied to every segment when segment_prompts is omitted",
    )
    segment_prompts: list[Annotated[str, StringConstraints(max_length=MAX_PROMPT_CHARS)]] | None = Field(
        default=None,
        max_length=MAX_SEGMENTS,
        description="One prompt per TimelinePlanner segment (length must equal segment_count)",
    )
    global_prompt: Annotated[str, StringConstraints(max_length=8000)] = ""

    seed: int | None = Field(default=None, ge=0, le=VideoMaxSeed)
    input_image: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] | None = Field(
        default=None,
        description="library_asset id (kind=image) uploaded to ComfyUI before submit",
    )
    input_image_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=240)] | None = Field(
        default=None,
        description="Existing ComfyUI input-relative image name (alternative to input_image)",
    )
    input_image_width: int | None = Field(default=None, ge=0, le=16384)
    input_image_height: int | None = Field(default=None, ge=0, le=16384)

    resolution: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    width: int | None = Field(default=None, ge=64, le=4096)
    height: int | None = Field(default=None, ge=64, le=4096)
    segment_count: int | None = Field(default=None, ge=1, le=MAX_SEGMENTS)
    overlap_frames: int | None = Field(default=None, ge=0, le=96)
    fps: int | None = Field(default=None, ge=1, le=60)

    unet_name: NameText | None = None
    clip_name: NameText | None = None
    video_vae: NameText | None = None
    audio_vae: NameText | None = None
    steps: int | None = Field(default=None, ge=1, le=100)
    denoise: float | None = Field(default=None, ge=0.0, le=1.0)
    scheduler: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    sampler: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    second_pass: bool | None = None
    second_pass_model: NameText | None = None
    second_pass_high_steps: int | None = Field(default=None, ge=1, le=20)
    video_audio_enabled: bool | None = None
    continue_audio_latent: bool | None = None
    ref_image_size: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] | None = None
    filename_prefix: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None

    @field_validator("width", "height")
    @classmethod
    def _dimension_range(cls, value: int | None) -> int | None:
        if value is not None and not 64 <= value <= 4096:
            raise ValueError("width/height must be between 64 and 4096")
        return value

    @model_validator(mode="after")
    def _check_pairs(self) -> VideoGenerateRequest:
        if (self.width is None) != (self.height is None):
            raise ValueError("width and height must be provided together")
        if (self.input_image_width is None) != (self.input_image_height is None):
            raise ValueError("input_image_width and input_image_height must be provided together")
        if not (self.prompt and self.prompt.strip()) and not self.segment_prompts:
            raise ValueError("prompt or segment_prompts is required")
        return self


__all__ = ["MAX_SEGMENTS", "VideoGenerateRequest", "VideoMaxSeed"]
