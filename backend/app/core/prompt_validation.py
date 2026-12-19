"""Prompt submission validation helpers shared by the core prompt-task API.

The pipeline module packs work-order requirements (required source, skill
version, prompt fields and timeline end) into ``validation_json`` when a
prompt task is opened.  Core ``PUT /prompt-tasks/{id}`` must keep those
requirements while recording the Q0 structure check result instead of
overwriting the whole document with ``{"challenge": true}``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any


def load_json_dict(value: Any) -> dict[str, Any] | None:
    """Parse a JSON object column, returning ``None`` for missing/invalid data."""

    if value is None:
        return None
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (str, bytes, bytearray)):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return dict(parsed) if isinstance(parsed, Mapping) else None
    return None


def _structure_helpers():
    # Lazy import avoids a core -> reviews import cycle at module import time.
    from ..reviews.q0 import (
        DEFAULT_END_SECONDS,
        DEFAULT_REQUIRED_FIELDS,
        validate_prompt_structure,
    )

    return DEFAULT_END_SECONDS, DEFAULT_REQUIRED_FIELDS, validate_prompt_structure


def _required_fields(requirements: Mapping[str, Any] | None) -> Sequence[str]:
    _default_end, default_fields, _validator = _structure_helpers()
    if isinstance(requirements, Mapping):
        fields = requirements.get("fields")
        if isinstance(fields, (list, tuple)) and fields and all(
            isinstance(item, str) and item.strip() for item in fields
        ):
            return tuple(fields)
    return default_fields


def _end_seconds(requirements: Mapping[str, Any] | None) -> float:
    default_end, _fields, _validator = _structure_helpers()
    if isinstance(requirements, Mapping):
        value = requirements.get("timeline_end_seconds")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    return float(default_end)


def merge_submission_validation(
    existing_raw: Any, prompt: str
) -> tuple[dict[str, Any], list[str]]:
    """Merge work-order requirements and Q0 structure validation results.

    Returns ``(merged_validation_json, structure_problems)``.  Existing
    ``requirements`` (and any other work-order metadata) are preserved; the
    one-time challenge marker and Q0 structure result are added.
    """

    existing = load_json_dict(existing_raw) or {}
    requirements = existing.get("requirements")
    if not isinstance(requirements, Mapping):
        requirements = None
    _default_end, _default_fields, validate_prompt_structure = _structure_helpers()
    problems = validate_prompt_structure(
        prompt or "",
        required_fields=_required_fields(requirements),
        end_seconds=_end_seconds(requirements),
    )
    merged = dict(existing)
    if requirements is not None:
        merged["requirements"] = dict(requirements)
    merged["challenge"] = True
    merged["structure"] = {"valid": not problems, "problems": list(problems)}
    merged["q0"] = {
        "gate": "Q0",
        "automatic": True,
        "structure_valid": not problems,
        "verdict": "pass" if not problems else "fail",
        "blocked": bool(problems),
        "problems": list(problems),
    }
    merged["problems"] = list(problems)
    return merged, problems


def requirement_problems(
    requirements: Mapping[str, Any] | None,
    *,
    source: str,
    skill_version: str,
) -> tuple[list[str], list[str]]:
    """Return ``(problems, fields)`` for work-order provenance requirements."""

    problems: list[str] = []
    fields: list[str] = []
    if not isinstance(requirements, Mapping):
        return problems, fields
    required_source = requirements.get("source")
    if isinstance(required_source, str) and required_source and source != required_source:
        problems.append(f"source must be {required_source}")
        fields.append("source")
    required_skill = requirements.get("skill_version")
    if (
        isinstance(required_skill, str)
        and required_skill
        and skill_version != required_skill
    ):
        problems.append(f"skill_version must be {required_skill}")
        fields.append("skill_version")
    return problems, fields


__all__ = [
    "load_json_dict",
    "merge_submission_validation",
    "requirement_problems",
]
