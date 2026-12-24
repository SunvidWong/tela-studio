"""Pydantic contracts for the Review Center (Q0-Q3 + Q1a, plan v4.7).

The models cover:
- polymorphic review subjects (``prompt`` / ``render`` / ``cut``),
- gates ``Q0`` / ``Q1`` / ``Q1a`` / ``Q2`` / ``Q3``,
- verdicts ``pass`` / ``fail`` / ``unsure`` / ``pass-flagged``,
- shadow-only VLM review requests/results (never authoritative),
- per-item technical check results for Q0/Q1/Q1a.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StringConstraints,
    field_validator,
)

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ReviewGate(StrEnum):
    Q0 = "Q0"
    Q1 = "Q1"
    Q1A = "Q1a"
    Q2 = "Q2"
    Q3 = "Q3"


class SubjectType(StrEnum):
    PROMPT = "prompt"
    RENDER = "render"
    CUT = "cut"


class ReviewVerdict(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNSURE = "unsure"
    PASS_FLAGGED = "pass-flagged"


class CheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNSURE = "unsure"


class ReviewStatus(StrEnum):
    PENDING = "pending"
    DECIDED = "decided"
    SHADOW = "shadow"
    SUPERSEDED = "superseded"


class ReviewMode(StrEnum):
    MANUAL = "manual"
    AUTO = "auto"
    VLM_SHADOW = "vlm_shadow"


class CheckItem(BaseModel):
    """One technical check item (Q0 / Q1 / Q1a)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    status: CheckStatus
    measured: Any = None
    threshold: Any = None
    message: str = ""


class GateCheckReport(BaseModel):
    """Framework result returned by Q0/Q1/Q1a helper functions."""

    gate: ReviewGate
    verdict: ReviewVerdict
    passed: bool
    blocked: bool = False
    needs_human_review: bool = False
    checks: list[CheckItem] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    review_id: str | None = None
    subject_type: SubjectType | None = None
    subject_id: str | None = None
    expected_version: int | None = None


class ReviewCreate(BaseModel):
    """Create a review record (usually a pending queue item)."""

    model_config = ConfigDict(extra="forbid")

    subject_type: SubjectType
    subject_id: Text
    expected_version: PositiveInt
    gate: ReviewGate
    verdict: ReviewVerdict | None = None
    reason_code: str | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence: dict[str, Any] = Field(default_factory=dict)
    reviewer: str | None = None
    agent_name: str | None = None
    model_name: str | None = None
    contact_sheet_url: str | None = None

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        return [tag.strip() for tag in value if tag and tag.strip()]


class VerdictRequest(BaseModel):
    """Submit a verdict for a pending review.

    ``subject_type`` / ``subject_id`` / ``gate`` are optional double-checks of
    the review row (the REST plan lists them in the body); when present they
    must match the row addressed by the URL.
    """

    model_config = ConfigDict(extra="forbid")

    expected_version: PositiveInt
    verdict: ReviewVerdict
    subject_type: SubjectType | None = None
    subject_id: Text | None = None
    gate: ReviewGate | None = None
    reason_code: str | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence: dict[str, Any] = Field(default_factory=dict)
    reviewer: Text
    agent_name: Text | None = None
    model_name: Text | None = None

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        return [tag.strip() for tag in value if tag and tag.strip()]


class VlmReviewRequest(BaseModel):
    """Request to run a shadow VLM review for a render."""

    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    model: str | None = None
    checklist: list[str] | None = None
    qa_profile: Literal["default", "shot_qa"] | None = None
    frames: list[str] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)


class VlmCheckResult(BaseModel):
    """One checklist item returned by the VLM (strict JSON)."""

    model_config = ConfigDict(extra="forbid")

    name: Text
    verdict: CheckStatus
    reason: str | None = None
    reason_code: str | None = None
    timecode: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    confidence: float | None = Field(default=None, ge=0, le=1)


class VlmReviewResult(BaseModel):
    """Strict JSON output of a VLM shadow pre-review.

    Shadow mode only records suggestions; it never sets an authoritative
    pass/fail on the render or changes a pending review's status.
    """

    model_config = ConfigDict(extra="forbid")

    provider: Text
    model: Text
    request_id: Text
    model_snapshot: str | None = None
    checks: list[VlmCheckResult] = Field(min_length=1)
    confidence: float | None = Field(default=None, ge=0, le=1)
    summary: str | None = None
    suggested_verdict: ReviewVerdict | None = None
    shadow: bool = True
    authoritative: bool = False
    review_id: str | None = None
    usage: dict[str, Any] | None = None
    cost_microcredits: int | None = None


class ReviewRecord(BaseModel):
    """Stored review record as returned by the REST API."""

    id: str
    subject_type: SubjectType
    subject_id: str
    expected_version: int
    gate: ReviewGate
    status: ReviewStatus
    mode: ReviewMode
    authoritative: bool
    verdict: ReviewVerdict | None = None
    reason_code: str | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None
    confidence: float | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    reviewer: str | None = None
    agent_name: str | None = None
    model_name: str | None = None
    series_id: str | None = None
    contact_sheet_url: str | None = None
    supersedes_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


def verdict_from_checks(checks: list[CheckItem]) -> ReviewVerdict:
    """Aggregate per-item checks: any fail -> fail, else any unsure -> unsure."""

    statuses = {check.status for check in checks}
    if CheckStatus.FAIL in statuses:
        return ReviewVerdict.FAIL
    if CheckStatus.UNSURE in statuses:
        return ReviewVerdict.UNSURE
    return ReviewVerdict.PASS


GATE_BLOCKS = {
    ReviewGate.Q0: True,
    ReviewGate.Q1: False,
    ReviewGate.Q1A: False,
    ReviewGate.Q2: False,
    ReviewGate.Q3: True,
}

# Q3 blocks delivery only (never rendering); Q0 blocks rendering.
GATE_BLOCKS_DELIVERY = {
    ReviewGate.Q0: False,
    ReviewGate.Q1: False,
    ReviewGate.Q1A: False,
    ReviewGate.Q2: False,
    ReviewGate.Q3: True,
}
