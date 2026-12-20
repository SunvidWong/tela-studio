"""Regression tests for the generation sidecar atomic-before-success ordering.

Invariant: whenever the database exposes a render job as ``succeeded`` (or a
``job.done`` event / SSE cursor for it), the generation sidecar JSON must
already exist on disk with complete content and a matching checksum. A failed
sidecar write must fail the job without emitting a success event.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from test_generation_support import env  # noqa: F401 (fixture)

from app.engine.mock import MockEngine
from app.jobs.models import JobState

VIDEO = {
    "type": "video",
    "prompt": "sidecar race fox",
    "seed": 31,
    "checkpoint": "fast-h3",
}


def _submit(env, body=None, key=None):
    return env.post("writer", "/shots/s/render", key=key, json=dict(body or VIDEO))


def _events(env, job_id):
    return [
        row["type"]
        for row in env.db_rows(
            "SELECT type FROM event WHERE target=? ORDER BY cursor", (job_id,)
        )
    ]


def test_sidecar_is_written_before_job_succeeded_and_done_event(env, monkeypatch):
    env.fast_scheduler()
    original = env.service._write_sidecar
    observed = {}
    submitted = _submit(env, key="race-order").json()
    job_id, render_id = submitted["job_id"], submitted["render_id"]
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"

    def observing_write(path, doc):
        # Runs inside the scheduler completion barrier: the DB must still say
        # "running" and no job.done event may exist while the file is written.
        with env.app.state.db.connect() as db:
            job_row = db.execute(
                "SELECT status FROM job WHERE id=?", (job_id,)
            ).fetchone()
            gen_row = db.execute(
                "SELECT status FROM gen_render WHERE id=?", (render_id,)
            ).fetchone()
            core_render = db.execute(
                "SELECT status FROM render WHERE id=?", (render_id,)
            ).fetchone()
            event_rows = [
                r["type"]
                for r in db.execute(
                    "SELECT type FROM event WHERE target=? ORDER BY cursor", (job_id,)
                ).fetchall()
            ]
        observed.update(
            {
                "sidecar_existed_before_write": Path(path).is_file(),
                "job_status": job_row["status"],
                "gen_render_status": gen_row["status"],
                "core_render_status": core_render["status"],
                "events": event_rows,
            }
        )
        return original(path, doc)

    monkeypatch.setattr(env.service, "_write_sidecar", observing_write)
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert observed == {
        "sidecar_existed_before_write": False,
        "job_status": "running",
        "gen_render_status": "running",
        "core_render_status": "running",
        "events": ["job.queued", "job.started"],
    }

    # At success visibility time the sidecar already exists and matches DB.
    assert sidecar_path.is_file()
    raw = sidecar_path.read_bytes()
    doc = json.loads(raw.decode("utf8"))
    digest = hashlib.sha256(raw).hexdigest()
    assert doc["schema"] == "tela.render.sidecar/1"
    assert doc["render_id"] == render_id and doc["job_id"] == job_id
    assert doc["status"] == "succeeded" and doc["seed"] == 31
    render = env.db_rows("SELECT * FROM gen_render WHERE id=?", (render_id,))[0]
    assert render["status"] == "succeeded"
    assert render["sidecar_sha256"] == digest
    job_raw = env.db_rows("SELECT * FROM gen_job WHERE id=?", (job_id,))[0]
    job_doc = json.loads(job_raw["data_json"])
    assert job_doc["state"] == "succeeded"
    assert job_doc["result"]["render_sidecar_path"] == str(sidecar_path)
    assert job_doc["result"]["render_sidecar_sha256"] == digest
    events = env.db_rows(
        "SELECT type,payload_json FROM event WHERE target=? ORDER BY cursor",
        (job_id,),
    )
    assert [e["type"] for e in events] == ["job.queued", "job.started", "job.done"]
    done_payload = json.loads(events[-1]["payload_json"])
    assert done_payload["render_sidecar"] == str(sidecar_path)
    assert done_payload["render_sidecar_sha256"] == digest


def test_sidecar_write_failure_fails_job_without_success_event(env, monkeypatch):
    env.fast_scheduler()
    submitted = _submit(env, key="race-fail").json()
    job_id, render_id = submitted["job_id"], submitted["render_id"]
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"

    def failing_write(path, doc):
        raise OSError("simulated sidecar disk failure")

    monkeypatch.setattr(env.service, "_write_sidecar", failing_write)
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "failed"
    assert outcome.job.state is JobState.FAILED

    detail = env.get("reader", f"/jobs/{job_id}").json()
    assert detail["status"] == "failed"
    assert detail["result"] is None
    assert "simulated sidecar disk failure" in detail["error"]
    assert detail["render"]["status"] == "failed"
    assert "simulated sidecar disk failure" in detail["render"]["error"]
    assert [e["type"] for e in detail["events"]] == [
        "job.queued",
        "job.started",
        "job.failed",
    ]
    assert "job.done" not in [e["type"] for e in detail["events"]]
    assert detail["events"][-1]["payload"]["state"] == "failed"
    assert env.db_rows("SELECT status FROM job WHERE id=?", (job_id,))[0]["status"] == "failed"
    assert (
        env.db_rows("SELECT status FROM render WHERE id=?", (render_id,))[0]["status"]
        == "failed"
    )
    assert not sidecar_path.exists()
    assert not list(env.runtime.output_dir.glob("*.part"))
    # No automatic retry: the job is terminally failed and the queue is idle.
    assert env.run_job() is None


def test_sidecar_atomic_replace_failure_preserves_old_file_and_cleans_temp(
    env, monkeypatch
):
    env.fast_scheduler()
    submitted = _submit(env, key="race-atomic").json()
    job_id, render_id = submitted["job_id"], submitted["render_id"]
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    old_bytes = json.dumps(
        {
            "schema": "tela.render.sidecar/1",
            "render_id": render_id,
            "job_id": "job_previous_attempt",
            "status": "succeeded",
            "note": "keep me until the new sidecar is complete",
        }
    ).encode("utf8")
    sidecar_path.write_bytes(old_bytes)

    import app.generation.service as service_module

    real_replace = service_module.os.replace

    def flaky_replace(src, dst):
        if str(dst).endswith(".sidecar.json"):
            raise OSError("simulated rename failure")
        return real_replace(src, dst)

    monkeypatch.setattr(service_module.os, "replace", flaky_replace)
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "failed"
    assert sidecar_path.read_bytes() == old_bytes  # old version intact
    assert not list(env.runtime.output_dir.glob("*.part"))
    assert _events(env, job_id) == ["job.queued", "job.started", "job.failed"]
    detail = env.get("reader", f"/jobs/{job_id}").json()
    assert detail["status"] == "failed" and detail["render"]["status"] == "failed"


def test_retry_attempt_has_no_sidecar_until_success(env):
    env.fast_scheduler()
    flaky = MockEngine(name="sidecar_flaky", fail_first=1)
    env.runtime.register_engine("sidecar_flaky", flaky, type="mock")
    submitted = _submit(env, body={**VIDEO, "engine": "sidecar_flaky"}, key="race-retry").json()
    job_id, render_id = submitted["job_id"], submitted["render_id"]
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"

    first = env.run_job()
    assert first is not None and first.state == "retrying"
    assert not sidecar_path.exists()
    assert _events(env, job_id) == ["job.queued", "job.started", "job.queued"]

    time.sleep(0.02)
    second = env.run_job()
    assert second is not None and second.state == "succeeded"
    assert sidecar_path.is_file()
    doc = json.loads(sidecar_path.read_text(encoding="utf8"))
    assert doc["render_id"] == render_id and doc["job_id"] == job_id
    assert doc["attempts"] == 2 and doc["status"] == "succeeded"
    assert _events(env, job_id) == [
        "job.queued",
        "job.started",
        "job.queued",
        "job.started",
        "job.done",
    ]


def test_cancel_landing_during_complete_rolls_back_sidecar_and_settles(env):
    """N2/N1: cancel racing complete() settles cancelled and removes sidecar."""
    env.fast_scheduler()
    submitted = _submit(env, key="race-cancel-complete").json()
    job_id, render_id = submitted["job_id"], submitted["render_id"]
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    store = env.runtime.store
    original = store.compare_and_set
    injected = {"n": 0}

    def racy(target_job, expected_version):
        if target_job.state is JobState.SUCCEEDED and injected["n"] == 0:
            injected["n"] += 1
            current = store.get(target_job.id)
            original(current.evolve(cancel_requested=True), current.version)
        return original(target_job, expected_version)

    store.compare_and_set = racy
    outcome = env.run_job()
    assert injected["n"] == 1
    assert outcome is not None and outcome.state == "cancelled"
    assert not sidecar_path.exists()
    detail = env.get("reader", f"/jobs/{job_id}").json()
    assert detail["status"] == "cancelled"
    assert detail["render"]["status"] == "cancelled"
    assert [e["type"] for e in detail["events"]] == [
        "job.queued",
        "job.started",
        "job.failed",
    ]
    assert detail["events"][-1]["payload"]["state"] == "cancelled"
    assert detail["events"][-1]["payload"]["cancelled"] is True


def test_prepare_sidecar_rollback_failure_logs_warning(env, monkeypatch, caplog):
    """P2-7: sidecar rollback failure during prepare_sidecar is logged."""
    env.fast_scheduler()
    submitted = _submit(env, key="race-rollback-log").json()
    job_id, render_id = submitted["job_id"], submitted["render_id"]
    original_write = env.service._write_sidecar

    def writing_then_cancel(path, doc):
        artifact = original_write(path, doc)
        env.runtime.scheduler.request_cancel(job_id)
        return artifact

    monkeypatch.setattr(env.service, "_write_sidecar", writing_then_cancel)

    import app.generation.service as service_module

    def failing_rollback(self):
        raise OSError("simulated sidecar rollback failure")

    monkeypatch.setattr(service_module.PreparedSidecar, "rollback", failing_rollback)
    with caplog.at_level("WARNING", logger="app.generation.service"):
        outcome = env.run_job()
    assert outcome is not None and outcome.state == "cancelled"
    messages = [record.getMessage() for record in caplog.records]
    sidecar_path = str(env.runtime.output_dir / f"{render_id}.sidecar.json")
    assert any(
        "rollback" in message
        and job_id in message
        and sidecar_path in message
        and "simulated sidecar rollback failure" in message
        for message in messages
    )


def test_sidecar_invariant_stress_loop(env, monkeypatch):
    """Repeat the render/complete cycle and check the invariant every time."""
    env.fast_scheduler()
    writes = {"count": 0}
    original = env.service._write_sidecar

    def counting_write(path, doc):
        writes["count"] += 1
        return original(path, doc)

    monkeypatch.setattr(env.service, "_write_sidecar", counting_write)
    for i in range(12):
        response = env.post(
            "writer",
            "/renders",
            key=f"stress-sidecar-{i}",
            json={"prompt": f"stress fox {i}", "seed": 100 + i, "frames": 24},
        )
        assert response.status_code == 202, response.text
        body = response.json()
        job_id, render_id = body["job_id"], body["render_id"]
        sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
        before = writes["count"]
        outcome = env.run_job()
        assert outcome is not None and outcome.state == "succeeded"
        assert writes["count"] == before + 1  # written once before completion
        assert sidecar_path.is_file()
        raw = sidecar_path.read_bytes()
        doc = json.loads(raw.decode("utf8"))
        assert doc["render_id"] == render_id and doc["job_id"] == job_id
        assert doc["seed"] == 100 + i and doc["frames"] == 24
        assert doc["status"] == "succeeded"
        assert doc["output"] and Path(doc["output"]).is_file()
        digest = hashlib.sha256(raw).hexdigest()
        render = env.db_rows("SELECT * FROM gen_render WHERE id=?", (render_id,))[0]
        assert render["status"] == "succeeded"
        assert render["sidecar_sha256"] == digest
        assert env.db_rows("SELECT status FROM job WHERE id=?", (job_id,))[0][
            "status"
        ] == "succeeded"
        assert env.db_rows("SELECT status FROM render WHERE id=?", (render_id,))[0][
            "status"
        ] == "succeeded"
        assert _events(env, job_id) == ["job.queued", "job.started", "job.done"]
    assert writes["count"] == 12
    assert not list(env.runtime.output_dir.glob("*.part"))
