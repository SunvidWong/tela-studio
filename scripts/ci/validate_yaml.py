#!/usr/bin/env python3
"""Validate YAML syntax for workflow files and Windows script configs.

With no arguments, validates ``.github/workflows/*.yml|*.yaml`` plus any
YAML files under ``scripts/windows`` (when that directory exists).

Note: PyYAML implements YAML 1.1, so a bare top-level ``on:`` key (standard
in GitHub Actions workflows) parses as boolean ``True``. GitHub parses
workflows as YAML 1.2 where ``on`` is the string key; this script only checks
that each file is syntactically valid and maps to a top-level mapping.
"""

from __future__ import annotations

import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - environment guard
    print("PyYAML is required: python -m pip install pyyaml", file=sys.stderr)
    raise SystemExit(2) from None


def default_targets(root: Path) -> list[Path]:
    workflows = root / ".github" / "workflows"
    targets = sorted(workflows.glob("*.yml")) + sorted(workflows.glob("*.yaml"))
    windows_dir = root / "scripts" / "windows"
    if windows_dir.is_dir():
        targets += sorted(windows_dir.rglob("*.yml"))
        targets += sorted(windows_dir.rglob("*.yaml"))
    return targets


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[2]
    targets = [Path(arg) for arg in argv[1:]] if len(argv) > 1 else default_targets(root)
    if not targets:
        print("No YAML files to validate.")
        return 0

    failures: list[str] = []
    for target in targets:
        if not target.is_file():
            failures.append(f"{target}: file not found")
            continue
        try:
            data = yaml.safe_load(target.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            failures.append(f"{target}: {exc}")
            continue
        if not isinstance(data, dict):
            failures.append(f"{target}: expected a top-level mapping, got {type(data).__name__}")
            continue
        print(f"OK: {target} ({len(data)} top-level keys)")

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
