"""Multi-GPU device selection: request/env gpu_index, per-GPU leases, serve env."""

from __future__ import annotations

import pytest
from test_generation_support import env  # noqa: F401 (pytest fixture)
from test_library_support import auth, lib  # noqa: F401 (pytest fixture)

from app.core.errors import Error
from app.core.gpu_devices import allowed_gpu_indices
from app.core.models import GpuLeaseRequest
from app.engine.tela_serve import (
    TelaServeProfile,
    build_serve_env,
    serve_profile_from_env,
)
from app.generation.schemas import GpuSpec
from app.jobs.gpu import LeaseRequest, check_admission, gpu_key

BASE = "/api/v1"


def test_check_admission_is_per_gpu_index(monkeypatch):
    assert gpu_key(None) == 0 and gpu_key(0) == 0 and gpu_key(2) == 2
    render0 = LeaseRequest("j0", 14336, tag="render", gpu_index=0)
    render1 = LeaseRequest("j1", 14336, tag="render", gpu_index=1)
    # Default allowlist is GPU 0 only: a non-existent/non-enabled index is
    # rejected instead of creating an isolated admission bucket.
    monkeypatch.delenv("TELA_GPU_INDICES", raising=False)
    monkeypatch.delenv("TELA_SERVE_GPU_INDEX", raising=False)
    monkeypatch.delenv("TELA_TELA_GPU_INDEX", raising=False)
    assert check_admission([], render1) == (False, "gpu_index_unavailable")
    assert check_admission(
        [render0], LeaseRequest("j7", 14336, tag="render", gpu_index=7)
    ) == (False, "gpu_index_unavailable")
    # Without TELA_GPU_INDICES, the configured tela serve GPU is included in
    # the default allowlist (TELA_SERVE_GPU_INDEX precedence, then
    # TELA_TELA_GPU_INDEX fallback).
    monkeypatch.setenv("TELA_SERVE_GPU_INDEX", "1")
    assert allowed_gpu_indices() == (0, 1)
    assert check_admission([], render1) == (True, "ok")
    monkeypatch.delenv("TELA_SERVE_GPU_INDEX")
    monkeypatch.setenv("TELA_TELA_GPU_INDEX", "2")
    assert allowed_gpu_indices() == (0, 2)
    assert check_admission(
        [], LeaseRequest("j2", 14336, tag="render", gpu_index=2)
    ) == (True, "ok")
    monkeypatch.delenv("TELA_TELA_GPU_INDEX")
    monkeypatch.setenv("TELA_GPU_INDICES", "0,1")
    assert check_admission([], render0) == (True, "ok")
    # A render on GPU 0 does not block a render on GPU 1.
    assert check_admission([render0], render1) == (True, "ok")
    # Same GPU still enforces the render rules.
    assert check_admission([render0], render0) == (
        False,
        "render active: only <12288MB tasks may run concurrently",
    )
    assert check_admission(
        [render0], LeaseRequest("j2", 1024, tag="render", gpu_index=None)
    ) == (False, "one render at a time")
    # Default None == GPU 0 (blocked by an exclusive lease on GPU 0).
    exclusive0 = LeaseRequest("tr0", 80000, mode="exclusive", gpu_index=0)
    assert check_admission(
        [exclusive0], LeaseRequest("j2", 1024, gpu_index=None)
    ) == (False, "exclusive lease held")
    exclusive1 = LeaseRequest("tr1", 80000, mode="exclusive", gpu_index=1)
    assert check_admission([render0], exclusive1) == (True, "ok")
    assert check_admission([exclusive1], render0) == (True, "ok")
    assert check_admission([exclusive1], render1) == (False, "exclusive lease held")
    assert check_admission(
        [render0], LeaseRequest("j7", 14336, tag="render", gpu_index=7)
    ) == (False, "gpu_index_unavailable")


