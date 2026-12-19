"""Safe subprocess execution: list args only (never a shell), env hook, timeout, cancel, bounded capture.

Process-tree termination:
- Windows: try ``app.core.jobobject`` (Win32 Job Object). The child is spawned
  suspended, assigned to the Job Object and resumed; timeout/cancel terminates
  the whole tree via ``TerminateJobObject``. If the Job Object is unavailable
  or cannot be attached, fall back to ``taskkill /F /T /PID``.
- POSIX: the child gets its own process group/session and the whole group is
  killed with ``os.killpg``.

The platform check and Job Object factory are module-level hooks so tests can
exercise the Windows selection/fallback paths without calling Win32 APIs.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.core import jobobject
from app.core.jobobject import CREATE_NEW_PROCESS_GROUP, CREATE_SUSPENDED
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


def _is_windows() -> bool:
    return sys.platform == "win32"


def _create_job_object():
    """Create a Windows Job Object (injectable for tests; raises off Windows)."""
    return jobobject.create_job_object()


def _close_job(job) -> None:
    """Best-effort cleanup: terminate any survivors, then close the job handle."""
    if job is None:
        return
    try:
        if not getattr(job, "terminated", False):
            try:
                job.terminate()
            except Exception:
                pass
    finally:
        try:
            job.close()
        except Exception:
            pass


def _kill_tree(proc: subprocess.Popen, job=None) -> bool:
    """Kill the whole child tree; returns True when a Job Object handled it."""
    if job is not None:
        try:
            if job.terminate():
                return True
        except Exception:
            pass
    try:
        if _is_windows():
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except Exception:
            pass
    return False


def _spawn_windows(argv: list[str], popen_kwargs: dict, job_factory=None):
    """Spawn with a Job Object when possible; return ``(proc, job_or_None)``."""
    factory = job_factory or _create_job_object
    job = None
    try:
        job = factory()
    except Exception:
        job = None
    if job is None:
        proc = subprocess.Popen(
            argv, creationflags=CREATE_NEW_PROCESS_GROUP, **popen_kwargs
        )
        return proc, None
    try:
        proc = subprocess.Popen(
            argv,
            creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED,
            **popen_kwargs,
        )
    except Exception:
        _close_job(job)
        raise
    try:
        job.assign(int(proc._handle))
        job.resume(int(proc._handle))
    except Exception:
        # The suspended child was never attached: clean it up and fall back to
        # a normal spawn whose timeout/cancel path uses taskkill /F /T.
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        _close_job(job)
        proc = subprocess.Popen(
            argv, creationflags=CREATE_NEW_PROCESS_GROUP, **popen_kwargs
        )
        return proc, None
    return proc, job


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
    stdin_data: bytes | str | None = None,
    max_output: int = DEFAULT_MAX_OUTPUT,
    poll_interval: float = 0.02,
    job_object_factory: Callable[[], object] | None = None,
) -> ProcessResult:
    argv = _validate(args)
    full_env = _build_env(base_env, env, env_hook, inherit_env)
    stdin_payload: bytes | None = None
    if stdin_data is not None:
        stdin_payload = stdin_data.encode("utf8") if isinstance(stdin_data, str) else bytes(stdin_data)
    popen_kwargs: dict = {
        "env": full_env,
        "cwd": cwd,
        "stdin": subprocess.PIPE if stdin_payload is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "shell": False,
    }
    started = time.monotonic()
    if _is_windows():
        proc, job = _spawn_windows(argv, popen_kwargs, job_object_factory)
    else:
        proc = subprocess.Popen(argv, start_new_session=True, **popen_kwargs)
        job = None
    try:
        stdin_thread = None
        if stdin_payload is not None and proc.stdin is not None:
            def _write_stdin() -> None:
                try:
                    proc.stdin.write(stdin_payload)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass
                finally:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass

            stdin_thread = threading.Thread(target=_write_stdin, daemon=True)
            stdin_thread.start()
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
                _kill_tree(proc, job)
                break
            time.sleep(poll_interval)
        proc.wait()
        for t in threads:
            t.join(timeout=2)
        if stdin_thread is not None:
            stdin_thread.join(timeout=2)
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
    finally:
        _close_job(job)
