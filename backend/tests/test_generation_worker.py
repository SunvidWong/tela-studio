"""Background worker, lifespan wiring and env-var configuration."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient
from test_generation_support import (  # noqa: F401 (fixtures)
    BASE,
    Env,
    bearer,
    env,
    mint,
)

from app.core.config import Settings
from app.main import create_app

VIDEO = {"type": "video", "prompt": "worker fox", "seed": 21}


def _wait_status(env_obj: Env, job_id: str, status: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    detail = {}
    while time.time() < deadline:
        detail = env_obj.get("reader", f"/jobs/{job_id}").json()
        if detail.get("status") == status:
            return detail
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not reach {status}: {detail}")


def test_default_worker_disabled_and_explicit_start_stop(env):
    assert env.runtime.worker_enabled is False
    assert env.runtime.worker.is_running() is False
    env.fast_scheduler()
    submitted = env.post("writer", "/shots/s/render", json=VIDEO).json()
    # nothing consumes the queue until the worker is explicitly started
    time.sleep(0.05)
    assert env.runtime.store.get(submitted["job_id"]).state.value == "queued"

    env.runtime.start_worker()
    try:
        assert env.runtime.worker.is_running() is True
        detail = _wait_status(env, submitted["job_id"], "succeeded")
        assert detail["render"]["status"] == "succeeded"
        assert detail["render"]["sidecar_exists"] is True
        # The job can flip to succeeded just before run_once returns and bumps
        # the counter, so wait for the worker loop to finish accounting for it.
        deadline = time.time() + 1.0
        while env.runtime.worker.processed < 1 and time.time() < deadline:
            time.sleep(0.01)
        assert env.runtime.worker.processed >= 1
    finally:
        env.runtime.stop_worker()
    assert env.runtime.worker.is_running() is False
    # stopping twice is harmless
    env.runtime.stop_worker()


def test_lifespan_env_flag_starts_and_stops_worker(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_GENERATION_WORKER", "1")
    monkeypatch.setenv("TELA_GENERATION_WORKER_INTERVAL", "0.005")
    app = create_app(Settings(data_root=tmp_path / "worker-tela"))
    with TestClient(app) as client:
        with app.state.db.write() as db:
            db.execute("INSERT INTO series(id,name) VALUES('a','Series A')")
            db.execute("INSERT INTO episode(id,series_id) VALUES('e','a')")
            db.execute("INSERT INTO shot(id,episode_id) VALUES('s','e')")
            _, token = mint(db, "writer", ["produce", "read"], ["a"])
            _, reader = mint(db, "reader", ["read"], ["a"])
        env_obj = Env(client, app, {"writer": token, "reader": reader}, tmp_path)
        runtime = app.state.generation
        assert runtime.worker_enabled is True
        assert runtime.worker.is_running() is True
        env_obj.fast_scheduler()
        submitted = env_obj.post("writer", "/shots/s/render", json=VIDEO).json()
        detail = _wait_status(env_obj, submitted["job_id"], "succeeded")
        assert detail["render"]["output_exists"] is True
        worker = runtime.worker
    assert worker.is_running() is False


def test_lifespan_default_does_not_start_worker(tmp_path, monkeypatch):
    monkeypatch.delenv("TELA_GENERATION_WORKER", raising=False)
    app = create_app(Settings(data_root=tmp_path / "no-worker"))
    with TestClient(app) as client:
        assert client.get(BASE + "/health").status_code == 200
        runtime = app.state.generation
        assert runtime.worker_enabled is False
        assert runtime.worker.is_running() is False


def test_drain_runs_multiple_jobs_and_schema_init_is_idempotent(env):
    env.fast_scheduler()
    env.runtime.init()
    env.runtime.init()
    first = env.post("writer", "/shots/s/render", json={**VIDEO, "prompt": "one"}).json()
    second = env.post("writer", "/shots/s/render", json={**VIDEO, "prompt": "two"}).json()
    outcomes = env.runtime.drain()
    # equal priority: FIFO by created_at; newest version supersedes the older one
    assert [o.job.id for o in outcomes] == [first["job_id"], second["job_id"]]
    assert all(o.state == "succeeded" for o in outcomes)
    assert env.runtime.drain() == []
    # both versions still exist; the newer one is current and the older is stale
    renders = env.get("reader", "/shots/s/renders").json()
    assert len(renders) == 2
    assert [r["stale"] for r in renders] == [True, False]
    # free render helper endpoint / job listing still consistent
    assert env.get("reader", f"/jobs/{first['job_id']}").json()["status"] == "succeeded"
    assert env.get("reader", "/jobs", params={"status": "succeeded"}).json()
