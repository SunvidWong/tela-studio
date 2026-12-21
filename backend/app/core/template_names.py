"""Canonical delivery template ids/aliases (shared by Settings and delivery).

Kept in ``app.core`` so ``Settings`` can validate ``delivery_template`` at
startup without importing the delivery package (which would create a cycle via
``app.delivery.routes`` → ``core.guards`` → ``core.config``).
"""

from __future__ import annotations

TEMPLATE_IDS: tuple[str, ...] = ("default", "1080p", "4k", "vertical_1080")

TEMPLATE_ALIASES: dict[str, tuple[str, ...]] = {
    "default": ("1376x768", "16:9", "16x9"),
    "1080p": ("fhd", "full_hd", "1920x1080"),
    "4k": ("2160p", "uhd", "4k_uhd", "3840x2160"),
    "vertical_1080": (
        "9:16",
        "9x16",
        "1080x1920",
        "portrait",
        "vertical",
        "shorts",
        "reels",
    ),
}

_ALIAS_TO_ID: dict[str, str] = {}
for _template_id in TEMPLATE_IDS:
    _ALIAS_TO_ID[_template_id.lower()] = _template_id
    for _alias in TEMPLATE_ALIASES[_template_id]:
        _ALIAS_TO_ID[_alias.lower()] = _template_id


class TemplateNameError(ValueError):
    """Unknown or invalid delivery template name."""


def normalize_template_name(name: str | None) -> str | None:
    """Return the canonical template id for an id or alias (``None`` passthrough)."""

    if name is None:
        return None
    if not isinstance(name, str) or not name.strip():
        raise TemplateNameError("template name must be a non-empty string")
    canonical = _ALIAS_TO_ID.get(name.strip().lower())
    if canonical is None:
        allowed = ", ".join(TEMPLATE_IDS)
        raise TemplateNameError(f"unknown delivery template {name!r} (allowed: {allowed})")
    return canonical
