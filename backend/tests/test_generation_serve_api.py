"""API tests for the tela serve lifecycle + engine error catalog endpoints."""
from __future__ import annotations

import asyncio

from test_generation_support import BASE, admin_env, env  # noqa: F401 (fixtures)
from test_tela_serve import (
    FakeCancelAdapter,
    FakeCancelResult,
    FakeClock,
    FakeProc,
)

from app.engine.mock import MockEngine
from app.engine.tela_messages import catalog
from app.engine.tela_serve import HealthProbe, TelaServeManager, TelaServeProfile

VIDEO = {
    "type": "video",
    "prompt": "a fox runs through snow",
    "seed": 7,
    "checkpoint": "fast-h3",
    "lora": [{"name": "3dsrx", "weight": 0.8}],
    "sampling": {"steps": 8, "cfg": 1.0},
    "provider": "fake",
    "model": "fake-chat",
}


def install_fake_manager(runtime):
    procs: list[FakeProc] = []

    async def spawn(argv, env, cwd):
        proc = FakeProc(pid=8000 + len(procs), chunks=[b"loading weights\n"])
        procs.append(proc)
        return proc, None

    async def probe(base_url: str) -> HealthProbe:
        return HealthProbe(True, "ready")

    clock = FakeClock()

    async def sleep(seconds: float) -> None:
        clock.advance(seconds)
        await asyncio.sleep(0)

    manager = TelaServeManager(
        executable="tela",
        default_profile=TelaServeProfile(preset="D:/presets/demo.txt"),
        spawn=spawn,
        health_probe=probe,
        is_port_free=lambda host, port: True,
        clock=clock.now,
        wait_clock=clock.now,
        wait_sleep=sleep,
        base_env={"BASE": "1"},
    )
    runtime.tela_serve = manager
    return manager, procs


def test_serve_endpoints_auth_and_initial_state(env):
    anon = env.client.get(BASE + "/engines/tela/serve")
    assert anon.status_code == 401

    status = env.get("reader", "/engines/tela/serve")
    assert status.status_code == 200
    body = status.json()
    assert body["state"] == "stopped" and body["ready"] is False
    assert body["pid"] is None and body["port"] is None
    assert body["log_capacity"] == 600
    assert body["executable"]

    logs = env.get("reader", "/engines/tela/serve/logs")
    assert logs.status_code == 200
    assert logs.json()["lines"] == [] and logs.json()["count"] == 0

    assert env.post("writer", "/engines/tela/serve/start", json={"preset": "p.txt"}).status_code == 403
    assert env.post("writer", "/engines/tela/serve/stop").status_code == 403
    assert env.post("reader", "/engines/tela/serve/cancel", json={"job_id": "v1"}).status_code == 403


def test_error_catalog_endpoints(env):
    assert env.client.get(BASE + "/engine/errors").status_code == 401
    listing = env.get("reader", "/engine/errors")
    assert listing.status_code == 200
    body = listing.json()
    assert body["count"] == len(catalog()) >= 35
    codes = [item["code"] for item in body["errors"]]
    assert len(codes) == len(set(codes))
    assert "vram_oom" in codes and "frames_not_17k_plus_5" in codes
    assert "memory" in body["categories"]

    explained = env.post(
        "writer",
        "/engine/errors/explain",
        json={"text": "RuntimeError: CUDA out of memory. 2.00 / 24.00 GiB free"},
    )
    assert explained.status_code == 200
    payload = explained.json()
    assert payload["code"] == "vram_oom" and payload["known"] is True
    assert "2.00" in payload["detail"] and "24.00" in payload["detail"]
    assert payload["category_label"] == "显存与系统内存"
    assert payload["hints"] and payload["original"].startswith("RuntimeError")

    tail = env.post(
        "writer",
        "/engine/errors/explain",
        json={
            "text": "[tela:perf] step=3\nevent=progress\nValueError: frames must be 17k+5, got 250",
            "tail": True,
            "lines": 4,
        },
    )
    assert tail.status_code == 200
    assert tail.json()["code"] == "frames_not_17k_plus_5"

    unknown = env.post("writer", "/engine/errors/explain", json={"text": "Wobbleflux died"}).json()
    assert unknown["known"] is False and unknown["original"] == "Wobbleflux died"

    empty = env.post("writer", "/engine/errors/explain", json={"text": ""})
    assert empty.status_code == 422


