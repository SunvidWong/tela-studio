"""REST endpoints for H3 prompt compilation, validation, coaching and QA template.

Routes (all require the ``read`` scope; pure computation, no DB writes):

- ``POST /api/v1/prompts/compile`` - compile or patch an H3 prompt.
- ``POST /api/v1/prompts/validate`` - validate hard structure + risk scan.
- ``POST /api/v1/prompts/coach`` - extract format anchors / guard an expansion.
- ``GET  /api/v1/prompts/shot-qa`` - six-item per-shot QA reviewer template.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from ..core.auth import Principal, require
from ..core.errors import Error
from . import coach, h3_compile, shot_qa
from .schemas import (
    H3CompileRequest,
    H3CompileResponse,
    H3ValidateRequest,
    H3ValidateResponse,
    PromptCoachRequest,
    PromptCoachResponse,
    ShotQaTemplateResponse,
)

router = APIRouter(prefix="/api/v1", tags=["prompts"])

Reader = Annotated[Principal, Depends(require("read"))]


@router.post("/prompts/compile", response_model=H3CompileResponse)
def compile_prompt(user: Reader, body: H3CompileRequest):
    """Compile a new H3 prompt or patch an existing one in place."""

    del user
    payload = body.model_dump(mode="json", exclude_none=False)
    # ``references`` is always present; drop unused optional fields that would
    # otherwise look like explicit values to the compiler.
    for key in ("shots", "description", "prompt", "soundscape", "music", "task_types"):
        if payload.get(key) is None:
            payload.pop(key, None)
    try:
        result = h3_compile.compile_or_patch(payload)
    except h3_compile.H3CompileError as exc:
        raise Error(
            "invalid_input",
            422,
            message=str(exc),
            reason=exc.code,
            fields=["prompt"],
        ) from exc
    return H3CompileResponse(**result.to_dict())


@router.post("/prompts/validate", response_model=H3ValidateResponse)
def validate_prompt(user: Reader, body: H3ValidateRequest):
    """Validate H3 prompt structure, dialogue tags and material limits."""

    del user
    result = h3_compile.validate_h3_prompt(
        body.prompt,
        mode=body.mode,
        duration=body.duration,
        dialogue=body.dialogue,
        images=body.images,
        audios=body.audios,
        videos=body.videos,
        files=body.files,
    )
    risks = h3_compile.scan_h3_risks(body.prompt) if body.include_risks else []
    return H3ValidateResponse(
        ok=result.ok,
        mode=result.mode,
        issues=result.issues,
        warnings=result.warnings,
        needs_rebuild=h3_compile.compiled_h3_prompt_needs_rebuild(body.prompt),
        risks=risks,
    )


@router.post("/prompts/coach", response_model=PromptCoachResponse)
def coach_prompt(user: Reader, body: PromptCoachRequest):
    """Extract format anchors and optionally guard one expansion candidate."""

    del user
    anchors = coach.extract_format_anchors(body.original)
    rules = (
        coach.build_format_rules(
            body.original, kind=body.kind, duration=body.duration, anchors=anchors
        )
        if body.include_rules
        else None
    )
    if body.candidate is None:
        return PromptCoachResponse(
            ok=True,
            anchors=anchors,
            missing=[],
            reasoning_dump=False,
            break_reason=None,
            needs_retry=False,
            feedback=None,
            note=None,
            rules=rules,
        )
    check = coach.guard_expansion(body.original, body.candidate)
    return PromptCoachResponse(
        ok=check.ok,
        anchors=check.anchors,
        missing=check.missing,
        reasoning_dump=check.reasoning_dump,
        break_reason=check.break_reason,
        needs_retry=check.needs_retry,
        feedback=check.feedback,
        note=check.note,
        rules=rules,
    )


@router.get("/prompts/shot-qa", response_model=ShotQaTemplateResponse)
def shot_qa_template(user: Reader):
    """Return the six-item per-shot QA checklist and system prompt template."""

    del user
    return ShotQaTemplateResponse(
        profile=shot_qa.SHOT_QA_PROFILE,
        checklist=list(shot_qa.SHOT_QA_CHECKLIST),
        items=shot_qa.shot_qa_items_payload(),
        system_prompt=shot_qa.SHOT_QA_SYSTEM_PROMPT,
        checklist_text=shot_qa.format_shot_qa_checklist(),
    )


__all__ = ["router"]
