"""Small injectable subprocess runner used by the face swap pipeline.

Tests replace the runner with a deterministic fake so the pipeline never
needs real ffmpeg/PySceneDetect/ultralytics binaries.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class CommandRunner(Protocol):
    def run(self, argv: list[str], *, timeout: float = 120.0) -> CommandResult: ...


class SubprocessRunner:
    """Real runner (``subprocess.run`` with captured text output)."""

    def run(self, argv: list[str], *, timeout: float = 120.0) -> CommandResult:
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise MediaCommandError(f"command not found: {argv[0]} ({exc})") from exc
        except subprocess.TimeoutExpired as exc:
            raise MediaCommandError(f"command timed out after {timeout:g}s: {argv[0]}") from exc
        return CommandResult(proc.returncode, proc.stdout or "", proc.stderr or "")


class MediaCommandError(RuntimeError):
    """A local media tool (ffmpeg/ffprobe/python helper) failed."""


def resolve_binary(name: str, env_var: str | None = None) -> str:
    """Return an executable path from an env override or PATH."""

    override = (os.getenv(env_var) or "").strip() if env_var else ""
    if override:
        return override
    return shutil.which(name) or name


__all__ = [
    "CommandResult",
    "CommandRunner",
    "MediaCommandError",
    "SubprocessRunner",
    "resolve_binary",
]
