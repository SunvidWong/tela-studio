"""Admin API key lifecycle + Agent connection status."""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ..core import events, idempotency
from ..core.auth import SCOPES, Principal, key_hash, require
from ..core.errors import Error
from .common import OptionalKey, ensure_ready, now_iso, require_any

router = APIRouter(dependencies=[Depends(ensure_ready)])

Admin = Annotated[Principal, Depends(require("admin"))]
ReaderOrAdmin = Annotated[Principal, Depends(require_any("read", "admin"))]

Label = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=120,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]


class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: Label | None = None
    agent: Label = Field(
        validation_alias=AliasChoices("agent", "agent_name"),
    )
    scopes: list[str] = Field(min_length=1, max_length=len(SCOPES))
    series_scope: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("series_scope", "series"),
    )
    rate_limit: int = Field(default=60, ge=0, le=1_000_000)
    daily_write_limit: int = Field(default=1000, ge=0, le=10_000_000)

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in value:
            scope = str(raw).strip()
            if scope not in SCOPES:
                raise ValueError(f"unknown scope: {scope}")
            if scope not in cleaned:
                cleaned.append(scope)
        if not cleaned:
            raise ValueError("at least one scope is required")
        return cleaned

    @field_validator("series_scope")
    @classmethod
    def _series_scope(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for raw in value:
            text = str(raw).strip()
            if (
                not text
                or len(text) > 100
                or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
            ):
                raise ValueError("invalid series id")
            if text not in cleaned:
                cleaned.append(text)
        return cleaned


def _parse_list(value) -> list | None:
    if value is None:
        return None
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def iso_utc_from_epoch(value) -> str | None:
    """Serialize SQLite ``last_used_at`` (REAL epoch seconds) as ISO 8601 UTC.

    ``None`` stays ``None``. Already-serialized strings are preserved, and
    numeric strings are converted defensively; invalid values become ``None``.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        timestamp = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            timestamp = float(text)
        except ValueError:
            return text
    else:
        return None
    try:
        return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def serialize_key(row) -> dict:
    data = dict(row)
    scopes = _parse_list(data.get("scopes")) or []
    series = _parse_list(data.get("series_scope"))
    prefix = data.get("key_prefix")
    agent = data.get("agent_name")
    return {
        "id": data.get("id"),
        "name": data.get("name") or agent,
        "agent": agent,
        "agent_name": agent,
        "scopes": scopes,
        "series_scope": series,
        "rate_limit": data.get("rate_limit"),
        "daily_write_limit": data.get("daily_write_limit"),
        "last_used_at": iso_utc_from_epoch(data.get("last_used_at")),
        "status": data.get("status") or "active",
        "key_prefix": prefix,
        "key_hint": f"{prefix}…" if prefix else None,
        "created_at": data.get("created_at"),
        "created_by": data.get("created_by"),
        "revoked_at": data.get("revoked_at"),
        "revoked_by": data.get("revoked_by"),
    }


def connection_views(db) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM api_key ORDER BY agent_name, COALESCE(created_at,''), id"
    ).fetchall()
    views: list[dict] = []
    for row in rows:
        key = serialize_key(row)
        views.append(
            {
                "id": key["id"],
                "agent": key["agent"],
                "agent_name": key["agent_name"],
                "name": key["name"],
                "scopes": key["scopes"],
                "series_scope": key["series_scope"],
                "rate_limit": key["rate_limit"],
                "daily_write_limit": key["daily_write_limit"],
                "status": key["status"],
                "last_used_at": key["last_used_at"],
                "key_prefix": key["key_prefix"],
                "key_hint": key["key_hint"],
                "created_at": key["created_at"],
                "revoked_at": key["revoked_at"],
            }
        )
    return views


def _validate_filter(name: str, value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if (
        not text
        or len(text) > 100
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise Error("invalid_input", 422, fields=[name])
    return text


@router.get("/api-keys")
def list_api_keys(
    request: Request,
    user: Admin,
    status: str | None = Query(default=None),
    agent: str | None = Query(default=None),
):
    status_filter = _validate_filter("status", status)
    agent_filter = _validate_filter("agent", agent)
    with request.app.state.db.connect() as db:
        query = "SELECT * FROM api_key WHERE 1=1"
        params: list[object] = []
        if status_filter is not None:
            query += " AND status=?"
            params.append(status_filter)
        if agent_filter is not None:
            query += " AND agent_name=?"
            params.append(agent_filter)
        query += " ORDER BY COALESCE(created_at,'') DESC, id"
        rows = db.execute(query, params).fetchall()
        return [serialize_key(row) for row in rows]


@router.post("/api-keys", status_code=201)
def create_api_key(
    request: Request,
    user: Admin,
    body: ApiKeyCreate,
    key: OptionalKey = None,
):
    # Deliberately not persisted through the idempotency table: doing so would
    # store the one-time plaintext token in SQLite.  Only key_hash is stored.
    del key
    token = secrets.token_urlsafe(32)
    key_id = "key_" + uuid4().hex
    prefix = token[:8]
    name = body.name or body.agent
    scopes = list(body.scopes)
    series_scope = body.series_scope
    with request.app.state.db.write() as db:
        db.execute(
            """INSERT INTO api_key(
                   id,key_hash,agent_name,scopes,series_scope,rate_limit,
                   daily_write_limit,status,minute,hits,day,writes,last_ip,
                   last_used_at,name,key_prefix,created_at,created_by,
                   revoked_at,revoked_by
               ) VALUES(?,?,?,?,?,?,?,'active',NULL,0,NULL,0,NULL,NULL,?,?,?,?,NULL,NULL)""",
            (
                key_id,
                key_hash(token),
                body.agent,
                json.dumps(scopes),
                None if series_scope is None else json.dumps(series_scope),
                body.rate_limit,
                body.daily_write_limit,
                name,
                prefix,
                now_iso(),
                user.agent,
            ),
        )
        events.append(
            db,
            "api_key.created",
            key_id,
            {
                "api_key_id": key_id,
                "name": name,
                "agent": body.agent,
                "scopes": scopes,
                "series_scope": series_scope,
                "key_prefix": prefix,
                "actor": user.agent,
                "created_by": user.agent,
            },
            None,
        )
        row = db.execute("SELECT * FROM api_key WHERE id=?", (key_id,)).fetchone()
        view = serialize_key(row)
    # The plaintext key appears only in this creation response, once.
    return {**view, "key": token, "token": token}


def _revoke(request: Request, key_id: str, user: Principal, key: str | None):
    content = [request.method, request.url.path]

    def action(db):
        row = db.execute("SELECT * FROM api_key WHERE id=?", (key_id,)).fetchone()
        if row is None:
            raise Error("not_found", 404, resource="api_key", id=key_id)
        if row["status"] != "revoked":
            revoked_at = now_iso()
            db.execute(
                "UPDATE api_key SET status='revoked', revoked_at=?, revoked_by=? WHERE id=?",
                (revoked_at, user.agent, key_id),
            )
            events.append(
                db,
                "api_key.revoked",
                key_id,
                {
                    "api_key_id": key_id,
                    "agent": row["agent_name"],
                    "name": row["name"] or row["agent_name"],
                    "status": "revoked",
                    "actor": user.agent,
                    "revoked_by": user.agent,
                    "revoked_at": revoked_at,
                },
                None,
            )
        updated = db.execute(
            "SELECT * FROM api_key WHERE id=?", (key_id,)
        ).fetchone()
        return serialize_key(updated), 200

    with request.app.state.db.write() as db:
        data, status = idempotency.execute(db, user.id, key, content, lambda: action(db))
    return JSONResponse(data, status)


@router.post("/api-keys/{key_id}/revoke")
def revoke_api_key(
    request: Request,
    key_id: str,
    user: Admin,
    key: OptionalKey = None,
):
    return _revoke(request, key_id, user, key)


@router.delete("/api-keys/{key_id}")
def delete_api_key(
    request: Request,
    key_id: str,
    user: Admin,
    key: OptionalKey = None,
):
    return _revoke(request, key_id, user, key)


@router.get("/agents/connections")
def agent_connections(request: Request, user: ReaderOrAdmin):
    with request.app.state.db.connect() as db:
        return connection_views(db)
