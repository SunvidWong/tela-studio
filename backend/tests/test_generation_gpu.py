"""GPU lease bridge: shared/exclusive/preemptible, scheduler deferral, gpu_lease table."""
from __future__ import annotations

import time

from test_generation_support import admin_env, env  # noqa: F401 (fixtures)

from app.jobs.gpu import LeaseRequest
from app.jobs.models import JobState

VIDEO = {
    "type": "video",
    "prompt": "gpu lease fox",
    "seed": 3,
    "checkpoint": "fast-h3",
}


def render(env, **overrides):
    body = {**VIDEO, **overrides}
    return env.post("writer", "/shots/s/render", json=body)


def test_bridge_shared_exclusive_preemptible_and_table(env):
    bridge = env.runtime.gpu
    manager = env.runtime.gpu_manager

    render_lease = bridge.acquire(
        LeaseRequest(owner="job-r1", vram_mb=14336, mode="shared", preemptible=True, tag="render")
    )
    assert render_lease is not None
    assert manager.active[render_lease.lease_id].request.preemptible is True
    rows = env.db_rows("SELECT * FROM gpu_lease WHERE lease_token=?", (render_lease.lease_id,))
    assert rows[0]["state"] == "active" and rows[0]["preemptible"] == 1
    assert rows[0]["job_type"] == "render" and rows[0]["target"] == "job-r1"
    assert rows[0]["vram_mb"] == 14336 and rows[0]["mode"] == "shared"

    # only one render at a time
    assert bridge.acquire(LeaseRequest(owner="job-r2", vram_mb=14336, tag="render")) is None
    assert bridge.last_denial["reason"] == "gpu_busy"
    assert bridge.last_denial["owner"] == "job-r2"
    # while a render is active only <12GB shared tasks may run alongside
    assert bridge.acquire(LeaseRequest(owner="vlm", vram_mb=12288, tag="vlm")) is None
    light = bridge.acquire(LeaseRequest(owner="tts", vram_mb=4096, tag="tts"))
    assert light is not None
    # admission preview agrees with the gate
    assert bridge.can_admit(LeaseRequest(owner="x", vram_mb=2048, tag="tts"))[0] is True
    assert bridge.can_admit(LeaseRequest(owner="x", vram_mb=16000, tag="tts")) == (
        False,
        "render active: only <12288MB tasks may run concurrently",
    )
    assert bridge.can_admit(LeaseRequest(owner="x", vram_mb=2048, mode="exclusive"))[0] is False
    # exclusive request is denied and starts draining
    assert bridge.acquire(
        LeaseRequest(owner="train", vram_mb=80000, mode="exclusive", tag="train")
    ) is None
    assert manager.draining is not None
    assert bridge.last_denial["reason"] == "gpu_busy"
    # once draining, admission preview reports the drain to other callers
    assert bridge.can_admit(LeaseRequest(owner="x", vram_mb=2048, tag="tts"))[0] is False
    assert "draining" in bridge.can_admit(LeaseRequest(owner="x", vram_mb=2048, tag="tts"))[1]

    # heartbeat keeps the lease alive and bumps expiry in the table
    before = env.db_rows("SELECT lease_expires_at FROM gpu_lease WHERE lease_token=?", (render_lease.lease_id,))[0]
    assert bridge.heartbeat(render_lease.lease_id, ttl=120) is True
    after = env.db_rows("SELECT lease_expires_at FROM gpu_lease WHERE lease_token=?", (render_lease.lease_id,))[0]
    assert after["lease_expires_at"] >= before["lease_expires_at"]
    assert bridge.heartbeat("missing-token") is False

    bridge.release(render_lease.lease_id)
    bridge.release(light.lease_id)
    states = {
        r["target"]: r["state"] for r in env.db_rows("SELECT target,state FROM gpu_lease")
    }
    assert states == {"job-r1": "released", "tts": "released"}
    assert manager.active == {}

    # exclusive lease now fits and blocks everything else until released
    # core GpuLeaseManager keeps draining only for the identical exclusive request
    exclusive = bridge.acquire(
        LeaseRequest(owner="train", vram_mb=80000, mode="exclusive", preemptible=False, tag="train")
    )
    assert exclusive is not None
    assert bridge.acquire(LeaseRequest(owner="tts", vram_mb=1024, tag="tts")) is None
    assert bridge.last_denial["reason"] == "gpu_busy"
    bridge.release(exclusive.lease_id)
    assert manager.active == {}


