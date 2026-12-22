"""Strict request contracts for the Library / Cards / Uploads API.

All models forbid extra fields so consent-sensitive or state-machine fields
(for example ``license_evidence`` on a model PATCH, or ``kind``/``status`` on
a character) cannot be smuggled through ``PATCH`` endpoints.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .models import (
    SHA256_RE,
    RecordStatus,
    json_size,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Tiny = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
PathText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]
StatusText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_-]*$"),
]
TriggerWord = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$"),
]

REFERENCE_IMAGE_KEYS = frozenset({"path", "caption", "kind", "label", "notes", "source"})
MAX_REFERENCE_IMAGES = 50


def _clean_string_list(value: Any, field: str, *, max_items: int = 100, max_len: int = 200) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                items = json.loads(text)
            except ValueError as exc:
                raise ValueError(f"{field} must be a list of strings") from exc
            if not isinstance(items, list):
                raise ValueError(f"{field} must be a list of strings")
        else:
            items = [part.strip() for part in text.split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        raise ValueError(f"{field} must be a list of strings")
    result: list[str] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError(f"{field} entries must be strings")
        cleaned = item.strip()
        if not cleaned:
            raise ValueError(f"{field} entries must not be empty")
        if len(cleaned) > max_len:
            raise ValueError(f"{field} entries are too long")
        if cleaned not in result:
            result.append(cleaned)
    if len(result) > max_items:
        raise ValueError(f"{field} has too many entries")
    return result


def _clean_reference_images(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("reference_images must be a list")
    if len(value) > MAX_REFERENCE_IMAGES:
        raise ValueError("too many reference_images")
    result: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, str):
            entry: dict[str, Any] = {"path": item.strip()}
        elif isinstance(item, dict):
            unknown = set(item) - REFERENCE_IMAGE_KEYS
            if unknown:
                raise ValueError(
                    "reference_images entries only allow: "
                    + ", ".join(sorted(REFERENCE_IMAGE_KEYS))
                )
            entry = {}
            for key, raw in item.items():
                if not isinstance(raw, str):
                    raise ValueError(f"reference_images.{key} must be a string")
                cleaned = raw.strip()
                if key == "path":
                    entry[key] = cleaned
                elif cleaned:
                    if len(cleaned) > 500:
                        raise ValueError(f"reference_images.{key} is too long")
                    entry[key] = cleaned
        else:
            raise ValueError("reference_images entries must be a path or an object")
        if not entry.get("path"):
            raise ValueError("reference_images.path is required")
        result.append(entry)
    if json_size(result) > 32000:
        raise ValueError("reference_images is too large")
    return result


def _clean_metadata(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("metadata must be an object")
    if json_size(value) > 16384:
        raise ValueError("metadata is too large")
    return value


def _clean_sha256(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("sha256 must be a string")
    text = value.strip().lower()
    if not SHA256_RE.match(text):
        raise ValueError("sha256 must be 64 lowercase hex characters")
    return text


class CharacterCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    role: Short | None = None
    description: Long | None = None
    appearance: Long | None = None
    prompt_tokens: list[str] = Field(default_factory=list)
    reference_images: list[dict[str, Any]] = Field(default_factory=list)
    voice_id: Tiny | None = None
    tags: list[str] = Field(default_factory=list)
    status: RecordStatus = RecordStatus.ACTIVE
    notes: Long | None = None
    series_id: Tiny | None = None

    @field_validator("prompt_tokens", "tags", mode="before")
    @classmethod
    def _lists(cls, value, info):
        return _clean_string_list(value, info.field_name)

    @field_validator("reference_images", mode="before")
    @classmethod
    def _refs(cls, value):
        return _clean_reference_images(value)


class CharacterUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    role: Short | None = None
    description: Long | None = None
    appearance: Long | None = None
    prompt_tokens: list[str] | None = None
    reference_images: list[dict[str, Any]] | None = None
    voice_id: Tiny | None = None
    tags: list[str] | None = None
    status: RecordStatus | None = None
    notes: Long | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("prompt_tokens", "tags", mode="before")
    @classmethod
    def _lists(cls, value, info):
        if value is None:
            return None
        return _clean_string_list(value, info.field_name)

    @field_validator("reference_images", mode="before")
    @classmethod
    def _refs(cls, value):
        if value is None:
            return None
        return _clean_reference_images(value)

    @model_validator(mode="after")
    def _required_and_non_empty(self):
        fields = set(self.model_fields_set) - {"expected_version"}
        if not fields:
            raise ValueError("no fields to update")
        if "name" in fields and self.name is None:
            raise ValueError("name cannot be null")
        if "status" in fields and self.status is None:
            raise ValueError("status cannot be null")
        if "prompt_tokens" in fields and self.prompt_tokens is None:
            raise ValueError("prompt_tokens cannot be null")
        if "reference_images" in fields and self.reference_images is None:
            raise ValueError("reference_images cannot be null")
        if "tags" in fields and self.tags is None:
            raise ValueError("tags cannot be null")
        return self


class CharacterSimilarityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_ids: list[Tiny] | None = Field(default=None, max_length=50)
    threshold: float | None = Field(default=None, ge=0, le=1)
    mode: str = Field(default="auto")
    include_details: bool = True

    @field_validator("mode", mode="before")
    @classmethod
    def _mode(cls, value):
        text = str(value or "auto").strip().lower()
        if text not in ("auto", "hybrid", "text", "image"):
            raise ValueError("mode must be one of auto, hybrid, text, image")
        return "auto" if text == "hybrid" else text

    @field_validator("candidate_ids")
    @classmethod
    def _candidate_ids(cls, value):
        if value is None:
            return None
        cleaned: list[str] = []
        for item in value:
            text = item.strip()
            if text not in cleaned:
                cleaned.append(text)
        if any(not item for item in cleaned):
            raise ValueError("candidate_ids entries must not be empty")
        return cleaned


class SceneCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    location: Short | None = None
    time_of_day: Tiny | None = None
    lighting: Short | None = None
    description: Long | None = None
    prompt_tokens: list[str] = Field(default_factory=list)
    reference_images: list[dict[str, Any]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    status: RecordStatus = RecordStatus.ACTIVE
    notes: Long | None = None
    series_id: Tiny | None = None

    @field_validator("prompt_tokens", "tags", mode="before")
    @classmethod
    def _lists(cls, value, info):
        return _clean_string_list(value, info.field_name)

    @field_validator("reference_images", mode="before")
    @classmethod
    def _refs(cls, value):
        return _clean_reference_images(value)


class SceneUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    location: Short | None = None
    time_of_day: Tiny | None = None
    lighting: Short | None = None
    description: Long | None = None
    prompt_tokens: list[str] | None = None
    reference_images: list[dict[str, Any]] | None = None
    tags: list[str] | None = None
    status: RecordStatus | None = None
    notes: Long | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("prompt_tokens", "tags", mode="before")
    @classmethod
    def _lists(cls, value, info):
        if value is None:
            return None
        return _clean_string_list(value, info.field_name)

    @field_validator("reference_images", mode="before")
    @classmethod
    def _refs(cls, value):
        if value is None:
            return None
        return _clean_reference_images(value)

    @model_validator(mode="after")
    def _required_and_non_empty(self):
        fields = set(self.model_fields_set) - {"expected_version"}
        if not fields:
            raise ValueError("no fields to update")
        if "name" in fields and self.name is None:
            raise ValueError("name cannot be null")
        if "status" in fields and self.status is None:
            raise ValueError("status cannot be null")
        if "prompt_tokens" in fields and self.prompt_tokens is None:
            raise ValueError("prompt_tokens cannot be null")
        if "reference_images" in fields and self.reference_images is None:
            raise ValueError("reference_images cannot be null")
        if "tags" in fields and self.tags is None:
            raise ValueError("tags cannot be null")
        return self


class ModelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    kind: str | None = None
    path: PathText
    base_model: Short | None = None
    sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    trigger_word: TriggerWord | None = None
    recommended_strength: float | None = Field(default=None, ge=0, le=2)
    license_status: str = "unverified"
    status: StatusText = "registered"
    notes: Long | None = None
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, value):
        if value is None:
            return None
        text = str(value).strip().lower()
        if text not in ("checkpoint", "lora"):
            raise ValueError("kind must be checkpoint or lora")
        return text

    @field_validator("license_status", mode="before")
    @classmethod
    def _license(cls, value):
        if value is None:
            return "unverified"
        text = str(value).strip().lower()
        if text not in ("unverified", "verified", "restricted", "rejected"):
            raise ValueError("invalid license_status")
        return text

    @field_validator("sha256", mode="before")
    @classmethod
    def _sha(cls, value):
        return _clean_sha256(value)

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, value):
        return _clean_string_list(value, "tags")

    @field_validator("metadata", mode="before")
    @classmethod
    def _metadata(cls, value):
        return _clean_metadata(value)


class ModelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    path: PathText | None = None
    base_model: Short | None = None
    sha256: str | None = None
    size_bytes: int | None = Field(default=None, ge=0)
    trigger_word: TriggerWord | None = None
    recommended_strength: float | None = Field(default=None, ge=0, le=2)
    status: StatusText | None = None
    notes: Long | None = None
    tags: list[str] | None = None
    metadata: dict[str, Any] | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("sha256", mode="before")
    @classmethod
    def _sha(cls, value):
        return _clean_sha256(value)

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, value):
        if value is None:
            return None
        return _clean_string_list(value, "tags")

    @field_validator("metadata", mode="before")
    @classmethod
    def _metadata(cls, value):
        if value is None:
            return None
        return _clean_metadata(value)

    @model_validator(mode="after")
    def _non_empty(self):
        fields = set(self.model_fields_set) - {"expected_version"}
        if not fields:
            raise ValueError("no fields to update")
        for required in ("name", "path", "status", "tags", "metadata", "sha256", "size_bytes"):
            if required in fields and getattr(self, required) is None:
                raise ValueError(f"{required} cannot be null")
        return self


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    content_type: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] | None = None
    data_base64: Annotated[str, StringConstraints(min_length=1)]
    source: Tiny | None = "upload"
    episode_id: Tiny | None = None
    notes: Long | None = None
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tags", mode="before")
    @classmethod
    def _tags(cls, value):
        return _clean_string_list(value, "tags")

    @field_validator("metadata", mode="before")
    @classmethod
    def _metadata(cls, value):
        return _clean_metadata(value)


class CScanRunRequest(BaseModel):
    """Parameters for an admin-triggered C: zero-write scan (fixed script args)."""

    model_config = ConfigDict(extra="forbid")

    hours: int = Field(default=24, ge=1, le=720)
    max_list: int = Field(default=100, ge=1, le=1000)
    # Default is read-only: do not move the baseline unless explicitly asked.
    update_baseline: bool = False


class BackupRunRequest(BaseModel):
    """Parameters for an admin-triggered daily backup / restore verification."""

    model_config = ConfigDict(extra="forbid")

    force: bool = False
    verify_only: bool = False


class DailyReportRequest(BaseModel):
    """Generate (and optionally push) the daily operations report."""

    model_config = ConfigDict(extra="forbid")

    day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    push: bool = True


class GpuLeaseCreateRequest(BaseModel):
    """Request a GPU lease through the shared core GpuLeaseManager."""

    model_config = ConfigDict(extra="forbid")

    job_type: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=64,
            pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
        ),
    ]
    target: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=200,
            pattern=r"^[^\x00-\x1f\x7f]+$",
        ),
    ]
    vram_mb: int = Field(gt=0, le=1_048_576)
    mode: Literal["shared", "exclusive"] = "shared"
    preemptible: bool = False
    ttl_sec: int = Field(default=60, ge=1, le=3600)
    gpu_index: int | None = Field(default=None, ge=0, le=31)


class LicenseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    license_status: str
    evidence: Any | None = None
    notes: Long | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("license_status", mode="before")
    @classmethod
    def _license(cls, value):
        if not isinstance(value, str):
            raise ValueError("license_status must be a string")
        text = value.strip().lower()
        if text not in ("unverified", "verified", "restricted", "rejected"):
            raise ValueError(
                "license_status must be verified, restricted, rejected or unverified"
            )
        return text

    @field_validator("evidence", mode="before")
    @classmethod
    def _evidence(cls, value):
        if value is None:
            return None
        if not isinstance(value, (str, dict, list)):
            raise ValueError("evidence must be a string, object or list")
        if isinstance(value, str):
            if len(value) > 8000:
                raise ValueError("evidence is too long")
            return value.strip()
        if json_size(value) > 16384:
            raise ValueError("evidence is too large")
        return value
