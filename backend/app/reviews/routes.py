"""FastAPI routes for the Review Center (prefix ``/api/v1``).

Implemented routes:
- ``GET  /api/v1/reviews/queue`` (read scope)
- ``POST /api/v1/reviews`` (review scope; opens a pending Q0/Q1/Q1a/Q2/Q3
  review row, optimistic ``expected_version`` lock, never auto-passes)
- ``GET  /api/v1/reviews/{id}`` (read scope)
- ``POST /api/v1/reviews/{id}/verdict`` (review scope, required
  ``Idempotency-Key``, optimistic ``expected_version`` lock, 409 stale)
- ``POST /api/v1/renders/{id}/vlm-review`` (review scope, injected VLM runner,
  shadow-only record)
- ``GET  /api/v1/episodes/{ep}/audit-report`` (read scope)
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from ..core import idempotency
from ..core.auth import Principal, require
from ..core.errors import Error
from ..core.models import ApiError
from . import audit, migrations, repository, vlm
from .models import (
    ReviewCreate,
    ReviewGate,
    ReviewRecord,
    ReviewStatus,
    SubjectType,
    VerdictRequest,
    VlmReviewRequest,
    VlmReviewResult,
)

router = APIRouter(prefix="/api/v1", responses={409: {"model": ApiError}, 422: {"model": ApiError}})

Reader = Annotated[Principal, Depends(require("read"))]
Reviewer = Annotated[Principal, Depends(require("review"))]
RequiredKey = Annotated[str, Header(alias="Idempotency-Key", max_length=256)]
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]


def _database(request: Request):
    database = request.app.state.db
    migrations.ensure_schema(database)
    return database


def get_vlm_runner(request: Request) -> Any:
    """Return the injected VLM runner (``app.state.vlm_runner``).

    Accepts either an object with a ``review(render_id, request)`` method or a
    plain callable; tests inject a fake here and production injects a real
    provider adapter. Dependency overrides also work.
    """

    runner = getattr(request.app.state, "vlm_runner", None)
    if runner is None:
        raise Error("vlm_unavailable", 503)
    return runner


@router.get("/reviews/queue", response_model=list[ReviewRecord])
def review_queue(
    request: Request,
    user: Reader,
    subject_type: SubjectType | None = None,
    gate: ReviewGate | None = None,
    status: ReviewStatus | None = None,
):
    database = _database(request)
    with database.connect() as db:
        return repository.list_queue(
            db,
            subject_type=subject_type,
            gate=gate,
            status=status,
            series=user.series,
        )


@router.post("/reviews", response_model=ReviewRecord, status_code=201)
def create_review(
    request: Request,
    user: Reviewer,
    body: ReviewCreate,
    key: OptionalKey = None,
):
    """Open a pending review row for a prompt/render/cut subject version.

    Creation always yields a ``pending`` manual review; verdicts (including
    Q2/Q3) still require ``POST /reviews/{id}/verdict`` from a human reviewer.
    """

    if body.verdict is not None:
        raise Error(
            "invalid_input",
            422,
            fields=["verdict"],
            message="reviews are opened pending; submit a verdict via /reviews/{id}/verdict",
            gate=str(body.gate),
        )
    database = _database(request)
    content = [request.method, request.url.path, body.model_dump(mode="json")]
    with database.write() as db:

        def action():
            ctx = repository.resolve_subject(db, body.subject_type, body.subject_id)
            user.check(ctx.series_id)
            record = repository.open_review(
                db,
                body.subject_type,
                body.subject_id,
                body.gate,
                body.expected_version,
                contact_sheet_url=body.contact_sheet_url,
                evidence=body.evidence,
                notes=body.notes,
                tags=body.tags,
                reason_code=body.reason_code,
                reviewer=body.reviewer,
                agent_name=body.agent_name or user.agent,
            )
            return record.model_dump(mode="json"), 201

        data, status = idempotency.execute(db, user.id, key, content, action)
    return JSONResponse(data, status)


@router.get("/reviews/{id}", response_model=ReviewRecord)
def get_review(request: Request, id: str, user: Reader):
    database = _database(request)
    with database.connect() as db:
        row = repository.fetch_review_row(db, id)
        if not row:
            raise Error("not_found", 404, review_id=id)
        user.check(row["series_id"])
        return repository.row_to_record(row)


@router.post("/reviews/{id}/verdict", response_model=ReviewRecord)
def submit_verdict(
    request: Request,
    id: str,
    user: Reviewer,
    body: VerdictRequest,
    key: RequiredKey,
):
    database = _database(request)
    with database.write() as db:
        row = repository.fetch_review_row(db, id)
        if not row:
            raise Error("not_found", 404, review_id=id)
        user.check(row["series_id"])
        content = [request.method, request.url.path, body.model_dump(mode="json")]

        def action():
            return (
                repository.apply_verdict(
                    db, row, body, user, request.state.request_id
                ),
                200,
            )

        data, status = idempotency.execute(db, user.id, key, content, action)
        return JSONResponse(data, status)


@router.post("/renders/{id}/vlm-review", response_model=VlmReviewResult)
def vlm_review(
    request: Request,
    id: str,
    user: Reviewer,
    runner: Annotated[Any, Depends(get_vlm_runner)],
    body: VlmReviewRequest | None = None,
    key: OptionalKey = None,
):
    database = _database(request)
    req = body or VlmReviewRequest()
    content = [request.method, request.url.path, req.model_dump(mode="json")]
    # Resolve/authorize and check for an idempotent replay without holding a
    # write transaction: the VLM runner may write usage to the provider ledger
    # on a separate SQLite connection.
    with database.connect() as db:
        ctx = repository.resolve_subject(db, SubjectType.RENDER, id)
        user.check(ctx.series_id)
        if key is not None:
            if not key.strip():
                raise Error("invalid_key", 422)
            digest = hashlib.sha256(
                json.dumps(content, sort_keys=True).encode()
            ).hexdigest()
            row = db.execute(
                "SELECT * FROM idempotency WHERE scope=? AND key=?",
                (user.id, key),
            ).fetchone()
            if row is not None:
                if row["content_hash"] != digest:
                    raise Error("idempotency_conflict")
                stored = json.loads(row["response_json"])
                if isinstance(stored, dict):
                    # Responses stored before ``authoritative`` was added still
                    # replay through the current response model contract.
                    stored.setdefault("authoritative", False)
                    stored.setdefault("shadow", True)
                return JSONResponse(stored, row["status"])
    # Provider/runner errors (503 vlm_not_configured / provider_unavailable,
    # 502 vlm_failed / vlm_invalid_response) propagate before any shadow row
    # is written.
    result_out = vlm.invoke_shadow_runner(
        id, ctx, req, runner, user, request.state.request_id
    )
    with database.write() as db:
        current_ctx = repository.resolve_subject(db, SubjectType.RENDER, id)

        def action():
            stored = vlm.store_shadow_result(
                db,
                current_ctx,
                id,
                result_out,
                req,
                user,
                request.state.request_id,
            )
            return stored.model_dump(mode="json"), 200

        data, status = idempotency.execute(db, user.id, key, content, action)
        return JSONResponse(data, status)


@router.get("/episodes/{ep}/audit-report")
def episode_audit_report(request: Request, ep: str, user: Reader):
    database = _database(request)
    with database.connect() as db:
        return audit.episode_audit_report(db, ep, user)
