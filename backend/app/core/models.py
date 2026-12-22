from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AudioPolicy(StrEnum):
    NATIVE = "native"
    NATIVE_MUSIC_OFF = "native_music_off"
    EXTERNAL_DUB = "external_dub"


class TrackType(StrEnum):
    NATIVE = "native"
    DIALOGUE = "dialogue"
    MUSIC = "music"
    SFX = "sfx"


class TrackRef(BaseModel):
    type: TrackType
    asset_id: Text
    version: PositiveInt


class EpisodeCutTracks(BaseModel):
    expected_version: PositiveInt
    tracks: list[TrackRef]


class PromptTask(BaseModel):
    id: str
    shot_id: str
    type: str
    status: str
    expected_version: PositiveInt
    prompt: str | None = None
    lease_expires_at: float | None = None
    series_id: str | None = None
    episode_id: str | None = None
    source: str | None = None
    skill_version: str | None = None
    author_agent: str | None = None
    provider: str | None = None
    model: str | None = None
    request_id: str | None = None
    validation: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None
    created_at: str | None = None


class Lease(BaseModel):
    lease_token: str
    expires_at: float


class Claim(Lease):
    expected_version: PositiveInt
    nonce: str
    signature: str


class Heartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lease_token: Text


class Submission(Heartbeat):
    expected_version: PositiveInt
    source: Literal["h3-prompt-writing"]
    skill_version: Text
    nonce: Text
    signature: Text
    prompt: Text
    provider: Text | None = None
    model: Text | None = None


class GpuLeaseRequest(BaseModel):
    job_type: Text
    target: Text
    vram_mb: PositiveInt
    mode: Literal["shared", "exclusive"] = "shared"
    preemptible: bool = False
    # Optional physical GPU index (0-based, None means the default GPU 0).
    gpu_index: int | None = Field(default=None, ge=0, le=31)


class GpuLeaseGrant(Lease):
    request: GpuLeaseRequest


class ApprovalRequest(BaseModel):
    id: str
    type: str
    target: str
    requested_by: str
    status: str = "pending"


class ProviderCall(BaseModel):
    id: str
    provider: str
    model: str
    request_id: str
    status: str
    cost: float = Field(default=0, ge=0)


class ApiError(BaseModel):
    code: str
    message: str
    details: dict = Field(default_factory=dict)
    request_id: str


class Conflict(ApiError):
    code: Literal[
        "stale_version",
        "lease_expired",
        "idempotency_conflict",
        "already_claimed",
        "gpu_busy",
    ]
