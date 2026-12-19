import os
import signal
import subprocess
from contextlib import contextmanager, suppress


@contextmanager
def process_tree(args, **kwargs):
    if not isinstance(args, list) or kwargs.get("shell"):
        raise ValueError("argv list required")
    if os.name != "nt":
        proc = subprocess.Popen(args, start_new_session=True, **kwargs)
        try:
            yield proc
        finally:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        return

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
    resume = bind(ct.WinDLL("ntdll").NtResumeProcess, ct.c_long, HANDLE)
    job = create(None, None)
    if not job:
        raise ct.WinError(ct.get_last_error())
    try:
        # CREATE_SUSPENDED prevents children escaping before assignment.
        proc = subprocess.Popen(
            args, creationflags=0x4 | kwargs.pop("creationflags", 0), **kwargs
        )
        try:
            if not assign(job, int(proc._handle)):
                raise ct.WinError(ct.get_last_error())
            if resume(int(proc._handle)) != 0:
                raise OSError("resume failed")
            yield proc
        finally:
            stopped = terminate(job, 1)
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if not stopped:
                raise OSError("job termination failed")
    finally:
        close(job)
