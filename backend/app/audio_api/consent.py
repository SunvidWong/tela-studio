"""Voice consent evaluation shared by voices, dubbing and the delivery gate.

A voice card may only be used for dubbing / cloning when it carries a consent
record (signed document hash, usage scope and expiry) and that record has not
been revoked or expired (plan v4.7 sections 19/22).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any, Mapping

from ..core.errors import Error

ALLOWED_CONSENT_SCOPES = frozenset(
    {"dubbing", "clone", "training", "marketing", "all"}
)
CONSENT_USAGES = ("dubbing", "clone")

# reason -> HTTP status (used when a route raises on an invalid consent)
REASON_STATUS = {
    "voice_consent_revoked": 409,
    "voice_consent_expired": 409,
    "voice_consent_missing": 422,
    "voice_consent_expiry_required": 422,
    "voice_consent_expiry_invalid": 422,
    "voice_consent_scope_denied": 422,
}


def parse_consent_scope(value: Any) -> list[str]:
    """Accept a JSON list, a comma separated string or a list instance."""

    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            items = [part.strip() for part in text.split(",")]
        else:
            if isinstance(parsed, list):
                items = parsed
            elif isinstance(parsed, str):
                items = [parsed]
            else:
                items = []
    else:
        raise ValueError("consent_scope must be a list or string")
    result: list[str] = []
    for item in items:
        text = str(item).strip().lower()
        if text and text not in result:
            result.append(text)
    return result


def validate_consent_scope(values: list[str]) -> list[str]:
    scopes = []
    for value in values:
        text = str(value).strip().lower()
        if text not in ALLOWED_CONSENT_SCOPES:
            allowed = ", ".join(sorted(ALLOWED_CONSENT_SCOPES))
            raise ValueError(f"invalid consent scope {value!r}; allowed: {allowed}")
        if text not in scopes:
            scopes.append(text)
    return scopes


def parse_expiry(value: Any) -> datetime | None:
    """Parse an ISO date / datetime into an aware UTC datetime.

    Date-only values are valid through the end of that UTC day.
    """

    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(
            value.year, value.month, value.day, 23, 59, 59, 999999,
            tzinfo=timezone.utc,
        )
        return parsed
    else:
        text = str(value).strip()
        if not text:
            return None
        if len(text) == 10:
            day = date.fromisoformat(text)
            return datetime(
                day.year, day.month, day.day, 23, 59, 59, 999999,
                tzinfo=timezone.utc,
            )
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _as_mapping(voice: Any) -> Mapping[str, Any]:
    if isinstance(voice, Mapping):
        return voice
    try:
        return dict(voice)
    except (TypeError, ValueError) as exc:
        raise TypeError("voice must be a mapping or row") from exc


def evaluate_consent(
    voice: Any, usage: str = "dubbing", now: datetime | None = None
) -> list[str]:
    """Return stable reason codes why ``usage`` is not allowed (empty = valid)."""

    data = _as_mapping(voice)
    usage = str(usage).strip().lower()
    current = now or datetime.now(timezone.utc)
    if data.get("revoked_at") or str(data.get("status") or "").lower() == "revoked":
        return ["voice_consent_revoked"]
    reasons: list[str] = []
    consent_hash = data.get("consent_hash")
    if not consent_hash:
        reasons.append("voice_consent_missing")
    expires_raw = data.get("expires_at")
    if not expires_raw:
        reasons.append("voice_consent_expiry_required")
    else:
        try:
            expires = parse_expiry(expires_raw)
        except (TypeError, ValueError):
            reasons.append("voice_consent_expiry_invalid")
        else:
            if expires is not None and expires <= current:
                reasons.append("voice_consent_expired")
    if consent_hash:
        try:
            scopes = parse_consent_scope(data.get("consent_scope"))
        except ValueError:
            scopes = []
        if usage not in scopes and "all" not in scopes:
            reasons.append("voice_consent_scope_denied")
    return list(dict.fromkeys(reasons))


def require_consent(voice: Any, usage: str = "dubbing") -> None:
    """Raise the core API error when the consent record is not valid."""

    reasons = evaluate_consent(voice, usage)
    if not reasons:
        return
    code = reasons[0]
    data = _as_mapping(voice)
    raise Error(code, REASON_STATUS.get(code, 409), voice_id=data.get("id"), usage=usage, reasons=reasons)


def consent_summary(voice: Any) -> dict[str, dict[str, Any]]:
    data = _as_mapping(voice)
    summary: dict[str, dict[str, Any]] = {}
    for usage in CONSENT_USAGES:
        reasons = evaluate_consent(data, usage)
        summary[usage] = {"valid": not reasons, "reasons": reasons}
    return summary
