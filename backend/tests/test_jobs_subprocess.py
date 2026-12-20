import io
import json
import sys
import threading

import pytest

from app.core import jobobject
from app.core.jobobject import WindowsJobObject
from app.engine.base import CancelToken
from app.jobs import subprocess_runner as runner
from app.jobs.subprocess_runner import SubprocessError, run_process

PY = sys.executable


def test_list_args_not_shell_interpreted():
    nasty = "a b; echo INJECTED && $HOME `id`"
    r = run_process([PY, "-c", "import sys, json; print(json.dumps(sys.argv[1:]))", nasty, "two words"])
    assert r.ok and json.loads(r.stdout) == [nasty, "two words"]


def test_rejects_shell_strings_and_empty():
    for bad in ("echo hi", [], b"x", [PY, 5]):
        with pytest.raises(SubprocessError):
            run_process(bad)


def test_env_injection_and_hook():
    code = "import os; print(os.environ.get('TELA_OUTPUT_DIR'), os.environ.get('HOOKED'), os.environ.get('GONE'))"
    r = run_process(
        [PY, "-c", code],
        env={"TELA_OUTPUT_DIR": "D:/out", "GONE": "x"},
        env_hook=lambda e: {**{k: v for k, v in e.items() if k != "GONE"}, "HOOKED": "1"},
    )
    assert r.stdout.split() == ["D:/out", "1", "None"]


def test_isolated_env():
    r = run_process([PY, "-c", "import os; print(sorted(k for k in os.environ if k.startswith('MY_')))"], inherit_env=False, env={"MY_A": "1"})
    assert r.stdout.strip() == "['MY_A']"


