"""Render / retake / free-render job API, scheduler execution, sidecars, events."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from dataclasses import replace

import httpx
import pytest
from test_generation_support import (  # noqa: F401 (fixtures)
    BASE,
    admin_env,
    env,
    parse_sse,
)

from app.engine.base import RenderResult
from app.engine.mock import MockEngine
from app.engine.tela import TelaAdapter
from app.jobs.models import JobState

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


def submit(env, body=None, key=None, shot="s"):
    return env.post(
        "writer",
        f"/shots/{shot}/render",
        key=key,
        json=dict(body or VIDEO),
    )


def test_submit_render_creates_job_render_events_and_idempotency(env):
    response = submit(env, key="render-key-1")
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued" and body["type"] == "render"
    assert body["job_id"] == body["id"]
    assert body["render_id"].startswith("r_")
    assert (body["render_type"], body["render_version"]) == ("video", 1)
    assert body["shot_id"] == "s" and body["series_id"] == "a"
    assert body["seed"] == 7 and body["is_redo"] is False
    assert body["gpu"] == {
        "vram_mb": 14336,
        "mode": "shared",
        "preemptible": False,
        "admitted": True,
        "reason": "ok",
    }
    assert body["events"].startswith("/api/v1/events?since=")

    # core job mirror + module render records agree in one transaction
    jobs = env.db_rows("SELECT * FROM job WHERE id=?", (body["job_id"],))
    assert len(jobs) == 1
    job = jobs[0]
    assert (job["type"], job["target"], job["status"]) == ("render", "s", "queued")
    assert job["series_id"] == "a" and job["priority"] == 0
    assert job["idempotency_key"] and job["idempotency_key"].startswith("/api/v1/shots/s/render:")
    render = env.db_rows("SELECT * FROM gen_render WHERE id=?", (body["render_id"],))[0]
    assert render["status"] == "queued" and render["engine"] == "mock"
    assert render["prompt"] == VIDEO["prompt"] and render["checkpoint"] == "fast-h3"
    assert json.loads(render["lora_json"]) == [{"name": "3dsrx", "weight": 0.8}]
    assert render["provider"] == "fake" and render["model"] == "fake-chat"
    assert render["sidecar_path"].endswith(f"{body['render_id']}.sidecar.json")
    core_render = env.db_rows("SELECT * FROM render WHERE id=?", (body["render_id"],))
    assert core_render[0]["status"] == "queued" and core_render[0]["shot_id"] == "s"
    events = env.db_rows(
        "SELECT type,target,payload_json,series_id FROM event WHERE target=?",
        (body["job_id"],),
    )
    assert [e["type"] for e in events] == ["job.queued"]
    assert events[0]["series_id"] == "a"
    payload = json.loads(events[0]["payload_json"])
    assert payload["render_id"] == body["render_id"] and payload["state"] == "queued"

    # listed and readable through the job API
    listed = env.get("reader", "/jobs", params={"status": "queued"}).json()
    assert [j["id"] for j in listed] == [body["job_id"]]
    assert listed[0]["render_id"] == body["render_id"]
    detail = env.get("reader", f"/jobs/{body['job_id']}").json()
    assert detail["status"] == "queued" and detail["version"] == 1
    assert detail["render"]["status"] == "queued"
    assert [e["type"] for e in detail["events"]] == ["job.queued"]

    # idempotent replay: same key + same content returns the original 202 body
    replay = submit(env, key="render-key-1")
    assert replay.status_code == 202 and replay.json() == body
    assert len(env.db_rows("SELECT id FROM job WHERE type='render'")) == 1
    assert len(env.db_rows("SELECT id FROM gen_render")) == 1

    # same key + different content -> 409 idempotency_conflict
    conflict = submit(env, body={**VIDEO, "prompt": "changed"}, key="render-key-1")
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    # a new render for the same shot/type bumps the version and marks the old stale
    second = submit(env, body={**VIDEO, "prompt": "second take"}, key="render-key-2")
    assert second.status_code == 202
    second_body = second.json()
    assert second_body["render_version"] == 2
    assert second_body["superseded"] == [body["render_id"]]
    old = env.get("reader", f"/renders/{body['render_id']}").json()
    assert old["stale"] is True and old["stale_reason"] == "superseded"
    assert old["superseded_by"] == second_body["render_id"]
    core_old = env.db_rows("SELECT status FROM render WHERE id=?", (body["render_id"],))[0]
    assert core_old["status"] == "stale"
    versions = env.get("reader", "/shots/s/renders").json()
    assert [(r["version"], r["stale"]) for r in versions] == [(1, True), (2, False)]


def test_submit_validation_and_error_statuses(env):
    assert submit(env, shot="missing").status_code == 404
    for bad in [
        {**VIDEO, "prompt": ""},
        {**VIDEO, "prompt": "   "},
        {**VIDEO, "frames": 0},
        {**VIDEO, "type": "weird"},
        {**VIDEO, "seed": -1},
        {**VIDEO, "unexpected": 1},
        {**VIDEO, "prompt": "x" * 16001},
    ]:
        response = submit(env, body=bad)
        assert response.status_code == 422, (bad, response.text)
        assert response.json()["code"] == "invalid_input"

    # no prompt in body and no submitted prompt_task for the shot -> 422
    no_prompt = submit(env, body={"type": "video"}, shot="s2")
    assert no_prompt.status_code == 422
    assert no_prompt.json()["code"] == "prompt_required"

    # prompt falls back to the latest submitted prompt_task of the shot
    fallback = submit(env, body={"type": "video"})
    assert fallback.status_code == 202, fallback.text
    rid = fallback.json()["render_id"]
    render = env.get("reader", f"/renders/{rid}").json()
    assert render["prompt"] == "a prompt from task"
    assert isinstance(render["seed"], int)  # deterministic when omitted

    # unknown / disabled engine
    ghost = submit(env, body={**VIDEO, "engine": "ghost"})
    assert ghost.status_code == 404 and ghost.json()["code"] == "not_found"
    tela = submit(env, body={**VIDEO, "engine": "tela"})
    assert tela.status_code == 409 and tela.json()["code"] == "engine_disabled"

    # first_frame defaults: 1 frame, no audio
    ff = submit(env, body={"type": "first_frame", "prompt": "a fox face"})
    assert ff.status_code == 202
    ff_render = env.get("reader", f"/renders/{ff.json()['render_id']}").json()
    assert ff_render["frames"] == 1 and ff_render["audio_mode"] == "none"
    assert ff_render["fps"] == 24.0

    # series scope and auth
    assert submit(env, key="series-b").status_code == 202  # sanity for writer
    assert env.post(
        "other", "/shots/s/render", json={**VIDEO, "prompt": "nope"}
    ).status_code == 403
    assert env.post("reader", "/shots/s/render", json=VIDEO).status_code == 403
    assert env.client.post(
        BASE + "/shots/s/render", json=VIDEO
    ).status_code == 401


def test_execute_job_success_render_record_sidecar_and_events(env):
    env.fast_scheduler()
    submitted = submit(env, key="run-ok").json()
    job_id, render_id = submitted["job_id"], submitted["render_id"]

    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert outcome.job.state is JobState.SUCCEEDED
    mock = env.runtime.engines.entries["mock"].adapter
    assert isinstance(mock, MockEngine) and mock.render_calls == 1

    detail = env.get("reader", f"/jobs/{job_id}").json()
    assert detail["status"] == "succeeded"
    assert detail["started_at"] and detail["finished_at"]
    assert detail["attempts"] == 1 and detail["error"] is None
    assert detail["result"]["frames"] == 294
    assert detail["result"]["audio_present"] is True
    render = detail["render"]
    assert render["status"] == "succeeded"
    output_path = render["output_path"]
    assert output_path.endswith(f"{render_id}.mp4")
    assert render["output_exists"] and render["sidecar_exists"]
    assert render["engine_version"] == "mock-1.0"
    assert render["elapsed"] is not None and render["elapsed"] >= 0
    scenario = env.render_sidecar(render_id)
    assert scenario["schema"] == "tela.render.sidecar/1"
    assert scenario["render_id"] == render_id and scenario["version"] == 1
    assert scenario["shot_id"] == "s" and scenario["series_id"] == "a"
    assert scenario["job_id"] == job_id and scenario["status"] == "succeeded"
    assert scenario["stale"] is False
    assert scenario["engine"] == {"id": "mock", "type": "mock", "version": "mock-1.0"}
    assert scenario["checkpoint"] == "fast-h3"
    assert scenario["lora"] == [{"name": "3dsrx", "weight": 0.8}]
    assert scenario["sampling"] == {"steps": 8, "cfg": 1.0}
    assert scenario["seed"] == 7
    assert (scenario["provider"], scenario["model"]) == ("fake", "fake-chat")
    assert scenario["frames"] == 294 and scenario["fps"] == 24.0
    assert scenario["duration"] == pytest.approx(12.25)
    assert scenario["output"] == output_path
    assert scenario["prompt"] == VIDEO["prompt"] and scenario["elapsed"] >= 0
    assert scenario["completed_at"] and scenario["attempts"] == 1
    assert scenario["spec_hash"]
    # engine-native sidecar + video exist next to our generation sidecar
    engine_sidecar = env.runtime.output_dir / f"{render_id}.json"
    assert engine_sidecar.is_file()
    assert json.loads(engine_sidecar.read_text(encoding="utf8"))["complete"] is True
    assert (env.runtime.output_dir / f"{render_id}.mp4").is_file()
    assert not list(env.runtime.output_dir.glob("*.part"))

    core_job = env.db_rows("SELECT * FROM job WHERE id=?", (job_id,))[0]
    assert core_job["status"] == "succeeded" and core_job["error"] is None
    assert core_job["started_at"] and core_job["finished_at"]
    core_render = env.db_rows("SELECT * FROM render WHERE id=?", (render_id,))[0]
    assert core_render["status"] == "succeeded" and core_render["path"] == output_path

    # gpu lease acquired and released around the render
    leases = env.db_rows("SELECT * FROM gpu_lease ORDER BY created_at")
    assert len(leases) == 1
    assert leases[0]["state"] == "released" and leases[0]["target"] == job_id
    assert leases[0]["vram_mb"] == 14336 and leases[0]["mode"] == "shared"
    assert env.runtime.gpu.manager.active == {}

    # events: job.queued -> job.started -> job.done, replayable over SSE
    kinds = [e["type"] for e in detail["events"]]
    assert kinds == ["job.queued", "job.started", "job.done"]
    cursors = [e["cursor"] for e in detail["events"]]
    assert cursors == sorted(cursors)
    done_payload = detail["events"][-1]["payload"]
    assert done_payload["frames"] == 294 and done_payload["output"] == output_path
    assert done_payload["state"] == "succeeded"
    sse = env.client.get(
        BASE + "/events",
        params={"since": 0, "timeout": 0},
        headers=env.headers("reader"),
    )
    assert sse.status_code == 200
    assert sse.headers["content-type"].startswith("text/event-stream")
    items, ids = parse_sse(sse)
    job_items = [i for i in items if i["target"] == job_id]
    assert [i["type"] for i in job_items] == kinds
    assert ids == [i["cursor"] for i in items] == sorted(ids)
    # cursor replay: nothing new after the last cursor
    tail = env.client.get(
        BASE + "/events",
        params={"since": ids[-1], "timeout": 0},
        headers=env.headers("reader"),
    )
    tail_items, _ = parse_sse(tail)
    assert [i for i in tail_items if i["target"] == job_id] == []
    # queue is idle again
    assert env.run_job() is None


def test_execute_job_failure_retry_and_park(env):
    env.fast_scheduler()
    broken = MockEngine(
        name="broken",
        fail_on=lambda spec, attempt: "engine rejected request",
        fail_retryable=False,
    )
    env.runtime.register_engine("broken", broken, type="mock")
    submitted = submit(env, body={**VIDEO, "engine": "broken"}, key="fail-1").json()
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "failed"
    detail = env.get("reader", f"/jobs/{submitted['job_id']}").json()
    assert detail["status"] == "failed"
    assert "engine rejected request" in detail["error"]
    assert detail["render"]["status"] == "failed"
    assert "engine rejected request" in detail["render"]["error"]
    assert [e["type"] for e in detail["events"]] == ["job.queued", "job.started", "job.failed"]
    assert detail["events"][-1]["payload"]["state"] == "failed"
    assert detail["events"][-1]["payload"].get("cancelled") is not True

    # retryable failure: retry then succeed on the second attempt
    flaky = MockEngine(name="flaky1", fail_first=1)
    env.runtime.register_engine("flaky1", flaky, type="mock")
    retried = submit(env, body={**VIDEO, "engine": "flaky1"}, key="retry-1").json()
    first = env.run_job()
    assert first is not None and first.state == "retrying"
    detail = env.get("reader", f"/jobs/{retried['job_id']}").json()
    assert detail["status"] == "queued" and detail["attempts"] == 1
    assert detail["render"]["status"] == "queued"
    time.sleep(0.02)
    second = env.run_job()
    assert second is not None and second.state == "succeeded"
    assert env.get("reader", f"/jobs/{retried['job_id']}").json()["attempts"] == 2
    kinds = [e["type"] for e in env.get("reader", f"/jobs/{retried['job_id']}").json()["events"]]
    assert kinds == ["job.queued", "job.started", "job.queued", "job.started", "job.done"]

    # persistent retryable failure: parked after max_attempts (3)
    parking = MockEngine(name="parking", fail_first=5)
    env.runtime.register_engine("parking", parking, type="mock")
    parked_job = submit(env, body={**VIDEO, "engine": "parking"}, key="park-1").json()
    states = []
    for _ in range(3):
        outcome = env.run_job()
        assert outcome is not None
        states.append(outcome.state)
        time.sleep(0.02)
    assert states == ["retrying", "retrying", "parked"]
    detail = env.get("reader", f"/jobs/{parked_job['job_id']}").json()
    assert detail["status"] == "parked"
    assert detail["consecutive_failures"] == 3
    assert detail["render"]["status"] == "failed"
    assert detail["events"][-1]["type"] == "job.failed"
    assert detail["events"][-1]["payload"]["state"] == "parked"
    assert parking.render_calls == 3
    assert env.run_job() is None


def test_job_list_filters_cancel_and_priority(env):
    env.fast_scheduler()
    first = submit(env, body={**VIDEO, "priority": 0}, key="job-a").json()
    second = submit(env, body={**VIDEO, "priority": 50, "prompt": "b"}, key="job-b").json()

    listed = env.get("reader", "/jobs").json()
    assert {j["id"] for j in listed} == {first["job_id"], second["job_id"]}
    assert env.get("reader", "/jobs", params={"status": "queued"}).json()[0]["status"] == "queued"
    assert env.get("reader", "/jobs", params={"status": "succeeded"}).json() == []
    assert env.get("reader", "/jobs", params={"status": "bogus"}).status_code == 422
    # series scoping
    assert env.get("other", "/jobs").json() == []
    assert env.get("other", f"/jobs/{first['job_id']}").status_code == 403
    assert env.get("reader", "/jobs/missing").status_code == 404
    assert env.get("reader", "/jobs", params={"status": "queued"}).status_code == 200
    assert env.client.get(BASE + "/jobs").status_code == 401

    # PATCH priority with optimistic locking
    assert env.patch("reader", f"/jobs/{first['job_id']}", json={"priority": 5}).status_code == 403
    assert env.patch("writer", f"/jobs/{first['job_id']}", json={}).status_code == 422
    stale = env.patch(
        "writer", f"/jobs/{first['job_id']}", json={"priority": 5, "expected_version": 99}
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"
    patched = env.patch(
        "writer", f"/jobs/{first['job_id']}", json={"priority": 80, "expected_version": 1}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["priority"] == 80 and patched.json()["version"] == 2
    assert env.get("other", f"/jobs/{first['job_id']}").status_code == 403
    assert env.patch("writer", "/jobs/missing", json={"priority": 1}).status_code == 404
    # core job table mirrors the priority change
    assert env.db_rows("SELECT priority FROM job WHERE id=?", (first["job_id"],))[0]["priority"] == 80

    # priority ordering: the higher-priority job is claimed first
    order = [env.run_job().job.id, env.run_job().job.id]
    assert order == [first["job_id"], second["job_id"]]
    assert env.run_job() is None
    assert env.patch("writer", f"/jobs/{first['job_id']}", json={"priority": 1}).status_code == 409
    assert env.get("reader", "/jobs", params={"status": "succeeded"}).json()[0]["status"] == "succeeded"

    # cancel a queued job
    queued = submit(env, body={**VIDEO, "prompt": "cancel me"}, key="job-c").json()
    assert env.post("reader", f"/jobs/{queued['job_id']}/cancel").status_code == 403
    assert env.post("writer", "/jobs/missing/cancel").status_code == 404
    cancelled = env.post("writer", f"/jobs/{queued['job_id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    detail = env.get("reader", f"/jobs/{queued['job_id']}").json()
    assert detail["status"] == "cancelled" and detail["render"]["status"] == "cancelled"
    assert detail["events"][-1]["type"] == "job.failed"
    assert detail["events"][-1]["payload"]["state"] == "cancelled"
    assert detail["events"][-1]["payload"]["cancelled"] is True
    assert env.db_rows("SELECT status FROM job WHERE id=?", (queued["job_id"],))[0]["status"] == "cancelled"
    again = env.post("writer", f"/jobs/{queued['job_id']}/cancel")
    assert again.status_code == 409 and again.json()["code"] == "job_not_cancellable"

    # cancel with expected_version: stale -> 409, matching -> 200
    another = submit(env, body={**VIDEO, "prompt": "cancel me twice"}, key="job-d").json()
    stale_cancel = env.post(
        "writer",
        f"/jobs/{another['job_id']}/cancel",
        json={"expected_version": 99},
    )
    assert stale_cancel.status_code == 409 and stale_cancel.json()["code"] == "stale_version"
    ok_cancel = env.post(
        "writer",
        f"/jobs/{another['job_id']}/cancel",
        json={"expected_version": 1},
    )
    assert ok_cancel.status_code == 200 and ok_cancel.json()["status"] == "cancelled"


def test_cancel_running_job_stops_engine(env):
    env.fast_scheduler()
    slow = MockEngine(name="slow", render_seconds=1.0)
    env.runtime.register_engine("slow", slow, type="mock")
    for index in range(5):
        submitted = submit(env, body={**VIDEO, "engine": "slow"}, key=f"slow-{index}").json()
        job_id = submitted["job_id"]
        outcome_box: dict = {}

        def run(box=outcome_box):
            box["outcome"] = env.run_job()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        deadline = time.time() + 5
        while time.time() < deadline:
            if env.runtime.store.get(job_id).state is JobState.RUNNING:
                break
            time.sleep(0.01)
        assert env.runtime.store.get(job_id).state is JobState.RUNNING
        response = env.post("writer", f"/jobs/{job_id}/cancel")
        assert response.status_code == 200, response.text
        body = response.json()
        # Cooperative cancellation settles within cancel_grace, so the cancel
        # response deterministically reports the final cancelled state (no
        # race between response construction and the scheduler transition).
        assert body["status"] == "cancelled"
        assert body["cancel_requested"] is True
        assert body["render"]["status"] == "cancelled"
        thread.join(5)
        assert not thread.is_alive()
        outcome = outcome_box["outcome"]
        assert outcome is not None and outcome.state == "cancelled"
        detail = env.get("reader", f"/jobs/{job_id}").json()
        assert detail["status"] == "cancelled"
        assert detail["render"]["status"] == "cancelled"
        assert detail["events"][-1]["payload"]["state"] == "cancelled"
        assert env.runtime.gpu.manager.active == {}
        assert env.db_rows("SELECT state FROM gpu_lease WHERE target=?", (job_id,))[0][
            "state"
        ] == "released"


class _StubbornEngine(MockEngine):
    """Ignores the cancel token until the test releases it."""

    def __init__(self):
        super().__init__(name="stubborn", render_seconds=0.0)
        self.started = threading.Event()
        self.release = threading.Event()

    def render(self, spec, *, cancel=None, on_progress=None):
        self.started.set()
        self.release.wait(5)
        return RenderResult(
            success=False,
            error="cancelled",
            error_code="cancelled",
            retryable=False,
            elapsed=0.0,
            cancelled=True,
        )


def test_cancel_running_job_bounded_wait_reports_running_then_cancelled(env):
    from dataclasses import replace

    env.fast_scheduler()
    env.runtime.scheduler.config = replace(env.runtime.scheduler.config, cancel_grace=0.15)
    stubborn = _StubbornEngine()
    env.runtime.register_engine("stubborn", stubborn, type="mock")
    submitted = submit(env, body={**VIDEO, "engine": "stubborn"}, key="stubborn-1").json()
    job_id = submitted["job_id"]
    outcome_box: dict = {}
    thread = threading.Thread(target=lambda: outcome_box.setdefault("outcome", env.run_job()), daemon=True)
    thread.start()
    assert stubborn.started.wait(5)
    started = time.monotonic()
    response = env.post("writer", f"/jobs/{job_id}/cancel")
    elapsed = time.monotonic() - started
    assert response.status_code == 200, response.text
    body = response.json()
    # Engine has not acknowledged the cancel token yet: the endpoint waits the
    # bounded cancel_grace then reports running + cancel_requested=True.
    assert body["status"] == "running"
    assert body["cancel_requested"] is True
    assert 0.1 <= elapsed < 2.0
    assert thread.is_alive()
    stubborn.release.set()
    thread.join(5)
    assert not thread.is_alive()
    outcome = outcome_box["outcome"]
    assert outcome is not None and outcome.state == "cancelled"
    detail = env.get("reader", f"/jobs/{job_id}").json()
    assert detail["status"] == "cancelled"
    assert detail["cancel_requested"] is True
    assert env.runtime.gpu.manager.active == {}


def test_retake_new_version_old_kept_and_seed_lineage(env):
    env.fast_scheduler()
    first = submit(env, key="rt-1").json()
    assert env.run_job().state == "succeeded"
    v1_id = first["render_id"]
    v1_output = env.get("reader", f"/renders/{v1_id}").json()["output_path"]
    v1_sidecar = env.runtime.output_dir / f"{v1_id}.sidecar.json"
    assert v1_sidecar.is_file()

    retake = env.post("writer", "/shots/s/retake", key="rt-2", json={})
    assert retake.status_code == 202, retake.text
    body = retake.json()
    assert body["is_redo"] is True and body["render_version"] == 2
    assert body["seed"] == 8 and body["superseded"] == [v1_id]
    v2_id = body["render_id"]
    assert v2_id != v1_id
    old = env.get("reader", f"/renders/{v1_id}").json()
    assert old["status"] == "succeeded" and old["stale"] is True
    assert old["stale_reason"] == "superseded" and old["superseded_by"] == v2_id
    assert old["output_path"] == v1_output
    assert v1_output and env.runtime.output_dir.joinpath(f"{v1_id}.mp4").is_file()
    assert v1_sidecar.is_file()  # old files are never deleted
    assert env.db_rows("SELECT status FROM render WHERE id=?", (v1_id,))[0]["status"] == "stale"

    assert env.run_job().state == "succeeded"
    v2 = env.get("reader", f"/renders/{v2_id}").json()
    assert v2["status"] == "succeeded" and v2["version"] == 2 and v2["seed"] == 8
    assert v2["stale"] is False and v2["engine_sidecar_path"]
    v2_sidecar = env.render_sidecar(v2_id)
    assert v2_sidecar["version"] == 2 and v2_sidecar["seed"] == 8
    assert v2_sidecar["prompt"] == VIDEO["prompt"]
    versions = env.get("reader", "/shots/s/renders").json()
    assert [(v["id"], v["version"], v["stale"]) for v in versions] == [
        (v1_id, 1, True),
        (v2_id, 2, False),
    ]

    # explicit base_render_id: version 3 derives a fresh, unused seed (v1 seed 7
    # -> 8 is taken by v2, so it bumps to 9)
    third = env.post(
        "writer", "/shots/s/retake", key="rt-3", json={"base_render_id": v1_id}
    ).json()
    assert third["render_version"] == 3 and third["seed"] == 9
    # only the then-current version (v2) becomes stale; v1 stays stale as before
    assert third["superseded"] == [v2_id]

    # explicit seed is honoured verbatim
    fourth = env.post(
        "writer", "/shots/s/retake", key="rt-4", json={"seed": 42, "prompt": "new prompt"}
    ).json()
    assert fourth["render_version"] == 4 and fourth["seed"] == 42
    v4 = env.get("reader", f"/renders/{fourth['render_id']}").json()
    assert v4["prompt"] == "new prompt"

    # retake errors
    assert env.post("writer", "/shots/missing/retake", json={}).status_code == 404
    no_base = env.post("writer", "/shots/s2/retake", json={})
    assert no_base.status_code == 409 and no_base.json()["code"] == "retake_no_base"
    missing_base = env.post(
        "writer", "/shots/s/retake", json={"base_render_id": "r_missing"}
    )
    assert missing_base.status_code == 404
    mismatch = env.post(
        "writer", "/shots/s2/retake", json={"base_render_id": v1_id}
    )
    assert mismatch.status_code == 409 and mismatch.json()["code"] == "render_shot_mismatch"
    assert env.post("reader", "/shots/s/retake", json={}).status_code == 403
    assert env.post("other", "/shots/s/retake", json={}).status_code == 403

    # redo jobs outrank ordinary queued jobs in the scheduler ranking
    env.fast_scheduler()
    retake_pending = fourth  # queued v4 retake (is_redo)
    ordinary = submit(env, body={**VIDEO, "seed": 5, "prompt": "ordinary"}, key="rt-5").json()
    ranked = env.runtime.queue.ranked()
    assert [j.is_redo for j in ranked] == [True, True, False]
    assert ranked[-1].id == ordinary["job_id"]
    assert retake_pending["job_id"] in {j.id for j in ranked[:2]}
    assert env.runtime.queue.effective_priority(
        env.runtime.queue.store.get(retake_pending["job_id"]), time.time()
    ) > env.runtime.queue.effective_priority(
        env.runtime.queue.store.get(ordinary["job_id"]), time.time()
    )


def test_first_frame_retake_invalidates_video(env):
    env.fast_scheduler()
    ff = submit(env, body={"type": "first_frame", "prompt": "a fox face"}, key="ff-1").json()
    assert env.run_job().state == "succeeded"
    video = submit(env, body=VIDEO, key="vid-1").json()
    assert env.run_job().state == "succeeded"
    assert env.get("reader", f"/renders/{ff['render_id']}").json()["stale"] is False
    assert env.get("reader", f"/renders/{video['render_id']}").json()["stale"] is False

    retake = env.post("writer", "/shots/s/retake", key="ff-2", json={"type": "first_frame"})
    assert retake.status_code == 202, retake.text
    body = retake.json()
    assert body["render_type"] == "first_frame" and body["render_version"] == 2
    assert body["seed"] == ff["seed"] + 1
    new_ff = body["render_id"]
    assert sorted(body["superseded"]) == sorted([ff["render_id"], video["render_id"]])

    old_ff = env.get("reader", f"/renders/{ff['render_id']}").json()
    assert old_ff["stale"] is True and old_ff["stale_reason"] == "superseded"
    old_video = env.get("reader", f"/renders/{video['render_id']}").json()
    assert old_video["stale"] is True
    assert old_video["stale_reason"] == "first_frame_replaced"
    assert old_video["superseded_by"] == new_ff
    # core render mirror marks both stale; old output retained on disk
    assert {
        r["id"]: r["status"] for r in env.db_rows("SELECT id,status FROM render")
    }[video["render_id"]] == "stale"
    assert env.runtime.output_dir.joinpath(f"{video['render_id']}.mp4").is_file()
    assert env.runtime.output_dir.joinpath(f"{video['render_id']}.sidecar.json").is_file()
    assert env.run_job().state == "succeeded"
    assert env.get("reader", f"/renders/{new_ff}").json()["status"] == "succeeded"


def test_first_frame_tela_render_writes_png_sidecar_without_leaking_key(env):
    secret = "sk-tela-frame-secret-123456"

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v1/images/generations":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "b64_json": base64.b64encode(b"\x89PNG\r\n").decode(),
                        }
                    ],
                    "debug": f"key={secret}",
                },
            )
        return httpx.Response(
            404,
            json={
                "error": {
                    "code": "not_found",
                    "message": f"no route {secret}",
                    "param": None,
                    "type": "invalid_request_error",
                }
            },
        )

    adapter = TelaAdapter(
        "http://tela.test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        api_key=secret,
    )
    entry = env.runtime.engines.entries["tela"]
    entry._adapter = adapter
    env.runtime.engines.enable("tela", True)
    env.runtime.engines._tela_api_key = secret
    env.fast_scheduler()

    submitted = env.post(
        "writer",
        "/shots/s/render",
        key="tela-ff-1",
        json={
            "type": "first_frame",
            "prompt": "a fox face",
            "engine": "tela",
            "seed": 5,
        },
    )
    assert submitted.status_code == 202, submitted.text
    body = submitted.json()
    render_id = body["render_id"]
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"

    detail = env.get("reader", f"/jobs/{body['job_id']}")
    assert detail.status_code == 200
    render = detail.json()["render"]
    assert render["status"] == "succeeded"
    assert render["output_path"].endswith(f"{render_id}.png")
    assert render["output_exists"] is True
    assert render["sidecar_exists"] is True
    assert secret not in detail.text

    png = env.runtime.output_dir / f"{render_id}.png"
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    assert png.read_bytes() == b"\x89PNG\r\n"
    sidecar_text = sidecar_path.read_text(encoding="utf-8")
    assert secret not in sidecar_text
    sidecar = json.loads(sidecar_text)
    assert sidecar["status"] == "succeeded"
    assert sidecar["output"] == str(png)
    assert sidecar["frames"] == 1 and sidecar["audio_present"] is False
    assert secret not in repr(adapter)


def test_free_render_without_shot(env):
    env.fast_scheduler()
    response = env.post(
        "writer",
        "/renders",
        key="free-1",
        json={"prompt": "free render fox", "seed": 11, "frames": 96, "fps": 24},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["shot_id"] is None and body["series_id"] is None
    assert body["render_type"] == "video" and body["render_version"] == 1
    assert body["events"] == "/api/v1/events?since=0"
    assert env.post("writer", "/renders", json={"prompt": "free render fox", "seed": 11, "frames": 96, "fps": 24}, key="free-1").json() == body
    assert env.post("writer", "/renders", json={"prompt": "free render fox", "seed": 11, "frames": 96, "fps": 24}, key="free-1").status_code == 202
    assert env.post("writer", "/renders", json={"prompt": "changed"}, key="free-1").status_code == 409
    assert env.post("writer", "/renders", json={"type": "video"}).status_code == 422

    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    render = env.get("models", f"/renders/{body['render_id']}").json()
    assert render["status"] == "succeeded" and render["shot_id"] is None
    assert render["frames"] == 96 and render["output_exists"] and render["sidecar_exists"]
    sidecar = env.render_sidecar(body["render_id"])
    assert sidecar["shot_id"] is None and sidecar["seed"] == 11 and sidecar["frames"] == 96
    job_row = env.db_rows("SELECT * FROM job WHERE id=?", (body["job_id"],))[0]
    assert job_row["status"] == "succeeded" and job_row["series_id"] is None
    assert job_row["target"] == "free"
    event_rows = env.db_rows(
        "SELECT type, series_id FROM event WHERE target=? ORDER BY cursor", (body["job_id"],)
    )
    assert [e["type"] for e in event_rows] == ["job.queued", "job.started", "job.done"]
    assert all(e["series_id"] is None for e in event_rows)

    # series-scoped tokens never see free-render jobs/events/renders
    assert env.get("other", "/jobs").json() == []
    assert env.get("reader", f"/renders/{body['render_id']}").status_code == 403
    assert env.get("reader", f"/jobs/{body['job_id']}").status_code == 403
    sse = env.client.get(
        BASE + "/events", params={"since": 0, "timeout": 0}, headers=env.headers("reader")
    )
    items, _ = parse_sse(sse)
    assert all(item["target"] != body["job_id"] for item in items)
    # an unrestricted token sees them through the API
    env.provision("root", ["produce", "read"], None)
    assert body["job_id"] in {j["id"] for j in env.get("root", "/jobs").json()}
    assert env.get("root", f"/renders/{body['render_id']}").status_code == 200
    root_sse = env.client.get(
        BASE + "/events", params={"since": 0, "timeout": 0}, headers=env.headers("root")
    )
    root_items, _ = parse_sse(root_sse)
    assert [i["type"] for i in root_items if i["target"] == body["job_id"]] == [
        "job.queued",
        "job.started",
        "job.done",
    ]
    assert env.get("reader", "/renders/missing").status_code == 404


def test_idempotency_key_is_scoped_per_endpoint(env):
    first = submit(env, key="shared-key")
    assert first.status_code == 202
    other = env.post(
        "writer", "/renders", key="shared-key", json={"prompt": "different endpoint"}
    )
    assert other.status_code == 409
    assert other.json()["code"] == "idempotency_conflict"
    # empty key rejected
    blank = env.post("writer", "/renders", key="   ", json={"prompt": "x"})
    assert blank.status_code in (422,)


def test_event_cursor_replay_across_jobs(env):
    env.fast_scheduler()
    one = submit(env, body={**VIDEO, "prompt": "first"}, key="ev-1").json()
    assert env.run_job().state == "succeeded"
    sse = env.client.get(
        BASE + "/events", params={"since": 0, "timeout": 0}, headers=env.headers("reader")
    )
    items, ids = parse_sse(sse)
    first_cursor = ids[-1]
    assert [i["type"] for i in items if i["target"] == one["job_id"]] == [
        "job.queued",
        "job.started",
        "job.done",
    ]

    two = submit(env, body={**VIDEO, "prompt": "second"}, key="ev-2").json()
    assert env.run_job().state == "succeeded"
    tail = env.client.get(
        BASE + "/events",
        params={"since": first_cursor, "timeout": 0},
        headers=env.headers("reader"),
    )
    tail_items, tail_ids = parse_sse(tail)
    # Render success may be followed by review automation events (Q0/Q1/Q1a/Q2);
    # the job's own event stream stays exactly queued -> started -> done.
    job_events = [i for i in tail_items if i["target"] == two["job_id"]]
    assert [i["type"] for i in job_events] == ["job.queued", "job.started", "job.done"]
    assert tail_ids == sorted(tail_ids) and tail_ids[0] > first_cursor
    # Last-Event-ID works like core: reconnects resume from the cursor
    resumed = env.client.get(
        BASE + "/events",
        params={"since": 0, "timeout": 0},
        headers={**env.headers("reader"), "Last-Event-ID": str(first_cursor)},
    )
    resumed_items, _ = parse_sse(resumed)
    assert [i["target"] for i in resumed_items if i["target"] == two["job_id"]] == [
        two["job_id"]
    ] * 3


def test_data_uri_refs_are_stored_as_digests_not_raw_uris(env):
    env.fast_scheduler()
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"A" * 600_000
    jpg_bytes = b"\xff\xd8\xff" + b"B" * 500_000
    png_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    jpg_uri = (
        "data:image/jpeg;name=second.jpg;base64,"
        + base64.b64encode(jpg_bytes).decode("ascii")
    )
    submitted = env.post(
        "writer",
        "/renders",
        key="refs-digest-1",
        json={
            "type": "video",
            "prompt": "refs digest test",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "refs": [png_uri, jpg_uri],
        },
    )
    assert submitted.status_code == 202, submitted.text
    assert "data:image" not in submitted.text and len(submitted.text) < 5000
    body = submitted.json()
    render_id, job_id = body["render_id"], body["job_id"]

    stored_row = env.db_rows("SELECT refs_json FROM gen_render WHERE id=?", (render_id,))[0]
    assert "data:image" not in stored_row["refs_json"]
    assert len(stored_row["refs_json"]) < 2000
    job_row = env.db_rows("SELECT data_json FROM gen_job WHERE id=?", (job_id,))[0]
    assert "data:image" not in job_row["data_json"]
    assert "refstore://" in job_row["data_json"]
    assert len(job_row["data_json"]) < 20_000

    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    mock = env.runtime.engines.entries["mock"].adapter
    assert isinstance(mock, MockEngine)
    # The engine still receives the original data URIs at render time.
    assert mock.specs[-1].refs == (png_uri, jpg_uri)

    png_sha = hashlib.sha256(png_bytes).hexdigest()
    jpg_sha = hashlib.sha256(jpg_bytes).hexdigest()
    render_response = env.get("models", f"/renders/{render_id}")
    assert "data:image" not in render_response.text
    refs = render_response.json()["refs"]
    assert refs == [
        {
            "type": "data_uri",
            "sha256": png_sha,
            "bytes": len(png_bytes),
            "content_type": "image/png",
            "filename": None,
            "chars": len(png_uri),
        },
        {
            "type": "data_uri",
            "sha256": jpg_sha,
            "bytes": len(jpg_bytes),
            "content_type": "image/jpeg",
            "filename": "second.jpg",
            "chars": len(jpg_uri),
        },
    ]

    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    sidecar_text = sidecar_path.read_text(encoding="utf-8")
    assert "data:image" not in sidecar_text
    assert len(sidecar_text) < 12_000
    sidecar = json.loads(sidecar_text)
    assert sidecar["refs"] == refs
    # Engine-native mock sidecar is compact too.
    engine_sidecar_text = (env.runtime.output_dir / f"{render_id}.json").read_text(
        encoding="utf-8"
    )
    assert "data:image" not in engine_sidecar_text
    assert len(engine_sidecar_text) < 12_000

    job_detail = env.get("models", f"/jobs/{job_id}")
    assert "data:image" not in job_detail.text
    assert len(job_detail.text) < 20_000
    assert job_detail.json()["render"]["refs"] == refs
    assert job_detail.json()["result"]["attribution"]["lora"] is None

    store_dir = env.runtime.output_dir / "refs"
    assert (store_dir / f"{png_sha}.bin").read_bytes() == png_bytes
    assert (store_dir / f"{jpg_sha}.bin").read_bytes() == jpg_bytes
    assert json.loads((store_dir / f"{png_sha}.json").read_text())["content_type"] == "image/png"


def test_short_refs_remain_plain_strings(env):
    env.fast_scheduler()
    submitted = env.post(
        "writer",
        "/renders",
        key="short-ref",
        json={
            "prompt": "short ref test",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "refs": ["assets/ref.png", "character:ollie"],
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    assert env.run_job().state == "succeeded"
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["refs"] == ["assets/ref.png", "character:ollie"]
    mock = env.runtime.engines.entries["mock"].adapter
    assert isinstance(mock, MockEngine)
    assert mock.specs[-1].refs == ("assets/ref.png", "character:ollie")
    assert env.render_sidecar(render_id)["refs"] == ["assets/ref.png", "character:ollie"]


def test_same_bytes_refs_keep_per_ref_mime_and_filename(env):
    env.fast_scheduler()
    raw = b"\x89PNG\r\n\x1a\n" + b"S" * 4096
    encoded = base64.b64encode(raw).decode("ascii")
    png_uri = f"data:image/png;name=avatar.png;base64,{encoded}"
    jpg_uri = f"data:image/jpeg;name=avatar.jpg;base64,{encoded}"
    submitted = env.post(
        "writer",
        "/shots/s/render",
        key="same-bytes-diff-mime",
        json={
            "type": "video",
            "prompt": "same bytes different mime",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "refs": [png_uri, jpg_uri],
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    render = env.get("reader", f"/renders/{render_id}").json()
    assert render["refs"][0]["sha256"] == render["refs"][1]["sha256"]
    assert render["refs"][0]["content_type"] == "image/png"
    assert render["refs"][0]["filename"] == "avatar.png"
    assert render["refs"][1]["content_type"] == "image/jpeg"
    assert render["refs"][1]["filename"] == "avatar.jpg"
    assert env.run_job().state == "succeeded"
    mock = env.runtime.engines.entries["mock"].adapter
    assert isinstance(mock, MockEngine)
    assert mock.specs[-1].refs == (png_uri, jpg_uri)

    retake = env.post(
        "writer",
        "/shots/s/retake",
        key="same-bytes-diff-mime-retake",
        json={"type": "video", "prompt": "same bytes different mime retake"},
    )
    assert retake.status_code == 202, retake.text
    retake_id = retake.json()["render_id"]
    retake_render = env.get("reader", f"/renders/{retake_id}").json()
    assert [ref["content_type"] for ref in retake_render["refs"]] == [
        "image/png",
        "image/jpeg",
    ]
    assert [ref["filename"] for ref in retake_render["refs"]] == [
        "avatar.png",
        "avatar.jpg",
    ]
    assert env.run_job().state == "succeeded"
    assert mock.specs[-1].refs == (png_uri, jpg_uri)


def test_retake_reuses_digest_refs_without_persisting_data_uri(env):
    env.fast_scheduler()
    raw = b"\x89PNG\r\n\x1a\n" + b"R" * 50_000
    uri = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    first = env.post(
        "writer",
        "/shots/s/render",
        key="retake-refs-1",
        json={
            "type": "video",
            "prompt": "shot with ref",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "refs": [uri],
        },
    )
    assert first.status_code == 202, first.text
    assert env.run_job().state == "succeeded"
    retake = env.post(
        "writer",
        "/shots/s/retake",
        key="retake-refs-2",
        json={"type": "video", "prompt": "shot with ref retake"},
    )
    assert retake.status_code == 202, retake.text
    new_render = retake.json()["render_id"]
    row = env.db_rows("SELECT refs_json FROM gen_render WHERE id=?", (new_render,))[0]
    assert "data:image" not in row["refs_json"]
    assert env.run_job().state == "succeeded"
    mock = env.runtime.engines.entries["mock"].adapter
    assert isinstance(mock, MockEngine)
    assert mock.specs[-1].refs == (uri,)
    render = env.get("reader", f"/renders/{new_render}").json()
    assert render["refs"][0]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert "data:image" not in env.get("reader", f"/jobs/{retake.json()['job_id']}").text


def test_invalid_data_uri_ref_returns_422(env):
    bad = env.post(
        "writer",
        "/renders",
        key="bad-data-uri",
        json={
            "prompt": "bad ref",
            "frames": 24,
            "fps": 24,
            "refs": ["data:image/png;base64,@@@not-base64@@@"],
        },
    )
    assert bad.status_code == 422, bad.text
    payload = bad.json()
    assert payload["code"] == "invalid_input"
    assert "refs" in str(payload["details"])
    assert env.db_rows("SELECT id FROM gen_render") == []


def test_render_record_sidecar_and_job_carry_preset_checkpoint_lora(env):
    env.fast_scheduler()
    submitted = env.post(
        "writer",
        "/renders",
        key="attribution-1",
        json={
            "prompt": "attribution test",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "preset": "m0-ref2va-pruned-int8.txt",
            "checkpoint": "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
            "lora": [
                {"name": "pika_h3_flex_ref2va_v1_bf16.safetensors", "weight": 1.0}
            ],
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id, job_id = submitted.json()["render_id"], submitted.json()["job_id"]
    assert env.run_job().state == "succeeded"
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["preset"] == "m0-ref2va-pruned-int8.txt"
    assert render["checkpoint"] == "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    assert render["lora"] == [
        {"name": "pika_h3_flex_ref2va_v1_bf16.safetensors", "weight": 1.0}
    ]
    sidecar = env.render_sidecar(render_id)
    assert sidecar["preset"] == "m0-ref2va-pruned-int8.txt"
    assert sidecar["checkpoint"] == "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    assert sidecar["lora"] == render["lora"]
    assert sidecar["requested_lora"] == render["lora"]
    assert sidecar["observed_lora"] is None
    assert sidecar["attribution_source"] == {
        "preset": "request",
        "checkpoint": "request",
        "lora": "request",
    }
    job = env.get("models", f"/jobs/{job_id}").json()
    assert job["result"]["attribution"] == {
        "preset": "m0-ref2va-pruned-int8.txt",
        "checkpoint": "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        "lora": render["lora"],
        "source": {
            "preset": "request",
            "checkpoint": "request",
            "lora": "request",
        },
    }


class _AttributionEngine(MockEngine):
    def render(self, spec, *, cancel=None, on_progress=None):
        result = super().render(spec, cancel=cancel, on_progress=on_progress)
        meta = {
            **dict(result.metadata or {}),
            "video": {
                "model": "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
            },
        }
        return replace(result, metadata=meta)


def test_sidecar_and_render_record_fill_attribution_from_engine_metadata(env):
    """Real tela jobs only report `model`; preset/LoRA stay explicitly unknown."""
    env.fast_scheduler()
    env.runtime.register_engine("attrib", _AttributionEngine(name="attrib"), type="mock")
    submitted = env.post(
        "writer",
        "/renders",
        key="attribution-observed",
        json={
            "engine": "attrib",
            "prompt": "observed attribution",
            "frames": 24,
            "fps": 24,
            "audio": "none",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    assert env.run_job().state == "succeeded"
    sidecar = env.render_sidecar(render_id)
    assert sidecar["checkpoint"] == "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    assert sidecar["preset"] is None
    assert sidecar["lora"] is None  # unknown, not "no LoRA"
    assert sidecar["requested_lora"] is None
    assert sidecar["observed_checkpoint"] == (
        "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    )
    assert sidecar["observed_preset"] is None
    assert sidecar["observed_lora"] is None
    assert sidecar["attribution_source"] == {
        "preset": "unknown",
        "checkpoint": "engine",
        "lora": "unknown",
    }
    render = env.get("models", f"/renders/{render_id}").json()
    # Request values stay separate from observed values (S2).
    assert render["checkpoint"] is None
    assert render["preset"] is None
    assert render["lora"] == [] and render["lora_specified"] is False
    assert render["observed_checkpoint"] == (
        "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    )
    assert render["observed_preset"] is None
    assert render["observed_lora"] is None


def test_explicit_empty_lora_is_known_none_not_unknown(env):
    env.fast_scheduler()
    submitted = env.post(
        "writer",
        "/renders",
        key="lora-explicit-none",
        json={
            "prompt": "explicit no lora",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "lora": [],
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    assert env.run_job().state == "succeeded"
    sidecar = env.render_sidecar(render_id)
    assert sidecar["lora"] == []
    assert sidecar["requested_lora"] == []
    assert sidecar["attribution_source"]["lora"] == "request"
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["lora"] == [] and render["lora_specified"] is True


def test_retake_does_not_send_observed_checkpoint(env):
    env.fast_scheduler()
    engine = _AttributionEngine(name="attrib_retake")
    env.runtime.register_engine("attrib_retake", engine, type="mock")
    first = env.post(
        "writer",
        "/shots/s/render",
        key="observed-checkpoint-retake-1",
        json={
            "engine": "attrib_retake",
            "type": "video",
            "prompt": "first request without checkpoint",
            "frames": 24,
            "fps": 24,
            "audio": "none",
        },
    )
    assert first.status_code == 202, first.text
    first_id = first.json()["render_id"]
    assert env.run_job().state == "succeeded"
    first_render = env.get("reader", f"/renders/{first_id}").json()
    assert first_render["checkpoint"] is None
    assert first_render["observed_checkpoint"] == (
        "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    )
    assert engine.specs[-1].checkpoint is None

    retake = env.post(
        "writer",
        "/shots/s/retake",
        key="observed-checkpoint-retake-2",
        json={"type": "video", "prompt": "retake must not inherit observed checkpoint"},
    )
    assert retake.status_code == 202, retake.text
    retake_id, retake_job_id = retake.json()["render_id"], retake.json()["job_id"]
    new_job = env.db_rows("SELECT data_json FROM gen_job WHERE id=?", (retake_job_id,))[0]
    spec = json.loads(new_job["data_json"])["payload"]["spec"]
    assert spec["checkpoint"] is None
    assert env.run_job().state == "succeeded"
    assert engine.specs[-1].checkpoint is None
    retake_render = env.get("reader", f"/renders/{retake_id}").json()
    assert retake_render["checkpoint"] is None
    assert retake_render["observed_checkpoint"] == (
        "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    )


def test_serve_preset_config_attributes_preset_and_lora(env, tmp_path):
    env.fast_scheduler()
    preset = tmp_path / "m0-ref2va-pruned-int8.txt"
    preset.write_text(
        "checkpoint=minimax_h3_ref2va_pruned_int8_convrot.safetensors\n"
        "lora=pika_h3_flex_ref2va_v1_bf16.safetensors:1\n"
        "spark=on\n",
        encoding="utf-8",
    )
    env.runtime.tela_serve_preset = str(preset)
    env.runtime.register_engine("attrib_cfg", _AttributionEngine(name="attrib_cfg"), type="tela")
    submitted = env.post(
        "writer",
        "/renders",
        key="serve-preset-config",
        json={
            "engine": "attrib_cfg",
            "prompt": "deployment serve preset attribution",
            "frames": 24,
            "fps": 24,
            "audio": "none",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    assert env.run_job().state == "succeeded"
    sidecar = env.render_sidecar(render_id)
    assert sidecar["preset"] == "m0-ref2va-pruned-int8.txt"
    assert sidecar["lora"] == [
        {"name": "pika_h3_flex_ref2va_v1_bf16.safetensors", "weight": 1.0}
    ]
    assert sidecar["attribution_source"] == {
        "preset": "serve_preset",
        "checkpoint": "engine",
        "lora": "serve_preset",
    }
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["preset"] is None and render["lora"] == []
    assert render["observed_preset"] == "m0-ref2va-pruned-int8.txt"
    assert render["observed_lora"] == sidecar["lora"]


class _OtherCheckpointEngine(MockEngine):
    def render(self, spec, *, cancel=None, on_progress=None):
        result = super().render(spec, cancel=cancel, on_progress=on_progress)
        meta = {
            **dict(result.metadata or {}),
            "video": {"model": "other_checkpoint.safetensors"},
        }
        return replace(result, metadata=meta)


def test_serve_preset_attribution_is_ignored_for_non_tela_engine(env, tmp_path):
    env.fast_scheduler()
    preset = tmp_path / "m0-ref2va-pruned-int8.txt"
    preset.write_text(
        "checkpoint=minimax_h3_ref2va_pruned_int8_convrot.safetensors\n"
        "lora=pika_h3_flex_ref2va_v1_bf16.safetensors:1\n",
        encoding="utf-8",
    )
    env.runtime.tela_serve_preset = str(preset)
    submitted = env.post(
        "writer",
        "/renders",
        key="serve-preset-mock-ignored",
        json={
            "prompt": "mock engine must not get tela preset attribution",
            "frames": 24,
            "fps": 24,
            "audio": "none",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    assert env.run_job().state == "succeeded"
    sidecar = env.render_sidecar(render_id)
    assert sidecar["preset"] is None
    assert sidecar["lora"] is None
    assert sidecar["attribution_source"] == {
        "preset": "unknown",
        "checkpoint": "unknown",
        "lora": "unknown",
    }
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["observed_preset"] is None
    assert render["observed_lora"] is None


def test_serve_preset_attribution_rejects_checkpoint_mismatch(
    env, tmp_path, caplog
):
    env.fast_scheduler()
    preset = tmp_path / "m0-ref2va-pruned-int8.txt"
    preset.write_text(
        "checkpoint=minimax_h3_ref2va_pruned_int8_convrot.safetensors\n"
        "lora=pika_h3_flex_ref2va_v1_bf16.safetensors:1\n",
        encoding="utf-8",
    )
    env.runtime.tela_serve_preset = str(preset)
    env.runtime.register_engine(
        "tela_mismatch", _OtherCheckpointEngine(name="tela_mismatch"), type="tela"
    )
    submitted = env.post(
        "writer",
        "/renders",
        key="serve-preset-mismatch",
        json={
            "engine": "tela_mismatch",
            "prompt": "preset checkpoint mismatch",
            "frames": 24,
            "fps": 24,
            "audio": "none",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    with caplog.at_level("WARNING"):
        assert env.run_job().state == "succeeded"
    assert any(
        "does not match engine-observed checkpoint" in record.getMessage()
        for record in caplog.records
    )
    sidecar = env.render_sidecar(render_id)
    assert sidecar["checkpoint"] == "other_checkpoint.safetensors"
    assert sidecar["preset"] is None
    assert sidecar["lora"] is None
    assert sidecar["observed_checkpoint"] == "other_checkpoint.safetensors"
    assert sidecar["observed_preset"] is None
    assert sidecar["observed_lora"] is None
    assert sidecar["attribution_source"] == {
        "preset": "unknown",
        "checkpoint": "engine",
        "lora": "unknown",
    }
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["observed_checkpoint"] == "other_checkpoint.safetensors"
    assert render["observed_preset"] is None
    assert render["observed_lora"] is None


def test_serve_preset_lora_overrides_explicit_empty_request_lora(env, tmp_path):
    env.fast_scheduler()
    preset = tmp_path / "m0-ref2va-pruned-int8.txt"
    preset.write_text(
        "checkpoint=minimax_h3_ref2va_pruned_int8_convrot.safetensors\n"
        "lora=pika_h3_flex_ref2va_v1_bf16.safetensors:0.75\n",
        encoding="utf8",
    )
    env.runtime.tela_serve_preset = str(preset)
    env.runtime.register_engine(
        "attrib_empty_lora", _AttributionEngine(name="attrib_empty_lora"), type="tela"
    )
    submitted = env.post(
        "writer",
        "/renders",
        key="serve-preset-over-empty-lora",
        json={
            "engine": "attrib_empty_lora",
            "prompt": "serve preset lora must win over explicit empty request",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "lora": [],
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id, job_id = submitted.json()["render_id"], submitted.json()["job_id"]
    assert env.run_job().state == "succeeded"
    expected_lora = [
        {"name": "pika_h3_flex_ref2va_v1_bf16.safetensors", "weight": 0.75}
    ]
    sidecar = env.render_sidecar(render_id)
    assert sidecar["preset"] == "m0-ref2va-pruned-int8.txt"
    assert sidecar["lora"] == expected_lora
    assert sidecar["requested_lora"] == []
    assert sidecar["observed_lora"] == expected_lora
    assert sidecar["attribution_source"] == {
        "preset": "serve_preset",
        "checkpoint": "engine",
        "lora": "serve_preset",
    }
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["lora"] == [] and render["lora_specified"] is True
    assert render["observed_lora"] == expected_lora
    assert render["observed_preset"] == "m0-ref2va-pruned-int8.txt"
    job = env.get("models", f"/jobs/{job_id}").json()
    assert job["result"]["attribution"]["lora"] == expected_lora
    assert job["result"]["attribution"]["source"]["lora"] == "serve_preset"


def test_request_attribution_does_not_pollute_observed_render_fields(env):
    env.fast_scheduler()
    submitted = env.post(
        "writer",
        "/renders",
        key="request-only-not-observed",
        json={
            "prompt": "request attribution is not observed attribution",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "preset": "request-preset.txt",
            "checkpoint": "request_checkpoint.safetensors",
            "lora": [{"name": "request-lora.safetensors", "weight": 0.5}],
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    assert env.run_job().state == "succeeded"
    sidecar = env.render_sidecar(render_id)
    assert sidecar["attribution_source"] == {
        "preset": "request",
        "checkpoint": "request",
        "lora": "request",
    }
    assert sidecar["observed_preset"] is None
    assert sidecar["observed_checkpoint"] is None
    assert sidecar["observed_lora"] is None
    assert sidecar["requested_preset"] == "request-preset.txt"
    assert sidecar["requested_checkpoint"] == "request_checkpoint.safetensors"
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["preset"] == "request-preset.txt"
    assert render["checkpoint"] == "request_checkpoint.safetensors"
    assert render["observed_preset"] is None
    assert render["observed_checkpoint"] is None
    assert render["observed_lora"] is None


def test_active_serve_profile_attribution_beats_request_values(env):
    from app.engine.tela_serve import TelaServeProfile

    env.fast_scheduler()
    env.runtime.register_engine(
        "served_tela", MockEngine(name="served_tela"), type="tela"
    )
    env.runtime.tela_serve._active_profile = TelaServeProfile(
        checkpoint="active_checkpoint.safetensors",
        loras=(("active_lora.safetensors", 0.6, None),),
    )
    submitted = env.post(
        "writer",
        "/renders",
        key="active-profile-beats-request",
        json={
            "engine": "served_tela",
            "prompt": "active serve profile attribution",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "preset": "request-preset.txt",
            "checkpoint": "request_checkpoint.safetensors",
            "lora": [],
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    assert env.run_job().state == "succeeded"
    expected_lora = [
        {"name": "active_lora.safetensors", "weight": 0.6}
    ]
    sidecar = env.render_sidecar(render_id)
    assert sidecar["preset"] is None
    assert sidecar["checkpoint"] == "active_checkpoint.safetensors"
    assert sidecar["lora"] == expected_lora
    assert sidecar["requested_preset"] == "request-preset.txt"
    assert sidecar["requested_checkpoint"] == "request_checkpoint.safetensors"
    assert sidecar["requested_lora"] == []
    assert sidecar["observed_preset"] is None
    assert sidecar["observed_checkpoint"] == "active_checkpoint.safetensors"
    assert sidecar["observed_lora"] == expected_lora
    assert sidecar["attribution_source"] == {
        "preset": "serve_profile",
        "checkpoint": "serve_profile",
        "lora": "serve_profile",
    }
    render = env.get("models", f"/renders/{render_id}").json()
    assert render["preset"] == "request-preset.txt"
    assert render["checkpoint"] == "request_checkpoint.safetensors"
    assert render["lora"] == [] and render["lora_specified"] is True
    assert render["observed_preset"] is None
    assert render["observed_checkpoint"] == "active_checkpoint.safetensors"
    assert render["observed_lora"] == expected_lora


def test_sampling_first_frame_data_uri_is_stored_as_digest(env):
    env.fast_scheduler()
    first_bytes = b"\x89PNG\r\n\x1a\n" + b"F" * 650_000
    last_bytes = b"\xff\xd8\xff" + b"L" * 300_000
    image_bytes = b"RIFFWEBP" + b"I" * 1024
    first_uri = (
        "data:image/png;name=ollie_first.png;base64,"
        + base64.b64encode(first_bytes).decode("ascii")
    )
    last_uri = (
        "data:image/jpeg;name=ollie_last.jpg;base64,"
        + base64.b64encode(last_bytes).decode("ascii")
    )
    image_uri = (
        "data:image/webp;base64," + base64.b64encode(image_bytes).decode("ascii")
    )
    submitted = env.post(
        "writer",
        "/renders",
        key="sampling-first-frame-digest",
        json={
            "prompt": "I2VA first frame digest",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "sampling": {
                "first_frame": first_uri,
                "last_frame": last_uri,
                "image": image_uri,
                "steps": 6,
                "denoise": 0.5,
                "spark": True,
            },
        },
    )
    assert submitted.status_code == 202, submitted.text
    assert "data:image" not in submitted.text and len(submitted.text) < 5000
    render_id, job_id = submitted.json()["render_id"], submitted.json()["job_id"]

    stored_row = env.db_rows("SELECT sampling_json FROM gen_render WHERE id=?", (render_id,))[0]
    assert "data:image" not in stored_row["sampling_json"]
    assert len(stored_row["sampling_json"]) < 3000
    stored_sampling = json.loads(stored_row["sampling_json"])
    first_sha = hashlib.sha256(first_bytes).hexdigest()
    last_sha = hashlib.sha256(last_bytes).hexdigest()
    image_sha = hashlib.sha256(image_bytes).hexdigest()
    assert stored_sampling["first_frame"] == {
        "type": "data_uri",
        "sha256": first_sha,
        "bytes": len(first_bytes),
        "content_type": "image/png",
        "filename": "ollie_first.png",
        "chars": len(first_uri),
    }
    assert stored_sampling["last_frame"]["sha256"] == last_sha
    assert stored_sampling["image"]["sha256"] == image_sha
    assert stored_sampling["steps"] == 6
    assert stored_sampling["denoise"] == 0.5
    assert stored_sampling["spark"] is True

    job_row = env.db_rows("SELECT data_json FROM gen_job WHERE id=?", (job_id,))[0]
    assert "data:image" not in job_row["data_json"]
    assert "refstore://" in job_row["data_json"]
    assert len(job_row["data_json"]) < 20_000

    assert env.run_job().state == "succeeded"
    mock = env.runtime.engines.entries["mock"].adapter
    assert isinstance(mock, MockEngine)
    engine_sampling = mock.specs[-1].sampling
    assert engine_sampling["first_frame"] == first_uri
    assert engine_sampling["last_frame"] == last_uri
    assert engine_sampling["image"] == image_uri
    assert engine_sampling["steps"] == 6
    assert engine_sampling["denoise"] == 0.5
    assert engine_sampling["spark"] is True

    render_response = env.get("models", f"/renders/{render_id}")
    assert "data:image" not in render_response.text
    render = render_response.json()
    assert render["sampling"] == stored_sampling
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    sidecar_text = sidecar_path.read_text(encoding="utf-8")
    assert "data:image" not in sidecar_text
    assert len(sidecar_text) < 12_000
    sidecar = json.loads(sidecar_text)
    assert sidecar["sampling"] == stored_sampling
    engine_sidecar_text = (env.runtime.output_dir / f"{render_id}.json").read_text(
        encoding="utf-8"
    )
    assert "data:image" not in engine_sidecar_text
    assert len(engine_sidecar_text) < 12_000
    job_response = env.get("models", f"/jobs/{job_id}")
    assert "data:image" not in job_response.text
    assert len(job_response.text) < 20_000
    assert job_response.json()["render"]["sampling"] == stored_sampling

    store_dir = env.runtime.output_dir / "refs"
    assert (store_dir / f"{first_sha}.bin").read_bytes() == first_bytes
    assert (store_dir / f"{last_sha}.bin").read_bytes() == last_bytes
    assert (store_dir / f"{image_sha}.bin").read_bytes() == image_bytes
    first_meta = json.loads((store_dir / f"{first_sha}.json").read_text())
    assert first_meta["content_type"] == "image/png"
    assert first_meta["filename"] == "ollie_first.png"


def test_sampling_first_frame_digest_survives_retake(env):
    env.fast_scheduler()
    raw = b"\x89PNG\r\n\x1a\n" + b"R" * 80_000
    uri = "data:image/png;name=first.png;base64," + base64.b64encode(raw).decode("ascii")
    first = env.post(
        "writer",
        "/shots/s/render",
        key="sampling-retake-1",
        json={
            "type": "video",
            "prompt": "I2VA retake base",
            "frames": 24,
            "fps": 24,
            "audio": "none",
            "sampling": {"first_frame": uri, "steps": 6},
        },
    )
    assert first.status_code == 202, first.text
    first_id = first.json()["render_id"]
    assert env.run_job().state == "succeeded"
    sha = hashlib.sha256(raw).hexdigest()
    first_render = env.get("reader", f"/renders/{first_id}").json()
    assert first_render["sampling"]["first_frame"]["sha256"] == sha
    mock = env.runtime.engines.entries["mock"].adapter
    assert isinstance(mock, MockEngine)
    assert mock.specs[-1].sampling["first_frame"] == uri

    retake = env.post(
        "writer",
        "/shots/s/retake",
        key="sampling-retake-2",
        json={"type": "video", "prompt": "I2VA retake inherits first frame"},
    )
    assert retake.status_code == 202, retake.text
    retake_id, retake_job_id = retake.json()["render_id"], retake.json()["job_id"]
    new_job = env.db_rows("SELECT data_json FROM gen_job WHERE id=?", (retake_job_id,))[0]
    job_text = new_job["data_json"]
    assert "data:image" not in job_text
    retake_spec_sampling = json.loads(job_text)["payload"]["spec"]["sampling"]
    assert retake_spec_sampling["first_frame"].startswith("refstore://")
    assert retake_spec_sampling["steps"] == 6
    assert env.run_job().state == "succeeded"
    assert mock.specs[-1].sampling["first_frame"] == uri
    retake_render = env.get("reader", f"/renders/{retake_id}").json()
    assert retake_render["sampling"] == first_render["sampling"]
    assert env.render_sidecar(retake_id)["sampling"] == first_render["sampling"]

    # Explicitly overriding sampling with a new data URI replaces the digest.
    raw_new = b"\x89PNG\r\n\x1a\n" + b"N" * 40_000
    new_uri = (
        "data:image/png;name=new_first.png;base64,"
        + base64.b64encode(raw_new).decode("ascii")
    )
    override = env.post(
        "writer",
        "/shots/s/retake",
        key="sampling-retake-3",
        json={
            "type": "video",
            "prompt": "I2VA retake new first frame",
            "sampling": {"first_frame": new_uri, "steps": 4},
        },
    )
    assert override.status_code == 202, override.text
    override_id = override.json()["render_id"]
    assert env.run_job().state == "succeeded"
    assert mock.specs[-1].sampling["first_frame"] == new_uri
    override_render = env.get("reader", f"/renders/{override_id}").json()
    new_sha = hashlib.sha256(raw_new).hexdigest()
    assert override_render["sampling"]["first_frame"]["sha256"] == new_sha
    assert override_render["sampling"]["steps"] == 4
    assert (env.runtime.output_dir / "refs" / f"{new_sha}.bin").read_bytes() == raw_new
    assert "data:image" not in (
        env.runtime.output_dir / f"{override_id}.sidecar.json"
    ).read_text(encoding="utf-8")


def test_invalid_sampling_data_uri_returns_422(env):
    bad = env.post(
        "writer",
        "/renders",
        key="bad-sampling-data-uri",
        json={
            "prompt": "bad first frame",
            "frames": 24,
            "fps": 24,
            "refs": [],
            "sampling": {"first_frame": "data:image/png;base64,@@@not-base64@@@"},
        },
    )
    assert bad.status_code == 422, bad.text
    payload = bad.json()
    assert payload["code"] == "invalid_input"
    assert "sampling" in str(payload["details"])
    assert env.db_rows("SELECT id FROM gen_render") == []
