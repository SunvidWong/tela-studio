"""Read-only audit event queries over the core ``event`` table."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from ..core.auth import Principal
from ..core.errors import Error
from .common import (
    ensure_ready,
    load_json,
    redact_text,
    require_any,
    scrub,
)

router = APIRouter(dependencies=[Depends(ensure_ready)])

ReaderOrAdmin = Annotated[Principal, Depends(require_any("read", "admin"))]

ACTOR_KEYS = (
    "actor",
    "agent",
    "decided_by",
    "revoked_by",
    "requested_by",
    "reviewer",
    "created_by",
    "author_agent",
    "updated_by",
)
ACTOR_EXPR = (
    "CASE WHEN json_valid(payload_json) THEN COALESCE("
    + ",".join(
        f"CAST(json_extract(payload_json, '$.{key}') AS TEXT)" for key in ACTOR_KEYS
    )
    + ") ELSE NULL END"
)


def _actor_from_payload(payload) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ACTOR_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _parse_time_bound(name: str, value: str, *, end: bool) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        raise Error("invalid_input", 422, fields=[name])
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError as exc:
            raise Error("invalid_input", 422, fields=[name]) from exc
        if end:
            parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
        return parsed.strftime(
            "%Y-%m-%d %H:%M:%S.%f" if parsed.microsecond else "%Y-%m-%d %H:%M:%S"
        )
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise Error("invalid_input", 422, fields=[name]) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    else:
        parsed = parsed.astimezone(UTC)
    if end and parsed.microsecond == 0:
        parsed = parsed.replace(microsecond=999999)
    return parsed.strftime(
        "%Y-%m-%d %H:%M:%S.%f" if parsed.microsecond else "%Y-%m-%d %H:%M:%S"
    )


def _validate_text(name: str, value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if (
        not text
        or len(text) > 120
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)
    ):
        raise Error("invalid_input", 422, fields=[name])
    return text


@router.get("/audit/events")
def list_audit_events(
    request: Request,
    user: ReaderOrAdmin,
    limit: int = Query(default=100, ge=1, le=500),
    after: int | None = Query(default=None, ge=0),
    type: str | None = Query(default=None),
    actor: str | None = Query(default=None),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    series: str | None = Query(default=None),
):
    event_type = _validate_text("type", type)
    actor_filter = _validate_text("actor", actor)
    series_filter = _validate_text("series", series)
    from_sql = _parse_time_bound("from", from_, end=False) if from_ is not None else None
    to_sql = _parse_time_bound("to", to, end=True) if to is not None else None
    if from_sql is not None and to_sql is not None and from_sql > to_sql:
        raise Error("invalid_input", 422, fields=["from", "to"])

    where = ["1=1"]
    params: list[object] = []
    if after is not None:
        where.append("cursor > ?")
        params.append(after)
    if event_type is not None:
        where.append("(type = ? OR type LIKE ?)")
        params.extend([event_type, event_type + ".%"])
    if actor_filter is not None:
        where.append(f"{ACTOR_EXPR} = ?")
        params.append(actor_filter)
    if from_sql is not None:
        where.append("created_at >= ?")
        params.append(from_sql)
    if to_sql is not None:
        where.append("created_at <= ?")
        params.append(to_sql)
    if series_filter is not None:
        where.append("series_id = ?")
        params.append(series_filter)
    query = (
        "SELECT cursor,series_id,type,target,payload_json,created_at FROM event WHERE "
        + " AND ".join(where)
        + " ORDER BY cursor LIMIT ?"
    )
    params.append(limit + 1)
    with request.app.state.db.connect() as db:
        rows = db.execute(query, params).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    events: list[dict] = []
    for row in rows:
        raw_payload = load_json(row["payload_json"], {})
        actor_value = _actor_from_payload(raw_payload)
        payload = scrub(raw_payload)
        events.append(
            {
                "cursor": row["cursor"],
                "series_id": row["series_id"],
                "type": row["type"],
                "target": row["target"],
                "actor": redact_text(actor_value) if actor_value else None,
                "payload": payload,
                "created_at": row["created_at"],
            }
        )
    last_cursor = events[-1]["cursor"] if events else after
    return {
        "events": events,
        "count": len(events),
        "limit": limit,
        "cursor": last_cursor,
        "next_cursor": last_cursor,
        "after": after,
        "has_more": has_more,
    }
