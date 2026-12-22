"""Delivery webhook notifications (JSON POST with optional HMAC signature).

Configuration mirrors the W5 adapter style: environment variables win over a
YAML ``adapters:`` mapping (``TELA_WEBHOOK_*``).

* ``TELA_WEBHOOK_URL``             target URL (POST JSON; http/https only)
* ``TELA_WEBHOOK_EVENTS``          comma/space list, default ``episode.delivered``
                                   (``*`` subscribes to every event)
* ``TELA_WEBHOOK_SECRET``          optional HMAC-SHA256 secret; never logged
* ``TELA_WEBHOOK_TIMEOUT``         per-attempt timeout seconds (default 5, max 30)
* ``TELA_WEBHOOK_RETRIES``         retries after the first attempt (default 2, max 5)
* ``TELA_WEBHOOK_BACKOFF_SEC``     exponential backoff base seconds (default 0.5)
* ``TELA_WEBHOOK_ALLOWED_HOSTS``   comma-separated host allowlist (supports ``*.example.com``)
* ``TELA_WEBHOOK_ALLOW_ONLINE``    ``1`` permits public hosts without an allowlist entry

Requests are only sent to loopback/private hosts, explicitly allowlisted hosts
or (when enabled) public hosts; redirects are not followed.  Every attempt is
bounded by a timeout and retried on timeouts/network errors/408/429/5xx with
exponential backoff.  Receipts returned to callers never contain the secret or
signature.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ..core.config import Settings, adapter_flag, adapter_float, adapter_int, adapter_setting

LOGGER = logging.getLogger("tela.webhook")
SUPPORTED_EVENTS = (
    "episode.delivered",
    "resolve_bridge.completed",
    "report.daily",
)
WEBHOOK_SCHEMA = "tela.webhook.delivery.v1"
DEFAULT_TIMEOUT = 5.0
DEFAULT_RETRIES = 2
DEFAULT_BACKOFF_SEC = 0.5
DEFAULT_MAX_TOTAL_SEC = 10.0
_MAX_EVENT_LEN = 100


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_event_id() -> str:
    return "wevt_" + uuid4().hex[:16]


@dataclass(frozen=True)
class WebhookConfig:
    url: str | None
    secret: str | None = field(repr=False, default=None)
    events: tuple[str, ...] = ("episode.delivered",)
    timeout: float = DEFAULT_TIMEOUT
    retries: int = DEFAULT_RETRIES
    backoff_sec: float = DEFAULT_BACKOFF_SEC
    max_total_sec: float = DEFAULT_MAX_TOTAL_SEC
    allowed_hosts: tuple[str, ...] = ()
    allow_online: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.url)


def _parse_list(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    parts = [part.strip().lower() for part in raw.replace(";", ",").replace(",", " ").split()]
    return tuple(part for part in parts if part)


def load_webhook_config(settings: Settings | None) -> WebhookConfig:
    url = (adapter_setting(settings, "TELA_WEBHOOK_URL") or "").strip() or None
    secret_raw = adapter_setting(settings, "TELA_WEBHOOK_SECRET")
    secret = secret_raw if secret_raw else None
    events_raw = adapter_setting(settings, "TELA_WEBHOOK_EVENTS", "episode.delivered")
    events = _parse_list(events_raw) or ("episode.delivered",)
    allowed_hosts = _parse_list(adapter_setting(settings, "TELA_WEBHOOK_ALLOWED_HOSTS"))
    timeout = adapter_float(
        settings, "TELA_WEBHOOK_TIMEOUT", DEFAULT_TIMEOUT, minimum=0.1, maximum=30.0
    )
    retries = adapter_int(settings, "TELA_WEBHOOK_RETRIES", DEFAULT_RETRIES, minimum=0, maximum=5)
    backoff = adapter_float(
        settings, "TELA_WEBHOOK_BACKOFF_SEC", DEFAULT_BACKOFF_SEC, minimum=0.0, maximum=10.0
    )
    max_total = adapter_float(
        settings,
        "TELA_WEBHOOK_MAX_TOTAL_SEC",
        DEFAULT_MAX_TOTAL_SEC,
        minimum=0.5,
        maximum=300.0,
    )
    allow_online = adapter_flag(settings, "TELA_WEBHOOK_ALLOW_ONLINE", False)
    return WebhookConfig(
        url=url,
        secret=secret,
        events=events,
        timeout=timeout,
        retries=retries,
        backoff_sec=backoff,
        max_total_sec=max_total,
        allowed_hosts=allowed_hosts,
        allow_online=allow_online,
    )


def _host_matches(hostname: str, port: int | None, patterns: tuple[str, ...]) -> bool:
    host = hostname.lower().strip("[]")
    host_port = f"{host}:{port}" if port else host
    for pattern in patterns:
        candidate = pattern.lower().strip()
        if not candidate:
            continue
        if candidate.startswith("*."):
            suffix = candidate[1:]
            if host.endswith(suffix) and host != suffix[1:]:
                return True
        elif candidate == host or candidate == host_port:
            return True
    return False


def _normalize_ip(value: str):
    address = ipaddress.ip_address(str(value).strip("[]").split("%")[0])
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _ip_is_allowed(hostname: str) -> tuple[bool, str | None]:
    try:
        address = _normalize_ip(hostname)
    except ValueError:
        return False, None
    if address.is_loopback:
        return True, "loopback"
    if address.is_link_local or address.is_multicast or address.is_unspecified or address.is_reserved:
        return False, "blocked_address"
    if address.is_private:
        return True, "private"
    return False, None


def _default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def check_webhook_target(
    config: WebhookConfig,
    *,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    """Validate the configured URL and return a host decision (no network)."""

    if not config.url:
        return {"allowed": False, "reason": "not_configured"}
    url = config.url
    if any(ord(ch) < 0x20 for ch in url):
        return {"allowed": False, "reason": "invalid_url", "detail": "control characters"}
    try:
        parsed = urlsplit(url)
    except ValueError:
        return {"allowed": False, "reason": "invalid_url"}
    if parsed.scheme.lower() not in ("http", "https"):
        return {"allowed": False, "reason": "invalid_url", "detail": "scheme must be http/https"}
    if parsed.username or parsed.password:
        return {"allowed": False, "reason": "invalid_url", "detail": "credentials in URL not allowed"}
    hostname = parsed.hostname
    if not hostname:
        return {"allowed": False, "reason": "invalid_url", "detail": "missing host"}
    try:
        port = parsed.port
    except ValueError:
        return {"allowed": False, "reason": "invalid_url", "detail": "invalid port"}
    host = hostname.lower().strip("[]")
    decision = {
        "host": host,
        "port": port,
        "scheme": parsed.scheme.lower(),
    }
    if _host_matches(host, port, config.allowed_hosts):
        return {**decision, "allowed": True, "reason": "allowlist"}
    if host == "localhost" or host.endswith(".localhost"):
        return {**decision, "allowed": True, "reason": "loopback"}
    ip_allowed, reason = _ip_is_allowed(host)
    if ip_allowed:
        return {**decision, "allowed": True, "reason": reason}
    if reason == "blocked_address":
        return {**decision, "allowed": False, "reason": "host_not_allowed"}
    try:
        literal_ip = _normalize_ip(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None and config.allow_online and literal_ip.is_global:
        return {**decision, "allowed": True, "reason": "online_opt_in"}
    if config.allow_online:
        resolve = resolver or _default_resolver
        try:
            addresses = resolve(host, port or (443 if parsed.scheme.lower() == "https" else 80))
        except Exception as exc:
            return {
                **decision,
                "allowed": False,
                "reason": "dns_resolution_failed",
                "detail": type(exc).__name__,
            }
        normalized = []
        for address in addresses or []:
            try:
                parsed_ip = _normalize_ip(address)
            except ValueError:
                continue
            normalized.append(parsed_ip)
        if not normalized:
            return {
                **decision,
                "allowed": False,
                "reason": "dns_resolution_failed",
            }
        if any(not address.is_global for address in normalized):
            return {
                **decision,
                "allowed": False,
                "reason": "host_resolves_to_blocked_address",
            }
        return {
            **decision,
            "allowed": True,
            "reason": "online_opt_in",
            "resolved_addresses": len(normalized),
        }
    return {
        **decision,
        "allowed": False,
        "reason": "host_not_allowed",
        "hint": (
            "Private/loopback hosts are allowed by default. For a public host add it to "
            "TELA_WEBHOOK_ALLOWED_HOSTS or set TELA_WEBHOOK_ALLOW_ONLINE=1."
        ),
    }


def _sign_body(secret: str, timestamp: str, body: bytes) -> str:
    message = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode("utf8"), message, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def _redact(text: Any, *, secret: str | None, url: str | None) -> str:
    value = str(text)
    if secret:
        value = value.replace(secret, "[redacted]")
    if url:
        value = value.replace(url, "[webhook-url]")
        try:
            parsed = urlsplit(url)
            if parsed.netloc:
                value = value.replace(parsed.netloc, "[webhook-host]")
        except ValueError:
            pass
    if len(value) > 500:
        value = value[-500:]
    return value


def _event_subscribed(config: WebhookConfig, event: str) -> bool:
    if not config.events:
        return False
    return "*" in config.events or event.lower() in config.events


def _artifact_summary(entry: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(entry, Mapping):
        return None
    summary = {}
    for key in ("relative", "sha256", "size_bytes", "artifact_id", "url"):
        if key in entry:
            summary[key] = entry.get(key)
    return summary


def build_delivery_payload(response: Mapping[str, Any]) -> dict[str, Any]:
    """Build the compact ``episode.delivered`` webhook payload."""

    deliverables = response.get("deliverables") or {}
    if isinstance(deliverables, Mapping):
        deliverable_summary = {
            key: _artifact_summary(value)
            for key, value in deliverables.items()
            if key != "stems" and isinstance(value, Mapping)
        }
        stems = deliverables.get("stems")
        if isinstance(stems, list):
            deliverable_summary["stems"] = [
                {
                    "relative": item.get("relative"),
                    "sha256": item.get("sha256"),
                    "placeholder": item.get("placeholder"),
                }
                for item in stems
                if isinstance(item, Mapping)
            ]
    else:
        deliverable_summary = {}
    checksums = response.get("checksums") or {}
    checksum_summary = None
    if isinstance(checksums, Mapping):
        checksum_summary = {
            "algorithm": checksums.get("algorithm"),
            "path": checksums.get("path"),
            "verification": checksums.get("verification"),
            "file_count": len(checksums.get("files") or {}),
        }
    video = response.get("video")
    video_summary = None
    if isinstance(video, Mapping):
        video_summary = {
            key: video.get(key)
            for key in ("sha256", "size_bytes", "real", "degraded", "burned_in", "width", "height")
            if key in video
        }
    delivery = {
        "delivery_id": response.get("delivery_id"),
        "version": response.get("version"),
        "cut_id": (response.get("cut") or {}).get("id")
        if isinstance(response.get("cut"), Mapping)
        else response.get("cut_id"),
        "cut_version": (response.get("cut") or {}).get("version")
        if isinstance(response.get("cut"), Mapping)
        else response.get("cut_version"),
        "mode": response.get("mode"),
        "degraded": response.get("degraded"),
        "include_stems": response.get("include_stems"),
        "note": response.get("note"),
        "request_params": response.get("request_params"),
        "video": video_summary,
        "deliverables": deliverable_summary,
        "checksums": checksum_summary,
        "gates": response.get("gates"),
        "warnings": response.get("warnings"),
    }
    audit_report = _artifact_summary(deliverables.get("audit_report"))
    audit = {
        "artifact": audit_report,
        "schema": (response.get("audit_report") or {}).get("schema")
        if isinstance(response.get("audit_report"), Mapping)
        else None,
    }
    timestamp = now_iso()
    return {
        "schema": WEBHOOK_SCHEMA,
        "event": "episode.delivered",
        "id": response.get("delivery_id") or new_event_id(),
        "webhook_event_id": new_event_id(),
        "timestamp": timestamp,
        "episode": {
            "id": response.get("episode_id"),
            "series_id": response.get("series_id"),
        },
        "delivery": delivery,
        "audit": audit,
    }


def build_resolve_bridge_payload(response: Mapping[str, Any]) -> dict[str, Any]:
    """Build the compact ``resolve_bridge.completed`` webhook payload."""

    bridge = response.get("resolve_bridge") or {}
    if isinstance(bridge, Mapping):
        bridge_summary = {
            "status": bridge.get("status"),
            "ok": bridge.get("ok"),
            "verified": bridge.get("verified"),
            "project": bridge.get("project"),
            "timeline": bridge.get("timeline"),
            "receipt_artifact_id": bridge.get("receipt_artifact_id"),
            "receipt_url": bridge.get("receipt_url"),
        }
    else:
        bridge_summary = {}
    return {
        "schema": WEBHOOK_SCHEMA,
        "event": "resolve_bridge.completed",
        "id": bridge.get("receipt_artifact_id") or new_event_id(),
        "webhook_event_id": new_event_id(),
        "timestamp": now_iso(),
        "episode": {
            "id": response.get("episode_id"),
            "series_id": response.get("series_id"),
        },
        "resolve_bridge": bridge_summary,
        "export": {
            "format": response.get("format"),
            "version": response.get("version"),
            "sha256": response.get("sha256"),
        },
    }


def _base_receipt(event: str, config: WebhookConfig) -> dict[str, Any]:
    return {
        "configured": config.configured,
        "event": event,
        "signed": bool(config.secret),
    }


def dispatch_webhook(
    settings: Settings | None,
    event: str,
    payload: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    """POST ``payload`` to the configured webhook URL with retries."""

    log = logger or LOGGER
    config = load_webhook_config(settings)
    receipt = _base_receipt(event, config)
    if not config.configured:
        receipt.update({"status": "not_configured", "delivered": False})
        return receipt
    if not _event_subscribed(config, event):
        receipt.update(
            {
                "status": "event_not_subscribed",
                "delivered": False,
                "subscribed_events": list(config.events),
            }
        )
        return receipt
    target = check_webhook_target(config, resolver=resolver)
    receipt["host"] = target.get("host")
    if not target.get("allowed"):
        reason = target.get("reason")
        receipt.update(
            {
                "status": "blocked",
                "delivered": False,
                "reason": reason,
                "hint": target.get("hint"),
            }
        )
        log.warning(
            "webhook blocked event=%s host=%s reason=%s",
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
    }
    if config.secret:
        headers["X-Tela-Signature"] = _sign_body(config.secret, sent_at, body)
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
                    config.url,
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
            final_error = error_kind or (f"http_{status_code}" if status_code else None)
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
            "webhook delivered event=%s id=%s host=%s status=%s attempts=%d duration_ms=%d",
            event,
            body_payload.get("id"),
            target.get("host"),
            final_code,
            len(attempts),
            duration_ms,
        )
    else:
        log.warning(
            "webhook delivery failed event=%s id=%s host=%s status=%s attempts=%d error=%s",
            event,
            body_payload.get("id"),
            target.get("host"),
            final_code,
            len(attempts),
            _redact(final_error, secret=config.secret, url=config.url),
        )
    return receipt


def replay_webhook_receipt(settings: Settings | None, event: str) -> dict[str, Any]:
    """Receipt for an idempotent replay: never re-sends the webhook."""

    config = load_webhook_config(settings)
    receipt = _base_receipt(event, config)
    if not config.configured:
        receipt.update({"status": "not_configured", "delivered": False})
    else:
        receipt.update({"status": "skipped_replay", "delivered": False})
    return receipt


def notify_delivery(
    settings: Settings | None,
    response: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    return dispatch_webhook(
        settings,
        "episode.delivered",
        build_delivery_payload(response),
        transport=transport,
        sleeper=sleeper,
        logger=logger,
    )


def notify_resolve_bridge(
    settings: Settings | None,
    response: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    return dispatch_webhook(
        settings,
        "resolve_bridge.completed",
        build_resolve_bridge_payload(response),
        transport=transport,
        sleeper=sleeper,
        logger=logger,
    )


def new_outbox_id() -> str:
    return "whk_" + uuid4().hex[:16]


def store_webhook_outbox(
    db,
    *,
    episode_id: str | None,
    event: str,
    payload: Mapping[str, Any],
    receipt: Mapping[str, Any],
) -> str:
    """Persist a failed/blocked webhook delivery for later manual resend."""

    outbox_id = new_outbox_id()
    stamp = now_iso()
    db.execute(
        """INSERT INTO webhook_outbox(
               id,episode_id,event,payload_json,status,attempts,last_status_code,
               last_error,receipt_json,created_at,updated_at,delivered_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            outbox_id,
            episode_id,
            event,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
            receipt.get("status") or "failed",
            int(receipt.get("attempt_count") or 0),
            receipt.get("status_code"),
            str(receipt.get("error") or "")[:500] or None,
            json.dumps(dict(receipt), ensure_ascii=False, sort_keys=True, default=str),
            stamp,
            stamp,
            stamp if receipt.get("delivered") else None,
        ),
    )
    return outbox_id


