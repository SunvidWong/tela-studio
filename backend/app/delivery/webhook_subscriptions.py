"""Managed webhook subscriptions (CRUD, test sends and delivery receipts).

The existing env/YAML webhook (``webhook.py``) remains a single legacy
subscription.  This module adds database-backed subscriptions that coexist
with it:

* ``GET/POST /webhooks``, ``GET/PATCH/DELETE /webhooks/{id}``,
  ``POST /webhooks/{id}/test`` and ``GET /webhooks/{id}/deliveries`` (all
  ``admin`` scope, local-only via ``core.auth.require``).
* URL validation and outbound egress checks reuse ``check_webhook_target``
  (private/loopback allowed by default; public hosts need
  ``TELA_WEBHOOK_ALLOWED_HOSTS`` or ``TELA_WEBHOOK_ALLOW_ONLINE=1``).
* Secrets are generated server-side (``whsec_...``), returned **once** on
  create/rotate and otherwise only as ``secret_present``/``secret_masked``.
  They are never logged, placed in receipts, or returned by list/get.
* Every dispatch/test attempt is recorded in ``webhook_delivery`` (receipts)
  with sanitized error text; logs only include event/id/host/status.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core import events as core_events
from ..core.config import Settings
from ..core.errors import Error
from .webhook import (
    SUPPORTED_EVENTS,
    _redact,
    _sign_body,
    check_webhook_target,
    load_webhook_config,
    new_event_id,
    now_iso,
)

LOGGER = logging.getLogger("tela.webhook")
MANAGED_EVENTS = tuple(SUPPORTED_EVENTS)
MAX_EVENTS = 20
MAX_URL_LEN = 2048
MAX_NAME_LEN = 120
MAX_DESCRIPTION_LEN = 500
SECRET_PREFIX = "whsec_"
TEST_EVENT = "webhook.test"
TEST_SCHEMA = "tela.webhook.test.v1"
_MAX_EVENT_LEN = 100
_DELIVERY_LIMIT_MAX = 200


def _normalize_events(value: Any) -> list[str]:
    if isinstance(value, str):
        items = [
            part.strip().lower()
            for part in value.replace(";", ",").replace(",", " ").split()
            if part.strip()
        ]
    elif isinstance(value, (list, tuple, set)):
        items = [str(part).strip().lower() for part in value]
    else:
        raise ValueError("events must be a list of event names")
    cleaned: list[str] = []
    for item in items:
        if not item:
            raise ValueError("events entries must not be empty")
        if len(item) > _MAX_EVENT_LEN:
            raise ValueError("event name is too long")
        if item != "*" and item not in MANAGED_EVENTS:
            raise ValueError(
                "unsupported event; allowed: *, " + ", ".join(MANAGED_EVENTS)
            )
        if item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        raise ValueError("at least one event is required")
    if len(cleaned) > MAX_EVENTS:
        raise ValueError("too many events")
    return cleaned


class SubscriptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=MAX_NAME_LEN)
    url: str = Field(min_length=1, max_length=MAX_URL_LEN)
    events: list[str] = Field(default_factory=lambda: ["episode.delivered"])
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LEN)
    enabled: bool = True

    @field_validator("name", "url", mode="before")
    @classmethod
    def _strip_text(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("events", mode="before")
    @classmethod
    def _events(cls, value):
        return _normalize_events(value)


class SubscriptionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME_LEN)
    url: str | None = Field(default=None, min_length=1, max_length=MAX_URL_LEN)
    events: list[str] | None = None
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_LEN)
    enabled: bool | None = None
    rotate_secret: bool = False

    @field_validator("name", "url", mode="before")
    @classmethod
    def _strip_text(cls, value):
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("events", mode="before")
    @classmethod
    def _events(cls, value):
        if value is None:
            return None
        return _normalize_events(value)


def new_subscription_id() -> str:
    return "wh_" + uuid4().hex[:16]


def new_delivery_id() -> str:
    return "whd_" + uuid4().hex[:16]


def generate_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(24)


def mask_secret(secret: str | None) -> str | None:
    if not secret:
        return None
    tail = secret[-4:] if len(secret) >= 4 else ""
    if secret.startswith(SECRET_PREFIX):
        return f"{SECRET_PREFIX}…{tail}"
    return f"…{tail}"


def _table_exists(db, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _host_of(url: str) -> str | None:
    try:
        return (urlsplit(url).hostname or "").lower() or None
    except ValueError:
        return None


def validate_subscription_url(
    settings: Settings | None,
    url: str,
    *,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    config = load_webhook_config(settings)
    candidate = replace(config, url=url)
    decision = check_webhook_target(candidate, resolver=resolver)
    if not decision.get("allowed"):
        details: dict[str, Any] = {
            "reason": decision.get("reason"),
            "host": decision.get("host"),
        }
        if decision.get("detail"):
            details["detail"] = decision["detail"]
        if decision.get("hint"):
            details["hint"] = decision["hint"]
        raise Error("webhook_target_not_allowed", 422, **details)
    return decision


def _subscription_events(row) -> list[str]:
    try:
        parsed = json.loads(row["events_json"] or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str)]


def serialize_subscription(row, *, include_secret: bool = False) -> dict[str, Any]:
    data = dict(row)
    secret = data.get("secret")
    payload: dict[str, Any] = {
        "id": data.get("id"),
        "name": data.get("name"),
        "url": data.get("url"),
        "host": _host_of(str(data.get("url") or "")),
        "events": _subscription_events(row),
        "description": data.get("description"),
        "enabled": bool(data.get("enabled")),
        "signed": bool(secret),
        "secret_present": bool(secret),
        "secret_masked": mask_secret(secret),
        "created_by": data.get("created_by"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "last_delivery_at": data.get("last_delivery_at"),
        "last_status": data.get("last_status"),
        "last_status_code": data.get("last_status_code"),
        "last_error": data.get("last_error"),
    }
    if include_secret and secret:
        payload["secret"] = secret
        payload["secret_returned_once"] = True
    return payload


def _fetch_row(db, subscription_id: str):
    return db.execute(
        "SELECT * FROM webhook_subscription WHERE id=?", (subscription_id,)
    ).fetchone()


def get_subscription(db, subscription_id: str) -> dict[str, Any] | None:
    if not _table_exists(db, "webhook_subscription"):
        return None
    row = _fetch_row(db, subscription_id)
    return serialize_subscription(row) if row is not None else None


def legacy_subscription_summary(settings: Settings | None) -> dict[str, Any]:
    config = load_webhook_config(settings)
    return {
        "configured": config.configured,
        "events": list(config.events),
        "signed": bool(config.secret),
        "host": _host_of(config.url) if config.url else None,
        "allow_online": config.allow_online,
        "allowed_hosts": list(config.allowed_hosts),
    }


def list_subscriptions(
    db,
    settings: Settings | None,
    *,
    enabled: bool | None = None,
    event: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    if not _table_exists(db, "webhook_subscription"):
        return {
            "count": 0,
            "items": [],
            "legacy": legacy_subscription_summary(settings),
            "checked_at": now_iso(),
        }
    rows = db.execute(
        "SELECT * FROM webhook_subscription ORDER BY created_at DESC, id DESC"
    ).fetchall()
    items = []
    wanted_event = event.strip().lower() if isinstance(event, str) and event.strip() else None
    for row in rows:
        item = serialize_subscription(row)
        if enabled is not None and item["enabled"] is not bool(enabled):
            continue
        if wanted_event is not None and wanted_event not in item["events"] and "*" not in item["events"]:
            continue
        items.append(item)
        if len(items) >= max(1, min(int(limit), 200)):
            break
    return {
        "count": len(items),
        "items": items,
        "legacy": legacy_subscription_summary(settings),
        "checked_at": now_iso(),
    }


def create_subscription(
    db,
    settings: Settings | None,
    body: SubscriptionCreate,
    *,
    actor: str | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    validate_subscription_url(settings, body.url, resolver=resolver)
    subscription_id = new_subscription_id()
    secret = generate_secret()
    stamp = now_iso()
    db.execute(
        """INSERT INTO webhook_subscription(
               id,name,url,secret,events_json,description,enabled,created_by,
               created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            subscription_id,
            body.name,
            body.url,
            secret,
            json.dumps(body.events),
            body.description,
            int(bool(body.enabled)),
            actor,
            stamp,
            stamp,
        ),
    )
    core_events.append(
        db,
        "webhook.subscription.created",
        subscription_id,
        {
            "subscription_id": subscription_id,
            "name": body.name,
            "host": _host_of(body.url),
            "events": body.events,
            "enabled": bool(body.enabled),
            "actor": actor,
        },
        None,
    )
    row = _fetch_row(db, subscription_id)
    return serialize_subscription(row, include_secret=True)


