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
``frontend_not_built`` with a hint instead of a cryptic 404 (the absolute dist
path is logged server-side only); asset misses stay 404.  GET and HEAD are
supported.  The service worker and ``index.html`` are served ``Cache-Control:
no-cache`` so a new deploy with hashed assets is picked up immediately, while
hashed ``/assets/*`` files are immutable.  Known extensions use an explicit
MIME table (Windows registry entries cannot turn ``.js`` into ``text/plain``).
"""
from __future__ import annotations

import logging
import mimetypes
import os
from collections.abc import Mapping
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from .errors import Error

logger = logging.getLogger("tela.frontend")

FRONTEND_DIST_ENV = "TELA_FRONTEND_DIST"

_NO_CACHE = "no-cache"
_IMMUTABLE = "public, max-age=31536000, immutable"
_ONE_DAY = "public, max-age=86400"

# Explicit table wins over ``mimetypes.guess_type``: on Windows Python reads
# HKCR registry mappings where ``.js`` can be registered as ``text/plain``,
# which combined with ``nosniff`` would make <script type="module"> fail and
# the app render blank.  Unknown extensions fall back to mimetypes.
_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".wasm": "application/wasm",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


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
        media_type = media_type_for(path.name)
    return FileResponse(
        path,
        media_type=media_type,
        headers={
            "Cache-Control": cache_control,
            "X-Content-Type-Options": "nosniff",
        },
    )


def media_type_for(filename: str) -> str:
    """Pick a deterministic MIME type, independent of OS registry state."""
    suffix = Path(filename).suffix.lower()
    if suffix in _MIME_TYPES:
        return _MIME_TYPES[suffix]
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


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
            logger.warning(
                "frontend dist not built: %s (set %s or run npm run build)",
                dist,
                FRONTEND_DIST_ENV,
            )
            raise Error(
                "frontend_not_built",
                503,
                hint=(
                    "build the frontend (cd frontend && npm ci && npm run build) "
                    "or set TELA_FRONTEND_DIST to the built dist directory"
                ),
            )
        return _file_response(
            index_file, cache_control=_NO_CACHE, media_type=media_type_for("index.html")
        )

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_root():
        return _require_index()

    @app.api_route("/index.html", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_index():
        return _require_index()

    @app.api_route("/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_service_worker():
        target = _safe_file(dist, "sw.js")
        if target is None:
            raise Error("not_found", 404, resource="sw.js")
        return _file_response(
            target, cache_control=_NO_CACHE, media_type=media_type_for("sw.js")
        )

    @app.api_route("/manifest.webmanifest", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_manifest():
        target = _safe_file(dist, "manifest.webmanifest")
        if target is None:
            raise Error("not_found", 404, resource="manifest.webmanifest")
        return _file_response(
            target,
            cache_control=_NO_CACHE,
            media_type=media_type_for("manifest.webmanifest"),
        )

    @app.api_route("/assets/{asset_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_asset(asset_path: str):
        target = _safe_file(dist / "assets", asset_path)
        if target is None:
            raise Error("not_found", 404, resource="assets/" + asset_path)
        return _file_response(target, cache_control=_IMMUTABLE)

    @app.api_route("/icons/{asset_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def frontend_icon(asset_path: str):
        target = _safe_file(dist / "icons", asset_path)
        if target is None:
            raise Error("not_found", 404, resource="icons/" + asset_path)
        return _file_response(target, cache_control=_ONE_DAY)

    return dist
