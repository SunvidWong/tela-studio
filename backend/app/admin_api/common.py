"""Shared helpers for the Admin / Assets / Audit API."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from fastapi.security import HTTPBearer

from ..core.auth import Principal, require
from ..core.errors import Error

OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]

_bearer = HTTPBearer(auto_error=False)

# Markers only; keys ending with a safe suffix such as "_id" or "_prefix" are
# structural metadata and are kept (for example audit ``api_key_id``).
SECRET_KEY_MARKERS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "key_hash",
    "authorization",
    "credential",
    "private_key",
    "session_key",
)
_SAFE_KEY_SUFFIXES = (
    "_id",
    "_ids",
    "_prefix",
    "_present",
    "_count",
    "_name",
    "_type",
    "_status",
    "_at",
    "_url",
    "_mode",
    "_code",
)
_PATTERNS = (
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{6,}"), "Bearer [REDACTED]"),
    (
        re.compile(
            r"(?i)\b(sk|pk|rk|api[_-]?key|secret|token|password|passwd)[-_:= ]+[A-Za-z0-9._\-]{4,}"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(?i)\btela_[A-Za-z0-9._\-]{12,}"), "[REDACTED]"),
)

IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}
MEDIA_TYPES = {
    **IMAGE_MEDIA_TYPES,
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".json": "application/json",
    ".srt": "text/plain; charset=utf-8",
    ".ass": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".edl": "text/plain; charset=utf-8",
    ".fcpxml": "application/xml; charset=utf-8",
}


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
    """Apply idempotent admin schema additions once per app instance."""

    state = request.app.state
    if getattr(state, "admin_schema_ready", False):
        return
    from . import migrations

    with state.db.write() as db:
        migrations.apply(db)
    state.admin_schema_ready = True


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load_json(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    if lowered in {"key", "keys"}:
        return True
    if lowered.endswith(_SAFE_KEY_SUFFIXES):
        return False
    return any(marker in lowered for marker in SECRET_KEY_MARKERS)


def redact_text(value: str, *, limit: int = 4000) -> str:
    out = value
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    if len(out) > limit:
        out = out[: limit - 3] + "..."
    return out


def scrub(value: Any, *, depth: int = 0) -> Any:
    """Recursively remove secret-looking keys/values from response metadata."""

    if depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            text_key = str(key)
            if _sensitive_key(text_key):
                result[text_key] = "[REDACTED]"
            else:
                result[text_key] = scrub(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [scrub(item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return redact_text(str(value))


def table_exists(db, table: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def table_columns(db, table: str) -> set[str]:
    if not table_exists(db, table):
        return set()
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def safe_path(data_root: Path | str, raw: Any) -> Path | None:
    """Resolve ``raw`` to a file inside ``data_root`` or return ``None``.

    Rejects non-strings, NUL bytes, ``..`` components, paths resolving outside
    ``data_root`` (including symlinks), any ``secrets`` directory and local
    secret/database files.
    """

    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or "\x00" in text:
        return None
    normalized = text.replace("\\", "/")
    raw_parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in raw_parts):
        return None
    root = Path(data_root).resolve()
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(root):
        return None
    relative = resolved.relative_to(root)
    lowered = [part.lower() for part in relative.parts]
    if any(part == "secrets" for part in lowered):
        return None
    if any(
        part.startswith(".env") or part.startswith("studio.db")
        for part in lowered
    ):
        return None
    return resolved


def relative_path(data_root: Path | str, raw: Any) -> str | None:
    resolved = safe_path(data_root, raw)
    if resolved is None:
        return None
    return resolved.relative_to(Path(data_root).resolve()).as_posix() or None


def existing_safe_file(data_root: Path | str, raw: Any) -> Path | None:
    resolved = safe_path(data_root, raw)
    if resolved is None or not resolved.is_file():
        return None
    return resolved


def sanitize_metadata(data_root: Path | str, value: Any, *, depth: int = 0) -> Any:
    """Scrub secrets and confine path-like metadata values to relative paths."""

    if depth > 8:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            text_key = str(key)
            lowered = text_key.lower()
            if _sensitive_key(text_key):
                result[text_key] = "[REDACTED]"
            elif (
                isinstance(item, str)
                and ("path" in lowered or "file" in lowered)
                and "url" not in lowered
            ):
                result[text_key] = relative_path(data_root, item)
            else:
                result[text_key] = sanitize_metadata(
                    data_root, item, depth=depth + 1
                )
        return result
    if isinstance(value, (list, tuple)):
        return [sanitize_metadata(data_root, item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return redact_text(str(value))


def principal_allows(user: Principal, series_id: str | None) -> bool:
    if user.series is None or series_id is None:
        return True
    try:
        allowed = json.loads(user.series)
    except (TypeError, ValueError):
        return False
    return isinstance(allowed, list) and series_id in allowed
