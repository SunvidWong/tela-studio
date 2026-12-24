"""Small, sandboxed media helpers shared by Q1 probing and VLM frame extraction.

Everything here avoids the project C: drive (plan v4.7), runs subprocesses with
argv lists (never ``shell=True``), applies timeouts and turns missing tools or
broken files into structured error tuples instead of raising.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_WINDOWS_TOOLS_ROOT = Path(
    os.getenv("TELA_WORKBENCH_ROOT", str(Path.home() / "TelaStudio"))
) / "tools"


def _is_c_drive(path: str | os.PathLike[str]) -> bool:
    raw = str(path).strip().upper()
    if raw.startswith("C:") or raw.startswith("\\\\?\\C:"):
        return True
    try:
        drive = Path(path).expanduser().resolve().drive.upper()
    except (OSError, RuntimeError, ValueError):
        return False
    return drive == "C:"


def assert_not_c_drive(path: str | os.PathLike[str]) -> None:
    if _is_c_drive(path):
        raise ValueError("project files must not be written to C:")


def find_binary(name: str, *, env_var: str | None = None) -> str | None:
    """Locate a media binary without touching the network or C:.

    Order: explicit env var, ``PATH``, then Windows project tools directory
    (<TELA_WORKBENCH_ROOT>/tools). On non-Windows hosts the Windows candidates are
    harmless non-existent paths.
    """

    if env_var:
        value = os.getenv(env_var)
        if value:
            candidate = Path(value)
            if candidate.is_file():
                return value
            if candidate.is_dir():
                for name_variant in (name, f"{name}.exe"):
                    nested = candidate / name_variant
                    if nested.is_file():
                        return str(nested)
    found = shutil.which(name)
    if found:
        return found
    candidates = [
        _WINDOWS_TOOLS_ROOT / "ffmpeg" / f"{name}.exe",
        _WINDOWS_TOOLS_ROOT / f"{name}.exe",
        _WINDOWS_TOOLS_ROOT / "ffmpeg" / "bin" / f"{name}.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def path_within_root(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> Path | None:
    """Resolve ``path`` and return it only when it stays inside ``root``."""

    try:
        root_path = Path(root).expanduser().resolve()
        target = Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if target == root_path or root_path in target.parents:
        return target
    return None


def run_command(
    argv: Sequence[str],
    *,
    timeout: float,
    runner: Any = None,
) -> tuple[int | None, str, str, str | None]:
    """Run an argv list; return ``(returncode, stdout, stderr, error_code)``."""

    tool = Path(argv[0]).name if argv else "command"
    run = runner or subprocess.run
    try:
        proc = run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return None, "", "", f"{tool}_missing"
    except subprocess.TimeoutExpired:
        return None, "", "", "timeout"
    except OSError:
        return None, "", "", f"{tool}_error"
    stdout = getattr(proc, "stdout", "") or ""
    stderr = getattr(proc, "stderr", "") or ""
    return getattr(proc, "returncode", 0), stdout, stderr, None


__all__ = [
    "assert_not_c_drive",
    "find_binary",
    "path_within_root",
    "run_command",
]
