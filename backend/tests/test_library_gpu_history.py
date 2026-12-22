"""GPU per-process metrics, history time series and lifespan sampler."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from test_library_support import (
    BASE,
    auth,
    lib,  # noqa: F401 (pytest fixture)
)

from app import main as main_module
from app.core.config import Settings
from app.library import ops
from app.main import create_app


class FakeCompleted:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeGpu:
    """Fake nvidia-smi answering both the --query-gpu and compute-apps calls."""

    def __init__(self, gpu_rows=None, process_rows=None, *, process_failure=None):
        self.gpu_rows = (
            "0, NVIDIA RTX 6000D, 12, 1234, 85651, 34\n"
            if gpu_rows is None
            else gpu_rows
        )
        self.process_rows = (
            "1234, python.exe, 2048\n4321, tela.exe, 4096\n"
            if process_rows is None
            else process_rows
        )
        self.process_failure = process_failure
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if any("--query-compute-apps" in part for part in argv):
            if self.process_failure is not None:
                return self.process_failure
            return FakeCompleted(stdout=self.process_rows)
        return FakeCompleted(stdout=self.gpu_rows)

    @property
    def gpu_calls(self):
        return [
            argv for argv, _ in self.calls if any("--query-gpu" in part for part in argv)
        ]


@pytest.fixture(autouse=True)
def _gpu_env(monkeypatch):
    ops.clear_gpu_metrics_cache()
    monkeypatch.setenv("TELA_GPU_METRICS_TTL", "0")
    monkeypatch.setenv("TELA_GPU_HISTORY_MIN_INTERVAL_SEC", "0")
    yield
    ops.clear_gpu_metrics_cache()


def _sample(epoch: float, *, util=10.0, used=1000.0, temp=40.0, processes=None):
    return {
        "status": "available",
        "source": "nvidia-smi",
        "gpus": [
            {
                "index": 0,
                "name": "GPU A",
                "utilization_percent": util,
                "memory_used_mb": used,
                "memory_total_mb": 80000.0,
                "memory_used_percent": round(used / 80000.0 * 100, 2),
                "temperature_c": temp,
            }
        ],
        "count": 1,
        "processes": processes
        if processes is not None
        else [{"pid": 1, "process_name": "python.exe", "used_memory_mb": 500.0}],
    }


def test_parse_gpu_process_csv_edge_cases():
    assert ops.parse_gpu_process_csv("") == ([], None)
    assert ops.parse_gpu_process_csv("   \n\n") == ([], None)
    processes, error = ops.parse_gpu_process_csv(
        "10, python.exe, 512\n20, weird, name, 1024\n30, x.exe, [N/A]\n"
    )
    assert error is None
    assert processes == [
        {"pid": 10, "process_name": "python.exe", "used_memory_mb": 512.0},
        {"pid": 20, "process_name": "weird,name", "used_memory_mb": 1024.0},
        {"pid": 30, "process_name": "x.exe", "used_memory_mb": None},
    ]
    assert ops.parse_gpu_process_csv("1, only-two")[0] is None
    assert ops.parse_gpu_process_csv("abc, name, 10")[0] is None
    assert ops.parse_gpu_process_csv("1, , 10")[0] is None
    many = "\n".join(f"{index}, p{index}.exe, {index}" for index in range(200))
    capped, error = ops.parse_gpu_process_csv(many)
    assert error is None and len(capped) == ops.MAX_GPU_PROCESSES


def test_system_gpu_process_failure_keeps_gpu_reading(lib, monkeypatch):
    fake = FakeGpu(process_failure=FakeCompleted(returncode=7, stderr="compute apps failed"))
    monkeypatch.setattr(ops.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(ops.subprocess, "run", fake)
    body = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert body["status"] == "available"
    assert body["count"] == 1
    assert body["processes"] == []
    assert body["process_count"] == 0
    assert body["processes_reason"].startswith("nvidia_smi_failed")
    recorded = ops.gpu_history(lib.root)
    assert recorded["status"] == "available"
    assert recorded["latest"]["processes"] == []

    fake_bad = FakeGpu(process_rows="not,valid\n")
    monkeypatch.setattr(ops.subprocess, "run", fake_bad)
    body = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert body["status"] == "available"
    assert body["process_count"] == 0
    assert body["processes_reason"].startswith("invalid_output")

    fake_empty = FakeGpu(process_rows="")
    monkeypatch.setattr(ops.subprocess, "run", fake_empty)
    body = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert body["status"] == "available"
    assert body["processes"] == [] and body["processes_reason"] is None


def test_gpu_probe_records_and_serves_history(lib, monkeypatch):
    fake = FakeGpu()
    monkeypatch.setattr(ops.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(ops.subprocess, "run", fake)
    live = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader"))
    assert live.status_code == 200, live.text
    live_body = live.json()
    assert live_body["processes"] == [
        {"pid": 1234, "process_name": "python.exe", "used_memory_mb": 2048.0},
        {"pid": 4321, "process_name": "tela.exe", "used_memory_mb": 4096.0},
    ]
    history_file = lib.root / "logs" / "gpu-metrics-history.jsonl"
    assert history_file.is_file()
    stored = history_file.read_text(encoding="utf8").strip().splitlines()
    assert len(stored) == 1
    sample = json.loads(stored[0])
    assert sample["source"] == "nvidia-smi"
    assert sample["gpus"][0]["index"] == 0
    assert sample["processes"][1]["process_name"] == "tela.exe"
    assert sample["epoch"] and sample["ts"].endswith("+00:00")

    second = FakeGpu(
        gpu_rows="0, NVIDIA RTX 6000D, 80, 3000, 85651, 70\n",
        process_rows="1234, python.exe, 3000\n",
    )
    monkeypatch.setattr(ops.subprocess, "run", second)
    lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader"))
    history = lib.client.get(
        BASE + "/system/gpu/history", headers=auth(lib, "reader")
    )
    assert history.status_code == 200, history.text
    body = history.json()
    assert body["status"] == "available"
    assert body["source"] == "nvidia-smi"
    assert body["read_only"] is True
    assert body["count"] == 2 and body["total"] == 2 and body["stored"] == 2
    assert body["window_hours"] == 24.0 and body["retention_hours"] == 24.0
    assert body["max_samples"] == 5000
    assert [item["epoch"] for item in body["samples"]] == sorted(
        item["epoch"] for item in body["samples"]
    )
    assert body["latest"]["gpus"][0]["utilization_percent"] == 80.0
    summary_gpu = body["summary"]["gpus"][0]
    assert summary_gpu["index"] == 0 and summary_gpu["name"] == "NVIDIA RTX 6000D"
    assert summary_gpu["samples"] == 2
    assert summary_gpu["utilization_percent"] == {
        "avg": 46.0,
        "min": 12.0,
        "max": 80.0,
        "last": 80.0,
    }
    assert summary_gpu["memory_used_mb"]["max"] == 3000.0
    assert summary_gpu["temperature_c"]["last"] == 70.0
    processes = {item["process_name"]: item for item in body["summary"]["processes"]}
    assert processes["python.exe"]["samples"] == 2
    assert processes["python.exe"]["max_used_memory_mb"] == 3000.0
    assert processes["tela.exe"]["samples"] == 1
    assert body["summary"]["processes_latest"] == [
        {"pid": 1234, "process_name": "python.exe", "used_memory_mb": 3000.0}
    ]

    limited = lib.client.get(
        BASE + "/system/gpu/history",
        params={"limit": 1},
        headers=auth(lib, "reader"),
    ).json()
    assert limited["count"] == 1 and limited["total"] == 2
    assert limited["latest"]["gpus"][0]["utilization_percent"] == 80.0

    filtered = lib.client.get(
        BASE + "/system/gpu/history",
        params={"gpu_index": 1},
        headers=auth(lib, "reader"),
    ).json()
    assert filtered["status"] == "empty" and filtered["count"] == 0
    assert filtered["gpu_index"] == 1


def test_gpu_history_window_filtering_projection_and_bounds(lib, monkeypatch):
    monkeypatch.setenv("TELA_GPU_HISTORY_RETENTION_HOURS", "0.05")  # 180 seconds
    monkeypatch.setenv("TELA_GPU_HISTORY_MAX_SAMPLES", "3")
    now = time.time()
    ops.record_gpu_sample(lib.root, _sample(now - 7200, util=1.0), now=now - 7200)
    ops.record_gpu_sample(lib.root, _sample(now - 400, util=2.0), now=now - 400)
    for offset in (60, 40, 20):
        ops.record_gpu_sample(
            lib.root,
            _sample(now - offset, util=float(offset)),
            now=now - offset,
        )
    body = lib.client.get(
        BASE + "/system/gpu/history", headers=auth(lib, "reader")
    ).json()
    assert body["retention_hours"] == 0.05
    assert body["max_samples"] == 3
    # Samples older than the 180s retention window are excluded by default.
    assert body["total"] == 3 and body["count"] == 3
    assert body["stored"] == 5
    assert [item["gpus"][0]["utilization_percent"] for item in body["samples"]] == [
        60.0,
        40.0,
        20.0,
    ]
    # An explicit hours window may be wider than the compaction retention.
    wide = lib.client.get(
        BASE + "/system/gpu/history",
        params={"hours": 3, "limit": 100},
        headers=auth(lib, "reader"),
    ).json()
    assert wide["total"] == 5
    assert wide["samples"][0]["gpus"][0]["utilization_percent"] == 1.0
    assert wide["samples"][1]["gpus"][0]["utilization_percent"] == 2.0

    # Multi-GPU sample projection by gpu_index.
    multi = _sample(now)
    multi["gpus"].append(
        {
            "index": 1,
            "name": "GPU B",
            "utilization_percent": 55.0,
            "memory_used_mb": 2000.0,
            "memory_total_mb": 16000.0,
            "memory_used_percent": 12.5,
            "temperature_c": 50.0,
        }
    )
    ops.record_gpu_sample(lib.root, multi, now=now + 1)
    projected = lib.client.get(
        BASE + "/system/gpu/history",
        params={"gpu_index": 1},
        headers=auth(lib, "reader"),
    ).json()
    assert projected["count"] == 1
    assert [gpu["index"] for gpu in projected["latest"]["gpus"]] == [1]
    assert projected["summary"]["gpus"][0]["index"] == 1

    # Invalid query bounds are rejected (422), scopes enforced.
    assert (
        lib.client.get(
            BASE + "/system/gpu/history",
            params={"limit": 0},
            headers=auth(lib, "reader"),
        ).status_code
        == 422
    )
    assert (
        lib.client.get(
            BASE + "/system/gpu/history",
            params={"hours": 9999},
            headers=auth(lib, "reader"),
        ).status_code
        == 422
    )
    assert lib.client.get(BASE + "/system/gpu/history").status_code == 401
    assert (
        lib.client.get(
            BASE + "/system/gpu/history", headers=auth(lib, "writer_only")
        ).status_code
        == 403
    )


def test_gpu_history_compaction_keeps_bounded_file(tmp_path, monkeypatch):
    root = tmp_path / "gpu-compact"
    root.mkdir()
    monkeypatch.setattr(ops, "MAX_GPU_HISTORY_BYTES", 300)
    monkeypatch.setenv("TELA_GPU_HISTORY_MAX_SAMPLES", "2")
    monkeypatch.setenv("TELA_GPU_HISTORY_RETENTION_HOURS", "24")
    now = time.time()
    for index in range(6):
        ops.record_gpu_sample(root, _sample(now - 10 + index), now=now - 10 + index)
    path = root / "logs" / "gpu-metrics-history.jsonl"
    lines = [line for line in path.read_text(encoding="utf8").splitlines() if line.strip()]
    assert 1 <= len(lines) <= 2
    epochs = [json.loads(line)["epoch"] for line in lines]
    assert epochs == sorted(epochs)
    # The newest sample always survives.
    assert epochs[-1] == round(now - 10 + 5, 3)
    # record_gpu_sample ignores non-available results.
    assert ops.record_gpu_sample(root, {"status": "unknown"}) is None


def test_gpu_history_byte_cap_enforced_with_hysteresis(tmp_path, monkeypatch):
    """P1-1 regression: 2 MiB cap is enforced by bytes and not rewritten per append."""

    root = tmp_path / "gpu-bytes"
    root.mkdir()
    monkeypatch.setenv("TELA_GPU_HISTORY_MIN_INTERVAL_SEC", "0")
    sample = _sample(time.time())
    sample["processes"] = [
        {
            "pid": index,
            "process_name": (
                rf"C:\Program Files\Very Long Application Name\app{index}.exe"
            ),
            "used_memory_mb": 100.0 + index,
        }
        for index in range(ops.MAX_GPU_HISTORY_PROCESSES)
    ]
    rewrites: list[int] = []
    original_write = ops._write_jsonl_atomic

    def counting_write(path, entries):
        rewrites.append(len(entries))
        original_write(path, entries)

    monkeypatch.setattr(ops, "_write_jsonl_atomic", counting_write)
    base = time.time() - 1000.0
    for index in range(400):
        assert (
            ops.record_gpu_sample(root, sample, now=base + index) is not None
        )
    path = root / "logs" / "gpu-metrics-history.jsonl"
    size = path.stat().st_size
    assert size <= ops.MAX_GPU_HISTORY_BYTES
    # The cap actually shrinks the file (no permanent "always >2 MiB" state);
    # between compactions the file lives in (75%, 100%] of the cap.
    assert size > int(ops.MAX_GPU_HISTORY_BYTES * ops.GPU_HISTORY_COMPACT_RATIO) - 16 * 1024
    lines = [line for line in path.read_text(encoding="utf8").splitlines() if line.strip()]
    assert 0 < len(lines) < 400
    assert json.loads(lines[-1])["epoch"] == round(base + 399, 3)
    # Compactions are amortized by the 75% low-water target, not per append.
    assert 1 <= len(rewrites) <= 12


def test_gpu_history_min_interval_throttles_writes(tmp_path, monkeypatch):
    root = tmp_path / "gpu-throttle"
    root.mkdir()
    monkeypatch.setenv("TELA_GPU_HISTORY_MIN_INTERVAL_SEC", "10")
    base = time.time() - 100.0
    assert ops.record_gpu_sample(root, _sample(base), now=base) is not None
    assert ops.record_gpu_sample(root, _sample(base + 5), now=base + 5) is None
    assert ops.record_gpu_sample(root, _sample(base + 9.9), now=base + 9.9) is None
    assert ops.record_gpu_sample(root, _sample(base + 10.1), now=base + 10.1) is not None
    body = ops.gpu_history(root)
    assert body["count"] == 2
    # 0 (or non-numeric) disables the throttle.
    monkeypatch.setenv("TELA_GPU_HISTORY_MIN_INTERVAL_SEC", "0")
    assert ops.record_gpu_sample(root, _sample(base + 10.2), now=base + 10.2) is not None
    monkeypatch.setenv("TELA_GPU_HISTORY_MIN_INTERVAL_SEC", "bad")
    assert ops._gpu_history_min_interval() == ops.DEFAULT_GPU_HISTORY_MIN_INTERVAL_SEC
    monkeypatch.setenv("TELA_GPU_HISTORY_MIN_INTERVAL_SEC", "999999")
    assert ops._gpu_history_min_interval() == ops.MAX_GPU_HISTORY_MIN_INTERVAL_SEC


def test_gpu_history_env_clamps_and_unknown_not_recorded(lib, monkeypatch):
    monkeypatch.setenv("TELA_GPU_HISTORY_RETENTION_HOURS", "not-a-number")
    monkeypatch.setenv("TELA_GPU_HISTORY_MAX_SAMPLES", "-5")
    assert ops._gpu_history_settings() == (24.0, 1)
    monkeypatch.setenv("TELA_GPU_HISTORY_MAX_SAMPLES", "not-a-number")
    assert ops._gpu_history_settings() == (24.0, 5000)
    monkeypatch.setenv("TELA_GPU_HISTORY_RETENTION_HOURS", "100000")
    monkeypatch.setenv("TELA_GPU_HISTORY_MAX_SAMPLES", "9999999")
    assert ops._gpu_history_settings() == (
        ops.MAX_GPU_HISTORY_RETENTION_HOURS,
        ops.MAX_GPU_HISTORY_MAX_SAMPLES,
    )

    monkeypatch.setattr(ops, "_find_nvidia_smi", lambda: None)
    monkeypatch.setattr(ops.sys, "platform", "darwin")
    body = lib.client.get(BASE + "/system/gpu", headers=auth(lib, "reader")).json()
    assert body["status"] == "unknown"
    assert body["processes"] == []
    assert ops.gpu_history(lib.root)["status"] == "empty"
    assert not (lib.root / "logs" / "gpu-metrics-history.jsonl").exists()


def test_lifespan_gpu_history_sampler_records_and_stops(tmp_path, monkeypatch):
    ops.clear_gpu_metrics_cache()
    monkeypatch.setenv("TELA_GPU_METRICS_TTL", "0")
    monkeypatch.setenv("TELA_GPU_HISTORY_INTERVAL_SEC", "0.05")
    monkeypatch.setattr(main_module, "MIN_GPU_HISTORY_INTERVAL_SEC", 0.02)
    fake = FakeGpu()
    monkeypatch.setattr(ops.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(ops.subprocess, "run", fake)
    root = tmp_path / "sampler"
    root.mkdir()
    app = create_app(Settings(data_root=root))
    with TestClient(app) as client:
        assert app.state.gpu_history_interval == 0.05
        assert app.state.gpu_history_task is not None
        history_file = root / "logs" / "gpu-metrics-history.jsonl"
        deadline = time.time() + 5.0
        while time.time() < deadline:
            if history_file.is_file() and history_file.read_text(encoding="utf8").strip():
                break
            time.sleep(0.02)
        assert history_file.is_file()
        assert history_file.read_text(encoding="utf8").strip()
        assert client.get("/api/v1/health").status_code == 200
    # Shutdown cancelled the sampler task cleanly.
    assert app.state.gpu_history_task is None
    ops.clear_gpu_metrics_cache()


def test_lifespan_gpu_history_interval_has_minimum_and_maximum(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_GPU_METRICS_TTL", "0")
    monkeypatch.setenv("TELA_GPU_HISTORY_INTERVAL_SEC", "0.01")
    app = create_app(Settings(data_root=tmp_path / "interval-min"))
    with TestClient(app) as client:
        assert app.state.gpu_history_interval == main_module.MIN_GPU_HISTORY_INTERVAL_SEC
        assert app.state.gpu_history_interval == 10.0
        assert app.state.gpu_history_task is not None
        assert client.get("/api/v1/health").status_code == 200
    assert app.state.gpu_history_task is None

    monkeypatch.setenv("TELA_GPU_HISTORY_INTERVAL_SEC", "999999")
    app_max = create_app(Settings(data_root=tmp_path / "interval-max"))
    with TestClient(app_max) as client:
        assert app_max.state.gpu_history_interval == main_module.MAX_GPU_HISTORY_INTERVAL_SEC
        assert app_max.state.gpu_history_interval == 3600.0
        assert client.get("/api/v1/health").status_code == 200
    assert app_max.state.gpu_history_task is None

    monkeypatch.setenv("TELA_GPU_HISTORY_INTERVAL_SEC", "0")
    app_off = create_app(Settings(data_root=tmp_path / "interval-off"))
    with TestClient(app_off) as client:
        assert app_off.state.gpu_history_interval == 0.0
        assert app_off.state.gpu_history_task is None
        assert client.get("/api/v1/health").status_code == 200
