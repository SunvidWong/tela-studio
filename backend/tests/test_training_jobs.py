"""Training job creation, fake trainer lifecycle, events, approvals and retries."""

from __future__ import annotations

import json

from app.training import FakeTrainer, TrainingAdapters
from test_training_support import (  # noqa: F401
    BASE,
    approve_approval,
    auth,
    create_dataset,
    create_job,
    ctx,
    events_since,
    headers,
    job_body,
    make_frozen_dataset,
    make_succeeded_job,
)


def test_job_requires_frozen_dataset_and_valid_input(ctx):
    created = create_dataset(ctx)
    assert created.status_code == 201
    draft_id = created.json()["id"]
    unfrozen = create_job(ctx, draft_id)
    assert unfrozen.status_code == 409
    assert unfrozen.json()["code"] == "dataset_not_frozen"

    frozen = make_frozen_dataset(ctx)
    shared = create_job(
        ctx,
        frozen.dataset_id,
        gpu={"vram_mb": 8192, "mode": "shared"},
    )
    assert shared.status_code == 422
    assert shared.json()["code"] == "exclusive_required"

    bad_lr = create_job(
        ctx,
        frozen.dataset_id,
        config={"steps": 10, "lr": 0},
    )
    assert bad_lr.status_code == 422
    assert bad_lr.json()["code"] == "invalid_input"

    missing_base = ctx.client.post(
        BASE + "/training/jobs",
        json={"dataset_id": frozen.dataset_id, "skill_type": "style"},
        headers=headers(ctx, "trainer"),
    )
    assert missing_base.status_code == 422
    assert missing_base.json()["code"] == "invalid_input"


