"""API tests for the tela serve lifecycle + engine error catalog endpoints."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from test_generation_support import BASE, admin_env, env, mint  # noqa: F401 (fixtures)
from test_tela_serve import (
    FakeCancelAdapter,
    FakeCancelResult,
    FakeClock,
    FakeProc,
    noop_kill_tree,
)

from app.core.config import Settings
from app.engine.base import RenderSpec
from app.engine.mock import MockEngine
from app.engine.tela import TelaAdapter
from app.engine.tela_messages import catalog
from app.engine.tela_serve import HealthProbe, TelaServeManager, TelaServeProfile
from app.generation.engines import EngineManager
from app.main import create_app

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


def install_fake_manager(runtime, *, port_free=None, chunks=None):
    procs: list[FakeProc] = []
    proc_chunks = list(chunks) if chunks is not None else [b"loading weights\n"]

    async def spawn(argv, env, cwd):
        proc = FakeProc(pid=8000 + len(procs), chunks=proc_chunks)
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
        is_port_free=port_free or (lambda host, port: True),
        clock=clock.now,
        wait_clock=clock.now,
        wait_sleep=sleep,
        base_env={"BASE": "1"},
        on_base_url_change=runtime.engines.set_tela_base_url,
        kill_tree=noop_kill_tree,
    )
    runtime.tela_serve = manager
    return manager, procs


def wait_serve_status(client, headers, predicate, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = client.get(BASE + "/engines/tela/serve", headers=headers).json()
        if predicate(last):
            return last
        time.sleep(0.01)
    raise AssertionError(f"serve status condition not met: {last}")


def post_start(env, headers, body=None, *, expect_state: str = "ready"):
    kwargs = {"headers": headers}
    if body is not None:
        kwargs["json"] = body
    response = env.client.post(BASE + "/engines/tela/serve/start", **kwargs)
    assert response.status_code == 202, response.text
    snapshot = response.json()
    assert snapshot["state"] == "starting" and snapshot["pending_starts"] >= 1
    assert snapshot["action"] == "starting"
    if expect_state == "ready":
        return wait_serve_status(
            env.client,
            headers,
            lambda s: s["pending_starts"] == 0 and s["state"] in ("ready", "failed", "stopped"),
        )
    return wait_serve_status(
        env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["state"] == expect_state,
    )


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
    assert started.status_code == 202, started.text
    snapshot = started.json()
    assert snapshot["state"] == "starting" and snapshot["pending_starts"] == 1
    assert snapshot["requested_profile"]["preset"] == "D:/presets/demo.txt"
    assert "top-secret-value" not in started.text
    first = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
    )
    assert first["state"] == "ready" and first["ready"] is True
    assert first["last_action"] == "started" and first["pid"] == 8000
    assert first["base_url"] == "http://127.0.0.1:8765"
    assert first["profile"]["env_keys"] == ["FOO", "TELA_API_KEY"]
    assert "env" not in first["profile"]
    assert "top-secret-value" not in started.text
    assert len(procs) == 1

    reused = admin_env.client.post(
        BASE + "/engines/tela/serve/start", headers=headers, json={**profile_body, "port": 9000}
    )
    assert reused.status_code == 202
    reused_status = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["last_action"] == "reused",
    )
    assert reused_status["pid"] == 8000
    assert len(procs) == 1

    changed = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={**profile_body, "spark": False},
    )
    assert changed.status_code == 202
    restart = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0
        and s["state"] == "ready"
        and s["pid"] == 8001,
    )
    assert restart["last_action"] == "restarted" and restart["pid"] == 8001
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
    assert response.status_code == 202, response.text
    body = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
    )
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
    assert response.status_code == 202
    status = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["state"] == "failed",
    )
    assert status["last_action"] == "failed"
    assert status["last_error"]["code"] == "ready_timeout"
    details = status["last_error"]
    assert details["polls"] >= 2
    assert details["hints"] or details["explanation"]["hints"]
    assert "logs_tail" in details
    assert status["state"] == "failed" and status["last_error"]["code"] == "ready_timeout"

    invalid = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={"preset": "p.txt", "port": 0},
    )
    assert invalid.status_code == 422


def _write_fake_checkpoint(path: Path, block_count: int) -> Path:
    header: dict[str, dict[str, object]] = {
        "adaln_t_table": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}
    }
    for index in range(block_count):
        header[f"blocks.{index}.attn.qkv_proj.weight_scale"] = {
            "dtype": "F16",
            "shape": [1],
            "data_offsets": [0, 2],
        }
    raw = json.dumps(header).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(struct.pack("<Q", len(raw)))
        handle.write(raw)
        handle.write(b"\x00\x00")
    return path


def test_serve_start_rejects_trim_checkpoint_before_spawn(admin_env, tmp_path):
    _manager, procs = install_fake_manager(admin_env.runtime)
    models = tmp_path / "models" / "h3"
    checkpoint = _write_fake_checkpoint(
        models
        / "diffusion_models"
        / "fastvideo_fasth3_trim_8step_int8_convrot.safetensors",
        42,
    )
    preset = tmp_path / "fasth3-trim.txt"
    preset.write_text(
        f"checkpoint={checkpoint.name}\nlora=3dsrx_3d_animation_style_h3.safetensors:1\nspark=on\n",
        encoding="utf-8",
    )
    headers = admin_env.headers("admin_reader")
    response = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={
            "preset": str(preset),
            "models_dir": str(models),
            "ready_timeout": 5,
        },
    )
    assert response.status_code == 202, response.text
    status = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["state"] == "failed",
    )
    assert status["last_action"] == "failed"
    assert status["pid"] is None and status["ready"] is False
    assert procs == []
    last_error = status["last_error"]
    assert last_error["code"] == "trim_checkpoint_unsupported"
    assert last_error["explanation"]["code"] == "trim_checkpoint_unsupported"
    assert last_error["explanation"]["category"] == "model"
    assert "trim checkpoint" in last_error["message"]
    assert "blocks.42" in last_error["message"]
    assert "50-block" in last_error["message"]
    assert any(
        "minimax_h3_fl2va_pruned_int8_convrot.safetensors" in hint
        for hint in last_error["hints"]
    )
    assert last_error["preflight"]["block_count"] == 42
    logs = admin_env.client.get(
        BASE + "/engines/tela/serve/logs", headers=headers
    ).json()["lines"]
    assert any("preflight failed" in line and "blocks.42" in line for line in logs)


def test_serve_cancel_endpoint_uses_delete_then_optional_restart(admin_env):
    _manager, procs = install_fake_manager(admin_env.runtime)
    admin = admin_env.headers("admin_reader")
    started = admin_env.client.post(
        BASE + "/engines/tela/serve/start", headers=admin, json={"preset": "D:/presets/demo.txt"}
    )
    assert started.status_code == 202
    ready = wait_serve_status(
        admin_env.client,
        admin,
        lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
    )
    assert ready["ready"] is True

    ok_adapter = FakeCancelAdapter(FakeCancelResult(ok=True, deleted=True, status="in_progress"))
    admin_env.runtime.engines._tela_adapter_factory = lambda: ok_adapter
    cancelled = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin,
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
        headers=admin,
        json={"job_id": "v2"},
    )
    assert soft.status_code == 200
    assert soft.json()["cancelled"] is False
    assert soft.json()["explanation"]["code"] == "cancel_conflict_409"
    assert len(procs) == 1

    hard = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin,
        json={"job_id": "v2", "force_restart": True},
    )
    assert hard.status_code == 200
    assert hard.json()["cancelled"] is True and hard.json()["method"] == "process_restart"
    assert hard.json()["restarted"] is True and len(procs) == 2

    bad = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin,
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


def test_port_fallback_rebinds_render_probe_and_free_adapter(admin_env):
    seen: list[tuple[str, int]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.url.port))
        return httpx.Response(503, json={"error": {"message": "loading weights"}})

    adapter = TelaAdapter(
        "http://127.0.0.1:8765",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    runtime = admin_env.runtime
    runtime.engines._tela_adapter_factory = lambda: adapter
    runtime.engines.enable("tela", True)
    assert adapter.base_url == "http://127.0.0.1:8765"
    install_fake_manager(runtime, port_free=lambda host, port: port == 8766)

    headers = admin_env.headers("admin_reader")
    started = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={"preset": "D:/presets/demo.txt", "port": 8765},
    )
    assert started.status_code == 202, started.text
    ready = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
    )
    assert ready["base_url"] == "http://127.0.0.1:8766"
    assert runtime.engines.tela_url == "http://127.0.0.1:8766"
    assert adapter.base_url == "http://127.0.0.1:8766"

    runtime.engines.adapter("tela").health()
    runtime.engines.free("tela")
    result = adapter.render(RenderSpec(prompt="x", frames=294))
    assert result.success is False
    paths = [path for path, _port in seen]
    assert "/health" in paths and "/free" in paths and "/v1/videos" in paths
    assert all(port == 8766 for _path, port in seen), seen

    stopped = admin_env.client.post(BASE + "/engines/tela/serve/stop", headers=headers)
    assert stopped.status_code == 200
    assert runtime.engines.tela_url == "http://127.0.0.1:8765"
    assert adapter.base_url == "http://127.0.0.1:8765"


def test_engine_manager_tela_url_override_rebinds_lazy_and_existing_adapters():
    engines = EngineManager(tela_url="http://127.0.0.1:8765", tela_enabled=False)
    assert engines.tela_url == "http://127.0.0.1:8765"
    engines.set_tela_base_url("http://127.0.0.1:8766")
    assert engines.tela_url == "http://127.0.0.1:8766"
    adapter = engines.adapter("tela")
    try:
        assert adapter.base_url == "http://127.0.0.1:8766"
        engines.set_tela_base_url(None)
        assert engines.tela_url == "http://127.0.0.1:8765"
        assert adapter.base_url == "http://127.0.0.1:8765"
    finally:
        adapter.close()


def test_lifespan_shutdown_stops_running_serve(tmp_path):
    app = create_app(Settings(data_root=tmp_path / "tela"))
    runtime = app.state.generation
    with TestClient(app, client=("127.0.0.1", 50123)) as client:
        _manager, procs = install_fake_manager(runtime)
        with app.state.db.write() as db:
            _uid, token = mint(db, "admin", ["admin", "read", "produce"], None)
        headers = {"Authorization": f"Bearer {token}"}
        started = client.post(
            BASE + "/engines/tela/serve/start",
            headers=headers,
            json={"preset": "D:/presets/demo.txt"},
        )
        assert started.status_code == 202, started.text
        ready = wait_serve_status(
            client,
            headers,
            lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
        )
        assert ready["ready"] is True
        assert procs and procs[0].returncode is None
    # Leaving the TestClient context runs the lifespan shutdown hook.
    assert procs[0].terminated is True
    assert procs[0].returncode is not None
    assert runtime.tela_serve.status()["state"] == "stopped"
    assert runtime.tela_serve.status()["pid"] is None


def _insert_studio_job(db, job_id: str, series_id: str, engine_job_id: str | None = None) -> None:
    db.execute("INSERT OR IGNORE INTO series(id,name) VALUES(?,'Series')", (series_id,))
    db.execute("INSERT INTO job(id,series_id) VALUES(?,?)", (job_id, series_id))
    if engine_job_id is not None:
        data = {
            "id": job_id,
            "kind": "render",
            "state": "running",
            "version": 1,
            "payload": {},
            "result": {"job_id": engine_job_id, "metadata": {"job_id": engine_job_id}},
        }
        db.execute(
            "INSERT INTO gen_job(id,state,version,data_json) VALUES(?,?,?,?)",
            (job_id, "running", 1, json.dumps(data)),
        )


def test_cancel_endpoint_enforces_ownership_and_admin_for_restart(admin_env):
    runtime = admin_env.runtime
    _manager, procs = install_fake_manager(runtime)
    admin = admin_env.headers("admin_reader")
    started = admin_env.client.post(
        BASE + "/engines/tela/serve/start", headers=admin, json={"preset": "D:/presets/demo.txt"}
    )
    assert started.status_code == 202
    ready = wait_serve_status(
        admin_env.client,
        admin,
        lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
    )
    assert ready["ready"] is True
    adapter = FakeCancelAdapter(FakeCancelResult(ok=True, deleted=True, status="in_progress"))
    runtime.engines._tela_adapter_factory = lambda: adapter

    with admin_env.app.state.db.write() as db:
        _insert_studio_job(db, "job_a1", "a", "eng-a1")
        _insert_studio_job(db, "job_a2", "a", None)
        _insert_studio_job(db, "job_b1", "b", "eng-b1")

    writer = admin_env.headers("writer")
    # Raw engine ids require admin.
    raw = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel", headers=writer, json={"job_id": "v1"}
    )
    assert raw.status_code == 403
    assert raw.json()["code"] == "forbidden"
    # Studio job in another series is rejected by series scope.
    other = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel", headers=writer, json={"job_id": "job_b1"}
    )
    assert other.status_code == 403
    # Writer owns job_a1: resolves its engine job id and cancels via DELETE.
    owned = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel", headers=writer, json={"job_id": "job_a1"}
    )
    assert owned.status_code == 200, owned.text
    body = owned.json()
    assert body["cancelled"] is True and body["engine_job_id"] == "eng-a1"
    assert body["studio_job_id"] == "job_a1"
    assert adapter.calls == ["eng-a1"]

    # force_restart requires admin even for an owned Studio job.
    forced = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=writer,
        json={"job_id": "job_a1", "force_restart": True},
    )
    assert forced.status_code == 403
    assert forced.json()["code"] == "forbidden"
    assert "force_restart" in json.dumps(forced.json())
    assert adapter.calls == ["eng-a1"] and len(procs) == 1

    # Owned Studio job without a recorded engine job id cannot be mapped.
    unknown = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel", headers=writer, json={"job_id": "job_a2"}
    )
    assert unknown.status_code == 409
    assert unknown.json()["code"] == "engine_job_unknown"

    # Admin may force a restart even when DELETE returns a conflict.
    conflict = FakeCancelAdapter(
        FakeCancelResult(
            ok=False,
            status="in_progress",
            error="tela error (409): cannot delete a video job while in_progress",
        )
    )
    runtime.engines._tela_adapter_factory = lambda: conflict
    restarted = admin_env.client.post(
        BASE + "/engines/tela/serve/cancel",
        headers=admin,
        json={"job_id": "job_a1", "force_restart": True},
    )
    assert restarted.status_code == 200, restarted.text
    assert restarted.json()["cancelled"] is True
    assert restarted.json()["method"] == "process_restart"
    assert restarted.json()["restarted"] is True
    assert conflict.calls == ["eng-a1"]
    assert len(procs) == 2


def test_serve_status_and_logs_never_expose_secrets(admin_env):
    secret = "sk-super-secret-token-123"
    env_secret = "hf_auth_secret_value"
    runtime = admin_env.runtime
    _manager, _procs = install_fake_manager(
        runtime,
        chunks=[
            b"loading weights\n",
            f"using {secret}\n".encode(),
            f"auth {env_secret}\n".encode(),
            b"Authorization: Bearer abcdefghijklmnop\n",
        ],
    )
    admin = admin_env.headers("admin_reader")
    started = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=admin,
        json={
            "preset": "D:/presets/demo.txt",
            "extra_args": ["--api-key", secret, "--allow-local-paths"],
            "env": {"HF_AUTH": env_secret, "FOO": "1"},
        },
    )
    assert started.status_code == 202, started.text
    for body in (started.text,):
        assert secret not in body and env_secret not in body
    ready = wait_serve_status(
        admin_env.client,
        admin,
        lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
    )
    profile = ready["profile"]
    assert profile["extra_args"] == ["--api-key", "***", "--allow-local-paths"]
    assert profile["env_keys"] == ["FOO", "HF_AUTH"]
    assert "env" not in profile

    reader = admin_env.headers("reader")
    for path in ("/engines/tela/serve", "/engines/tela/serve/logs"):
        response = admin_env.client.get(BASE + path, headers=reader)
        assert response.status_code == 200
        assert secret not in response.text
        assert env_secret not in response.text
        assert "Bearer abcdefghijklmnop" not in response.text
    logs = admin_env.client.get(BASE + "/engines/tela/serve/logs", headers=reader).json()["lines"]
    assert any("using ***" in line for line in logs)
    assert any("auth ***" in line for line in logs)


def test_runtime_wires_on_base_url_change_callback_to_engine_manager(admin_env):
    runtime = admin_env.runtime
    manager = runtime.tela_serve
    configured = runtime.engines.configured_tela_url
    procs: list[FakeProc] = []

    async def spawn(argv, env, cwd):
        proc = FakeProc(pid=7000 + len(procs), chunks=[b"loading weights\n"])
        procs.append(proc)
        return proc, None

    async def probe(base_url: str) -> HealthProbe:
        return HealthProbe(True, "ready")

    manager._spawn = spawn
    manager._health_probe = probe
    manager._is_port_free = lambda host, port: port == 8766
    manager._kill_tree = noop_kill_tree

    headers = admin_env.headers("admin_reader")
    response = admin_env.client.post(
        BASE + "/engines/tela/serve/start",
        headers=headers,
        json={"preset": "D:/presets/demo.txt", "port": 8765},
    )
    assert response.status_code == 202, response.text
    ready = wait_serve_status(
        admin_env.client,
        headers,
        lambda s: s["pending_starts"] == 0 and s["state"] == "ready",
    )
    assert ready["base_url"] == "http://127.0.0.1:8766"
    assert runtime.engines.tela_url == "http://127.0.0.1:8766"
    stopped = admin_env.client.post(BASE + "/engines/tela/serve/stop", headers=headers)
    assert stopped.status_code == 200
    assert runtime.engines.tela_url == configured


def test_serve_preset_attribution_follows_active_manager_profile(admin_env, tmp_path):
    runtime = admin_env.runtime
    env_preset = tmp_path / "env-preset.txt"
    env_preset.write_text(
        "checkpoint=env-model.safetensors\nlora=env-lora.safetensors:0.5\n",
        encoding="utf8",
    )
    active_preset = tmp_path / "active-preset.txt"
    active_preset.write_text(
        "checkpoint=active-model.safetensors\nlora=active-lora.safetensors:0.8\n",
        encoding="utf8",
    )
    runtime.tela_serve_preset = str(env_preset)
    configured = runtime.service._serve_preset_attribution(engine_id="tela")
    assert configured["preset"] == "env-preset.txt"
    assert configured["checkpoint"] == "env-model.safetensors"

    install_fake_manager(runtime)
    headers = admin_env.headers("admin_reader")
    ready = post_start(
        admin_env,
        headers,
        {"preset": str(active_preset), "ready_timeout": 5},
    )
    assert ready["state"] == "ready"
    assert runtime.tela_serve_preset == str(active_preset)
    active = runtime.service._serve_preset_attribution(engine_id="tela")
    assert active["preset"] == "active-preset.txt"
    assert active["checkpoint"] == "active-model.safetensors"
    assert active["lora"] == [{"name": "active-lora.safetensors", "weight": 0.8}]
    assert active["sources"]["lora"] == "serve_preset"

    # Explicit profile loras are merged with preset loras (profile wins on
    # duplicates) and attributed to the serve profile.
    ready_loras = post_start(
        admin_env,
        headers,
        {
            "preset": str(active_preset),
            "loras": [{"name": "profile-lora.safetensors", "weight": 0.4}],
            "ready_timeout": 5,
        },
    )
    assert ready_loras["state"] == "ready"
    merged = runtime.service._serve_preset_attribution(engine_id="tela")
    assert merged["lora"] == [
        {"name": "active-lora.safetensors", "weight": 0.8},
        {"name": "profile-lora.safetensors", "weight": 0.4},
    ]
    assert merged["sources"]["preset"] == "serve_preset"
    assert merged["sources"]["lora"] == "serve_profile"

    # A checkpoint-only serve has no preset name, but its checkpoint file and
    # explicit LoRA list are still attributed from the active profile.
    ready_ckpt = post_start(
        admin_env,
        headers,
        {"checkpoint": "active-model.safetensors", "ready_timeout": 5},
    )
    assert ready_ckpt["state"] == "ready"
    assert runtime.tela_serve_preset is None
    checkpoint_only = runtime.service._serve_preset_attribution(engine_id="tela")
    assert checkpoint_only["preset"] is None
    assert checkpoint_only["checkpoint"] == "active-model.safetensors"
    assert checkpoint_only["lora"] == []
    assert checkpoint_only["sources"]["checkpoint"] == "serve_profile"
    assert checkpoint_only["sources"]["lora"] == "serve_profile"

    stopped = admin_env.client.post(BASE + "/engines/tela/serve/stop", headers=headers)
    assert stopped.status_code == 200
    assert runtime.tela_serve_preset == str(env_preset)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.skipif(sys.platform == "win32", reason="uvicorn SIGTERM test is POSIX")
def test_real_uvicorn_sigterm_during_pending_start_exits_promptly(tmp_path):
    import textwrap

    port = _free_port()
    data_root = tmp_path / "data"
    backend_root = Path(__file__).resolve().parents[1]
    script = tmp_path / "serve_app.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import asyncio, json, sys
            from pathlib import Path
            sys.path.insert(0, {str(backend_root)!r})
            import uvicorn
            from app.core.auth import provision
            from app.core.config import Settings
            from app.engine.tela_serve import HealthProbe, TelaServeManager, TelaServeProfile
            from app.main import create_app

            class BlockerProc:
                pid = 424242
                returncode = None
                stdout = None
                def __init__(self):
                    self.terminated = False
                    self._done = asyncio.Event()
                def terminate(self):
                    self.terminated = True
                    if self.returncode is None:
                        self.returncode = -15
                    self._done.set()
                def kill(self):
                    if self.returncode is None:
                        self.returncode = -9
                    self._done.set()
                async def wait(self):
                    await self._done.wait()
                    return self.returncode

            blocker = asyncio.Event()
            async def spawn(argv, env, cwd):
                return BlockerProc(), None
            async def probe(base_url):
                await blocker.wait()
                return HealthProbe(True, "ready")
            async def noop_kill(pid):
                return None

            app = create_app(Settings(data_root=Path({str(data_root)!r})))
            manager = TelaServeManager(
                executable="tela",
                default_profile=TelaServeProfile(preset="p.txt", ready_timeout=30),
                spawn=spawn,
                health_probe=probe,
                is_port_free=lambda host, port: True,
                kill_tree=noop_kill,
                poll_initial=0.05,
                poll_cap=0.1,
            )
            app.state.generation.tela_serve = manager
            app.state.db.init()
            token = []
            with app.state.db.write() as db:
                provision(db, "smoke_admin", ["admin", "read", "produce"], token.append, None)
            print("READY_JSON " + json.dumps({{"token": token[0], "port": {port}}}), flush=True)
            uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning", access_log=False)
            """
        ),
        encoding="utf8",
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(backend_root) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        cwd=str(backend_root),
    )
    client = None
    try:
        token = None
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            if line.startswith("READY_JSON "):
                token = json.loads(line[len("READY_JSON ") :])["token"]
                break
        assert token, "uvicorn subprocess did not report ready"
        base = f"http://127.0.0.1:{port}"
        client = httpx.Client(timeout=2.0, trust_env=False)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                if client.get(base + "/api/v1/health").status_code == 200:
                    break
            except Exception:
                time.sleep(0.05)
        else:
            raise AssertionError("uvicorn did not start")
        headers = {"Authorization": f"Bearer {token}"}
        response = client.post(
            base + "/api/v1/engines/tela/serve/start",
            headers=headers,
            json={"preset": "p.txt", "ready_timeout": 30},
        )
        assert response.status_code == 202, response.text
        assert response.json()["pending_starts"] >= 1
        status = None
        for _ in range(100):
            status = client.get(base + "/api/v1/engines/tela/serve", headers=headers).json()
            if status["state"] == "starting" and status["pending_starts"] >= 1:
                break
            time.sleep(0.02)
        assert status["state"] == "starting" and status["pending_starts"] >= 1
        started_at = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            raise AssertionError("uvicorn did not exit promptly after SIGTERM") from None
        assert time.monotonic() - started_at < 4.0
        assert proc.returncode is not None
    finally:
        if client is not None:
            client.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
