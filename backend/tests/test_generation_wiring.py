"""Core-contract wiring: audio policy -> engine audio mode, job store bridge."""
from __future__ import annotations

import pytest

from app.jobs.models import JobState, NotFound, VersionConflict
from app.jobs.queue import QueuePolicy
from test_generation_support import admin_env, env  # noqa: F401 (fixtures)

VIDEO = {"type": "video", "prompt": "audio fox", "seed": 31}


def test_audio_policy_maps_to_engine_audio_mode(env):
    env.fast_scheduler()
    mock = env.runtime.engines.entries["mock"].adapter
    dub_path = str(env.tmp_path / "dub.wav")

    # external_dub requires an explicit audio path
    with env.app.state.db.write() as db:
        db.execute("UPDATE series SET audio_policy='external_dub' WHERE id='a'")
    missing = env.post("writer", "/shots/s/render", json=VIDEO)
    assert missing.status_code == 422
    assert missing.json()["code"] == "audio_path_required"
    with_audio = env.post(
        "writer",
        "/shots/s/render",
        json={**VIDEO, "prompt": "dub fox", "audio_path": dub_path},
    )
    assert with_audio.status_code == 202, with_audio.text
    render = env.get("reader", f"/renders/{with_audio.json()['render_id']}").json()
    assert render["audio_mode"] == "path" and render["audio_path"] == dub_path
    assert env.run_job().state == "succeeded"
    spec = mock.specs[-1]
    assert spec.audio.value == "path" and spec.audio_path == dub_path
    sidecar = env.render_sidecar(with_audio.json()["render_id"])
    assert sidecar["audio_mode"] == "path" and sidecar["audio_present"] is True

    # native_music_off still lets tela generate native audio (no external dub)
    with env.app.state.db.write() as db:
        db.execute("UPDATE series SET audio_policy='native_music_off' WHERE id='a'")
    native = env.post("writer", "/shots/s/render", json={**VIDEO, "prompt": "native fox"})
    assert native.status_code == 202
    assert native.json()["render_version"] == 2
    assert env.get("reader", f"/renders/{native.json()['render_id']}").json()["audio_mode"] == "generate"
    assert env.run_job().state == "succeeded"
    assert env.render_sidecar(native.json()["render_id"])["audio_present"] is True

    # explicit audio=none overrides the series policy
    silent = env.post(
        "writer",
        "/shots/s/render",
        json={**VIDEO, "prompt": "silent fox", "audio": "none"},
    )
    assert silent.status_code == 202
    assert env.run_job().state == "succeeded"
    sidecar = env.render_sidecar(silent.json()["render_id"])
    assert sidecar["audio_mode"] == "none" and sidecar["audio_present"] is False

    # invalid explicit audio path request
    bad = env.post(
        "writer", "/shots/s/render", json={**VIDEO, "prompt": "x", "audio": "path"}
    )
    assert bad.status_code == 422 and bad.json()["code"] == "audio_path_required"


def test_core_job_store_bridge_protocol_and_events(env):
    env.fast_scheduler()
    store = env.runtime.store
    env.runtime.queue.policy = QueuePolicy(aging_interval=0)

    payload = {"target": "s", "series_id": "a", "engine": "mock"}
    job, created = env.runtime.queue.submit(
        payload, priority=3, idempotency_key="bridge-key-1", group_key=None
    )
    assert created is True
    again, created_again = env.runtime.queue.submit(
        payload, priority=9, idempotency_key="bridge-key-1"
    )
    assert created_again is False and again.id == job.id and again.priority == 3
    assert store.find_by_idempotency_key("bridge-key-1").id == job.id
    assert [j.id for j in store.list(JobState.QUEUED)] == [job.id]
    assert store.list(JobState.SUCCEEDED) == []

    row = env.db_rows("SELECT * FROM job WHERE id=?", (job.id,))[0]
    assert row["status"] == "queued" and row["priority"] == 3 and row["series_id"] == "a"
    assert row["target"] == "s" and row["type"] == "render"
    events = env.db_rows(
        "SELECT type, payload_json FROM event WHERE target=? ORDER BY cursor", (job.id,)
    )
    assert [e["type"] for e in events] == ["job.queued"]

    with pytest.raises(VersionConflict):
        store.compare_and_set(job.evolve(priority=4), expected_version=99)
    with pytest.raises(NotFound):
        store.get("nope")

    # drive the queue through claim -> complete and check core mirrors each step
    claimed = env.runtime.queue.claim_next("worker-x")
    assert claimed is not None and claimed.id == job.id
    running_row = env.db_rows("SELECT * FROM job WHERE id=?", (job.id,))[0]
    assert running_row["status"] == "running" and running_row["started_at"]
    assert running_row["lease_token"] == claimed.lease_token
    done = env.runtime.queue.complete(
        job.id, claimed.lease_token, {"success": True, "output_path": "/tmp/x.mp4", "frames": 294}
    )
    assert done.state is JobState.SUCCEEDED
    finished = env.db_rows("SELECT * FROM job WHERE id=?", (job.id,))[0]
    assert finished["status"] == "succeeded" and finished["finished_at"]
    assert finished["lease_token"] is None and finished["error"] is None
    events = env.db_rows(
        "SELECT type, payload_json FROM event WHERE target=? ORDER BY cursor", (job.id,)
    )
    assert [e["type"] for e in events] == ["job.queued", "job.started", "job.done"]
    assert '"frames": 294' in events[-1]["payload_json"]
