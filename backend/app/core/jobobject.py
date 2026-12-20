"""Windows Job Object process-tree helpers.

On POSIX ``process_tree`` starts the child in its own session/process group
and kills the whole group. On Windows it binds the child to a Job Object so
the child *and every descendant* can be terminated together.

No Windows API is touched on non-Windows platforms. The low-level kernel
bindings are injectable (``WindowsJobObject(api=...)``) so the lifecycle can
be tested without win32 or ctypes.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from contextlib import contextmanager, suppress

CREATE_SUSPENDED = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9


class WindowsJobObject:
    """Thin RAII wrapper around a Win32 Job Object handle.

    ``api`` provides ``create_job()``, ``assign(job, process_handle)``,
    ``resume(process_handle)``, ``terminate(job, exit_code)`` and
    ``close(job)``. The real ctypes implementation is only loaded lazily on
    Windows (see :func:`create_job_object`).
    """

    def __init__(self, api):
        self._api = api
        self.handle = api.create_job()
        if not self.handle:
            raise OSError("CreateJobObjectW failed")
        self._closed = False
        self.terminated = False
        enable_kill = getattr(api, "enable_kill_on_close", None)
        if callable(enable_kill):
            # Closing the last handle then terminates every process in the
            # job, so a killed backend cannot leave tela (and its VRAM) behind.
            enable_kill(self.handle)

    @property
    def closed(self) -> bool:
        return self._closed

    def assign(self, process_handle: int) -> None:
        self._check_open()
        if not self._api.assign(self.handle, process_handle):
            raise OSError("AssignProcessToJobObject failed")

    def resume(self, process_handle: int) -> None:
        self._check_open()
        if self._api.resume(process_handle) != 0:
            raise OSError("resume failed")

    def terminate(self, exit_code: int = 1) -> bool:
        self._check_open()
        ok = bool(self._api.terminate(self.handle, exit_code))
        if ok:
            self.terminated = True
        return ok

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._api.close(self.handle)

    def _check_open(self) -> None:
        if self._closed:
            raise OSError("job object is closed")

    def __enter__(self) -> WindowsJobObject:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.close()
        return False


def _load_windows_api():
    if sys.platform != "win32" or os.name != "nt":
        raise OSError("Windows Job Object is only available on Windows")
    import ctypes as ct
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR

    kernel = ct.WinDLL("kernel32", use_last_error=True)

    def bind(fn, result, *args):
        fn.restype = result
        fn.argtypes = args
        return fn

    create = bind(kernel.CreateJobObjectW, HANDLE, ct.c_void_p, LPCWSTR)
    assign = bind(kernel.AssignProcessToJobObject, BOOL, HANDLE, HANDLE)
    terminate = bind(kernel.TerminateJobObject, BOOL, HANDLE, DWORD)
    close = bind(kernel.CloseHandle, BOOL, HANDLE)
    set_info = bind(
        kernel.SetInformationJobObject, BOOL, HANDLE, ct.c_int, ct.c_void_p, DWORD
    )
    resume = bind(ct.WinDLL("ntdll").NtResumeProcess, ct.c_long, HANDLE)

    class _BasicLimitInformation(ct.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ct.c_longlong),
            ("PerJobUserTimeLimit", ct.c_longlong),
            ("LimitFlags", DWORD),
            ("MinimumWorkingSetSize", ct.c_size_t),
            ("MaximumWorkingSetSize", ct.c_size_t),
            ("ActiveProcessLimit", DWORD),
            ("Affinity", ct.c_size_t),
            ("PriorityClass", DWORD),
            ("SchedulingClass", DWORD),
        ]

    class _IoCounters(ct.Structure):
        _fields_ = [
            ("ReadOperationCount", ct.c_ulonglong),
            ("WriteOperationCount", ct.c_ulonglong),
            ("OtherOperationCount", ct.c_ulonglong),
            ("ReadTransferCount", ct.c_ulonglong),
            ("WriteTransferCount", ct.c_ulonglong),
            ("OtherTransferCount", ct.c_ulonglong),
        ]

    class _ExtendedLimitInformation(ct.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ct.c_size_t),
            ("JobMemoryLimit", ct.c_size_t),
            ("PeakProcessMemoryUsed", ct.c_size_t),
            ("PeakJobMemoryUsed", ct.c_size_t),
        ]

    class _KernelApi:
        @staticmethod
        def create_job():
            job = create(None, None)
            if not job:
                raise ct.WinError(ct.get_last_error())
            return job

        @staticmethod
        def assign(job, process_handle):
            if not assign(job, process_handle):
                raise ct.WinError(ct.get_last_error())
            return True

        @staticmethod
        def resume(process_handle):
            return resume(process_handle)

        @staticmethod
        def terminate(job, exit_code):
            if not terminate(job, exit_code):
                raise ct.WinError(ct.get_last_error())
            return True

        @staticmethod
        def close(job):
            return bool(close(job))

        @staticmethod
        def enable_kill_on_close(job):
            info = _ExtendedLimitInformation()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not set_info(
                job,
                JobObjectExtendedLimitInformation,
                ct.byref(info),
                ct.sizeof(info),
            ):
                raise ct.WinError(ct.get_last_error())
            return True

    return _KernelApi()


def create_job_object() -> WindowsJobObject:
    """Create a real Windows Job Object wrapper (raises OSError off Windows)."""
    return WindowsJobObject(_load_windows_api())


@contextmanager
def process_tree(args, *, job_factory=None, platform=None, **kwargs):
    """Spawn ``args`` in a process tree that is killed as a unit on exit."""
    if not isinstance(args, list) or kwargs.get("shell"):
        raise ValueError("argv list required")
    active_platform = sys.platform if platform is None else platform
    if active_platform != "win32":
        proc = subprocess.Popen(args, start_new_session=True, **kwargs)
        try:
            yield proc
        finally:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        return

    factory = job_factory or create_job_object
    job = factory()
    proc = None
    try:
        # CREATE_SUSPENDED prevents children escaping before assignment.
        creationflags = CREATE_SUSPENDED | int(kwargs.pop("creationflags", 0))
        proc = subprocess.Popen(args, creationflags=creationflags, **kwargs)
        try:
            job.assign(int(proc._handle))
            job.resume(int(proc._handle))
            yield proc
        finally:
            stopped = bool(job.terminate(1))
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if not stopped:
                raise OSError("job termination failed")
    finally:
        job.close()
