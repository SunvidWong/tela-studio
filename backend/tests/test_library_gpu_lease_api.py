"""HTTP GPU lease acquisition/release on the shared core GpuLeaseManager."""

from __future__ import annotations

import json
import time

from test_library_support import BASE, auth, lib  # noqa: F401


def _acquire(lib, role="producer", **overrides):
    body = {
        "job_type": "render",
        "target": "EP01",
        "vram_mb": 14336,
        "mode": "shared",
        "preemptible": True,
        "ttl_sec": 120,
    }
    body.update(overrides)
    return lib.client.post(
        BASE + "/gpu/leases", json=body, headers=auth(lib, role)
    )


def test_gpu_lease_acquire_release_auth_and_no_token_leak(lib):
    assert lib.client.post(
        BASE + "/gpu/leases",
        json={"job_type": "render", "target": "EP01", "vram_mb": 14336},
    ).status_code == 401
    denied = _acquire(lib, role="reader")
    assert denied.status_code == 403 and denied.json()["code"] == "forbidden"

    created = _acquire(lib)
    assert created.status_code == 201, created.text
    lease = created.json()
    lease_id = lease["id"]
    assert lease_id.startswith("gl_")
    assert lease["state"] == "active" and lease["expired"] is False
    assert lease["job_type"] == "render" and lease["target"] == "EP01"
    assert lease["vram_mb"] == 14336 and lease["mode"] == "shared"
    assert lease["preemptible"] is True and lease["ttl_sec"] == 120
    assert lease["lease_token_present"] is True
    assert "lease_token" not in lease
    assert "released" not in lease

    with lib.app.state.db.connect() as db:
        row = db.execute("SELECT * FROM gpu_lease WHERE id=?", (lease_id,)).fetchone()
    token = row["lease_token"]
    assert token and token != lease_id
    assert token not in created.text
    assert token in lib.app.state.generation.gpu_manager.active
    # The public id is what listing exposes; the token never appears in GET.
    listed = lib.client.get(BASE + "/gpu/leases", headers=auth(lib, "reader"))
    assert listed.status_code == 200
    assert token not in listed.text
    mine = [item for item in listed.json()["leases"] if item["id"] == lease_id]
    assert len(mine) == 1
    assert mine[0]["state"] == "active" and mine[0]["lease_token_present"] is True

    # Only one render lease at a time; another render/light acquisition conflict.
    conflict = _acquire(lib, target="EP02")
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "gpu_busy"

    # Light task (< 12 GB) can share with an active render.
    light = _acquire(
        lib, job_type="tts", target="voice-1", vram_mb=4096, preemptible=False
    )
    assert light.status_code == 201, light.text
    light_id = light.json()["id"]

    # Releasing needs a write scope; reader is rejected.
    assert lib.client.delete(
        f"{BASE}/gpu/leases/{lease_id}", headers=auth(lib, "reader")
    ).status_code == 403
    released = lib.client.delete(
        f"{BASE}/gpu/leases/{lease_id}", headers=auth(lib, "producer")
    )
    assert released.status_code == 200, released.text
    released_body = released.json()
    assert released_body["id"] == lease_id
    assert released_body["state"] == "released"
    assert released_body["released"] is True
    assert released_body["already_released"] is False
    assert released_body["was_active"] is True
    assert token not in released.text
    assert token not in lib.app.state.generation.gpu_manager.active

    again = lib.client.delete(
        f"{BASE}/gpu/leases/{lease_id}", headers=auth(lib, "producer")
    )
    assert again.status_code == 200
    assert again.json()["already_released"] is True
    assert again.json()["was_active"] is False

    lib.client.delete(f"{BASE}/gpu/leases/{light_id}", headers=auth(lib, "writer_only"))
    counts = lib.client.get(
        BASE + "/gpu/leases", params={"state": "released"}, headers=auth(lib, "reader")
    ).json()
    assert counts["counts"]["released"] == 2
    assert counts["active_count"] == 0

    # Audit events exist and never contain the lease token.
    with lib.app.state.db.connect() as db:
        events = db.execute(
            "SELECT type, payload_json FROM event WHERE type LIKE 'gpu.lease.%' ORDER BY cursor"
        ).fetchall()
    assert [row["type"] for row in events] == [
        "gpu.lease.acquired",
        "gpu.lease.acquired",
        "gpu.lease.released",
        "gpu.lease.released",
    ]
    assert all(token not in row["payload_json"] for row in events)


