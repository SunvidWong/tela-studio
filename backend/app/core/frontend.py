"""Serve the built frontend (``frontend/dist``) from the FastAPI backend.

The Vite production build is consumed by the backend in the same origin as
``/api/v1`` (no CORS / dev proxy needed in production).  Only the explicit
frontend asset namespaces are served; ``/api/*``, ``/docs``, ``/openapi.json``
and unknown API paths keep their normal JSON/404 behaviour.

Resolution order for the dist directory:

1. ``TELA_FRONTEND_DIST`` (absolute, or relative to the repo root);
2. ``<data_root>/app/frontend/dist`` when it exists (deployed Windows layout);
3. ``<repo root>/frontend/dist`` (local worktree / editable install).

When the dist is missing ``GET /`` returns a structured 503
``frontend_not_built`` with a hint instead of a cryptic 404; asset misses stay
404.  The service worker and ``index.html`` are served ``Cache-Control:
no-cache`` so a new deploy with hashed assets is picked up immediately, while
hashed ``/assets/*`` files are immutable.
"""
from __future__ import annotations

import mimetypes
import os
from collections.abc import Mapping
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from .errors import Error

FRONTEND_DIST_ENV = "TELA_FRONTEND_DIST"

_NO_CACHE = "no-cache"
_IMMUTABLE = "public, max-age=31536000, immutable"
_ONE_DAY = "public, max-age=86400"


def repo_root() -> Path:
    """Repository root for both worktrees and editable deployments."""
    return Path(__file__).resolve().parents[3]


def resolve_frontend_dist(
    *,
    data_root: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve the frontend dist directory (may not exist yet)."""
    source = os.environ if env is None else env
    raw = str(source.get(FRONTEND_DIST_ENV, "") or "").strip()
    root = repo_root()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        return candidate.resolve()
    if data_root is not None:
        deployed = Path(data_root).expanduser().resolve() / "app" / "frontend" / "dist"
        if deployed.is_dir():
            return deployed
    return (root / "frontend" / "dist").resolve()


def _safe_file(base: Path, relative: str) -> Path | None:
    """Return a file under ``base`` or None for traversal/missing paths."""
    if not relative or "\x00" in relative:
        return None
    try:
        target = (base / relative).resolve()
        resolved_base = base.resolve()
    except (OSError, RuntimeError):
        return None
    if target != resolved_base and not target.is_relative_to(resolved_base):
        return None
    if not target.is_file():
        return None
    return target


def _file_response(
    path: Path,
    *,
    cache_control: str,
    media_type: str | None = None,
) -> FileResponse:
    if media_type is None:
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        headers={
            "Cache-Control": cache_control,
            "X-Content-Type-Options": "nosniff",
        },
    )


def install_frontend(
    app: FastAPI,
    *,
    dist_dir: Path | None = None,
    data_root: str | os.PathLike[str] | None = None,
) -> Path:
    """Register read-only static routes for the built frontend."""
    dist = Path(dist_dir).resolve() if dist_dir is not None else resolve_frontend_dist(
        data_root=data_root
    )
    app.state.frontend_dist = dist

    index_file = dist / "index.html"

    def _require_index() -> FileResponse:
        if not index_file.is_file():
            raise Error(
                "frontend_not_built",
                503,
                dist=str(dist),
                hint=(
                    "build the frontend (cd frontend && npm ci && npm run build) "
                    "or set TELA_FRONTEND_DIST to the built dist directory"
                ),
            )
        return _file_response(
            index_file, cache_control=_NO_CACHE, media_type="text/html; charset=utf-8"
        )

    @app.get("/", include_in_schema=False)
    def frontend_root():
        return _require_index()

    @app.get("/index.html", include_in_schema=False)
    def frontend_index():
        return _require_index()

    @app.get("/sw.js", include_in_schema=False)
    def frontend_service_worker():
        target = _safe_file(dist, "sw.js")
        if target is None:
            raise Error("not_found", 404, resource="sw.js")
        return _file_response(
            target, cache_control=_NO_CACHE, media_type="application/javascript; charset=utf-8"
        )

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def frontend_manifest():
        target = _safe_file(dist, "manifest.webmanifest")
        if target is None:
            raise Error("not_found", 404, resource="manifest.webmanifest")
        return _file_response(
            target,
            cache_control=_NO_CACHE,
            media_type="application/manifest+json; charset=utf-8",
        )

    @app.get("/assets/{asset_path:path}", include_in_schema=False)
    def frontend_asset(asset_path: str):
        target = _safe_file(dist / "assets", asset_path)
        if target is None:
            raise Error("not_found", 404, resource="assets/" + asset_path)
        return _file_response(target, cache_control=_IMMUTABLE)

    @app.get("/icons/{asset_path:path}", include_in_schema=False)
    def frontend_icon(asset_path: str):
        target = _safe_file(dist / "icons", asset_path)
        if target is None:
            raise Error("not_found", 404, resource="icons/" + asset_path)
        return _file_response(target, cache_control=_ONE_DAY)

    return dist