def test_submission_reports_gpu_queue_state_and_defers_until_admitted(env):
    env.fast_scheduler()
    bridge = env.runtime.gpu
    mock = env.runtime.engines.entries["mock"].adapter
    # occupy the GPU with an exclusive training lease
    held = bridge.acquire(
        LeaseRequest(owner="train-job", vram_mb=80000, mode="exclusive", tag="train")
    )
    assert held is not None

    response = render(env)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert body["gpu"]["admitted"] is False
    assert body["gpu"]["reason"] == "exclusive lease held"
    assert body["gpu"]["vram_mb"] == 14336 and body["gpu"]["mode"] == "shared"
    job_id = body["job_id"]

    # the worker cannot run the job: it is deferred back to the queue
    assert env.run_job() is None
    assert mock.render_calls == 0
    assert env.runtime.store.get(job_id).state is JobState.QUEUED
    detail = env.get("reader", f"/jobs/{job_id}").json()
    assert detail["status"] == "queued" and detail["attempts"] == 0
    kinds = [e["type"] for e in detail["events"]]
    assert kinds == ["job.queued", "job.started", "job.queued"]
    assert detail["events"][-1]["payload"]["reason"] == "requeued"
    assert detail["render"]["status"] == "queued"
    denials = [d for d in bridge.denials if d["owner"] == job_id]
    assert denials and denials[0]["reason"] == "gpu_busy"

    # queue entry shows the job as waiting and the core job row stays queued
    assert env.db_rows("SELECT status FROM job WHERE id=?", (job_id,))[0]["status"] == "queued"
    listed = env.get("reader", "/jobs", params={"status": "queued"}).json()
    assert [j["id"] for j in listed] == [job_id]

    # free the GPU, wait out the defer delay, and the job completes
    bridge.release(held.lease_id)
    time.sleep(0.02)
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert mock.render_calls == 1
    job_leases = env.db_rows(
        "SELECT * FROM gpu_lease WHERE target=? ORDER BY rowid", (job_id,)
    )
    assert len(job_leases) == 1
    assert job_leases[0]["state"] == "released" and job_leases[0]["mode"] == "shared"
    assert job_leases[0]["vram_mb"] == 14336


def test_require_immediate_returns_409_gpu_busy(env):
    env.fast_scheduler()
    bridge = env.runtime.gpu
    held = bridge.acquire(LeaseRequest(owner="other-render", vram_mb=14336, tag="render"))
    assert held is not None
    renders_before = len(env.db_rows("SELECT id FROM gen_render"))
    jobs_before = len(env.db_rows("SELECT id FROM gen_job"))
    response = render(
        env,
        gpu={"vram_mb": 14336, "mode": "shared", "require_immediate": True},
    )
    assert response.status_code == 409, response.text
    error = response.json()
    assert error["code"] == "gpu_busy"
    assert "render active" in error["details"]["reason"]
    assert error["details"]["vram_mb"] == 14336 and error["details"]["mode"] == "shared"
    # nothing was persisted for the rejected submission
    assert len(env.db_rows("SELECT id FROM gen_render")) == renders_before
    assert len(env.db_rows("SELECT id FROM gen_job")) == jobs_before
    bridge.release(held.lease_id)
    # a light task (<12GB) would be admitted next to an active render
    assert bridge.can_admit(LeaseRequest(owner="tts", vram_mb=4096, tag="tts"))[0] is True

    # exclusive request on a busy GPU also fails fast with 409
    light = bridge.acquire(LeaseRequest(owner="vlm", vram_mb=4096, tag="vlm"))
    assert light is not None
    exclusive = render(
        env,
        gpu={"vram_mb": 40000, "mode": "exclusive", "require_immediate": True},
    )
    assert exclusive.status_code == 409
    assert exclusive.json()["code"] == "gpu_busy"
    assert "exclusive requires an idle GPU" in exclusive.json()["details"]["reason"]
    bridge.release(light.lease_id)
    assert bridge.manager.active == {}


def test_exclusive_job_waits_for_shared_lease_then_runs(env):
    env.fast_scheduler()
    bridge = env.runtime.gpu
    holder = bridge.acquire(LeaseRequest(owner="vlm-job", vram_mb=4096, tag="vlm"))
    assert holder is not None
    response = render(env, gpu={"vram_mb": 40000, "mode": "exclusive"})
    assert response.status_code == 202
    body = response.json()
    assert body["gpu"]["mode"] == "exclusive" and body["gpu"]["vram_mb"] == 40000
    assert body["gpu"]["admitted"] is False
    assert body["gpu"]["reason"] == "exclusive requires an idle GPU"
    job_id = body["job_id"]

    assert env.run_job() is None
    assert env.runtime.engines.entries["mock"].adapter.render_calls == 0
    assert bridge.manager.draining is not None
    # the waiting exclusive request did not create a stray lease row
    assert env.db_rows("SELECT target FROM gpu_lease WHERE target=?", (job_id,)) == []

    bridge.release(holder.lease_id)
    time.sleep(0.02)
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    leases = env.db_rows("SELECT * FROM gpu_lease ORDER BY rowid")
    by_target = {r["target"]: r for r in leases}
    assert by_target["vlm-job"]["state"] == "released"
    assert by_target[job_id]["state"] == "released"
    assert by_target[job_id]["mode"] == "exclusive"
    assert by_target[job_id]["vram_mb"] == 40000
    assert bridge.manager.active == {}


def test_preemptible_flag_flows_into_lease_and_job(env):
    env.fast_scheduler()
    response = render(env, gpu={"vram_mb": 15000, "preemptible": True})
    assert response.status_code == 202
    body = response.json()
    assert body["gpu"]["preemptible"] is True and body["gpu"]["vram_mb"] == 15000
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    detail = env.get("reader", f"/jobs/{body['job_id']}").json()
    assert detail["gpu"] == {"vram_mb": 15000, "mode": "shared", "preemptible": True}
    row = env.db_rows(
        "SELECT * FROM gpu_lease WHERE target=?", (body["job_id"],)
    )[0]
    assert row["preemptible"] == 1 and row["vram_mb"] == 15000
    assert row["state"] == "released"