def test_gpu_lease_exclusive_training_and_conflicts(lib):
    shared = _acquire(lib, job_type="render", target="EP09", vram_mb=2048)
    assert shared.status_code == 201, shared.text
    shared_id = shared.json()["id"]

    bad_training = _acquire(lib, role="trainer", job_type="training", target="job-train-1", vram_mb=80000, mode="shared")
    assert bad_training.status_code == 422, bad_training.text
    assert bad_training.json()["code"] == "exclusive_required"
    # Keep the shared lease for the exclusive conflict check.
    assert shared_id
    lib.client.delete(f"{BASE}/gpu/leases/{shared_id}", headers=auth(lib, "producer"))

    exclusive = _acquire(
        lib,
        role="trainer",
        job_type="training",
        target="job-train-1",
        vram_mb=80000,
        mode="exclusive",
        preemptible=False,
        ttl_sec=300,
    )
    assert exclusive.status_code == 201, exclusive.text
    exclusive_doc = exclusive.json()
    assert exclusive_doc["mode"] == "exclusive" and exclusive_doc["state"] == "active"
    blocked = _acquire(lib, target="EP10", vram_mb=1024)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "gpu_busy"

    done = lib.client.delete(
        f"{BASE}/gpu/leases/{exclusive_doc['id']}", headers=auth(lib, "admin")
    )
    assert done.status_code == 200 and done.json()["state"] == "released"
    assert lib.app.state.generation.gpu_manager.active == {}


def test_gpu_lease_validation_and_release_manual_row(lib):
    base = {"job_type": "render", "target": "EP01", "vram_mb": 1024}
    for bad in (
        {**base, "bogus": True},
        {**base, "vram_mb": 0},
        {**base, "mode": "bogus"},
        {**base, "ttl_sec": 0},
        {**base, "ttl_sec": 3601},
        {**base, "job_type": "bad type!"},
        {**base, "target": ""},
    ):
        response = lib.client.post(
            BASE + "/gpu/leases", json=bad, headers=auth(lib, "producer")
        )
        assert response.status_code == 422, (bad, response.text)

    missing = lib.client.delete(
        BASE + "/gpu/leases/gl_missing", headers=auth(lib, "producer")
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "gpu_lease_not_found"
    invalid = lib.client.delete(
        BASE + "/gpu/leases/%2E%2E%2Fescape", headers=auth(lib, "producer")
    )
    assert invalid.status_code in (404, 405)

    # A legacy/manually inserted row without a manager token can still be
    # closed out via the API; expiry is computed by time as before.
    now = time.time()
    with lib.app.state.db.write() as db:
        db.execute(
            """INSERT INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,
                   state,lease_token,lease_expires_at,heartbeat_at,created_at)
               VALUES('gl_manual','ollama','chat',4000,'shared',0,'active',
                   'legacy-token',?,?,datetime('now'))""",
            (now - 5, now - 100),
        )
    before = lib.client.get(
        BASE + "/gpu/leases", params={"state": "active"}, headers=auth(lib, "reader")
    ).json()
    item = next(entry for entry in before["leases"] if entry["id"] == "gl_manual")
    assert item["expired"] is True
    closed = lib.client.delete(
        BASE + "/gpu/leases/gl_manual", headers=auth(lib, "producer")
    )
    assert closed.status_code == 200
    assert closed.json()["state"] == "released"
    assert "legacy-token" not in json.dumps(closed.json())
    assert closed.json()["was_active"] is False