def test_job_sync_success_events_checkpoints_and_idempotency(ctx):
    frozen = make_frozen_dataset(ctx, with_negative=True)
    body = job_body(frozen.dataset_id)
    body["config"]["simulate"] = {"steps": 3, "checkpoint_every": 1}
    response = ctx.client.post(
        BASE + "/training/jobs",
        json=body,
        headers=headers(ctx, "trainer", "job-key-1"),
    )
    assert response.status_code == 202, response.text
    job = response.json()
    job_id = job["id"]
    assert job_id.startswith("trj_")
    assert job["status"] == "succeeded"
    assert job["progress"] == 100.0
    assert job["current_step"] == 3 and job["total_steps"] == 3
    assert job["checkpoint_count"] == 3
    assert job["model_sha256"] and len(job["model_sha256"]) == 64
    assert job["config"]["rank"] == 8 and job["config"]["num_ctx"] == 8192
    assert job["config_hash"] and len(job["config_hash"]) == 64
    assert job["manifest_hash"] == frozen.manifest_hash
    assert job["env_lock"]["cuda"] == "13.3"
    assert job["gpu"]["mode"] == "exclusive" and job["gpu"]["leased"] is False
    assert job["approval_id"] and job["approval_status"] == "pending"
    assert job["trainer_adapter"] == "fake-trainer"
    assert job["base_model"] == "MiniMax-H3-Base-FL2VA"

    fetched = ctx.client.get(
        BASE + f"/training/jobs/{job_id}", headers=auth(ctx, "reader_all")
    )
    assert fetched.status_code == 200
    assert len(fetched.json()["checkpoints"]) == 3

    checkpoints = ctx.client.get(
        BASE + f"/training/jobs/{job_id}/checkpoints", headers=auth(ctx, "reader_all")
    )
    assert checkpoints.status_code == 200
    items = checkpoints.json()
    assert [item["step"] for item in items] == [1, 2, 3]
    assert all(item["placeholder"] is True for item in items)
    assert all(item["path"].endswith(".safetensors") for item in items)
    assert all(len(item["sha256"]) == 64 for item in items)
    assert all(item["meta_path"] for item in items)

    # Core events were written in the same transaction.
    events = events_since(ctx)
    job_events = [event for event in events if event["target"] == job_id]
    kinds = [event["type"] for event in job_events]
    assert kinds[0] == "training.queued"
    assert "training.started" in kinds
    assert kinds.count("training.progress") == 3
    assert kinds.count("training.checkpoint") == 3
    assert kinds[-1] == "training.done"
    assert "training.failed" not in kinds
    assert all(event["series_id"] == "s1" for event in job_events)
    assert all(
        event["cursor"] > 0 and event["payload"]["job_id"] == job_id
        for event in job_events
    )

    # GPU exclusive lease was recorded and released (never a real GPU).
    with ctx.app.state.db.connect() as db:
        lease_rows = db.execute(
            "SELECT * FROM gpu_lease WHERE target=? ORDER BY created_at", (job_id,)
        ).fetchall()
    assert len(lease_rows) == 1
    assert lease_rows[0]["job_type"] == "training"
    assert lease_rows[0]["mode"] == "exclusive"
    assert lease_rows[0]["state"] == "released"
    assert lease_rows[0]["vram_mb"] == 80000

    # Same Idempotency-Key + same body replays the stored response.
    replay = ctx.client.post(
        BASE + "/training/jobs",
        json=body,
        headers=headers(ctx, "trainer", "job-key-1"),
    )
    assert replay.status_code == 202
    assert replay.json() == job
    with ctx.app.state.db.connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM training_job WHERE dataset_id=?", (frozen.dataset_id,)
        ).fetchone()[0] == 1

    conflict_body = dict(body)
    conflict_body["priority"] = 9
    conflict = ctx.client.post(
        BASE + "/training/jobs",
        json=conflict_body,
        headers=headers(ctx, "trainer", "job-key-1"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    listed = ctx.client.get(
        BASE + "/training/jobs?status=succeeded", headers=auth(ctx, "reader_all")
    )
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [job_id]

    outsider = ctx.client.get(
        BASE + f"/training/jobs/{job_id}", headers=auth(ctx, "outsider")
    )
    assert outsider.status_code == 403
    assert outsider.json()["code"] == "forbidden"

    invalid_status = ctx.client.get(
        BASE + "/training/jobs?status=bogus", headers=auth(ctx, "reader_all")
    )
    assert invalid_status.status_code == 422
    assert invalid_status.json()["code"] == "invalid_input"


def test_job_fake_failure_checkpoint_and_retry(ctx):
    frozen = make_frozen_dataset(ctx)
    body = job_body(frozen.dataset_id)
    body["config"]["simulate"] = {
        "steps": 3,
        "checkpoint_every": 1,
        "fail_at_step": 2,
    }
    response = ctx.client.post(
        BASE + "/training/jobs", json=body, headers=headers(ctx, "trainer")
    )
    assert response.status_code == 202, response.text
    job = response.json()
    job_id = job["id"]
    assert job["status"] == "failed"
    assert job["error_code"] == "simulated_failure"
    assert "failed at step 2" in job["error"]
    assert job["checkpoint_count"] == 1
    assert job["finished_at"]

    checkpoints = ctx.client.get(
        BASE + f"/training/jobs/{job_id}/checkpoints", headers=auth(ctx, "trainer")
    )
    assert checkpoints.status_code == 200
    assert [item["step"] for item in checkpoints.json()] == [1]

    events = [
        event
        for event in events_since(ctx)
        if event["target"] == job_id
    ]
    kinds = [event["type"] for event in events]
    assert "training.failed" in kinds
    assert "training.checkpoint" in kinds
    assert "training.done" not in kinds
    failed = next(event for event in events if event["type"] == "training.failed")
    assert failed["payload"]["error_code"] == "simulated_failure"
    assert failed["payload"]["step"] == 2

    # Retry with a clean config succeeds and emits a new queued/done cycle.
    retry = ctx.client.post(
        BASE + f"/training/jobs/{job_id}/retry",
        json={"config": {"steps": 2, "simulate": {"steps": 2}}},
        headers=headers(ctx, "trainer", "retry-1"),
    )
    assert retry.status_code == 200, retry.text
    retried = retry.json()
    assert retried["status"] == "succeeded"
    assert retried["retry_count"] == 1
    assert retried["version"] == 2
    assert retried["error"] is None
    assert retried["config"]["steps"] == 2
    assert retried["config_hash"] != job["config_hash"]
    retry_events = [
        event for event in events_since(ctx) if event["target"] == job_id
    ]
    resume = [
        event
        for event in retry_events
        if event["type"] == "training.queued" and event["payload"].get("resume")
    ]
    assert len(resume) == 1
    assert resume[0]["payload"]["from_checkpoint"].endswith("step_0001.safetensors")
    assert any(event["type"] == "training.done" for event in retry_events)

    # Retrying a succeeded job is rejected, and a stale version is rejected.
    again = ctx.client.post(
        BASE + f"/training/jobs/{job_id}/retry", headers=auth(ctx, "trainer")
    )
    assert again.status_code == 409
    assert again.json()["code"] == "invalid_state"

    # Injected failure via the adapter itself (not only config.simulate).
    ctx.adapters.trainer = FakeTrainer(fail_at_step=1)
    body2 = job_body(frozen.dataset_id)
    body2["config"]["simulate"] = {"steps": 2}
    failed2 = ctx.client.post(
        BASE + "/training/jobs", json=body2, headers=headers(ctx, "trainer")
    )
    assert failed2.status_code == 202
    assert failed2.json()["status"] == "failed"
    assert failed2.json()["error_code"] == "simulated_failure"
    ctx.adapters.trainer = FakeTrainer()


def test_job_cancel_queued_and_fake_cancel_mid_run(ctx):
    frozen = make_frozen_dataset(ctx)
    queued = create_job(ctx, frozen.dataset_id, auto_start=False)
    assert queued.status_code == 202, queued.text
    job = queued.json()
    job_id = job["id"]
    assert job["status"] == "queued"
    assert job["started_at"] is None

    stale = ctx.client.post(
        BASE + f"/training/jobs/{job_id}/cancel",
        json={"expected_version": 99},
        headers=auth(ctx, "trainer"),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"

    cancelled = ctx.client.post(
        BASE + f"/training/jobs/{job_id}/cancel",
        json={"expected_version": 1, "reason": "owner stopped run"},
        headers=headers(ctx, "trainer", "cancel-1"),
    )
    assert cancelled.status_code == 200, cancelled.text
    view = cancelled.json()
    assert view["status"] == "cancelled"
    assert view["error_code"] == "cancelled"
    assert view["version"] == 2
    assert view["finished_at"]

    replay = ctx.client.post(
        BASE + f"/training/jobs/{job_id}/cancel",
        json={"expected_version": 1, "reason": "owner stopped run"},
        headers=headers(ctx, "trainer", "cancel-1"),
    )
    assert replay.status_code == 200
    assert replay.json() == view

    twice = ctx.client.post(
        BASE + f"/training/jobs/{job_id}/cancel", headers=auth(ctx, "trainer")
    )
    assert twice.status_code == 409
    assert twice.json()["code"] == "invalid_state"

    events = [event for event in events_since(ctx) if event["target"] == job_id]
    assert any(event["type"] == "training.cancelled" for event in events)
    assert not any(event["type"] == "training.started" for event in events)

    # Fake trainer cancellation at a step marks the job cancelled.
    body = job_body(frozen.dataset_id)
    body["config"]["simulate"] = {"steps": 3, "cancel_at_step": 2}
    mid = ctx.client.post(
        BASE + "/training/jobs", json=body, headers=headers(ctx, "trainer")
    )
    assert mid.status_code == 202
    mid_job = mid.json()
    assert mid_job["status"] == "cancelled"
    assert mid_job["error_code"] == "cancelled"
    mid_events = [
        event for event in events_since(ctx) if event["target"] == mid_job["id"]
    ]
    assert any(event["type"] == "training.cancelled" for event in mid_events)
    assert not any(event["type"] == "training.done" for event in mid_events)


def test_job_approval_gate_auto_request_and_decisions(ctx):
    frozen = make_frozen_dataset(ctx)
    # Training with require_approval needs an approved request.
    blocked = create_job(ctx, frozen.dataset_id, require_approval=True)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "approval_required"

    # Pending approval was auto-created for a normal job and recorded on it.
    normal = create_job(ctx, frozen.dataset_id)
    assert normal.status_code == 202
    normal_job = normal.json()
    assert normal_job["approval_id"] and normal_job["approval_status"] == "pending"
    approvals = ctx.client.get(
        BASE + "/approvals", params={"type": "training"}, headers=auth(ctx, "reader_all")
    )
    assert approvals.status_code == 200
    auto_row = next(
        item for item in approvals.json() if item["id"] == normal_job["approval_id"]
    )
    assert auto_row["target"] == normal_job["id"]
    assert auto_row["status"] == "pending"

    # A pending request supplied explicitly blocks job creation (409).
    pending = ctx.client.post(
        BASE + "/approvals",
        json={"type": "training", "target": frozen.dataset_id, "payload": {"job": "x"}},
        headers=auth(ctx, "trainer"),
    )
    assert pending.status_code == 201
    pending_id = pending.json()["id"]
    pending_job = create_job(
        ctx,
        frozen.dataset_id,
        approval_request_id=pending_id,
        require_approval=True,
    )
    assert pending_job.status_code == 409
    assert pending_job.json()["code"] == "approval_pending"

    # Rejected approval blocks with 403.
    rejected = ctx.client.post(
        BASE + "/approvals",
        json={"type": "training", "target": frozen.dataset_id, "payload": {}},
        headers=auth(ctx, "trainer"),
    )
    rejected_id = rejected.json()["id"]
    decided = approve_approval(ctx, rejected_id, approve=False)
    assert decided.status_code == 200
    rejected_job = create_job(
        ctx, frozen.dataset_id, approval_request_id=rejected_id, require_approval=True
    )
    assert rejected_job.status_code == 403
    assert rejected_job.json()["code"] == "approval_rejected"

    # Approved request unlocks training and is echoed on the job.
    approved = ctx.client.post(
        BASE + "/approvals",
        json={"type": "training", "target": frozen.dataset_id, "payload": {}},
        headers=auth(ctx, "trainer"),
    )
    approved_id = approved.json()["id"]
    assert approve_approval(ctx, approved_id).status_code == 200
    allowed = create_job(
        ctx, frozen.dataset_id, approval_request_id=approved_id, require_approval=True
    )
    assert allowed.status_code == 202, allowed.text
    allowed_job = allowed.json()
    assert allowed_job["status"] == "succeeded"
    assert allowed_job["approval_id"] == approved_id
    assert allowed_job["approval_status"] == "approved"

    # Approving the auto-created request is visible to later gates.
    assert approve_approval(ctx, normal_job["approval_id"]).status_code == 200
    with ctx.app.state.db.connect() as db:
        row = db.execute(
            "SELECT status FROM approval_request WHERE id=?", (normal_job["approval_id"],)
        ).fetchone()
    assert row["status"] == "approved"
