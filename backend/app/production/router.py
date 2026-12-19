"""FastAPI routes for one-click episode production.

* ``POST /api/v1/episodes/{episode_id}/produce`` (produce or admin scope)
  - default: orchestrates validate -> prompt tasks -> mock renders -> pending
    reviews, returns ``202`` with the production job document.
  - ``dry_run=true``: validates and returns a plan/counts with ``200``; no
    prompt tasks, render jobs, reviews, production job or events are written
    (only an optional idempotency ledger row when ``Idempotency-Key`` is sent).
* ``GET /api/v1/productions/{production_id}`` (read or admin scope) - status,
  stages and result snapshot.

Idempotency: ``Idempotency-Key`` is scoped per API key (``user.id``) as in the
previous produce stub; same key + same content replays the original response
and status, same key + different content returns 409 ``idempotency_conflict``.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from ..core.auth import Principal, require
from ..core.errors import Error
from ..pipeline import migrations as pipeline_migrations
from ..reviews import migrations as review_migrations
from . import migrations as production_migrations
from . import service
from .models import ProduceRequest

router = APIRouter(
    prefix="/api/v1",
    tags=["production"],
)

_bearer = HTTPBearer(auto_error=False)


def require_any(*scopes: str):
    """Accept a token holding any one of ``scopes`` (core ``require`` rules)."""

    checks = tuple(require(scope) for scope in scopes)

    def authenticate(request: Request, credentials=Depends(_bearer)):
        if credentials is None:
            raise Error("unauthorized", 401)
        last: Error | None = None
        for check in checks:
            try:
                return check(request, credentials)
            except Error as exc:
                if exc.code not in ("unauthorized", "forbidden"):
                    raise
                last = exc
        raise last or Error("forbidden", 403)

    return authenticate


def ensure_ready(request: Request) -> None:
    """Apply production + pipeline/review/delivery schema additions once per app."""

    state = request.app.state
    if getattr(state, "production_schema_ready", False):
        return
    with state.db.write() as db:
        pipeline_migrations.ensure_schema(db)
        production_migrations.apply(db)
    review_migrations.ensure_schema(state.db)
    try:
        from ..delivery import ensure_schema as delivery_ensure_schema

        delivery_ensure_schema(state.db)
    except Exception:  # noqa: BLE001 - delivery schema is additive/best effort
        pass
    state.production_schema_ready = True


ProducerOrAdmin = Annotated[Principal, Depends(require_any("produce", "admin"))]
ReaderOrAdmin = Annotated[Principal, Depends(require_any("read", "admin"))]
OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]


def _digest(content) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _lookup_idempotency(database, scope: str, key: str | None, content):
    if key is None:
        return None
    if not key.strip():
        raise Error("invalid_key", 422)
    digest = _digest(content)
    with database.connect() as db:
        row = db.execute(
            "SELECT * FROM idempotency WHERE scope=? AND key=?", (scope, key)
        ).fetchone()
    if row is None:
        return None
    if row["content_hash"] != digest:
        raise Error("idempotency_conflict")
    return json.loads(row["response_json"]), row["status"]


def _store_idempotency(
    database, scope: str, key: str | None, content, body, status: int
) -> tuple[dict, int]:
    if key is None:
        return body, status
    digest = _digest(content)
    with database.write() as db:
        row = db.execute(
            "SELECT * FROM idempotency WHERE scope=? AND key=?", (scope, key)
        ).fetchone()
        if row is not None:
            if row["content_hash"] != digest:
                raise Error("idempotency_conflict")
            return json.loads(row["response_json"]), row["status"]
        db.execute(
            "INSERT INTO idempotency(scope,key,content_hash,response_json,status) "
            "VALUES(?,?,?,?,?)",
            (scope, key, digest, json.dumps(body), status),
        )
    return body, status


@router.post("/episodes/{episode_id}/produce", status_code=202)
def produce_episode(
    request: Request,
    episode_id: str,
    user: ProducerOrAdmin,
    body: ProduceRequest | None = None,
    key: OptionalKey = None,
):
    ensure_ready(request)
    payload = (body or ProduceRequest()).model_dump(mode="json")
    content = [request.method, request.url.path, payload]
    database = request.app.state.db
    replay = _lookup_idempotency(database, user.id, key, content)
    if replay is not None:
        return JSONResponse(replay[0], status_code=replay[1])
    data, status = service.produce(database, request, user, episode_id, payload)
    data, status = _store_idempotency(
        database, user.id, key, content, data, status
    )
    return JSONResponse(data, status_code=status)


@router.get("/productions/{production_id}")
def get_production(
    request: Request,
    production_id: str,
    user: ReaderOrAdmin,
):
    ensure_ready(request)
    return service.get_production(request.app.state.db, user, production_id)


__all__ = ["router"]
