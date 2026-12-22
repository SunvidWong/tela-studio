"""Shared request helpers for the audio API routers."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer

from ..audio.timeline import PathPolicyError, TimelineError, validate_path_arg
from ..core import idempotency
from ..core.auth import Principal, require
from ..core.errors import Error

OptionalKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=256)]
_bearer = HTTPBearer(auto_error=False)
_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def require_any(*scopes: str):
    """Like ``core.auth.require`` but accepts any of the given scopes.

    The core authenticator only counts a hit after the scope check succeeds,
    so failed fallbacks do not consume the rate limit.
    """

    checks = tuple(require(scope) for scope in scopes)

    def authenticate_any(request: Request, credentials=Depends(_bearer)):
        last: Error | None = None
        for check in checks:
            try:
                return check(request, credentials)
            except Error as exc:
                last = exc
        raise last or Error("unauthorized", 401)

    return authenticate_any


def ensure_ready(request: Request) -> None:
    """Lazily install default adapters and apply idempotent schema extensions."""

    state = request.app.state
    if getattr(state, "audio_adapters", None) is None:
        from .factory import build_audio_adapters

        state.audio_adapters = build_audio_adapters(getattr(state, "settings", None))
    if not getattr(state, "audio_schema_ready", False):
        from . import migrations

        with state.db.write() as db:
            migrations.apply(db)
        state.audio_schema_ready = True


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def load_json(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list, int, float, bool)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def safe_component(value: Any, field: str = "id") -> str:
    text = str(value) if value is not None else ""
    if (
        not text
        or len(text) > 80
        or not _SAFE_COMPONENT.match(text)
        or text in {".", ".."}
        or ".." in text
    ):
        raise Error("invalid_input", 422, fields=[field])
    return text


def validate_optional_path(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    try:
        return validate_path_arg(value, field_name=field)
    except (PathPolicyError, TimelineError) as exc:
        raise Error("invalid_input", 422, fields=[field], detail=str(exc)) from exc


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


def check_path_series_access(user: Principal, root: Path, target: Path) -> None:
    """Series-scoped API keys may only reference projects/<allowed series>/..."""

    if user.series is None:
        return
    projects_root = (Path(root).expanduser().resolve() / "projects").resolve()
    try:
        relative = target.expanduser().resolve().relative_to(projects_root)
    except (ValueError, OSError):
        raise Error("forbidden", 403, detail="path is outside the allowed series scope") from None
    if not relative.parts:
        raise Error("forbidden", 403, detail="path is outside the allowed series scope")
    user.check(relative.parts[0])


def get_episode(db, episode_id: str, user: Principal):
    row = db.execute(
        "SELECT e.id AS id, e.series_id AS series_id, e.status AS status, "
        "s.frame_count AS frame_count, s.fps AS fps, s.audio_policy AS audio_policy "
        "FROM episode e JOIN series s ON s.id=e.series_id WHERE e.id=?",
        (episode_id,),
    ).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="episode", id=episode_id)
    user.check(row["series_id"])
    return row


def fetch_voice(db, voice_id: str) -> dict[str, Any]:
    row = db.execute("SELECT * FROM voice_profile WHERE id=?", (voice_id,)).fetchone()
    if row is None:
        raise Error("not_found", 404, resource="voice", id=voice_id)
    return dict(row)


def atomic_write_bytes(root: Path, path: Path, data: bytes) -> Path:
    """Write a small placeholder file under ``root`` atomically."""

    resolved_root = root.resolve()
    target = path.resolve()
    if not target.is_relative_to(resolved_root):
        raise Error("invalid_path", 422, path=str(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return target
