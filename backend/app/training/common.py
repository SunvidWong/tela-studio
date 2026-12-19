"""Shared helpers for the Training Skill API routers."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from ..core import idempotency
from ..core.auth import Principal, require
from ..core.errors import Error

OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]
_bearer = HTTPBearer(auto_error=False)

SECRET_KEY_MARKERS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "credential",
    "authorization",
    "private_key",
)


def require_any(*scopes: str):
    """Accept a token holding any one of ``scopes`` (core ``require`` semantics)."""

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
    """Lazily install default adapters and apply idempotent schema extensions."""

    state = request.app.state
    if getattr(state, "training_adapters", None) is None:
        from .real_adapters import build_training_adapters

        state.training_adapters = build_training_adapters(
            getattr(state, "settings", None),
            app=request.app,
        )
    if not getattr(state, "training_schema_ready", False):
        from . import migrations

        migrations.ensure_schema(state.db)
        state.training_schema_ready = True


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    if not isinstance(value, str):
        return default
    text = value.strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf8")
    ).hexdigest()


def redact(value: Any) -> Any:
    """Recursively mask values stored under secret-looking keys."""

    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            text = str(key)
            lowered = text.lower()
            if any(marker in lowered for marker in SECRET_KEY_MARKERS):
                result[text] = "***redacted***"
            else:
                result[text] = redact(item)
        return result
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def run_write(
    request: Request,
    user: Principal,
    key: str | None,
    content: Any,
    action: Callable[[Any], tuple[Any, int]],
) -> JSONResponse:
    """Run a mutating action inside one write transaction with idempotency."""

    with request.app.state.db.write() as db:
        payload, status = idempotency.execute(db, user.id, key, content, lambda: action(db))
    return JSONResponse(payload, status_code=status)


def check_series(user: Principal, series_id: str | None) -> None:
    if series_id is not None:
        user.check(series_id)


def has_scope(db, user: Principal, scope: str) -> bool:
    row = db.execute("SELECT scopes FROM api_key WHERE id=?", (user.id,)).fetchone()
    if row is None:
        return False
    scopes = load_json(row["scopes"], [])
    return isinstance(scopes, list) and scope in scopes


def atomic_write_text(root: Path, relative: str, text: str) -> Path:
    """Write a small metadata file under ``root`` atomically."""

    resolved_root = root.resolve()
    target = (resolved_root / relative).resolve()
    if not target.is_relative_to(resolved_root):
        raise Error("invalid_path", 422, path=relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf8", newline="\n")
    os.replace(tmp, target)
    return target


def safe_component(value: Any, field: str = "id") -> str:
    text = str(value) if value is not None else ""
    if (
        not text
        or len(text) > 80
        or not text.replace("_", "").replace("-", "").replace(".", "").isalnum()
        or ".." in text
    ):
        raise Error("invalid_input", 422, fields=[field])
    return text
