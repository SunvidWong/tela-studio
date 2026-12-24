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
from ..prompts import shot_qa as shot_qa_template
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


def _effective_request(
    ctx: repository.SubjectContext, request: VlmReviewRequest
) -> VlmReviewRequest:
    updates: dict[str, Any] = {
        "context": {
            **dict(request.context or {}),
            "render_path": ctx.path,
            "series_id": ctx.series_id,
            "expected_version": ctx.expected_version,
        }
    }
    profile = shot_qa_template.normalize_qa_profile(
        request.qa_profile or (request.context or {}).get("qa_profile")
    )
    if (
        profile == shot_qa_template.SHOT_QA_PROFILE
        and not request.checklist
    ):
        updates["checklist"] = list(shot_qa_template.SHOT_QA_CHECKLIST)
        updates["qa_profile"] = shot_qa_template.SHOT_QA_PROFILE
    return request.model_copy(update=updates)


def _safe_message(exc: Exception) -> str:
    text = str(exc)[:500]
    for marker in ("Bearer ", "sk-"):
        if marker in text:
            text = text.split(marker)[0] + "[redacted]"
    return text


def invoke_shadow_runner(
    render_id: str,
    ctx: repository.SubjectContext,
    request: VlmReviewRequest,
    runner: Any,
    principal: Any = None,
    request_id: str | None = None,
) -> VlmReviewResult:
    """Invoke the VLM runner outside any open DB write transaction.

    Provider calls may write to the provider ledger on a separate connection;
    keeping this step transaction-free avoids SQLite write-lock deadlocks.
    """

    if ctx.subject_type is not SubjectType.RENDER:
        raise Error("invalid_input", 422, field="subject_type")

    effective_request = _effective_request(ctx, request)
    try:
        raw = _invoke_runner(runner, render_id, effective_request)
    except Error:
        raise
    except Exception as exc:  # provider/runner failure
        raise Error(
            "vlm_failed",
            502,
            error=type(exc).__name__,
            message=_safe_message(exc),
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
    return result.model_copy(
        update={
            "suggested_verdict": suggested,
            "confidence": confidence,
            "shadow": True,
            "authoritative": False,
            "review_id": repository.new_review_id(),
        }
    )


def store_shadow_result(
    db,
    ctx: repository.SubjectContext,
    render_id: str,
    result_out: VlmReviewResult,
    request: VlmReviewRequest,
    principal: Any = None,
    request_id: str | None = None,
) -> VlmReviewResult:
    """Persist a shadow-only review record for an already invoked result."""

    evidence: dict[str, Any] = result_out.model_dump(mode="json")
    evidence["request"] = request.model_dump(mode="json")
    evidence["requester_agent"] = getattr(principal, "agent", None)
    evidence["http_request_id"] = request_id
    evidence["shadow_only"] = True
    evidence["authoritative"] = False

    reason_code = next(
        (
            check.reason_code.strip()
            for check in result_out.checks
            if check.verdict is not CheckStatus.PASS and check.reason_code
        ),
        None,
    )
    repository.record_shadow_review(
        db,
        review_id=result_out.review_id or repository.new_review_id(),
        subject_type=SubjectType.RENDER,
        subject_id=render_id,
        expected_version=ctx.expected_version,
        gate=ReviewGate.Q2,
        series_id=ctx.series_id,
        verdict=result_out.suggested_verdict,
        reason_code=reason_code,
        tags=_shadow_tags(result_out.checks),
        notes=result_out.summary,
        confidence=result_out.confidence,
        evidence=evidence,
        reviewer=f"{result_out.provider}/{result_out.model}",
        agent_name=getattr(principal, "agent", None),
        model_name=result_out.model,
        event_payload={
            "render_id": render_id,
            "provider": result_out.provider,
            "model": result_out.model,
            "model_snapshot": result_out.model_snapshot,
            "vlm_request_id": result_out.request_id,
            "suggested_verdict": (
                result_out.suggested_verdict.value
                if result_out.suggested_verdict
                else None
            ),
        },
    )
    return result_out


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

    result_out = invoke_shadow_runner(
        render_id, ctx, request, runner, principal, request_id
    )
    return store_shadow_result(
        db, ctx, render_id, result_out, request, principal, request_id
    )
