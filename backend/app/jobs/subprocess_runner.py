"""Safe subprocess execution: list args only (never a shell), env hook, timeout, cancel, bounded capture.

Windows Job Object process-tree binding is NOT done here (needs pywin32/ctypes; M0/core worker).
On POSIX the child gets its own process group and the whole group is killed.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from app.engine.base import CancelToken

EnvHook = Callable[[dict], "dict | None"]
DEFAULT_MAX_OUTPUT = 1_000_000


@dataclass(frozen=True)
class ProcessResult:
    args: tuple[str, ...]
    returncode: int | None
    stdout: str
    stderr: str
    duration: float
    timed_out: bool = False
    cancelled: bool = False
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.cancelled


class SubprocessError(ValueError):
    pass


def _validate(args: Sequence[str]) -> list[str]:
    if isinstance(args, (str, bytes)) or not args:
        raise SubprocessError("args must be a non-empty list of strings (shell strings are not accepted)")
    out = [os.fspath(a) if isinstance(a, os.PathLike) else a for a in args]
    if not all(isinstance(a, str) and "\x00" not in a for a in out):
        raise SubprocessError("all args must be NUL-free strings")
    return out


def _build_env(base: Mapping[str, str] | None, extra: Mapping[str, str] | None, hook: EnvHook | None, inherit: bool) -> dict:
    env = dict(os.environ) if inherit else {}
    env.update(base or {})
    env.update(extra or {})
    if hook is not None:
        replaced = hook(env)
        env = dict(replaced) if replaced is not None else env
    return {str(k): str(v) for k, v in env.items()}


def _pump(stream, sink: list[bytes], limit: int, flag: list[bool]) -> None:
    used = 0
    for chunk in iter(lambda: stream.read(4096), b""):
        room = limit - used
        if room > 0:
            sink.append(chunk[:room])
            used += min(len(chunk), room)
        if len(chunk) > room:
            flag[0] = True  # keep draining so the child never blocks on a full pipe


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()


def run_process(
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    env_hook: EnvHook | None = None,
    inherit_env: bool = True,
    base_env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    timeout: float | None = None,
    cancel: CancelToken | None = None,
    max_output: int = DEFAULT_MAX_OUTPUT,
    poll_interval: float = 0.02,
) -> ProcessResult:
    argv = _validate(args)
    full_env = _build_env(base_env, env, env_hook, inherit_env)
    popen_kwargs: dict = {}
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    started = time.monotonic()
    proc = subprocess.Popen(  # noqa: S603 - list args, shell=False
        argv, env=full_env, cwd=cwd, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, **popen_kwargs,
    )
    out_buf: list[bytes] = []
    err_buf: list[bytes] = []
    truncated = [False]
    threads = [
        threading.Thread(target=_pump, args=(proc.stdout, out_buf, max_output, truncated), daemon=True),
        threading.Thread(target=_pump, args=(proc.stderr, err_buf, max_output, truncated), daemon=True),
    ]
    for t in threads:
        t.start()

    timed_out = cancelled = False
    while proc.poll() is None:
        if cancel is not None and cancel.cancelled:
            cancelled = True
        elif timeout is not None and time.monotonic() - started > timeout:
            timed_out = True
        if cancelled or timed_out:
            _kill_tree(proc)
            break
        time.sleep(poll_interval)
    proc.wait()
    for t in threads:
        t.join(timeout=2)
    return ProcessResult(
        args=tuple(argv),
        returncode=proc.returncode,
        stdout=b"".join(out_buf).decode("utf-8", "replace"),
        stderr=b"".join(err_buf).decode("utf-8", "replace"),
        duration=time.monotonic() - started,
        timed_out=timed_out,
        cancelled=cancelled,
        truncated=truncated[0],
    )