def test_nonzero_exit_and_stderr():
    r = run_process([PY, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"])
    assert r.returncode == 3 and r.stderr == "boom" and not r.ok


def test_timeout_kills_process():
    r = run_process([PY, "-c", "import time; time.sleep(30)"], timeout=0.3)
    assert r.timed_out and not r.ok and r.duration < 10


def test_cancel_kills_process():
    token = CancelToken()
    threading.Timer(0.2, token.cancel).start()
    r = run_process([PY, "-c", "import time; time.sleep(30)"], cancel=token)
    assert r.cancelled and r.duration < 10


def test_output_truncation_does_not_block():
    r = run_process([PY, "-c", "print('x' * 500000)"], max_output=1000)
    assert r.truncated and len(r.stdout) == 1000 and r.returncode == 0


def test_cwd(tmp_path):
    r = run_process([PY, "-c", "import os; print(os.getcwd())"], cwd=tmp_path)
    assert r.stdout.strip().endswith(tmp_path.name)


# ---------------------------------------------------------------- Job Object


class _FakeApi:
    def __init__(self):
        self.calls = []
        self.terminate_result = True

    def create_job(self):
        self.calls.append(("create",))
        return 123

    def assign(self, job, process_handle):
        self.calls.append(("assign", job, process_handle))
        return True

    def resume(self, process_handle):
        self.calls.append(("resume", process_handle))
        return 0

    def terminate(self, job, exit_code):
        self.calls.append(("terminate", job, exit_code))
        return self.terminate_result

    def close(self, job):
        self.calls.append(("close", job))
        return True


class _FakeProcess:
    def __init__(self, *, pid=4242, handle=77, immediate_exit=False):
        self.pid = pid
        self._handle = handle
        self.returncode = 0 if immediate_exit else None
        self.stdout = io.BytesIO(b"")
        self.stderr = io.BytesIO(b"")
        self.killed = False
        self.waited = False
        self.wait_timeouts = []

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.waited = True
        self.wait_timeouts.append(timeout)
        if self.returncode is None:
            self.returncode = -9
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


class _FakeJob:
    def __init__(self, *, processes=(), fail_assign=False, fail_terminate=False):
        self.processes = list(processes)
        self.fail_assign = fail_assign
        self.fail_terminate = fail_terminate
        self.assign_calls = []
        self.resume_calls = []
        self.terminate_calls = []
        self.closed = False
        self.terminated = False

    def assign(self, handle):
        self.assign_calls.append(handle)
        if self.fail_assign:
            raise OSError("assign failed")

    def resume(self, handle):
        self.resume_calls.append(handle)

    def terminate(self, exit_code=1):
        self.terminate_calls.append(exit_code)
        if self.fail_terminate:
            raise OSError("terminate failed")
        self.terminated = True
        for proc in self.processes:
            if proc.returncode is None:
                proc.returncode = -1
        return True

    def close(self):
        self.closed = True


def test_windows_job_object_wrapper_lifecycle_is_idempotent():
    api = _FakeApi()
    job = WindowsJobObject(api)
    assert job.handle == 123
    job.assign(10)
    job.resume(10)
    assert job.terminate(7) is True
    assert job.terminated is True
    job.close()
    job.close()
    assert api.calls == [
        ("create",),
        ("assign", 123, 10),
        ("resume", 10),
        ("terminate", 123, 7),
        ("close", 123),
    ]
    with pytest.raises(OSError):
        job.terminate()


def test_windows_job_object_enables_kill_on_job_close_when_supported():
    class _KillApi(_FakeApi):
        def __init__(self):
            super().__init__()
            self.kill_on_close = []

        def enable_kill_on_close(self, job):
            self.kill_on_close.append(job)
            self.calls.append(("enable_kill_on_close", job))
            return True

    api = _KillApi()
    job = WindowsJobObject(api)
    assert api.kill_on_close == [123]
    assert ("enable_kill_on_close", 123) in api.calls
    assert job.handle == 123


def test_kill_on_job_close_flag_constant_matches_win32_bit():
    assert jobobject.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE == 0x00002000


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object API test")
def test_real_job_object_sets_kill_on_job_close_limit():
    import ctypes as ct
    from ctypes import wintypes

    class BasicLimit(ct.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ct.c_longlong),
            ("PerJobUserTimeLimit", ct.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ct.c_size_t),
            ("MaximumWorkingSetSize", ct.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ct.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ct.Structure):
        _fields_ = [
            ("ReadOperationCount", ct.c_ulonglong),
            ("WriteOperationCount", ct.c_ulonglong),
            ("OtherOperationCount", ct.c_ulonglong),
            ("ReadTransferCount", ct.c_ulonglong),
            ("WriteTransferCount", ct.c_ulonglong),
            ("OtherTransferCount", ct.c_ulonglong),
        ]

    class ExtendedLimit(ct.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimit),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ct.c_size_t),
            ("JobMemoryLimit", ct.c_size_t),
            ("PeakProcessMemoryUsed", ct.c_size_t),
            ("PeakJobMemoryUsed", ct.c_size_t),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    query = kernel.QueryInformationJobObject
    query.argtypes = [wintypes.HANDLE, ct.c_int, ct.c_void_p, wintypes.DWORD]
    query.restype = wintypes.BOOL
    job = jobobject.create_job_object()
    try:
        info = ExtendedLimit()
        ok = query(
            job.handle,
            jobobject.JobObjectExtendedLimitInformation,
            ct.byref(info),
            ct.sizeof(info),
        )
        assert ok
        assert info.BasicLimitInformation.LimitFlags & jobobject.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    finally:
        job.close()


def test_create_job_object_never_touches_win32_off_windows(monkeypatch):
    if sys.platform == "win32":  # pragma: no cover - Linux/macOS CI
        pytest.skip("non-Windows guard test")
    with pytest.raises(OSError):
        jobobject.create_job_object()


def test_windows_runner_uses_job_object_for_timeout(monkeypatch):
    proc = _FakeProcess()
    job = _FakeJob(processes=[proc])
    popen_calls = []

    def fake_popen(args, **kwargs):
        popen_calls.append((args, kwargs))
        return proc

    taskkill_calls = []
    monkeypatch.setattr(runner, "_is_windows", lambda: True)
    monkeypatch.setattr(runner, "_create_job_object", lambda: job)
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda *args, **kwargs: taskkill_calls.append((args, kwargs)),
    )

    result = run_process(["tool", "--flag"], timeout=0.05)
    assert result.timed_out is True
    assert job.assign_calls == [77]
    assert job.resume_calls == [77]
    assert job.terminate_calls == [1]
    assert job.closed is True
    assert taskkill_calls == []
    assert len(popen_calls) == 1
    flags = popen_calls[0][1]["creationflags"]
    assert flags & runner.CREATE_NEW_PROCESS_GROUP
    assert flags & runner.CREATE_SUSPENDED


