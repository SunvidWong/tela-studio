"""Read-only GPU telemetry endpoint (``GET /system/gpu``)."""

from __future__ import annotations

import subprocess
import threading
import time

import pytest
from test_library_support import (
    BASE,
    auth,
    lib,  # noqa: F401 (pytest fixture)
)

from app.library import ops


@pytest.fixture(autouse=True)
def _gpu_metrics_cache_disabled(monkeypatch):
    ops.clear_gpu_metrics_cache()
    monkeypatch.setenv("TELA_GPU_METRICS_TTL", "0")
    yield
    ops.clear_gpu_metrics_cache()


class FakeCompleted:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _fake_which(path="/usr/bin/nvidia-smi"):
    def which(name):
        return path if name == "nvidia-smi" else None

    return which


def test_system_gpu_parses_nvidia_smi_csv(lib, monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if any("--query-compute-apps" in part for part in argv):
            return FakeCompleted(
                stdout=(
                    "1234, python.exe, 2048\n"
                    "4321, tela.exe, [N/A]\n"
                )
            )
        return FakeCompleted(
            stdout=(
                "0, NVIDIA RTX 6000D, 12, 1234, 85651, 34\n"
                "1, NVIDIA GeForce GTX 1660 Ti, [N/A], 4068, 6144, 51\n"
            )
        )

    monkeypatch.setattr(ops.shutil, "which", _fake_which())
    monkeypatch.setattr(ops.subprocess, "run", fake_run)

    response = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "available"
    assert body["source"] == "nvidia-smi"
    assert body["read_only"] is True
    assert body["count"] == 2
    assert body["reason"] is None
    assert body["checked_at"]
    first, second = body["gpus"]
    assert first == {
        "index": 0,
        "name": "NVIDIA RTX 6000D",
        "utilization_percent": 12.0,
        "memory_used_mb": 1234.0,
        "memory_total_mb": 85651.0,
        "memory_used_percent": 1.44,
        "temperature_c": 34.0,
    }
    assert second["index"] == 1
    assert second["name"] == "NVIDIA GeForce GTX 1660 Ti"
    assert second["utilization_percent"] is None
    assert second["memory_used_mb"] == 4068.0
    assert second["memory_total_mb"] == 6144.0
    assert second["memory_used_percent"] == 66.21
    assert second["temperature_c"] == 51.0
    assert body["process_count"] == 2
    assert body["processes_reason"] is None
    assert body["processes"] == [
        {"pid": 1234, "process_name": "python.exe", "used_memory_mb": 2048.0},
        {"pid": 4321, "process_name": "tela.exe", "used_memory_mb": None},
    ]

    assert len(calls) == 2
    argv, kwargs = calls[0]
    assert argv == [
        "/usr/bin/nvidia-smi",
        "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    assert kwargs["shell"] is False
    assert kwargs["capture_output"] is True
    assert kwargs["timeout"] == ops.DEFAULT_GPU_METRICS_TIMEOUT
    assert kwargs["check"] is False
    process_argv, process_kwargs = calls[1]
    assert process_argv == [
        "/usr/bin/nvidia-smi",
        "--query-compute-apps=pid,process_name,used_memory",
        "--format=csv,noheader,nounits",
    ]
    assert process_kwargs["shell"] is False


def test_system_gpu_env_override_and_timeout_override(lib, monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        if any("--query-compute-apps" in part for part in argv):
            return FakeCompleted(stdout="")
        return FakeCompleted(stdout="0, GPU, 5, 100, 1000, 40\n")

    monkeypatch.setenv("TELA_NVIDIA_SMI", r"D:\tools\nvidia-smi.exe")
    monkeypatch.setenv("TELA_GPU_METRICS_TIMEOUT", "99")
    monkeypatch.setattr(ops.shutil, "which", lambda name: None)
    monkeypatch.setattr(ops.subprocess, "run", fake_run)

    body = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert body["status"] == "available"
    assert calls[0][0][0] == r"D:\tools\nvidia-smi.exe"
    # Env timeout is clamped to the maximum allowed value.
    assert calls[0][1]["timeout"] == ops.MAX_GPU_METRICS_TIMEOUT

    lib.app.state.gpu_metrics_timeout = 2.5
    try:
        lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader"))
    finally:
        del lib.app.state.gpu_metrics_timeout
    assert calls[2][1]["timeout"] == 2.5


def test_system_gpu_missing_binary_is_unknown_not_fabricated(lib, monkeypatch):
    monkeypatch.delenv("TELA_NVIDIA_SMI", raising=False)
    monkeypatch.setattr(ops, "_find_nvidia_smi", lambda: None)
    monkeypatch.setattr(ops.sys, "platform", "linux")
    monkeypatch.setattr(ops.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError))

    body = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert body["status"] == "unknown"
    assert body["reason"] == "nvidia_smi_not_found"
    assert body["gpus"] == []
    assert body["count"] == 0
    assert body["detail"] is None


def test_system_gpu_macos_and_disabled_are_unknown_graceful(lib, monkeypatch):
    monkeypatch.delenv("TELA_NVIDIA_SMI", raising=False)
    monkeypatch.setattr(ops, "_find_nvidia_smi", lambda: None)
    monkeypatch.setattr(ops.sys, "platform", "darwin")
    body = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert body["status"] == "unknown"
    assert body["reason"] == "unsupported_platform"
    assert body["gpus"] == []

    monkeypatch.setenv("TELA_GPU_METRICS", "off")
    monkeypatch.setattr(ops.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    disabled = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert disabled["status"] == "unknown"
    assert disabled["reason"] == "disabled"
    assert disabled["gpus"] == []


def test_system_gpu_timeout_and_failures_return_unknown(lib, monkeypatch):
    monkeypatch.setattr(ops.shutil, "which", _fake_which())

    def timeout_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=kwargs.get("timeout", 1))

    monkeypatch.setattr(ops.subprocess, "run", timeout_run)
    timed = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert timed["status"] == "unknown"
    assert timed["reason"] == "nvidia_smi_timeout"
    assert timed["gpus"] == []
    assert "timed out" in timed["detail"]

    monkeypatch.setattr(
        ops.subprocess,
        "run",
        lambda argv, **kw: FakeCompleted(
            returncode=9,
            stderr="NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver.",
        ),
    )
    failed = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert failed["status"] == "unknown"
    assert failed["reason"] == "nvidia_smi_failed"
    assert failed["returncode"] == 9
    assert failed["gpus"] == []
    assert "NVIDIA-SMI has failed" in failed["detail"]

    monkeypatch.setattr(ops.subprocess, "run", lambda argv, **kw: FakeCompleted(stdout="", stderr=""))
    empty = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert empty["status"] == "unknown"
    assert empty["reason"] == "no_gpus"
    assert empty["gpus"] == []

    monkeypatch.setattr(ops.subprocess, "run", lambda argv, **kw: FakeCompleted(stdout="0, GPU only two\n"))
    invalid = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert invalid["status"] == "unknown"
    assert invalid["reason"] == "invalid_output"
    assert invalid["gpus"] == []

    def file_missing(argv, **kw):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(ops.subprocess, "run", file_missing)
    missing = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert missing["status"] == "unknown"
    assert missing["reason"] == "nvidia_smi_not_found"


def test_system_gpu_ttl_cache_and_singleflight(lib, monkeypatch):
    ops.clear_gpu_metrics_cache()
    monkeypatch.setenv("TELA_GPU_METRICS_TTL", "2")
    calls = []

    def slow_run(argv, **kwargs):
        calls.append(argv)
        time.sleep(0.1)
        if any("--query-compute-apps" in part for part in argv):
            return FakeCompleted(stdout="")
        return FakeCompleted(stdout="0, GPU A, 1, 2, 4, 40\n")

    monkeypatch.setattr(ops.shutil, "which", _fake_which())
    monkeypatch.setattr(ops.subprocess, "run", slow_run)

    results = []
    errors = []

    def worker():
        try:
            results.append(ops.gpu_metrics())
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    elapsed = time.monotonic() - started
    assert not errors
    gpu_calls = [argv for argv in calls if any("--query-gpu" in part for part in argv)]
    assert len(gpu_calls) == 1
    assert len(calls) == 2
    assert len(results) == 4
    assert all(item["status"] == "available" for item in results)
    assert results[0] is not results[1]
    assert elapsed < 1.0
    sequential = ops.gpu_metrics()
    assert sequential["gpus"][0]["name"] == "GPU A"
    assert len(calls) == 2

    monkeypatch.setenv("TELA_GPU_METRICS_TTL", "0")
    ops.gpu_metrics()
    gpu_calls = [argv for argv in calls if any("--query-gpu" in part for part in argv)]
    assert len(gpu_calls) == 2


def test_system_gpu_scopes(lib):
    assert lib.client.get(BASE + "/system/gpu").status_code == 401
    assert (
        lib.client.get(BASE + "/system/gpu", headers=auth(lib, "writer_only")).status_code
        == 403
    )
    admin = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "admin"))
    assert admin.status_code == 200
