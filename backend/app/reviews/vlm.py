"""VLM shadow pre-review (Q2, plan v4.7).

The VLM provider is injected via a ``VlmProviderRunner`` Protocol (fake in
tests, Ollama/DashScope adapters in production). Shadow mode only records a
suggestion with evidence; it never changes a pending review status and never
auto-passes or auto-fails a render.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import ValidationError

from ..core.errors import Error
from . import repository
from .models import (
    CheckStatus,
    ReviewGate,
    ReviewVerdict,
    SubjectType,
    VlmCheckResult,
    VlmReviewRequest,
    VlmReviewResult,
)


@runtime_checkable
class VlmProviderRunner(Protocol):
    """Injectable VLM provider (fake in tests, real adapters in production)."""

    def review(self, render_id: str, request: VlmReviewRequest) -> VlmReviewResult:
        ...


def derive_suggestion(checks: list[VlmCheckResult]) -> ReviewVerdict:
    """Suggestion only: any fail -> fail, else any unsure -> unsure."""

    statuses = {check.verdict for check in checks}
    if CheckStatus.FAIL in statuses:
        return ReviewVerdict.FAIL
    if CheckStatus.UNSURE in statuses:
        return ReviewVerdict.UNSURE
    return ReviewVerdict.PASS


def derive_confidence(
    checks: list[VlmCheckResult], provided: float | None = None
) -> float | None:
    """Use provider confidence, else mean of per-item confidences."""

    if provided is not None:
        return provided
    values = [check.confidence for check in checks if check.confidence is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def _invoke_runner(runner: Any, render_id: str, request: VlmReviewRequest) -> Any:
    method = getattr(runner, "review", None)
    if callable(method):
        return method(render_id, request)
    if callable(runner):
        return runner(render_id, request)
    raise Error("vlm_unavailable", 503)


def _shadow_tags(checks: list[VlmCheckResult]) -> list[str]:
    tags: list[str] = []
    for check in checks:
        if check.verdict is CheckStatus.PASS:
            continue
        tag = (check.reason_code or check.name).strip()
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def run_shadow_review(
    db,
    ctx: repository.SubjectContext,
    render_id: str,
    request: VlmReviewRequest,
    runner: Any,
    principal: Any,
    request_id: str | None = None,
) -> VlmReviewResult:
    """Run the injected VLM runner and store a shadow-only review record."""

    if ctx.subject_type is not SubjectType.RENDER:
        raise Error("invalid_input", 422, field="subject_type")

    try:
        raw = _invoke_runner(runner, render_id, request)
    except Error:
        raise
    except Exception as exc:  # provider/runner failure
        raise Error(
            "vlm_failed",
            502,
            error=type(exc).__name__,
            message=str(exc)[:500],
        ) from exc

    try:
        result = VlmReviewResult.model_validate(raw)
    except ValidationError as exc:
        errors = [
            {"loc": list(error.get("loc", ())), "msg": error.get("msg", "")}
            for error in exc.errors()[:10]
        ]
        raise Error("vlm_invalid_response", 502, errors=errors) from exc

    suggested = derive_suggestion(result.checks)
    confidence = derive_confidence(result.checks, result.confidence)
    review_id = repository.new_review_id()
    result_out = result.model_copy(
        update={
            "suggested_verdict": suggested,
            "confidence": confidence,
            "shadow": True,
            "review_id": review_id,
        }
    )

    evidence: dict[str, Any] = result_out.model_dump(mode="json")
    evidence["request"] = request.model_dump(mode="json")
    evidence["requester_agent"] = getattr(principal, "agent", None)
    evidence["http_request_id"] = request_id

    reason_code = next(
        (
            check.reason_code.strip()
            for check in result.checks
            if check.verdict is not CheckStatus.PASS and check.reason_code
        ),
        None,
    )
    repository.record_shadow_review(
        db,
        review_id=review_id,
        subject_type=SubjectType.RENDER,
        subject_id=render_id,
        expected_version=ctx.expected_version,
        gate=ReviewGate.Q2,
        series_id=ctx.series_id,
        verdict=suggested,
        reason_code=reason_code,
        tags=_shadow_tags(result.checks),
        notes=result.summary,
        confidence=confidence,
        evidence=evidence,
        reviewer=f"{result.provider}/{result.model}",
        agent_name=getattr(principal, "agent", None),
        model_name=result.model,
        event_payload={
            "render_id": render_id,
            "provider": result.provider,
            "model": result.model,
            "vlm_request_id": result.request_id,
            "suggested_verdict": suggested.value,
        },
    )
    return result_out
