"""Small shared helpers (secret redaction and safe error strings)."""
from __future__ import annotations

import re

# Anything that looks like a credential must never reach an HTTP response,
# an engine/provider error string or a core event payload.
_PATTERNS = (
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{6,}"), "Bearer ***"),
    (
        re.compile(
            r"(?i)\b(sk|pk|rk|api[_-]?key|secret|token|password|passwd)[-_:= ]+[A-Za-z0-9._\-]{6,}"
        ),
        r"\1=***",
    ),
)


def redact(text: object, limit: int = 300) -> str | None:
    if text is None:
        return None
    out = str(text)
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    if len(out) > limit:
        out = out[: limit - 3] + "..."
    return out


def safe_error(exc: BaseException, limit: int = 300) -> str:
    return redact(f"{type(exc).__name__}: {exc}", limit) or type(exc).__name__


def safe_text(text: object, limit: int = 300) -> str | None:
    return redact(text, limit)