def update_subscription(
    db,
    settings: Settings | None,
    subscription_id: str,
    body: SubscriptionUpdate,
    *,
    actor: str | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    row = _fetch_row(db, subscription_id)
    if row is None:
        raise Error("webhook_not_found", 404, webhook_id=subscription_id)
    changes = body.model_dump(exclude_unset=True)
    updates: dict[str, Any] = {}
    changed_fields: list[str] = []
    if "name" in changes and body.name is not None:
        updates["name"] = body.name
        changed_fields.append("name")
    if "url" in changes and body.url is not None:
        validate_subscription_url(settings, body.url, resolver=resolver)
        updates["url"] = body.url
        changed_fields.append("url")
    if "events" in changes and body.events is not None:
        updates["events_json"] = json.dumps(body.events)
        changed_fields.append("events")
    if "description" in changes:
        updates["description"] = body.description
        changed_fields.append("description")
    if "enabled" in changes and body.enabled is not None:
        updates["enabled"] = int(bool(body.enabled))
        changed_fields.append("enabled")
    rotated_secret: str | None = None
    if body.rotate_secret:
        rotated_secret = generate_secret()
        updates["secret"] = rotated_secret
        changed_fields.append("secret")
    if updates:
        updates["updated_at"] = now_iso()
        assignments = ", ".join(f"{name}=?" for name in updates)
        db.execute(
            f"UPDATE webhook_subscription SET {assignments} WHERE id=?",
            (*updates.values(), subscription_id),
        )
        core_events.append(
            db,
            "webhook.subscription.updated",
            subscription_id,
            {
                "subscription_id": subscription_id,
                "fields": changed_fields,
                "enabled": bool(
                    updates.get("enabled", row["enabled"])
                ),
                "actor": actor,
            },
            None,
        )
    updated = _fetch_row(db, subscription_id)
    payload = serialize_subscription(updated)
    if rotated_secret:
        payload["secret"] = rotated_secret
        payload["secret_returned_once"] = True
    return payload


def delete_subscription(db, subscription_id: str, *, actor: str | None = None) -> dict[str, Any]:
    row = _fetch_row(db, subscription_id)
    if row is None:
        raise Error("webhook_not_found", 404, webhook_id=subscription_id)
    db.execute(
        "DELETE FROM webhook_delivery WHERE subscription_id=?", (subscription_id,)
    )
    db.execute("DELETE FROM webhook_subscription WHERE id=?", (subscription_id,))
    core_events.append(
        db,
        "webhook.subscription.deleted",
        subscription_id,
        {
            "subscription_id": subscription_id,
            "name": row["name"],
            "host": _host_of(str(row["url"] or "")),
            "actor": actor,
        },
        None,
    )
    return {"deleted": True, "id": subscription_id}


def build_test_payload(subscription: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema": TEST_SCHEMA,
        "event": TEST_EVENT,
        "id": new_event_id(),
        "webhook_event_id": new_event_id(),
        "timestamp": now_iso(),
        "subscription": {
            "id": subscription.get("id"),
            "name": subscription.get("name"),
        },
        "message": "Tela Studio webhook test delivery",
    }


def dispatch_subscription(
    settings: Settings | None,
    subscription_row,
    event: str,
    payload: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
    trigger: str = "event",
) -> dict[str, Any]:
    """POST ``payload`` to one managed subscription with retries."""

    log = logger or LOGGER
    config = load_webhook_config(settings)
    url = str(subscription_row["url"])
    secret = subscription_row["secret"] or None
    subscription_id = subscription_row["id"]
    candidate = replace(config, url=url, secret=secret)
    receipt: dict[str, Any] = {
        "configured": True,
        "subscription_id": subscription_id,
        "subscription_name": subscription_row["name"],
        "event": event,
        "signed": bool(secret),
        "trigger": trigger,
    }
    target = check_webhook_target(candidate, resolver=resolver)
    receipt["host"] = target.get("host")
    if not target.get("allowed"):
        reason = target.get("reason")
        receipt.update(
            {
                "status": "blocked",
                "delivered": False,
                "reason": reason,
                "hint": target.get("hint"),
                "attempts": [],
                "attempt_count": 0,
                "duration_ms": 0,
            }
        )
        log.warning(
            "webhook subscription blocked id=%s event=%s host=%s reason=%s",
            subscription_id,
            event,
            target.get("host"),
            reason,
        )
        return receipt
    receipt["target_policy"] = target.get("reason")
    body_payload = dict(payload)
    body_payload.setdefault("event", event)
    body_payload.setdefault("timestamp", now_iso())
    if "id" not in body_payload:
        body_payload["id"] = new_event_id()
    receipt["payload_id"] = str(body_payload.get("id") or "")
    sent_at = now_iso()
    body = json.dumps(
        body_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "tela-studio-webhook/1",
        "X-Tela-Event": event[: _MAX_EVENT_LEN],
        "X-Tela-Delivery": str(body_payload.get("id") or ""),
        "X-Tela-Timestamp": sent_at,
        "X-Tela-Subscription": str(subscription_id),
    }
    if secret:
        headers["X-Tela-Signature"] = _sign_body(secret, sent_at, body)
    attempts: list[dict[str, Any]] = []
    total_attempts = config.retries + 1
    started = time.monotonic()
    deadline = started + config.max_total_sec
    budget_exhausted = False
    client_kwargs: dict[str, Any] = {
        "timeout": config.timeout,
        "follow_redirects": False,
    }
    if transport is not None:
        client_kwargs["transport"] = transport
    final_status = "failed"
    final_code: int | None = None
    final_error: str | None = None
    with httpx.Client(**client_kwargs) as client:
        for attempt in range(1, total_attempts + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                budget_exhausted = True
                final_error = final_error or "time_budget_exhausted"
                break
            attempt_started = time.monotonic()
            status_code: int | None = None
            error_kind: str | None = None
            retryable = False
            try:
                response = client.post(
                    url,
                    content=body,
                    headers=headers,
                    timeout=min(config.timeout, max(0.05, remaining)),
                )
                status_code = response.status_code
                if 200 <= status_code < 300:
                    final_status = "delivered"
                elif status_code >= 500 or status_code in (408, 429):
                    retryable = True
                else:
                    retryable = False
            except httpx.TimeoutException:
                error_kind = "timeout"
                retryable = True
            except httpx.HTTPError as exc:
                error_kind = type(exc).__name__
                retryable = True
            duration_ms = round((time.monotonic() - attempt_started) * 1000)
            attempts.append(
                {
                    "attempt": attempt,
                    "status_code": status_code,
                    "error": error_kind,
                    "retryable": retryable,
                    "duration_ms": duration_ms,
                }
            )
            if final_status == "delivered":
                final_code = status_code
                final_error = None
                break
            final_code = status_code
            final_error = error_kind or (
                f"http_{status_code}" if status_code else None
            )
            if not retryable or attempt >= total_attempts:
                break
            delay = config.backoff_sec * (2 ** (attempt - 1))
            if delay > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    budget_exhausted = True
                    break
                sleeper(min(delay, remaining))
    duration_ms = round((time.monotonic() - started) * 1000)
    receipt.update(
        {
            "status": final_status,
            "delivered": final_status == "delivered",
            "status_code": final_code,
            "attempts": attempts,
            "attempt_count": len(attempts),
            "duration_ms": duration_ms,
            "error": final_error,
            "max_total_sec": config.max_total_sec,
            "budget_exhausted": budget_exhausted,
            "sent_at": sent_at,
        }
    )
    if final_status == "delivered":
        log.info(
            "webhook subscription delivered id=%s event=%s host=%s status=%s attempts=%d duration_ms=%d",
            subscription_id,
            event,
            target.get("host"),
            final_code,
            len(attempts),
            duration_ms,
        )
    else:
        log.warning(
            "webhook subscription failed id=%s event=%s host=%s status=%s attempts=%d error=%s",
            subscription_id,
            event,
            target.get("host"),
            final_code,
            len(attempts),
            _redact(final_error, secret=secret, url=url),
        )
    return receipt


def _record_delivery(
    database,
    subscription_id: str,
    event: str,
    receipt: Mapping[str, Any],
    trigger: str,
    *,
    logger: logging.Logger | None = None,
) -> str:
    log = logger or LOGGER
    delivery_id = new_delivery_id()
    stamp = now_iso()
    try:
        with database.write() as db:
            db.execute(
                """INSERT INTO webhook_delivery(
                       id,subscription_id,event,payload_id,status,delivered,
                       status_code,attempts,duration_ms,error,receipt_json,
                       trigger,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    delivery_id,
                    subscription_id,
                    event,
                    receipt.get("payload_id"),
                    receipt.get("status") or "failed",
                    int(bool(receipt.get("delivered"))),
                    receipt.get("status_code"),
                    int(receipt.get("attempt_count") or 0),
                    receipt.get("duration_ms"),
                    str(receipt.get("error") or "")[:500] or None,
                    json.dumps(dict(receipt), ensure_ascii=False, sort_keys=True, default=str),
                    trigger,
                    stamp,
                ),
            )
            db.execute(
                """UPDATE webhook_subscription
                   SET last_delivery_at=?, last_status=?, last_status_code=?,
                       last_error=?
                   WHERE id=?""",
                (
                    stamp,
                    receipt.get("status"),
                    receipt.get("status_code"),
                    str(receipt.get("error") or "")[:500] or None,
                    subscription_id,
                ),
            )
    except Exception as exc:  # pragma: no cover - defensive
        log.warning(
            "failed to persist webhook delivery receipt id=%s: %s",
            subscription_id,
            type(exc).__name__,
        )
    return delivery_id


def dispatch_managed_event(
    settings: Settings | None,
    database,
    event: str,
    payload: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
    subscription_id: str | None = None,
    bypass_filter: bool = False,
    trigger: str = "event",
) -> dict[str, Any]:
    """Dispatch ``event`` to all enabled managed subscriptions (plus optional id)."""

    summary: dict[str, Any] = {
        "event": event,
        "attempted": 0,
        "delivered": 0,
        "failed": 0,
        "blocked": 0,
        "subscriptions": [],
        "checked_at": now_iso(),
    }
    if database is None:
        summary["checked_at"] = now_iso()
        return summary
    try:
        with database.connect() as db:
            if not _table_exists(db, "webhook_subscription"):
                summary["checked_at"] = now_iso()
                return summary
            if subscription_id is not None:
                row = _fetch_row(db, subscription_id)
                rows = [row] if row is not None else []
            else:
                rows = db.execute(
                    "SELECT * FROM webhook_subscription WHERE enabled=1 "
                    "ORDER BY created_at, id"
                ).fetchall()
    except Exception as exc:  # pragma: no cover - defensive
        (logger or LOGGER).warning("failed to load webhook subscriptions: %s", type(exc).__name__)
        return summary
    for row in rows:
        subscribed = _subscription_events(row)
        if not bypass_filter and "*" not in subscribed and event.lower() not in subscribed:
            continue
        receipt = dispatch_subscription(
            settings,
            row,
            event,
            payload,
            transport=transport,
            sleeper=sleeper,
            logger=logger,
            resolver=resolver,
            trigger=trigger,
        )
        receipt["delivery_id"] = _record_delivery(
            database, row["id"], event, receipt, trigger, logger=logger
        )
        summary["attempted"] += 1
        if receipt.get("status") == "delivered":
            summary["delivered"] += 1
        elif receipt.get("status") == "blocked":
            summary["blocked"] += 1
        else:
            summary["failed"] += 1
        summary["subscriptions"].append(receipt)
    summary["checked_at"] = now_iso()
    return summary


def skipped_managed_summary(event: str) -> dict[str, Any]:
    return {
        "event": event,
        "status": "skipped_replay",
        "attempted": 0,
        "delivered": 0,
        "failed": 0,
        "blocked": 0,
        "subscriptions": [],
    }


def has_managed_subscriptions(database, event: str) -> bool:
    """Return True when at least one enabled subscription matches ``event``."""

    if database is None:
        return False
    try:
        with database.connect() as db:
            if not _table_exists(db, "webhook_subscription"):
                return False
            rows = db.execute(
                "SELECT * FROM webhook_subscription WHERE enabled=1"
            ).fetchall()
    except Exception:  # pragma: no cover - defensive
        return False
    wanted = event.lower()
    for row in rows:
        events = _subscription_events(row)
        if "*" in events or wanted in events:
            return True
    return False


def serialize_delivery(row) -> dict[str, Any]:
    data = dict(row)
    try:
        receipt = json.loads(data.get("receipt_json") or "{}")
    except (TypeError, ValueError):
        receipt = {}
    return {
        "id": data.get("id"),
        "subscription_id": data.get("subscription_id"),
        "event": data.get("event"),
        "payload_id": data.get("payload_id"),
        "status": data.get("status"),
        "delivered": bool(data.get("delivered")),
        "status_code": data.get("status_code"),
        "attempts": data.get("attempts"),
        "duration_ms": data.get("duration_ms"),
        "error": data.get("error"),
        "trigger": data.get("trigger"),
        "receipt": receipt,
        "created_at": data.get("created_at"),
    }


def list_deliveries(
    db, subscription_id: str, *, limit: int = 50
) -> dict[str, Any]:
    if not _table_exists(db, "webhook_delivery"):
        return {"subscription_id": subscription_id, "count": 0, "items": []}
    bounded = max(1, min(int(limit), _DELIVERY_LIMIT_MAX))
    rows = db.execute(
        "SELECT * FROM webhook_delivery WHERE subscription_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (subscription_id, bounded),
    ).fetchall()
    items = [serialize_delivery(row) for row in rows]
    return {"subscription_id": subscription_id, "count": len(items), "items": items}


__all__ = [
    "MANAGED_EVENTS",
    "SubscriptionCreate",
    "SubscriptionUpdate",
    "build_test_payload",
    "create_subscription",
    "delete_subscription",
    "dispatch_managed_event",
    "dispatch_subscription",
    "generate_secret",
    "get_subscription",
    "has_managed_subscriptions",
    "legacy_subscription_summary",
    "list_deliveries",
    "list_subscriptions",
    "mask_secret",
    "serialize_subscription",
    "skipped_managed_summary",
    "update_subscription",
    "validate_subscription_url",
]
