"""Minimal ``POST /episodes/{ep}/produce`` planning stub.

Validates episode + script presence, then returns an honest ``202 planned``
response explaining that the full produce orchestrator is not implemented yet
and no jobs were queued.  The full orchestrator can replace this handler
without changing the URL or auth contract.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core import events, idempotency
from ..core.auth import Principal
from ..core.errors import Error
from .common import OptionalKey, ensure_ready, require_any, table_columns, table_exists

router = APIRouter(dependencies=[Depends(ensure_ready)])

ProducerOrAdmin = Annotated[Principal, Depends(require_any("produce", "admin"))]


class ProduceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    until: str | None = Field(default=None, max_length=40)
    review: str | None = Field(default=None, max_length=40)
    priority: int = Field(default=0, ge=-100, le=100)
    expected_script_version: int | None = Field(default=None, ge=0)

    @field_validator("until", "review")
    @classmethod
    def _safe_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if (
            not text
            or len(text) > 40
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
        ):
            raise ValueError("invalid value")
        return text


@router.post("/episodes/{episode_id}/produce", status_code=202)
def produce_episode(
    request: Request,
    episode_id: str,
    user: ProducerOrAdmin,
    body: ProduceRequest | None = None,
    key: OptionalKey = None,
):
    payload = (body or ProduceRequest()).model_dump(mode="json")
    content = [request.method, request.url.path, payload]

    def action(db):
        if not table_exists(db, "episode"):
            raise Error("not_found", 404, resource="episode", id=episode_id)
        episode_columns = table_columns(db, "episode")
        current_version = 0
        if "current_script_version" in episode_columns:
            row = db.execute(
                "SELECT id, series_id, current_script_version FROM episode WHERE id=?",
                (episode_id,),
            ).fetchone()
        else:
            row = db.execute(
                "SELECT id, series_id FROM episode WHERE id=?", (episode_id,)
            ).fetchone()
        if row is None:
            raise Error("not_found", 404, resource="episode", id=episode_id)
        user.check(row["series_id"])
        if "current_script_version" in episode_columns:
            current_version = int(row["current_script_version"] or 0)
        script_row = None
        if current_version and table_exists(db, "script_version"):
            script_row = db.execute(
                "SELECT id, version FROM script_version WHERE episode_id=? AND version=?",
                (episode_id, current_version),
            ).fetchone()
        if script_row is None:
            raise Error("script_missing", 409, episode_id=episode_id)
        expected = payload.get("expected_script_version")
        if expected is not None and expected != current_version:
            raise Error(
                "stale_version", 409, current_version=current_version
            )
        events.append(
            db,
            "episode.produce_planned",
            episode_id,
            {
                "episode_id": episode_id,
                "script_version": current_version,
                "until": payload.get("until"),
                "review": payload.get("review"),
                "priority": payload.get("priority"),
                "status": "planned",
                "executed": False,
                "implemented": False,
                "actor": user.agent,
            },
            row["series_id"],
        )
        result = {
            "status": "planned",
            "executed": False,
            "implemented": False,
            "episode_id": episode_id,
            "series_id": row["series_id"],
            "script_version": current_version,
            "until": payload.get("until"),
            "review": payload.get("review"),
            "priority": payload.get("priority"),
            "job": None,
            "job_id": None,
            "events": f"/api/v1/events?episode={episode_id}",
            "message": (
                "Produce orchestrator is not implemented yet; episode and script "
                "existence were validated and no jobs were queued."
            ),
        }
        return result, 202

    with request.app.state.db.write() as db:
        data, status = idempotency.execute(db, user.id, key, content, lambda: action(db))
    return JSONResponse(data, status_code=status)