def test_serve_start_reuses_and_restarts_only_on_profile_change(admin_env):
    _manager, procs = install_fake_manager(admin_env.runtime)
    headers = admin_env.headers("admin_reader")
    profile_body = {
        "preset": "D:/presets/demo.txt",
        "spark": True,
        "allow_local_paths": True,
        "quant": {"text": "int8"},
        "loras": [{"name": "3dsrx", "weight": 0.8, "mode": "fold"}],
        "port": 8765,
        "env": {"TELA_API_KEY": "top-secret-value", "FOO": "1"},
    }

    started = admin_env.client.post(
        BASE + "/engines/tela/serve/start", headers=headers, json=profile_body
    )
    assert started.status_code == 200, started.text
    first = started.json()
    assert first["state"] == "ready" and first["ready"] is True
    assert first["action"] == "started" and first["pid"] == 8000
    assert first["base_url"] == "http://127.0.0.1:8765"
    assert first["profile"]["env"]["TELA_API_KEY"] == "***"
    assert "top-secret-value" not in started.text
    assert len(procs) == 1

    reused = admin_env.client.post(
        BASE + "/engines/tela/serve/start", headers=headers, json={**profile_body, "port": 9000}
    )
    assert reused.status_code == 200
    assert reused.json()["action"] == "reused" and reused.json()["pid"] == 8000
    assert len(procs) == 1

    changed = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={**profile_body, "spark": False},
    )
    assert changed.status_code == 200
    restart = changed.json()
    assert restart["action"] == "restarted" and restart["pid"] == 8001
    assert restart["restarts"] == 1
    assert procs[0].terminated is True and procs[1].terminated is False

    status = admin_env.client.get(BASE + "/engines/tela/serve", headers=headers).json()
    assert status["state"] == "ready" and status["pid"] == 8001

    logs = admin_env.client.get(BASE + "/engines/tela/serve/logs", headers=headers, params={"tail": 5}).json()
    assert any("[serve] launch:" in line for line in logs["lines"])

    bad = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={"preset": "a.txt", "checkpoint": "b.safetensors"},
    )
    assert bad.status_code == 422

    stopped = admin_env.client.post(
        BASE + "/engines/tela/serve/stop", headers=headers, json={"reason": "maintenance"}
    )
    assert stopped.status_code == 200
    assert stopped.json()["state"] == "stopped"
    assert stopped.json()["last_stop"]["reason"] == "maintenance"
    assert procs[1].terminated is True

    no_body = admin_env.client.post(BASE + "/engines/tela/serve/stop", headers=headers)
    assert no_body.status_code == 200 and no_body.json()["action"] == "noop"


def test_serve_start_default_profile_from_manager(admin_env):
    install_fake_manager(admin_env.runtime)
    headers = admin_env.headers("admin_reader")
    response = admin_env.client.post(BASE + "/engines/tela/serve/start", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["profile"]["preset"] == "D:/presets/demo.txt"
    assert body["ready"] is True


def test_serve_start_failure_returns_structured_503(admin_env):
    manager, _procs = install_fake_manager(admin_env.runtime)

    async def never_ready(base_url: str) -> HealthProbe:
        return HealthProbe(False, "loading", "still loading")

    manager._health_probe = never_ready
    headers = admin_env.headers("admin_reader")
    response = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={"preset": "D:/presets/demo.txt", "ready_timeout": 2},
    )
    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "ready_timeout"
    details = body["details"]
    assert details["polls"] >= 2
    assert details["hints"] or details["explanation"]["hints"]
    assert "logs_tail" in details
    status = admin_env.client.get(BASE + "/engines/tela/serve", headers=headers).json()
    assert status["state"] == "failed" and status["last_error"]["code"] == "ready_timeout"

    invalid = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={"preset": "p.txt", "port": 0},
    )
    assert invalid.status_code == 422


def test_serve_cancel_endpoint_uses_delete_then_optional_restart(admin_env):
    _manager, procs = install_fake_manager(admin_env.runtime)
    admin = admin_env.headers("admin_reader")
    started = admin_env.client.post(
        BASE + "/engines/tela/serve/start", headers=admin, json={"preset": "D:/presets/demo.txt"}
    )
    assert started.status_code == 200

    ok_adapter = FakeCancelAdapter(FakeCancelResult(ok=True, deleted=True, status="in_progress"))
    admin_env.runtime.engines._tela_adapter_factory = lambda: ok_adapter
    cancelled = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin_env.headers("writer"),
        json={"job_id": "v1"},
    )
    assert cancelled.status_code == 200
    body = cancelled.json()
    assert body["cancelled"] is True and body["method"] == "delete"
    assert body["restarted"] is False
    assert ok_adapter.calls == ["v1"] and len(procs) == 1
    assert admin_env.runtime.tela_serve.status()["pid"] == 8000

    conflict = FakeCancelAdapter(
        FakeCancelResult(
            ok=False,
            status="in_progress",
            error="tela error (409): cannot delete a video job while in_progress",
        )
    )
    admin_env.runtime.engines._tela_adapter_factory = lambda: conflict
    soft = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin_env.headers("writer"),
        json={"job_id": "v2"},
    )
    assert soft.status_code == 200
    assert soft.json()["cancelled"] is False
    assert soft.json()["explanation"]["code"] == "cancel_conflict_409"
    assert len(procs) == 1

    hard = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin_env.headers("writer"),
        json={"job_id": "v2", "force_restart": True},
    )
    assert hard.status_code == 200
    assert hard.json()["cancelled"] is True and hard.json()["method"] == "process_restart"
    assert hard.json()["restarted"] is True and len(procs) == 2

    bad = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin_env.headers("writer"),
        json={"job_id": ""},
    )
    assert bad.status_code == 422


def test_failed_job_exposes_error_diagnosis(env):
    env.fast_scheduler()
    broken = MockEngine(
        name="oom-engine",
        fail_on=lambda spec, attempt: "RuntimeError: CUDA out of memory. 1.00 / 24.00 GiB free",
        fail_retryable=False,
    )
    env.runtime.register_engine("oom-engine", broken, type="mock")
    submitted = env.post(
        "writer",
        "/shots/s/render",
        key="serve-err-1",
        json={**VIDEO, "engine": "oom-engine"},
    )
    assert submitted.status_code == 202, submitted.text
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "failed"
    detail = env.get("reader", f"/jobs/{submitted.json()['job_id']}").json()
    diagnosis = detail["last_error_detail"]
    assert diagnosis["code"] == "vram_oom"
    assert diagnosis["known"] is True
    assert diagnosis["hints"]
    assert "CUDA out of memory" in diagnosis["original"]
    assert detail["last_error"]
