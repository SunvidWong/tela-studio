import json
import platform
import secrets
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..core import events, idempotency, lease
from ..core.auth import Principal, require
from ..core.errors import Error
from ..core.models import (
    ApiError,
    Claim,
    Conflict,
    Heartbeat,
    Lease,
    PromptTask,
    Submission,
)

router = APIRouter(
    prefix="/api/v1", responses={409: {"model": Conflict}, 422: {"model": ApiError}}
)
Producer = Annotated[Principal, Depends(require("produce"))]
Reader = Annotated[Principal, Depends(require("read"))]
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]
TASKS = """SELECT p.*,e.series_id FROM prompt_task p JOIN shot s ON s.id=p.shot_id
 JOIN episode e ON e.id=s.episode_id"""
VISIBLE = "(? IS NULL OR series_id IN (SELECT value FROM json_each(?)))"
JOBS = "SELECT id,type,target,priority,status,retry_count,created_at,started_at,finished_at,series_id FROM job"


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/system/host")
def host(user: Reader):
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
    }


@router.get("/jobs")
def jobs(request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        return [
            dict(r)
            for r in db.execute(JOBS + " WHERE " + VISIBLE, (user.series, user.series))
        ]


@router.get("/jobs/{id}")
def job(id: str, request: Request, user: Reader):
    with request.app.state.db.connect() as db:
        row = db.execute(JOBS + " WHERE id=?", (id,)).fetchone()
        if not row:
            raise Error("not_found", 404)
        user.check(row["series_id"])
        return dict(row)


@router.get(
    "/events",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
def stream(
    request: Request,
    user: Reader,
    since: int = Query(0, ge=0),
    last_event_id: int | None = Header(None, ge=0),
    timeout: float = Query(0, ge=0, le=25),
):
    # Bounded stream: EventSource reconnects with Last-Event-ID after each batch.
    batch = events.wait_for_event(
        request.app.state.db,
        since if last_event_id is None else last_event_id,
        timeout,
        user.series,
    )

    def frames():
        yield "retry: 2000\n\n"
        for item in batch["events"]:
            yield f"id: {item['cursor']}\ndata: {json.dumps(item)}\n\n"

    return StreamingResponse(
        frames(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


def fetch(db, id, user):
    row = db.execute(TASKS + " WHERE p.id=?", (id,)).fetchone()
    if not row:
        raise Error("not_found", 404)
    user.check(row["series_id"])
    return row


@router.get("/prompt-tasks")
def tasks(request: Request, user: Producer, status: str = "open"):
    with request.app.state.db.connect() as db:
        query = f"""SELECT * FROM ({TASKS}) WHERE {VISIBLE} AND
  CASE WHEN status='claimed' AND lease_expires_at<=? THEN 'open' ELSE status END=?"""
        return [
            PromptTask(**dict(row)).model_copy(update={"status": status})
            for row in db.execute(
                query, (user.series, user.series, time.time(), status)
            )
        ]


@router.get("/prompt-tasks/{id}")
def task(request: Request, id: str, user: Producer) -> PromptTask:
    with request.app.state.db.connect() as db:
        return PromptTask(**dict(fetch(db, id, user)))


def transition(db, row, user, body, request_id):
    uid = row["id"]
    now = time.time()
    version = row["expected_version"]
    if body is None:
        if row["status"] != "open" and not (
            row["status"] == "claimed" and row["lease_expires_at"] <= now
        ):
            raise Error("already_claimed")
        # One-time challenge, not attestation of prompt authorship.
        grant = Claim(
            **lease.issue().model_dump(),
            expected_version=version,
            nonce=secrets.token_hex(16),
            signature=secrets.token_urlsafe(),
        )
        db.execute(
            """UPDATE prompt_task SET status='claimed',lease_token=?,lease_owner=?,lease_expires_at=?,heartbeat_at=?,nonce=?,signature=? WHERE id=?""",
            (
                grant.lease_token,
                user.id,
                grant.expires_at,
                now,
                grant.nonce,
                grant.signature,
                uid,
            ),
        )
        kind = "claimed"
        result = grant.model_dump()
    else:
        if isinstance(body, Submission):
            lease.check_version(version, body.expected_version)
        if row["status"] != "claimed" or row["lease_owner"] != user.id:
            raise Error("lease_expired")
        current = Lease(
            lease_token=row["lease_token"], expires_at=row["lease_expires_at"]
        )
        renewed = lease.heartbeat(current, body.lease_token)
        if isinstance(body, Submission):
            if body.nonce != row["nonce"] or not secrets.compare_digest(
                body.signature.encode(), row["signature"].encode()
            ):
                raise Error("invalid_provenance", 422)
            db.execute(
                """UPDATE prompt_task SET status='submitted',prompt=?,source=?,skill_version=?,author_agent=?,provider=?,model=?,request_id=?,validation_json='{"challenge":true}',expected_version=expected_version+1,lease_token=NULL,lease_owner=NULL,lease_expires_at=NULL WHERE id=?""",
                (
                    body.prompt,
                    body.source,
                    body.skill_version,
                    user.agent,
                    body.provider,
                    body.model,
                    request_id,
                    uid,
                ),
            )
            kind = "submitted"
            result = PromptTask(**dict(fetch(db, uid, user))).model_dump()
        else:
            db.execute(
                "UPDATE prompt_task SET lease_expires_at=?,heartbeat_at=? WHERE id=?",
                (renewed.expires_at, now, uid),
            )
            kind = "heartbeat"
            result = renewed.model_dump()
    events.append(
        db,
        "prompt_task." + kind,
        uid,
        {"agent": user.agent, "request_id": request_id},
        row["series_id"],
    )
    return result, 200


def mutate(request, id, user, key, body=None):
    with request.app.state.db.write() as db:
        row = fetch(db, id, user)
        content = [
            request.method,
            request.url.path,
            body.model_dump() if body else None,
        ]
        data, status = idempotency.execute(
            db,
            user.id,
            key,
            content,
            lambda: transition(db, row, user, body, request.state.request_id),
        )
        return JSONResponse(data, status)


@router.post("/prompt-tasks/{id}/claim", response_model=Claim)
def claim(request: Request, id: str, user: Producer, key: OptionalKey = None):
    return mutate(request, id, user, key)


@router.post("/prompt-tasks/{id}/heartbeat", response_model=Lease)
def heartbeat(
    request: Request, id: str, user: Producer, body: Heartbeat, key: OptionalKey = None
):
    return mutate(request, id, user, key, body)


@router.put("/prompt-tasks/{id}", response_model=PromptTask)
def submit(
    request: Request,
    id: str,
    user: Producer,
    body: Submission,
    key: Annotated[str, Header(alias="Idempotency-Key", max_length=256)],
):
    return mutate(request, id, user, key, body)