def test_lease_manager_per_gpu_capacity_and_http_lease_annotation(lib, monkeypatch):
    monkeypatch.setenv("TELA_GPU_INDICES", "0,1")
    manager = lib.app.state.generation.gpu_manager
    request0 = GpuLeaseRequest(job_type="render", target="EP0", vram_mb=14336, gpu_index=0)
    request1 = GpuLeaseRequest(job_type="render", target="EP1", vram_mb=14336, gpu_index=1)
    grant0 = manager.acquire(request0)
    grant1 = manager.acquire(request1)
    assert grant0.request.gpu_index == 0 and grant1.request.gpu_index == 1
    with pytest.raises(Error) as conflict:
        manager.acquire(
            GpuLeaseRequest(job_type="render", target="EP2", vram_mb=14336, gpu_index=1)
        )
    assert getattr(conflict.value, "code", None) == "gpu_busy"
    manager.release(grant0.lease_token)
    manager.release(grant1.lease_token)

    created = lib.client.post(
        BASE + "/gpu/leases",
        json={
            "job_type": "render",
            "target": "EP10",
            "vram_mb": 14336,
            "ttl_sec": 120,
            "gpu_index": 1,
        },
        headers=auth(lib, "producer"),
    )
    assert created.status_code == 201, created.text
    lease = created.json()
    assert lease["gpu_index"] == 1
    listed = lib.client.get(
        BASE + "/gpu/leases", params={"state": "active"}, headers=auth(lib, "reader")
    ).json()
    entry = next(item for item in listed["leases"] if item["id"] == lease["id"])
    assert entry["gpu_index"] == 1

    # A render lease on GPU 0 can coexist; GPU 1 is busy.
    other = lib.client.post(
        BASE + "/gpu/leases",
        json={
            "job_type": "render",
            "target": "EP11",
            "vram_mb": 14336,
            "gpu_index": 0,
        },
        headers=auth(lib, "producer"),
    )
    assert other.status_code == 201, other.text
    assert other.json()["gpu_index"] == 0
    same_gpu = lib.client.post(
        BASE + "/gpu/leases",
        json={
            "job_type": "render",
            "target": "EP12",
            "vram_mb": 14336,
            "gpu_index": 1,
        },
        headers=auth(lib, "producer"),
    )
    assert same_gpu.status_code == 409
    assert same_gpu.json()["code"] == "gpu_busy"
    bad_index = lib.client.post(
        BASE + "/gpu/leases",
        json={
            "job_type": "render",
            "target": "EP13",
            "vram_mb": 1024,
            "gpu_index": 99,
        },
        headers=auth(lib, "producer"),
    )
    assert bad_index.status_code == 422
    unavailable_index = lib.client.post(
        BASE + "/gpu/leases",
        json={
            "job_type": "render",
            "target": "EP14",
            "vram_mb": 1024,
            "gpu_index": 7,
        },
        headers=auth(lib, "producer"),
    )
    assert unavailable_index.status_code == 422, unavailable_index.text
    assert unavailable_index.json()["code"] == "gpu_index_unavailable"
    with lib.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT payload_json FROM event WHERE type='gpu.lease.acquired' ORDER BY cursor"
        ).fetchall()
    assert any('"gpu_index": 1' in row["payload_json"] for row in rows)
    for item in listed["leases"]:
        assert "lease_token" not in item


