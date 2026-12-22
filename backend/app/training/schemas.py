"""Strict request/response contracts for the Training Skill API (plan v4.7).

All request models forbid extra fields, trim strings and bound sizes so the
API rejects malformed or oversized payloads with the unified 422 error shape.
Config dictionaries keep an allowance for trainer-specific keys but still
validate the known training knobs (rank/alpha/steps/lr/batch/num_ctx/...).
"""

from __future__ import annotations

import json
import re
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Semver = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=5,
        max_length=64,
        pattern=(
            r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
            r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
        ),
    ),
]
TriggerWord = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    ),
]
Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=2,
        max_length=80,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
    ),
]
Sha256Like = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=8, max_length=128)
]


class DatasetKind(StrEnum):
    STYLE = "style"
    CHARACTER = "character"
    CONCEPT = "concept"
    FIRST_FRAME = "first_frame"
    VIDEO = "video"


class ItemSourceType(StrEnum):
    RENDER = "render"
    FF = "ff"
    CHARACTER = "character"
    ASSET = "asset"


class Split(StrEnum):
    TRAIN = "train"
    VAL = "val"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CHECKPOINTING = "checkpointing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_JOB_STATUSES = frozenset(
    {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}
)


class SkillKind(StrEnum):
    LORA = "lora"
    BAKED_CHECKPOINT = "baked_checkpoint"


class SkillStatus(StrEnum):
    DRAFT = "draft"
    EVALUATED = "evaluated"
    PROMOTED = "promoted"
    RETIRED = "retired"


def _json_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, sort_keys=True))
    except (TypeError, ValueError):
        return -1


def _clean_string_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        items = (
            json.loads(text)
            if text.startswith("[")
            else [part.strip() for part in text.split(",")]
        )
        if not isinstance(items, list):
            raise ValueError(f"{field} must be a list of strings")
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        raise ValueError(f"{field} must be a list of strings")
    result: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError(f"{field} entries must be strings")
        text = item.strip()
        if not text:
            raise ValueError(f"{field} entries must not be empty")
        if len(text) > 200:
            raise ValueError(f"{field} entries are too long")
        result.append(text)
    if len(result) > 100:
        raise ValueError(f"{field} has too many entries")
    return result


class DatasetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    series_id: Text | None = Field(
        default=None, validation_alias=AliasChoices("series_id", "series")
    )
    kind: DatasetKind = Field(
        validation_alias=AliasChoices("kind", "type", "dataset_type")
    )
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    license: Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)] | None = None
    consent: Any = None

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, value):
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("consent")
    @classmethod
    def _consent(cls, value):
        if value is not None and _json_size(value) > 16384:
            raise ValueError("consent is too large")
        return value


class DatasetItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: ItemSourceType
    source_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    source_review_id: Text | None = None
    split: Split | None = None
    negative: bool = False
    caption: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] | None = None
    tags: list[str] = Field(default_factory=list)
    path: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None

    @field_validator("source_type", mode="before")
    @classmethod
    def _source_type(cls, value):
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("tags")
    @classmethod
    def _tags(cls, value):
        cleaned: list[str] = []
        for tag in value:
            text = tag.strip()
            if not text:
                continue
            if len(text) > 64:
                raise ValueError("tag is too long")
            if text not in cleaned:
                cleaned.append(text)
        if len(cleaned) > 50:
            raise ValueError("too many tags")
        return cleaned


class SnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class JobConfig(BaseModel):
    """Training config knobs; unknown extra keys are retained for trainers."""

    model_config = ConfigDict(extra="allow")

    rank: int | None = Field(default=None, ge=1, le=512)
    alpha: float | None = Field(default=None, ge=0, le=2048)
    steps: int | None = Field(default=None, ge=1, le=1_000_000)
    lr: float | None = Field(default=None, gt=0, le=1)
    batch: int | None = Field(default=None, ge=1, le=1024)
    batch_size: int | None = Field(default=None, ge=1, le=1024)
    num_ctx: int | None = Field(default=None, ge=1024, le=1_048_576)
    epochs: int | None = Field(default=None, ge=1, le=1000)
    seed: int | None = Field(default=None, ge=0, le=2_147_483_647)
    resolution: int | None = Field(default=None, ge=64, le=8192)
    gradient_checkpointing: bool | None = None
    quant: str | None = Field(default=None, max_length=40)
    simulate: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _check_ctx(self):
        # H3/Qwen LoRA smoke runs start at 8k-16k context (plan v4.7 §10/11).
        values = self.model_dump(exclude_none=True)
        for key in values:
            if isinstance(key, str) and any(
                marker in key.lower()
                for marker in ("secret", "password", "api_key", "apikey", "credential")
            ):
                raise ValueError(f"config key {key!r} is not allowed")
        return self


class GpuSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vram_mb: int = Field(default=80000, ge=1, le=200000)
    mode: Literal["shared", "exclusive"] = "exclusive"
    preemptible: bool = False


class TrainingJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: Text
    skill_type: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)] | None = None
    skill_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] | None = None
    base_model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    base_checkpoint: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)] | None = None
    trainer_adapter: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] = "fake-trainer"
    trainer_version: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None
    env_lock: dict[str, Any] | str | None = None
    config: JobConfig = Field(default_factory=JobConfig)
    priority: int = Field(default=0, ge=-100, le=100)
    budget: dict[str, Any] | float | int | None = None
    gpu: GpuSpec = Field(default_factory=GpuSpec)
    approval_request_id: Text | None = None
    require_approval: bool = False
    auto_start: bool = True

    @field_validator("skill_type", mode="before")
    @classmethod
    def _skill_type(cls, value):
        if value is None:
            return None
        text = str(value).strip().lower()
        if not re.match(r"^[a-z][a-z0-9_-]{1,39}$", text):
            raise ValueError("invalid skill_type")
        return text

    @model_validator(mode="after")
    def _base_model(self):
        if not self.base_model and not self.base_checkpoint:
            raise ValueError("base_model or base_checkpoint is required")
        if isinstance(self.budget, (int, float)) and not isinstance(self.budget, bool):
            if self.budget < 0:
                raise ValueError("budget must be non-negative")
        if isinstance(self.budget, dict) and _json_size(self.budget) > 16384:
            raise ValueError("budget is too large")
        return self


class JobCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None


class JobRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    auto_start: bool = True
    config: JobConfig | None = None


class QualitySamplePair(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] | None = None
    base_image: Text
    candidate_image: Text


class EvalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    eval_set: list[Text] | None = None
    seed: int | None = Field(default=None, ge=0, le=2_147_483_647)
    skill_id: Text | None = None
    baseline_metrics: dict[str, float] | None = None
    reviewer: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    blind_review: bool = True
    sample_pairs: list[QualitySamplePair] | None = None
    samples_manifest: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None

    @field_validator("eval_set")
    @classmethod
    def _eval_set(cls, value):
        if value is None:
            return None
        if not 10 <= len(value) <= 20:
            raise ValueError("eval_set must contain 10-20 holdout prompts")
        for prompt in value:
            if len(prompt) > 4000:
                raise ValueError("eval prompt is too long")
        return value

    @field_validator("baseline_metrics")
    @classmethod
    def _baseline(cls, value):
        if value is None:
            return None
        if len(value) > 20:
            raise ValueError("too many baseline metrics")
        for key, number in value.items():
            if not isinstance(key, str) or len(key) > 64:
                raise ValueError("invalid baseline metric name")
            if not isinstance(number, (int, float)) or isinstance(number, bool):
                raise ValueError("baseline metric values must be numbers")
        return value

    @field_validator("sample_pairs")
    @classmethod
    def _sample_pairs(cls, value):
        if value is None:
            return None
        if len(value) > 64:
            raise ValueError("sample_pairs supports at most 64 pairs")
        ids = [pair.id for pair in value if pair.id]
        if len(ids) != len(set(ids)):
            raise ValueError("sample_pairs ids must be unique")
        return value


class SkillCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    kind: SkillKind = Field(
        default=SkillKind.LORA,
        validation_alias=AliasChoices("kind", "type", "skill_kind"),
    )
    base_model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    training_job_id: Text | None = Field(
        default=None,
        validation_alias=AliasChoices("training_job_id", "job_id", "parent_job_id"),
    )
    dataset_id: Text | None = Field(
        default=None,
        validation_alias=AliasChoices("dataset_id", "parent_dataset_id"),
    )
    config_hash: Sha256Like | None = None
    model_sha256: Sha256Like | None = None
    semver: Semver
    trigger_word: TriggerWord
    recommended_strength: float = Field(default=0.8, ge=0, le=2)
    compatible_engine_versions: list[str] | str | None = None
    known_failures: list[str] | str | None = None
    prohibited_uses: list[str] | str | None = None
    license: Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)] | None = None
    status: SkillStatus = SkillStatus.DRAFT
    eval_id: Text | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, value):
        if isinstance(value, str):
            text = value.strip().lower().replace("-", "_").replace(" ", "_")
            if text in ("lora", "baked", "baked_checkpoint", "checkpoint"):
                return "baked_checkpoint" if text in ("baked", "baked_checkpoint", "checkpoint") else "lora"
            return text
        return value

    @field_validator("compatible_engine_versions", "known_failures", "prohibited_uses", mode="before")
    @classmethod
    def _lists(cls, value, info):
        return _clean_string_list(value, info.field_name)

    @model_validator(mode="after")
    def _check_status(self):
        if self.status not in (SkillStatus.DRAFT, SkillStatus.EVALUATED):
            raise ValueError("status must be draft or evaluated on creation")
        return self


class SkillPatch(BaseModel):
    """Metadata-only patch for a skill (never kind/base_model/status/eval state)."""

    model_config = ConfigDict(extra="forbid")

    trigger_word: TriggerWord | None = None
    recommended_strength: float | None = Field(default=None, ge=0, le=2)
    compatible_engine_versions: list[str] | str | None = None
    known_failures: list[str] | str | None = None
    prohibited_uses: list[str] | str | None = None
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None
    tags: list[str] | str | None = None
    license: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)] | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator(
        "compatible_engine_versions", "known_failures", "prohibited_uses", mode="before"
    )
    @classmethod
    def _lists(cls, value, info):
        if value is None:
            return None
        return _clean_string_list(value, info.field_name)

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, value):
        if value is None:
            return None
        items = _clean_string_list(value, "tags")
        for item in items:
            if len(item) > 60:
                raise ValueError("tags entries are too long")
        if len(items) > 30:
            raise ValueError("tags has too many entries")
        return items

    @model_validator(mode="after")
    def _check_fields(self):
        fields = set(self.model_fields_set) - {"expected_version"}
        if not fields:
            raise ValueError("no fields to update")
        for required in (
            "trigger_word",
            "recommended_strength",
            "compatible_engine_versions",
            "known_failures",
            "prohibited_uses",
            "tags",
            "license",
        ):
            if required in fields and getattr(self, required) is None:
                raise ValueError(f"{required} cannot be null")
        return self


class PromoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    approval_request_id: Text | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class BakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    expected_version: int | None = Field(default=None, ge=1)
    base_checkpoint: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None
    quant: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] = Field(
        default="int4", validation_alias=AliasChoices("quant", "quantization")
    )

    @field_validator("quant", mode="before")
    @classmethod
    def _quant(cls, value):
        if value is None:
            return "int4"
        text = str(value).strip().lower()
        if text not in ("int4", "nvfp4"):
            raise ValueError("quant must be int4 or nvfp4")
        return text


class RetireRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class BlindReviewPairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=64,
            pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
        ),
    ] | None = None
    prompt: Annotated[str, StringConstraints(max_length=4000)] = ""
    base_image: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]
    candidate_image: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)
    ]


class BlindReviewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] = (
        "Tela training A/B blind review"
    )
    job_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    skill_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    series_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    pairs: list[BlindReviewPairIn] = Field(min_length=1, max_length=64)

    @field_validator("pairs")
    @classmethod
    def _pair_ids(cls, value):
        pair_ids: list[str] = []
        for index, pair in enumerate(value):
            pair_id = pair.id or f"pair_{index + 1:03d}"
            if pair_id in pair_ids:
                raise ValueError(f"duplicate pair id: {pair_id}")
            pair_ids.append(pair_id)
        return value


class BlindReviewVoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    vote: Literal["a", "b", "tie", "both_bad", "skip"]