def update_webhook_outbox(db, outbox_id: str, receipt: Mapping[str, Any]) -> None:
    stamp = now_iso()
    db.execute(
        """UPDATE webhook_outbox
           SET status=?, attempts=COALESCE(attempts,0)+?, last_status_code=?,
               last_error=?, receipt_json=?, updated_at=?,
               delivered_at=CASE WHEN ?=1 THEN ? ELSE delivered_at END
           WHERE id=?""",
        (
            receipt.get("status") or "failed",
            int(receipt.get("attempt_count") or 0),
            receipt.get("status_code"),
            str(receipt.get("error") or "")[:500] or None,
            json.dumps(dict(receipt), ensure_ascii=False, sort_keys=True, default=str),
            stamp,
            1 if receipt.get("delivered") else 0,
            stamp,
            outbox_id,
        ),
    )


def _outbox_dict(row, *, include_payload: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": row["id"],
        "episode_id": row["episode_id"],
        "event": row["event"],
        "status": row["status"],
        "attempts": row["attempts"],
        "last_status_code": row["last_status_code"],
        "last_error": row["last_error"],
        "receipt": json.loads(row["receipt_json"] or "{}"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "delivered_at": row["delivered_at"],
    }
    if include_payload:
        data["payload"] = json.loads(row["payload_json"] or "{}")
    return data


def get_webhook_outbox(db, outbox_id: str) -> dict[str, Any] | None:
    row = db.execute(
        "SELECT * FROM webhook_outbox WHERE id=?", (outbox_id,)
    ).fetchone()
    return _outbox_dict(row, include_payload=True) if row is not None else None


def list_webhook_outbox(
    db,
    *,
    user=None,
    status: str | None = None,
    episode_id: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    query = (
        "SELECT o.* FROM webhook_outbox o "
        "LEFT JOIN episode e ON e.id = o.episode_id WHERE 1=1"
    )
    params: list[Any] = []
    if status:
        query += " AND o.status=?"
        params.append(status)
    if episode_id:
        query += " AND o.episode_id=?"
        params.append(episode_id)
    series_scope = getattr(user, "series", None) if user is not None else None
    if series_scope is not None:
        query += " AND e.series_id IN (SELECT value FROM json_each(?))"
        params.append(series_scope)
    query += " ORDER BY o.created_at DESC, o.rowid DESC LIMIT ?"
    params.append(max(1, min(int(limit), 200)))
    rows = db.execute(query, tuple(params)).fetchall()
    return [_outbox_dict(row) for row in rows]


__all__ = [
    "SUPPORTED_EVENTS",
    "WEBHOOK_SCHEMA",
    "WebhookConfig",
    "build_delivery_payload",
    "build_resolve_bridge_payload",
    "check_webhook_target",
    "dispatch_webhook",
    "get_webhook_outbox",
    "list_webhook_outbox",
    "load_webhook_config",
    "new_outbox_id",
    "notify_delivery",
    "notify_resolve_bridge",
    "replay_webhook_receipt",
    "store_webhook_outbox",
    "update_webhook_outbox",
]
