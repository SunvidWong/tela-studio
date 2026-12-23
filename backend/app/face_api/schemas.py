"""Request schemas for the video face swap / face edit API."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, field_validator

FaceSwapMode = Literal["refine", "swap", "replace"]
FaceSelectMode = Literal[
    "largest_face",
    "smallest_face",
    "left_most",
    "right_most",
    "top_most",
    "bottom_most",
    "centre_most",
    "detector_score",
]
CanvasMode = Literal["manual", "auto_no_downscale", "auto_capped_768"]
IdentityModel = Literal["clip_vision"]

FaceSwapMaxSeed = 2**32 - 1
MAX_CUTS = 500
MAX_SHOT_OPTIONS = 200


class FaceSwapShotOption(BaseModel):
    """Optional per-shot overrides (0-based shot index)."""

    model_config = ConfigDict(extra="forbid")

    shot: int = Field(ge=0, le=999)
    denoise: float | None = Field(default=None, ge=0.05, le=0.95)
    face_select: FaceSelectMode | None = None
    face_select_index: int | None = Field(default=None, ge=0, le=15)


class FaceSwapJobRequest(BaseModel):
    """Parameters for ``POST /api/v1/face-swap/jobs``."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source_video: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] = Field(
        validation_alias=AliasChoices("source_video", "source_artifact_id", "video"),
        description="源视频的 library_asset id（可先经 /library/uploads 上传）",
    )
    mode: FaceSwapMode = Field(default="refine", description="refine=修脸 / swap=换脸 / replace=换人（暂 501）")
    reference_image: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] | None = Field(
        default=None,
        validation_alias=AliasChoices("reference_image", "reference_artifact_id"),
        description="换脸参考脸图的 library_asset id；修脸可为空=用本人脸 crop",
    )
    auto_shot_split: bool = True
    cuts: list[int] | None = Field(default=None, max_length=MAX_CUTS, description="手动切点帧号列表（自动分镜关闭时用）")
    cut_threshold: float = Field(default=27.0, ge=1.0, le=100.0)

    denoise: float | None = Field(default=None, ge=0.05, le=0.95)
    steps: int = Field(default=8, ge=1, le=50)
    seed: int | None = Field(default=42, ge=0, le=FaceSwapMaxSeed)
    canvas: int = Field(default=512, ge=128, le=1344)
    canvas_mode: CanvasMode = "manual"
    crop_factor: float = Field(default=2.5, ge=1.2, le=8.0)
    feather: int = Field(default=24, ge=0, le=256)
    mask_dilation: int = Field(default=24, ge=0, le=256)
    colour_match: float = Field(default=1.0, ge=0.0, le=2.0)
    blend: float = Field(default=1.0, ge=0.0, le=1.0)
    confidence: float = Field(default=0.35, ge=0.05, le=0.95)
    smooth_window: int = Field(default=21, ge=1, le=201)
    size_smooth_window: int = Field(default=51, ge=1, le=201)
    face_select: FaceSelectMode = "largest_face"
    face_select_index: int = Field(default=0, ge=0, le=15)
    identity_track: bool = False
    identity_model: IdentityModel = "clip_vision"
    detector: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] = "face_yolov8m.pt"

    prompt: Annotated[str, StringConstraints(max_length=8000)] | None = None
    unet: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    lora: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    clip_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    video_vae: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None
    audio_vae: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] | None = None

    shot_options: list[FaceSwapShotOption] = Field(default_factory=list, max_length=MAX_SHOT_OPTIONS)
    consent_confirmed: bool = False

    @field_validator("identity_track")
    @classmethod
    def _identity_track_unsupported(cls, value: bool) -> bool:
        if value:
            raise ValueError(
                "identity_track=true is not supported in this version: the workflow does not wire "
                "H3FaceTrackCrop identity_reference / CLIPVisionLoader; leave identity_track=false"
            )
        return value

    @field_validator("canvas")
    @classmethod
    def _canvas_multiple_of_32(cls, value: int) -> int:
        if value % 32 != 0:
            raise ValueError("canvas must be a multiple of 32 (H3FaceTrackCrop canvas step)")
        return value

    @field_validator("cuts")
    @classmethod
    def _normalize_cuts(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        cleaned: list[int] = []
        for item in value:
            if item <= 0:
                raise ValueError("cuts must be positive frame indices")
            if item not in cleaned:
                cleaned.append(int(item))
        return sorted(cleaned)

    @field_validator("shot_options")
    @classmethod
    def _unique_shot_options(cls, value: list[FaceSwapShotOption]) -> list[FaceSwapShotOption]:
        seen: set[int] = set()
        for option in value:
            if option.shot in seen:
                raise ValueError("shot_options contains duplicate shot indexes")
            seen.add(option.shot)
        return sorted(value, key=lambda item: item.shot)


__all__ = [
    "FaceSelectMode",
    "FaceSwapJobRequest",
    "FaceSwapMaxSeed",
    "FaceSwapMode",
    "FaceSwapShotOption",
]
