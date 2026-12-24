"""HTTP GPU lease acquisition/release on the shared core GpuLeaseManager."""

from __future__ import annotations

import json
import re
import time

import pytest
from test_library_support import BASE, add_token, auth, lib  # noqa: F401

from app.core.models import GpuLeaseRequest
from app.jobs.gpu import LeaseRequest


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

    lib.client.delete(f"{BASE}/gpu/leases/{light_id}", headers=auth(lib, "producer"))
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


def test_http_lease_ttl_is_per_lease_and_does_not_mutate_manager_default(lib):
    manager = lib.app.state.generation.gpu_manager
    assert manager.ttl == 60
    short = _acquire(
        lib, job_type="tts", target="ttl-short", vram_mb=4096, ttl_sec=1
    )
    assert short.status_code == 201, short.text
    short_id = short.json()["id"]
    assert short.json()["ttl_sec"] == 1
    assert manager.ttl == 60  # global default untouched
    with lib.app.state.db.connect() as db:
        row = db.execute(
            "SELECT origin, owner FROM gpu_lease WHERE id=?", (short_id,)
        ).fetchone()
    assert row["origin"] == "http" and row["owner"] == "producer"

    # A worker lease acquired after the ttl_sec=1 HTTP request still gets the
    # normal 60s TTL and its heartbeat keeps renewing with its own TTL.
    bridge = lib.app.state.generation.gpu
    worker = bridge.acquire(
        LeaseRequest(owner="worker-render", vram_mb=14336, tag="render"), ttl=60
    )
    assert worker is not None
    assert manager.ttl == 60
    assert worker.expires_at - time.time() > 30
    assert bridge.heartbeat(worker.lease_id) is True
    assert manager.ttl == 60
    bridge.release(worker.lease_id)
    lib.client.delete(f"{BASE}/gpu/leases/{short_id}", headers=auth(lib, "producer"))

    long = _acquire(
        lib, job_type="tts", target="ttl-long", vram_mb=4096, ttl_sec=3600
    )
    assert long.status_code == 201, long.text
    assert manager.ttl == 60
    assert long.json()["ttl_sec"] == 3600
    lib.client.delete(
        f"{BASE}/gpu/leases/{long.json()['id']}", headers=auth(lib, "producer")
    )


def test_gpu_lease_manager_heartbeat_uses_lease_ttl(monkeypatch):
    from app.core import gpu_lease as core_gpu_lease
    from app.core.gpu_lease import GpuLeaseManager
    from app.core.models import GpuLeaseRequest

    clock = {"now": 1000.0}
    monkeypatch.setattr(core_gpu_lease.time, "time", lambda: clock["now"])
    manager = GpuLeaseManager(ttl=60)
    grant = manager.acquire(
        GpuLeaseRequest(job_type="tts", target="x", vram_mb=1024), ttl=5
    )
    assert manager.ttl == 60
    assert grant.expires_at == pytest.approx(1005.0)
    clock["now"] = 1004.0
    renewed = manager.heartbeat(grant.lease_token)
    assert renewed.expires_at == pytest.approx(1009.0)  # own 5s ttl, not 60s
    clock["now"] = 1010.0
    with pytest.raises(Exception) as excinfo:
        manager.heartbeat(grant.lease_token)
    assert getattr(excinfo.value, "code", None) == "lease_expired"


def test_http_lease_release_ownership_and_non_http_rejected(lib):
    add_token(lib, "producer2", ["produce", "read"])
    created = _acquire(lib, target="owned-EP")
    assert created.status_code == 201, created.text
    lease_id = created.json()["id"]

    # Another producer/trainer cannot release someone else's HTTP lease.
    other = lib.client.delete(
        f"{BASE}/gpu/leases/{lease_id}", headers=auth(lib, "producer2")
    )
    assert other.status_code == 403, other.text
    assert other.json()["code"] == "gpu_lease_forbidden"
    trainer = lib.client.delete(
        f"{BASE}/gpu/leases/{lease_id}", headers=auth(lib, "trainer")
    )
    assert trainer.status_code == 403
    assert trainer.json()["code"] == "gpu_lease_forbidden"
    # Owner and admin are allowed.
    owner_release = lib.client.delete(
        f"{BASE}/gpu/leases/{lease_id}", headers=auth(lib, "producer")
    )
    assert owner_release.status_code == 200 and owner_release.json()["released"]

    second = _acquire(lib, target="admin-release")
    assert second.status_code == 201
    admin_release = lib.client.delete(
        f"{BASE}/gpu/leases/{second.json()['id']}", headers=auth(lib, "admin")
    )
    assert admin_release.status_code == 200
    assert admin_release.json()["released"] is True

    # Training rows are not releasable through the HTTP endpoint (even by admin).
    with lib.app.state.db.write() as db:
        db.execute(
            """INSERT INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,
                   state,lease_token,lease_expires_at,heartbeat_at,created_at,
                   origin,owner)
               VALUES('glease_train_row','training','job-train',80000,'exclusive',0,
                   'active','training-secret-token',?,?,datetime('now'),
                   'training','trainer')""",
            (time.time() + 600, time.time()),
        )
    for role in ("producer", "trainer", "admin"):
        denied = lib.client.delete(
            f"{BASE}/gpu/leases/glease_train_row", headers=auth(lib, role)
        )
        assert denied.status_code == 403, (role, denied.text)
        assert denied.json()["code"] == "gpu_lease_not_releasable"
    with lib.app.state.db.connect() as db:
        state = db.execute(
            "SELECT state FROM gpu_lease WHERE id='glease_train_row'"
        ).fetchone()["state"]
    assert state == "active"
    assert "training-secret-token" not in lib.client.get(
        BASE + "/gpu/leases", headers=auth(lib, "reader")
    ).text


