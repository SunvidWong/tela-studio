"""FastAPI routes for the Training Skill workshop (prefix ``/api/v1``)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from ..core.auth import Principal, require
from ..core.errors import Error
from . import blind_reviews, datasets, jobs, skills
from .common import OptionalKey, ensure_ready, require_any, run_write
from .schemas import (
    BakeRequest,
    BlindReviewCreate,
    BlindReviewVoteIn,
    DatasetCreate,
    DatasetItemCreate,
    EvalRequest,
    JobCancelRequest,
    JobRetryRequest,
    JobStatus,
    PromoteRequest,
    RetireRequest,
    SkillCreate,
    SkillKind,
    SkillPatch,
    SkillStatus,
    SnapshotRequest,
    TrainingJobCreate,
)
from .serializers import serialize_checkpoint, serialize_job

router = APIRouter(prefix="/api/v1", dependencies=[Depends(ensure_ready)])

Reader = Annotated[Principal, Depends(require_any("read", "train", "admin"))]
Trainer = Annotated[Principal, Depends(require_any("train", "admin"))]
EvalUser = Annotated[Principal, Depends(require_any("train", "review", "admin"))]
BlindReviewer = Annotated[Principal, Depends(require("review"))]


def _content(request: Request, body) -> list:
    return [
        request.method,
        request.url.path,
        body.model_dump(mode="json") if body is not None and hasattr(body, "model_dump") else body,
    ]


# -- datasets ------------------------------------------------------------
@router.get("/training/datasets")
def list_datasets(request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return datasets.list_datasets(db, user)


@router.post("/training/datasets")
def create_dataset(
    request: Request,
    user: Trainer,
    body: DatasetCreate,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (datasets.create_dataset(db, user, body), 201),
    )


@router.get("/training/datasets/{dataset_id}")
def get_dataset(request: Request, dataset_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return datasets.get_dataset(db, user, dataset_id)


@router.post("/training/datasets/{dataset_id}/items")
def add_dataset_item(
    request: Request,
    dataset_id: str,
    user: Trainer,
    body: DatasetItemCreate,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (datasets.add_item(request, db, user, dataset_id, body), 201),
    )


@router.post("/training/datasets/{dataset_id}/snapshot")
def snapshot_dataset(
    request: Request,
    dataset_id: str,
    user: Trainer,
    body: SnapshotRequest | None = None,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (datasets.snapshot(request, db, user, dataset_id, body), 200),
    )


@router.get("/training/datasets/{dataset_id}/manifest")
@router.get("/training/datasets/{dataset_id}/export-manifest")
def get_dataset_manifest(request: Request, dataset_id: str, user: Trainer):
    with request.app.state.db.connect() as db:
        return datasets.get_manifest(db, user, dataset_id)


# -- training jobs -------------------------------------------------------
@router.post("/training/jobs")
def create_training_job(
    request: Request,
    user: Trainer,
    body: TrainingJobCreate,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (jobs.create_job(request, db, user, body), 202),
    )


@router.get("/training/jobs")
def list_training_jobs(
    request: Request,
    user: Reader,
    status: JobStatus | None = Query(default=None),
    dataset_id: str | None = None,
    skill_type: str | None = None,
    limit: int = Query(default=200, ge=1, le=500),
):
    with request.app.state.db.connect() as db:
        return jobs.list_jobs(
            db,
            user,
            status=status.value if status is not None else None,
            dataset_id=dataset_id,
            skill_type=skill_type,
            limit=limit,
        )


@router.get("/training/jobs/{job_id}")
def get_training_job(request: Request, job_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        row = jobs.fetch_job(db, job_id, user)
        view = serialize_job(row)
        checkpoint_rows = db.execute(
            "SELECT * FROM training_checkpoint WHERE job_id=? ORDER BY step, id",
            (job_id,),
        ).fetchall()
        view["checkpoints"] = [serialize_checkpoint(row) for row in checkpoint_rows]
        return view


@router.get("/training/jobs/{job_id}/checkpoints")
def list_checkpoints(request: Request, job_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return jobs.checkpoints(db, user, job_id)


# -- A/B blind review sessions ------------------------------------------
@router.post("/training/blind-reviews", status_code=201)
def create_blind_review(
    request: Request,
    user: Trainer,
    body: BlindReviewCreate,
    key: OptionalKey = None,
):
    content = _content(request, body)
    data_root = Path(request.app.state.settings.data_root)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            blind_reviews.create_session(db, user, body, data_root),
            201,
        ),
    )


@router.get("/training/blind-reviews/{session_id}")
def get_blind_review(request: Request, session_id: str, user: Trainer):
    with request.app.state.db.connect() as db:
        return blind_reviews.get_session(db, user, session_id)


@router.post("/training/blind-reviews/{session_id}/next")
def next_blind_review_item(request: Request, session_id: str, user: BlindReviewer):
    with request.app.state.db.connect() as db:
        return blind_reviews.next_item(db, user, session_id)


@router.get(
    "/training/blind-reviews/{session_id}/items/{item_id}/image/{side}"
)
def blind_review_item_image(
    request: Request,
    session_id: str,
    item_id: str,
    side: str,
    user: BlindReviewer,
):
    with request.app.state.db.connect() as db:
        content, media_type = blind_reviews.item_image_content(
            db,
            user,
            session_id,
            item_id,
            side,
            Path(request.app.state.settings.data_root),
        )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/training/blind-reviews/{session_id}/votes")
def submit_blind_review_vote(
    request: Request,
    session_id: str,
    user: BlindReviewer,
    body: BlindReviewVoteIn,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (
            blind_reviews.submit_vote(db, user, session_id, body),
            200,
        ),
    )


@router.post("/training/blind-reviews/{session_id}/close")
def close_blind_review(
    request: Request,
    session_id: str,
    user: Trainer,
    key: OptionalKey = None,
):
    content = [request.method, request.url.path, None]
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (blind_reviews.close_session(db, user, session_id), 200),
    )


@router.get("/training/blind-reviews/{session_id}/aggregate")
def aggregate_blind_review(
    request: Request,
    session_id: str,
    user: Trainer,
    include_unblinded: bool = Query(default=False),
):
    with request.app.state.db.connect() as db:
        return blind_reviews.aggregate_session(
            db,
            user,
            session_id,
            include_unblinded=include_unblinded,
        )


@router.post("/training/jobs/{job_id}/cancel")
def cancel_training_job(
    request: Request,
    job_id: str,
    user: Trainer,
    body: JobCancelRequest | None = None,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (jobs.cancel_job(request, db, user, job_id, body), 200),
    )


@router.post("/training/jobs/{job_id}/retry")
def retry_training_job(
    request: Request,
    job_id: str,
    user: Trainer,
    body: JobRetryRequest | None = None,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (jobs.retry_job(request, db, user, job_id, body), 200),
    )


@router.post("/training/jobs/{job_id}/eval")
def evaluate_training_job(
    request: Request,
    job_id: str,
    user: EvalUser,
    body: EvalRequest | None = None,
    key: OptionalKey = None,
):
    req = body or EvalRequest()
    content = _content(request, req)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (skills.run_eval(request, db, user, job_id, req), 200),
    )


# -- skills --------------------------------------------------------------
@router.get("/training/skills")
def list_skills(
    request: Request,
    user: Reader,
    status: SkillStatus | None = Query(default=None),
    kind: SkillKind | None = Query(default=None),
    trigger_word: str | None = None,
):
    with request.app.state.db.connect() as db:
        return skills.list_skills(
            db,
            user,
            status=status.value if status is not None else None,
            kind=kind.value if kind is not None else None,
            trigger_word=trigger_word,
        )


@router.post("/training/skills")
def create_skill(
    request: Request,
    user: Trainer,
    body: SkillCreate,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (skills.create_skill(db, user, body), 201),
    )


@router.get("/training/skills/{skill_id}")
def get_skill(request: Request, skill_id: str, user: Reader):
    with request.app.state.db.connect() as db:
        return skills.get_skill(db, user, skill_id)


@router.patch("/training/skills/{skill_id}")
def patch_skill(
    request: Request,
    skill_id: str,
    user: Trainer,
    body: SkillPatch,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (skills.patch_skill(db, user, skill_id, body), 200),
    )


@router.post("/training/skills/{skill_id}/promote")
def promote_skill(
    request: Request,
    skill_id: str,
    user: Trainer,
    body: PromoteRequest | None = None,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (skills.promote(request, db, user, skill_id, body), 200),
    )


@router.post("/training/skills/{skill_id}/bake")
def bake_skill(
    request: Request,
    skill_id: str,
    user: Trainer,
    body: BakeRequest | None = None,
    key: OptionalKey = None,
):
    req = body or BakeRequest()
    content = _content(request, req)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (skills.bake(request, db, user, skill_id, req), 200),
    )


@router.post("/training/skills/{skill_id}/retire")
def retire_skill(
    request: Request,
    skill_id: str,
    user: Trainer,
    body: RetireRequest | None = None,
    key: OptionalKey = None,
):
    content = _content(request, body)
    return run_write(
        request,
        user,
        key,
        content,
        lambda db: (skills.retire(request, db, user, skill_id, body), 200),
    )


@router.get("/training/skills/{skill_id}/export")
def export_skill(
    request: Request,
    skill_id: str,
    user: Trainer,
    approval_request_id: str | None = None,
    approval_id: str | None = None,
):
    if approval_request_id and approval_id and approval_request_id != approval_id:
        raise Error("invalid_input", 422, fields=["approval_request_id", "approval_id"])
    effective = approval_request_id or approval_id
    with request.app.state.db.write() as db:
        return skills.export_skill(
            db, user, skill_id, approval_request_id=effective
        )