def test_windows_runner_uses_job_object_for_cancel(monkeypatch):
    proc = _FakeProcess()
    job = _FakeJob(processes=[proc])
    monkeypatch.setattr(runner, "_is_windows", lambda: True)
    monkeypatch.setattr(runner, "_create_job_object", lambda: job)
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda *a, **k: pytest.fail("taskkill must not be used when the job killed the tree"),
    )
    token = CancelToken()
    token.cancel()
    result = run_process(["tool"], cancel=token, timeout=5)
    assert result.cancelled is True
    assert job.terminate_calls
    assert job.closed is True


def test_windows_runner_normal_exit_cleans_up_job(monkeypatch):
    proc = _FakeProcess(immediate_exit=True)
    job = _FakeJob(processes=[proc])
    monkeypatch.setattr(runner, "_is_windows", lambda: True)
    monkeypatch.setattr(runner, "_create_job_object", lambda: job)
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: proc)
    result = run_process(["tool"])
    assert result.ok is True
    assert job.assign_calls == [77] and job.resume_calls == [77]
    assert job.closed is True
    assert job.terminate_calls == [1]


def test_windows_runner_falls_back_to_taskkill_when_job_unavailable(monkeypatch):
    proc = _FakeProcess()
    popen_calls = []

    def fake_popen(args, **kwargs):
        popen_calls.append((args, kwargs))
        return proc

    taskkill_calls = []

    def fake_run(args, **kwargs):
        taskkill_calls.append(args)
        proc.returncode = -9

    monkeypatch.setattr(runner, "_is_windows", lambda: True)

    def no_job():
        raise OSError("no job object")

    monkeypatch.setattr(runner, "_create_job_object", no_job)
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    result = run_process(["tool"], timeout=0.05)
    assert result.timed_out is True
    assert taskkill_calls == [["taskkill", "/F", "/T", "/PID", str(proc.pid)]]
    assert len(popen_calls) == 1
    flags = popen_calls[0][1]["creationflags"]
    assert flags == runner.CREATE_NEW_PROCESS_GROUP
    assert not flags & runner.CREATE_SUSPENDED


def test_windows_runner_falls_back_when_job_assignment_fails(monkeypatch):
    first = _FakeProcess(pid=111, handle=1)
    second = _FakeProcess(pid=222, handle=2)
    procs = [first, second]
    job = _FakeJob(fail_assign=True)
    popen_calls = []

    def fake_popen(args, **kwargs):
        popen_calls.append(kwargs)
        return procs.pop(0)

    taskkill_calls = []

    def fake_run(args, **kwargs):
        taskkill_calls.append(args)
        second.returncode = -9

    monkeypatch.setattr(runner, "_is_windows", lambda: True)
    monkeypatch.setattr(runner, "_create_job_object", lambda: job)
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    result = run_process(["tool"], timeout=0.05)
    assert result.timed_out is True
    assert len(popen_calls) == 2
    assert popen_calls[0]["creationflags"] & runner.CREATE_SUSPENDED
    assert popen_calls[1]["creationflags"] == runner.CREATE_NEW_PROCESS_GROUP
    assert first.killed is True
    assert job.closed is True
    assert taskkill_calls == [["taskkill", "/F", "/T", "/PID", "222"]]


def test_windows_runner_falls_back_to_taskkill_if_job_terminate_fails(monkeypatch):
    proc = _FakeProcess()
    job = _FakeJob(processes=[proc], fail_terminate=True)
    taskkill_calls = []

    def fake_run(args, **kwargs):
        taskkill_calls.append(args)
        proc.returncode = -9

    monkeypatch.setattr(runner, "_is_windows", lambda: True)
    monkeypatch.setattr(runner, "_create_job_object", lambda: job)
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(runner.subprocess, "run", fake_run)

    result = run_process(["tool"], timeout=0.05)
    assert result.timed_out is True
    assert taskkill_calls == [["taskkill", "/F", "/T", "/PID", "4242"]]
    assert job.closed is True


def test_posix_runner_does_not_create_job_objects(monkeypatch):
    if sys.platform == "win32":  # pragma: no cover - Linux/macOS CI
        pytest.skip("POSIX process-group test")

    def explode():
        raise AssertionError("Job Object must not be created on POSIX")

    monkeypatch.setattr(runner, "_create_job_object", explode)
    result = run_process([PY, "-c", "print('ok')"])
    assert result.ok and result.stdout.strip() == "ok"