def test_generation_request_and_env_gpu_index_flow_to_job_sidecar(env, monkeypatch):
    env.provision("root", ["produce", "read"], None)
    monkeypatch.setenv("TELA_GPU_INDICES", "0,1,2")
    response = env.post(
        "root",
        "/renders",
        key="gpu-index-1",
        json={
            "prompt": "hello gpu 1",
            "engine": "mock",
            "type": "video",
            "frames": 24,
            "gpu": {"vram_mb": 1024, "gpu_index": 1},
        },
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["gpu"]["gpu_index"] == 1
    assert body["gpu"]["selection"] == {"gpu_index": 1, "source": "request"}
    render_id = body["render_id"]
    job_id = body["job_id"]
    fetched = env.get("root", f"/jobs/{job_id}")
    assert fetched.status_code == 200
    assert fetched.json()["gpu"]["gpu_index"] == 1
    assert fetched.json()["gpu"]["selection"]["source"] == "request"

    outcome = env.run_job()
    assert outcome is not None and outcome.job.id == job_id
    sidecar = env.render_sidecar(render_id)
    assert sidecar["gpu_index"] == 1
    assert sidecar["gpu_selection"] == {"gpu_index": 1, "source": "request"}

    # Environment default TELA_TELA_GPU_INDEX is used when the request omits it.
    monkeypatch.setenv("TELA_TELA_GPU_INDEX", "2")
    env_response = env.post(
        "root",
        "/renders",
        key="gpu-index-env",
        json={
            "prompt": "hello gpu 2",
            "engine": "mock",
            "type": "video",
            "frames": 24,
        },
    )
    assert env_response.status_code == 202, env_response.text
    env_body = env_response.json()
    assert env_body["gpu"]["gpu_index"] == 2
    assert env_body["gpu"]["selection"] == {
        "gpu_index": 2,
        "source": "env:TELA_TELA_GPU_INDEX",
    }

    # Invalid indices are rejected by request validation.
    bad = env.post(
        "root",
        "/renders",
        json={
            "prompt": "bad gpu",
            "engine": "mock",
            "gpu": {"gpu_index": 99},
        },
    )
    assert bad.status_code == 422
    unavailable = env.post(
        "root",
        "/renders",
        json={
            "prompt": "missing gpu",
            "engine": "mock",
            "gpu": {"gpu_index": 7},
        },
    )
    assert unavailable.status_code == 422, unavailable.text
    assert unavailable.json()["code"] == "gpu_index_unavailable"


def test_gpu_selection_requires_match_with_single_tela_serve(env, monkeypatch):
    monkeypatch.setenv("TELA_GPU_INDICES", "0,1")
    monkeypatch.setattr(env.service, "_tela_serve_gpu_index", lambda: 0)
    assert env.service._gpu_selection(None, engine_type="tela") == {
        "gpu_index": None,
        "source": "default",
    }
    assert env.service._gpu_selection(GpuSpec(gpu_index=0), engine_type="tela") == {
        "gpu_index": 0,
        "source": "request",
    }
    with pytest.raises(Error) as excinfo:
        env.service._gpu_selection(GpuSpec(gpu_index=1), engine_type="tela")
    assert excinfo.value.code == "gpu_index_unavailable"
    assert excinfo.value.status == 422
    assert excinfo.value.details["serve_gpu_index"] == 0

    monkeypatch.setattr(env.service, "_tela_serve_gpu_index", lambda: 1)
    assert env.service._gpu_selection(None, engine_type="tela") == {
        "gpu_index": 1,
        "source": "serve",
    }
    assert env.service._gpu_selection(GpuSpec(gpu_index=1), engine_type="tela") == {
        "gpu_index": 1,
        "source": "request",
    }
    with pytest.raises(Error):
        env.service._gpu_selection(GpuSpec(gpu_index=0), engine_type="tela")


def test_serve_gpu_on_nonzero_is_leased_by_default_and_explicit_rejects(env, monkeypatch):
    for name in (
        "TELA_GPU_INDICES",
        "TELA_SERVE_GPU_INDEX",
        "TELA_TELA_GPU_INDEX",
    ):
        monkeypatch.delenv(name, raising=False)
    # Active serve profile bound to GPU 1 (runtime hook) -> allowed by default,
    # render selection and lease admission agree (no silent queueing).
    monkeypatch.setattr(env.service, "_tela_serve_gpu_index", lambda: 1)
    monkeypatch.setattr(env.runtime.gpu, "serve_gpu_provider", lambda: 1)
    assert env.service._gpu_selection(None, engine_type="tela") == {
        "gpu_index": 1,
        "source": "serve",
    }
    assert env.service._gpu_selection(GpuSpec(gpu_index=1), engine_type="tela") == {
        "gpu_index": 1,
        "source": "request",
    }
    lease_request = LeaseRequest("job-gpu1", 1024, tag="render", gpu_index=1)
    assert env.runtime.gpu.can_admit(lease_request) == (True, "ok")
    lease = env.runtime.gpu.acquire(lease_request, ttl=10)
    assert lease is not None
    assert lease.request.gpu_index == 1
    env.runtime.gpu.release(lease.lease_id)

    # Configured via env fallback (no active profile provider needed).
    monkeypatch.setattr(env.runtime.gpu, "serve_gpu_provider", lambda: None)
    monkeypatch.setattr(env.service, "_tela_serve_gpu_index", lambda: 1)
    monkeypatch.setenv("TELA_TELA_GPU_INDEX", "1")
    assert env.service._gpu_selection(None, engine_type="tela") == {
        "gpu_index": 1,
        "source": "env:TELA_TELA_GPU_INDEX",
    }
    assert env.runtime.gpu.can_admit(lease_request) == (True, "ok")

    # An explicit TELA_GPU_INDICES that excludes the serve GPU rejects at
    # submission instead of enqueueing a job that can never acquire a lease.
    monkeypatch.setenv("TELA_GPU_INDICES", "0")
    with pytest.raises(Error) as excinfo:
        env.service._gpu_selection(None, engine_type="tela")
    assert excinfo.value.code == "gpu_index_unavailable"
    assert excinfo.value.status == 422
    assert excinfo.value.details["serve_gpu_index"] == 1
    assert "TELA_GPU_INDICES" in excinfo.value.details["reason"]


def test_serve_profile_uses_tela_gpu_index_fallback_and_env_selection(monkeypatch):
    profile = serve_profile_from_env(
        {
            "TELA_SERVE_PRESET": "preset.txt",
            "TELA_SERVE_MODELS_DIR": "models",
            "TELA_TELA_GPU_INDEX": "1",
        }
    )
    assert profile.gpu_index == 1
    env_map = build_serve_env(profile, base_env={}, platform="linux")
    assert env_map["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    assert env_map["CUDA_VISIBLE_DEVICES"] == "1"
    # Explicit TELA_SERVE_GPU_INDEX still wins over the shared fallback.
    preferred = serve_profile_from_env(
        {
            "TELA_SERVE_PRESET": "preset.txt",
            "TELA_SERVE_MODELS_DIR": "models",
            "TELA_SERVE_GPU_INDEX": "3",
            "TELA_TELA_GPU_INDEX": "1",
        }
    )
    assert preferred.gpu_index == 3
    # Request body gpu_index flows through ServeStartRequest.
    from app.generation.schemas import ServeStartRequest

    start = ServeStartRequest(gpu_index=2)
    from_mapping = TelaServeProfile.from_mapping(start.model_dump())
    assert from_mapping.gpu_index == 2
    assert from_mapping.key() != TelaServeProfile(gpu_index=1).key()