def test_bridge_and_legacy_rows_never_expose_or_release_lease_token(lib):
    bridge = lib.app.state.generation.gpu
    manager = lib.app.state.generation.gpu_manager
    lease = bridge.acquire(
        LeaseRequest(owner="bridge-render", vram_mb=14336, tag="render"), ttl=60
    )
    assert lease is not None
    token = lease.lease_id
    with lib.app.state.db.connect() as db:
        row = db.execute(
            "SELECT * FROM gpu_lease WHERE lease_token=?", (token,)
        ).fetchone()
    public_id = row["id"]
    assert public_id != token and public_id.startswith("gl_")
    listed = lib.client.get(BASE + "/gpu/leases", headers=auth(lib, "reader"))
    assert listed.status_code == 200
    assert token not in listed.text
    item = next(entry for entry in listed.json()["leases"] if entry["id"] == public_id)
    assert item["origin"] == "internal"
    # Bridge-created leases cannot be released by any HTTP caller.
    for role in ("producer", "trainer", "admin"):
        denied = lib.client.delete(
            f"{BASE}/gpu/leases/{public_id}", headers=auth(lib, role)
        )
        assert denied.status_code == 403, (role, denied.text)
        assert denied.json()["code"] == "gpu_lease_not_releasable"
    assert token in manager.active
    bridge.release(token)
    assert token not in manager.active

    # Legacy row written by the old bridge (id == lease_token) is masked in
    # serialization and cannot be released via the HTTP endpoint.
    # secrets.token_urlsafe() can start with "-" or "_" (~3%); the HTTP route
    # rejects ids that fail the public-id regex with 404 before the legacy-row
    # 403 check, so re-acquire until the legacy id is addressable.
    for _ in range(20):
        legacy = manager.acquire(
            GpuLeaseRequest(
                job_type="render", target="legacy-render", vram_mb=14336, mode="shared"
            )
        )
        legacy_token = legacy.lease_token
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", legacy_token):
            break
        manager.release(legacy_token)
    else:
        pytest.fail("could not acquire a legacy lease id matching the public id regex")
    with lib.app.state.db.write() as db:
        db.execute(
            """INSERT INTO gpu_lease(id,job_type,target,vram_mb,mode,preemptible,
                   state,lease_token,lease_expires_at,heartbeat_at,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,datetime('now'))""",
            (
                legacy_token,
                "render",
                "legacy-render",
                14336,
                "shared",
                1,
                "active",
                legacy_token,
                legacy.expires_at,
                time.time(),
            ),
        )
    legacy_listed = lib.client.get(BASE + "/gpu/leases", headers=auth(lib, "reader"))
    assert legacy_token not in legacy_listed.text
    legacy_item = next(
        entry
        for entry in legacy_listed.json()["leases"]
        if entry["id"] != legacy_token and entry["target"] == "legacy-render"
    )
    assert legacy_item["id"].startswith("gl_")
    assert legacy_item["origin"] == "legacy"
    denied_legacy = lib.client.delete(
        f"{BASE}/gpu/leases/{legacy_token}", headers=auth(lib, "producer")
    )
    assert denied_legacy.status_code == 403
    assert legacy_token in manager.active
    manager.release(legacy_token)
    with lib.app.state.db.write() as db:
        db.execute("DELETE FROM gpu_lease WHERE id=?", (legacy_token,))


def test_producer_cannot_acquire_exclusive_or_training_lease(lib):
    exclusive = _acquire(lib, mode="exclusive", vram_mb=2048)
    assert exclusive.status_code == 403, exclusive.text
    assert exclusive.json()["code"] == "forbidden"
    training = _acquire(
        lib, job_type="training", mode="exclusive", vram_mb=2048
    )
    assert training.status_code == 403
    assert training.json()["code"] == "forbidden"
    train_tag = _acquire(lib, job_type="train", mode="shared", vram_mb=2048)
    assert train_tag.status_code == 403
    # Trainer is allowed through the route but the manager still enforces
    # exclusive for training.
    trainer_shared = _acquire(
        lib, role="trainer", job_type="training", mode="shared", vram_mb=80000
    )
    assert trainer_shared.status_code == 422
    assert trainer_shared.json()["code"] == "exclusive_required"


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
                   state,lease_token,lease_expires_at,heartbeat_at,created_at,
                   origin,owner)
               VALUES('gl_manual','ollama','chat',4000,'shared',0,'active',
                   'legacy-token',?,?,datetime('now'),'http','producer')""",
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
