"""CORS allowlist parsing for ``TELA_CORS_ORIGINS``."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)


def cors_origins(environ=None) -> list[str]:
    """Return a safe CORS allowlist from ``TELA_CORS_ORIGINS``.

    Wildcards (``*``), ``null`` and malformed origins are rejected; an empty or
    fully rejected configuration falls back to the localhost dev defaults.
    """

    env = os.environ if environ is None else environ
    raw = env.get("TELA_CORS_ORIGINS")
    if raw is None:
        return list(DEFAULT_CORS_ORIGINS)
    origins: list[str] = []
    for piece in raw.split(","):
        candidate = piece.strip()
        if not candidate or candidate.lower() == "null" or "*" in candidate:
            continue
        parts = urlsplit(candidate)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            continue
        if "@" in parts.netloc or any(ch.isspace() for ch in parts.netloc):
            continue
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in origins:
            origins.append(origin)
    return origins or list(DEFAULT_CORS_ORIGINS)

