"""Small, dependency-free structural diff for immutable script versions."""

from __future__ import annotations

from typing import Any


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def diff_json(before: Any, after: Any, path: str = "") -> list[dict[str, Any]]:
    """Return a list of add/remove/replace changes between two JSON values."""
    changes: list[dict[str, Any]] = []
    if isinstance(before, dict) and isinstance(after, dict):
        keys = list(before.keys()) + [
            key for key in after.keys() if key not in before
        ]
        for key in keys:
            child = _join(path, str(key))
            if key not in before:
                changes.append(
                    {"path": child, "op": "add", "before": None, "after": after[key]}
                )
            elif key not in after:
                changes.append(
                    {
                        "path": child,
                        "op": "remove",
                        "before": before[key],
                        "after": None,
                    }
                )
            else:
                changes.extend(diff_json(before[key], after[key], child))
        return changes
    if isinstance(before, list) and isinstance(after, list):
        shared = min(len(before), len(after))
        for index in range(shared):
            changes.extend(
                diff_json(before[index], after[index], f"{path}[{index}]")
            )
        for index in range(shared, len(after)):
            changes.append(
                {
                    "path": f"{path}[{index}]",
                    "op": "add",
                    "before": None,
                    "after": after[index],
                }
            )
        for index in range(shared, len(before)):
            changes.append(
                {
                    "path": f"{path}[{index}]",
                    "op": "remove",
                    "before": before[index],
                    "after": None,
                }
            )
        return changes
    if before != after:
        changes.append(
            {"path": path, "op": "replace", "before": before, "after": after}
        )
    return changes


def diff_scripts(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    return diff_json(before, after)
