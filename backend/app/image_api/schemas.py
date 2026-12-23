"""Request schemas for the ComfyUI image generation API."""

from __future__ import annotations

from typing import Annotated

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, model_validator

# ComfyUI SeedVR2VideoUpscaler seed input max is 2**32 - 1; use one cap for both nodes.
ImageMaxSeed = 2**32 - 1


class ImageUpscaleOptions(BaseModel):
    """SeedVR2 upscale options (all optional; preset defaults fill the gaps)."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    resolution: int | None = Field(default=None, ge=256, le=16384)
    scale: float | None = Field(default=None, gt=1.0, le=8.0)
    max_resolution: int | None = Field(default=None, ge=256, le=16384)
    dit_model: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    vae_model: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    device: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    blocks_to_swap: int | None = Field(default=None, ge=0, le=100)
    swap_io_components: bool | None = None
    offload_device: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    attention_mode: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    color_correction: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] | None = None
    pre_scale_megapixels: float | None = Field(default=None, ge=0.1, le=8.0)
    pre_scale_method: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] | None = None


class ImagePostprocessOptions(BaseModel):
    """Optional LayerColor (brightness/contrast) + LayerFilter (AddGrain) pass."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    brightness: float | None = Field(default=None, ge=0.0, le=4.0)
    contrast: float | None = Field(default=None, ge=0.0, le=4.0)
    saturation: float | None = Field(default=None, ge=0.0, le=4.0)
    grain_power: float | None = Field(default=None, ge=0.0, le=10.0)
    grain_scale: float | None = Field(default=None, ge=0.0, le=10.0)
    grain_sat: float | None = Field(default=None, ge=0.0, le=1.0)


class ImageGenerateRequest(BaseModel):
    """All tunables of the Krea2 白玉 AIO text-to-image workflow."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    preset: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = (
        "krea2-white-marble-t2i"
    )
    checkpoint: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    lora_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    lora_weight: float | None = Field(default=None, ge=-10.0, le=10.0)
    prompt: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=8000),
    ] = Field(
        validation_alias=AliasChoices("prompt", "positive_prompt"),
        description="正向提示词（也可用 positive_prompt）",
    )
    negative_prompt: Annotated[str, StringConstraints(max_length=4000)] = Field(
        default="",
        validation_alias=AliasChoices("negative_prompt", "negative"),
    )
    resolution: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    width: int | None = Field(default=None, ge=64, le=4096)
    height: int | None = Field(default=None, ge=64, le=4096)
    steps: int | None = Field(default=None, ge=1, le=100)
    cfg: float | None = Field(default=None, ge=0.0, le=30.0)
    sampler: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    scheduler: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    seed: int | None = Field(default=None, ge=0, le=ImageMaxSeed)
    batch_size: int | None = Field(default=None, ge=1, le=8)
    denoise: float | None = Field(default=None, ge=0.0, le=1.0)
    upscale: ImageUpscaleOptions | None = None
    postprocess: ImagePostprocessOptions | None = None
    sage_attention: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] | None = None
    filename_prefix: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None

    @model_validator(mode="after")
    def _check_dimensions(self) -> ImageGenerateRequest:
        if (self.width is None) != (self.height is None):
            raise ValueError("width and height must be provided together")
        return self


__all__ = [
    "ImageGenerateRequest",
    "ImagePostprocessOptions",
    "ImageUpscaleOptions",
]
