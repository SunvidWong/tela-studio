"""Model registry (checkpoints/loras) and license status synchronization."""

from __future__ import annotations

import hashlib
import json

from test_library_support import (
    BASE,
    auth,
    b64,
    event_types,
    events_of,
    headers,
    lib,  # noqa: F401 (pytest fixture)
    write,
)

from app.audio.contracts import EpisodeTracks
from app.delivery.licensing import evaluate_license_gate

MODEL_BYTES = b"MODEL-WEIGHTS-H3-INT4"
LORA_BYTES = b"LORA-WEIGHTS-3DSRX"
PNG_BYTES = b"\x89PNG\r\n\x1a\nLICENSE-IMAGE"


def _checkpoint_body(root, **overrides):
    body = {
        "name": "H3 Base INT4",
        "path": str(root / "models" / "h3-base-int4.safetensors"),
        "base_model": "MiniMax-H3",
        "recommended_strength": 0.8,
        "tags": ["base", "int4"],
        "notes": "FastH3 distil checkpoint",
        "metadata": {"quant": "int4"},
    }
    body.update(overrides)
    return body


def _register(lib, endpoint, body, role="models", key=None):
    return lib.client.post(
        BASE + endpoint, json=body, headers=headers(lib, role, key)
    )


def test_register_checkpoint_lora_availability_and_listing(lib):
    root = lib.root
    write(root, "models/h3-base-int4.safetensors", MODEL_BYTES)
    created = _register(lib, "/library/checkpoints", _checkpoint_body(root))
    assert created.status_code == 201, created.text
    model = created.json()
    mid = model["id"]
    assert mid.startswith("mdl_")
    assert model["kind"] == "checkpoint"
    assert model["path"] == "models/h3-base-int4.safetensors"
    assert model["availability"] is True
    assert model["size_bytes"] == len(MODEL_BYTES)
    assert model["sha256"] == hashlib.sha256(MODEL_BYTES).hexdigest()
    assert model["license_status"] == "unverified"
    assert model["status"] == "registered"
    assert model["tags"] == ["base", "int4"]
    assert model["metadata"] == {"quant": "int4"}
    assert "library.model.registered" in event_types(lib)

    assert (
        lib.client.get(
            BASE + f"/library/checkpoints/{mid}", headers=auth(lib, "reader")
        ).json()["id"]
        == mid
    )
    assert [
        item["id"]
        for item in lib.client.get(
            BASE + "/library/checkpoints", headers=auth(lib, "reader")
        ).json()
    ] == [mid]
    assert [
        item["id"]
        for item in lib.client.get(
            BASE + "/library/models",
            params={"kind": "checkpoint"},
            headers=auth(lib, "reader"),
        ).json()
    ] == [mid]
    assert (
        lib.client.get(
            BASE + f"/library/models/{mid}", headers=auth(lib, "reader")
        ).json()["kind"]
        == "checkpoint"
    )

    # Registering a missing file succeeds but never claims availability.
    lora = _register(
        lib,
        "/library/loras",
        {
            "name": "3dsrx Style LoRA",
            "path": "models/loras/missing_3dsrx.safetensors",
            "base_model": "MiniMax-H3",
            "trigger_word": "3dsrx",
            "recommended_strength": 0.75,
            "license_status": "unverified",
            "notes": "planned download",
            "metadata": {"rank": 16},
        },
        role="trainer",
    )
    assert lora.status_code == 201, lora.text
    lora_view = lora.json()
    assert lora_view["kind"] == "lora"
    assert lora_view["availability"] is False
    assert lora_view["sha256"] is None
    assert lora_view["size_bytes"] is None
    assert lora_view["trigger_word"] == "3dsrx"
    assert lora_view["recommended_strength"] == 0.75
    assert [
        item["id"]
        for item in lib.client.get(
            BASE + "/library/loras", headers=auth(lib, "reader")
        ).json()
    ] == [lora_view["id"]]
    assert (
        lib.client.get(
            BASE + "/library/loras", params={"license_status": "verified"},
            headers=auth(lib, "reader"),
        ).json()
        == []
    )

    # Provided sha256/size are kept even when the file is absent.
    ghost = _register(
        lib,
        "/library/checkpoints",
        {
            "name": "Ghost Checkpoint",
            "path": "models/ghost.safetensors",
            "sha256": "a" * 64,
            "size_bytes": 12345,
        },
        role="producer",
    )
    assert ghost.status_code == 201, ghost.text
    assert ghost.json()["availability"] is False
    assert ghost.json()["sha256"] == "a" * 64
    assert ghost.json()["size_bytes"] == 12345

    # Same name is allowed for a different kind when the path differs.
    same_name = _register(
        lib,
        "/library/loras",
        {"name": "H3 Base INT4", "path": "models/loras/h3-base-int4-lora.safetensors"},
        role="models",
    )
    assert same_name.status_code == 201

    # Duplicate name (same kind) and duplicate path both conflict with 409.
    dup_name = _register(
        lib,
        "/library/checkpoints",
        {"name": "h3 base int4", "path": "models/other.safetensors"},
    )
    assert dup_name.status_code == 409
    assert dup_name.json()["code"] == "model_conflict"
    assert dup_name.json()["details"]["field"] == "name"
    dup_path = _register(
        lib,
        "/library/checkpoints",
        {"name": "Another Name", "path": "models/h3-base-int4.safetensors"},
    )
    assert dup_path.status_code == 409
    assert dup_path.json()["details"]["field"] == "path"


def test_model_registration_validation_and_scope(lib):
    root = lib.root
    outside = write(lib.tmp_path, "outside-model.safetensors", b"OUTSIDE")
    write(root, "secrets/model.bin", b"SECRET")
    (root / "models").mkdir(parents=True, exist_ok=True)
    link = root / "models" / "link-out.safetensors"
    try:
        link.symlink_to(outside)
        symlink_ready = True
    except OSError:  # pragma: no cover - platform without symlinks
        symlink_ready = False
    bad_paths = [
        "../outside-model.safetensors",
        str(outside),
        "//server/share/model.bin",
        "\\\\server\\share\\model.bin",
        "C:\\models\\evil.safetensors",
        "secrets/model.bin",
        "models",  # existing directory, not a file
    ]
    if symlink_ready:
        bad_paths.append("models/link-out.safetensors")
    for raw in bad_paths:
        response = _register(
            lib,
            "/library/checkpoints",
            {"name": f"Bad {raw[:10]}", "path": raw},
        )
        assert response.status_code == 422, (raw, response.text)
        assert response.json()["code"] == "invalid_path"

    for payload in (
        {"name": "Kind Mismatch", "kind": "lora", "path": "models/x.safetensors"},
        {"name": "Bad Sha", "path": "models/x.safetensors", "sha256": "xyz"},
        {"name": "Bad Strength", "path": "models/x.safetensors", "recommended_strength": 3},
        {"name": "Bad Trigger", "path": "models/x.safetensors", "trigger_word": "has space"},
        {"name": "Bad Status", "path": "models/x.safetensors", "status": "Bad Status!"},
        {"name": "Unknown", "path": "models/x.safetensors", "extra": 1},
    ):
        response = _register(lib, "/library/checkpoints", payload)
        assert response.status_code == 422, (payload, response.text)

    assert (
        lib.client.post(
            BASE + "/library/checkpoints",
            json={"name": "No Auth", "path": "models/x.safetensors"},
        ).status_code
        == 401
    )
    assert (
        _register(
            lib,
            "/library/checkpoints",
            {"name": "Reader", "path": "models/x.safetensors"},
            role="reader",
        ).status_code
        == 403
    )
    created = _register(
        lib,
        "/library/checkpoints",
        {"name": "Producer Checkpoint", "path": "models/producer.safetensors"},
        role="producer",
    )
    assert created.status_code == 201
    assert (
        lib.client.get(
            BASE + f"/library/checkpoints/{created.json()['id']}",
            headers=auth(lib, "reader"),
        ).status_code
        == 200
    )
    assert (
        lib.client.get(BASE + "/library/checkpoints", headers=auth(lib, "reader")).status_code
        == 200
    )
    assert (
        lib.client.get(BASE + "/library/checkpoints").status_code == 401
    )
    assert (
        lib.client.get(
            BASE + "/library/models", params={"kind": "bogus"},
            headers=auth(lib, "reader"),
        ).status_code
        == 422
    )
    assert (
        lib.client.get(
            BASE + "/library/models", params={"license_status": "unknown"},
            headers=auth(lib, "reader"),
        ).status_code
        == 422
    )


def test_model_patch_and_delete(lib):
    root = lib.root
    write(root, "models/lora.safetensors", LORA_BYTES)
    write(root, "models/lora_v2.safetensors", LORA_BYTES + b"-V2")
    first = _register(
        lib,
        "/library/loras",
        {"name": "Patch LoRA", "path": "models/lora.safetensors"},
    ).json()
    second = _register(
        lib,
        "/library/loras",
        {"name": "Other LoRA", "path": "models/lora_v2.safetensors"},
    ).json()
    lid = first["id"]

    patched = lib.client.patch(
        BASE + f"/library/loras/{lid}",
        json={
            "expected_version": 1,
            "recommended_strength": 0.6,
            "notes": "tuned strength",
            "tags": ["style", "3d"],
            "metadata": {"rank": 32},
            "base_model": "MiniMax-H3-Base",
            "status": "deprecated",
        },
        headers=auth(lib, "models"),
    )
    assert patched.status_code == 200, patched.text
    view = patched.json()
    assert view["version"] == 2
    assert view["recommended_strength"] == 0.6
    assert view["notes"] == "tuned strength"
    assert view["tags"] == ["style", "3d"]
    assert view["metadata"] == {"rank": 32}
    assert view["base_model"] == "MiniMax-H3-Base"
    assert view["status"] == "deprecated"
    assert events_of(lib, "library.model.updated")[0]["payload"]["changed"] == [
        "base_model",
        "metadata",
        "notes",
        "recommended_strength",
        "status",
        "tags",
    ]

    stale = lib.client.patch(
        BASE + f"/library/loras/{lid}",
        json={"expected_version": 1, "notes": "stale"},
        headers=auth(lib, "models"),
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"

    for payload in (
        {},
        {"kind": "checkpoint"},
        {"license_status": "verified"},
        {"status": None},
        {"name": None},
        {"expected_version": 0},
    ):
        bad = lib.client.patch(
            BASE + f"/library/loras/{lid}",
            json=payload,
            headers=auth(lib, "models"),
        )
        assert bad.status_code == 422, (payload, bad.text)

    # Patching the path re-checks the sandbox, availability and hash.
    repathed = lib.client.patch(
        BASE + f"/library/loras/{lid}",
        json={"path": "models/lora_v2.safetensors"},
        headers=auth(lib, "models"),
    )
    # Path is already used by ``second`` -> conflict.
    assert repathed.status_code == 409
    assert repathed.json()["code"] == "model_conflict"
    conflict = lib.client.patch(
        BASE + f"/library/loras/{lid}",
        json={"path": str(root / "models" / "lora_v2.safetensors")},
        headers=auth(lib, "models"),
    )
    assert conflict.status_code == 409
    bad_path = lib.client.patch(
        BASE + f"/library/loras/{lid}",
        json={"path": "../escape.safetensors"},
        headers=auth(lib, "models"),
    )
    assert bad_path.status_code == 422 and bad_path.json()["code"] == "invalid_path"

    # A fresh valid path recomputes availability/size/sha256 for the new file.
    moved_bytes = b"LORA-WEIGHTS-MOVED-V3"
    write(root, "models/lora_v3.safetensors", moved_bytes)
    moved = lib.client.patch(
        BASE + f"/library/loras/{lid}",
        json={"path": "models/lora_v3.safetensors"},
        headers=auth(lib, "models"),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["path"] == "models/lora_v3.safetensors"
    assert moved.json()["availability"] is True
    assert moved.json()["size_bytes"] == len(moved_bytes)
    assert moved.json()["sha256"] == hashlib.sha256(moved_bytes).hexdigest()
    assert moved.json()["version"] == 3

    wrong_kind = lib.client.patch(
        BASE + f"/library/checkpoints/{lid}",
        json={"notes": "wrong endpoint"},
        headers=auth(lib, "models"),
    )
    assert wrong_kind.status_code == 404
    assert (
        lib.client.patch(
            BASE + f"/library/loras/{lid}",
            json={"notes": "reader"},
            headers=auth(lib, "reader"),
        ).status_code
        == 403
    )

    deleted = lib.client.delete(
        BASE + f"/library/loras/{lid}", headers=auth(lib, "trainer")
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] is True
    again = lib.client.delete(
        BASE + f"/library/loras/{lid}", headers=auth(lib, "trainer")
    )
    assert again.status_code == 200 and again.json()["already_deleted"] is True
    assert (
        lib.client.get(
            BASE + f"/library/loras/{lid}", headers=auth(lib, "reader")
        ).status_code
        == 404
    )
    assert (
        lib.client.get(
            BASE + f"/library/checkpoints/{lid}", headers=auth(lib, "reader")
        ).status_code
        == 404
    )
    assert [item["id"] for item in lib.client.get(BASE + "/library/loras", headers=auth(lib, "reader")).json()] == [second["id"]]
    assert events_of(lib, "library.model.deleted")[0]["payload"]["deleted_by"] == "trainer"
    assert (
        lib.client.delete(
            BASE + f"/library/loras/{lid}", headers=auth(lib, "reader")
        ).status_code
        == 403
    )


def _upload_image(ctx, data=PNG_BYTES, filename="license_ref.png"):
    response = ctx.client.post(
        BASE + "/library/uploads",
        json={
            "filename": filename,
            "content_type": "image/png",
            "data_base64": b64(data),
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_license_on_library_asset_expected_version_and_alias(lib):
    asset = _upload_image(lib)
    aid = asset["id"]
    evidence = {"license": "CC-BY-4.0", "source_url": "https://example.test/license"}
    licensed = lib.client.post(
        BASE + f"/library/assets/{aid}/license",
        json={
            "license_status": "verified",
            "evidence": evidence,
            "notes": "owner checked the license",
            "expected_version": 1,
        },
        headers=auth(lib, "producer"),
    )
    assert licensed.status_code == 200, licensed.text
    body = licensed.json()
    assert body["license_status"] == "verified"
    assert body["evidence"] == evidence
    assert body["notes"] == "owner checked the license"
    assert body["verified_by"] == "producer"
    assert body["verified_at"]
    assert body["synced"] == ["library_asset"]
    assert body["skipped"] == []
    assert body["asset"]["license_status"] == "verified"
    assert body["asset"]["license"]["evidence"] == evidence
    assert body["asset"]["license"]["verified_by"] == "producer"
    assert body["asset"]["version"] == 2
    assert "library.license.updated" in event_types(lib)

    detail = lib.client.get(
        BASE + f"/library/assets/{aid}", headers=auth(lib, "reader")
    ).json()
    assert detail["license_status"] == "verified"
    assert detail["license"]["evidence"] == evidence
    listed = lib.client.get(
        BASE + "/library/assets",
        params={"license_status": "verified"},
        headers=auth(lib, "reader"),
    ).json()
    assert [item["id"] for item in listed] == [aid]

    audit = lib.client.get(
        BASE + "/audit/events",
        params={"type": "library.license.updated", "actor": "producer"},
        headers=auth(lib, "reader"),
    ).json()["events"]
    assert audit
    payload_text = json.dumps(audit[0]["payload"])
    assert audit[0]["payload"]["license_status"] == "verified"
    assert audit[0]["payload"]["evidence_present"] is True
    assert audit[0]["payload"]["evidence_sha256"]
    assert "CC-BY-4.0" not in payload_text

    stale = lib.client.post(
        BASE + f"/library/assets/{aid}/license",
        json={"license_status": "restricted", "expected_version": 1},
        headers=auth(lib, "producer"),
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"

    # The /api/v1/assets/{id}/license alias updates the same asset.
    alias = lib.client.post(
        BASE + f"/assets/{aid}/license",
        json={"license_status": "restricted", "notes": "only internal use"},
        headers=auth(lib, "admin"),
    )
    assert alias.status_code == 200, alias.text
    assert alias.json()["license_status"] == "restricted"
    assert alias.json()["asset"]["version"] == 3

    for payload in (
        {"license_status": "approved"},
        {"license_status": "verified", "evidence": 123},
        {"license_status": "verified", "evidence": {"blob": "x" * 17000}},
        {"license_status": "verified", "notes": "x" * 4001},
        {"license_status": "verified", "expected_version": 0},
        {"license_status": "verified", "verified_by": "spoofed"},
    ):
        bad = lib.client.post(
            BASE + f"/library/assets/{aid}/license",
            json=payload,
            headers=auth(lib, "producer"),
        )
        assert bad.status_code == 422, (payload, bad.text)

    assert (
        lib.client.post(
            BASE + f"/library/assets/{aid}/license",
            json={"license_status": "verified"},
        ).status_code
        == 401
    )
    assert (
        lib.client.post(
            BASE + f"/library/assets/{aid}/license",
            json={"license_status": "verified"},
            headers=auth(lib, "reader"),
        ).status_code
        == 403
    )
    assert (
        lib.client.post(
            BASE + f"/library/assets/{aid}/license",
            json={"license_status": "verified"},
            headers=auth(lib, "models"),
        ).status_code
        == 403
    )
    assert (
        lib.client.post(
            BASE + "/library/assets/missing/license",
            json={"license_status": "verified"},
            headers=auth(lib, "producer"),
        ).status_code
        == 404
    )

    # Deleted library assets are not licensable anymore.
    lib.client.delete(BASE + f"/library/assets/{aid}", headers=auth(lib, "producer"))
    assert (
        lib.client.post(
            BASE + f"/library/assets/{aid}/license",
            json={"license_status": "verified"},
            headers=auth(lib, "producer"),
        ).status_code
        == 404
    )


def test_license_syncs_audio_asset_and_unblocks_delivery_gate(lib):
    with lib.app.state.db.write() as db:
        db.execute(
            "INSERT INTO audio_asset(id,type,version,path,license_status,status) "
            "VALUES('m1','music',1,'library/music/m1.wav','verified','ready')"
        )
        db.execute(
            "INSERT INTO audio_asset(id,type,version,path,license_status,status) "
            "VALUES('d1','dialogue',1,'library/voices/d1.wav','unverified','ready')"
        )

    tracks = EpisodeTracks(tracks=[{"type": "dialogue", "asset_id": "d1", "version": 1}])
    with lib.app.state.db.connect() as db:
        before = evaluate_license_gate(db, tracks)
    assert before["passed"] is False
    assert [v["code"] for v in before["violations"]] == ["license_unverified"]

    response = lib.client.post(
        BASE + "/library/assets/d1/license",
        json={"license_status": "verified", "evidence": "signed license doc ref"},
        headers=auth(lib, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["license_status"] == "verified"
    assert "audio_asset" in body["synced"]
    assert "library_asset" not in body["synced"]
    assert body["asset"] is None
    assert body["model"] is None

    with lib.app.state.db.connect() as db:
        row = db.execute(
            "SELECT license_status FROM audio_asset WHERE id='d1'"
        ).fetchone()
        assert row["license_status"] == "verified"
        after = evaluate_license_gate(db, tracks)
    assert row["license_status"] == "verified"
    assert after["passed"] is True
    assert after["assets_checked"] == 1

    # delivery_artifact currently has no license_status column: report and skip safely.
    from app.delivery.migrations import ensure_schema as ensure_delivery_schema

    ensure_delivery_schema(lib.app.state.db)
    with lib.app.state.db.write() as db:
        db.execute(
            "INSERT INTO delivery_artifact(id,episode_id,kind,version,path) "
            "VALUES('art1','ep1','srt',1,'projects/s1/ep1/out/final.srt')"
        )
    artifact = lib.client.post(
        BASE + "/library/assets/art1/license",
        json={"license_status": "verified"},
        headers=auth(lib, "producer"),
    )
    assert artifact.status_code == 200, artifact.text
    assert artifact.json()["synced"] == []
    assert artifact.json()["skipped"] == [
        {"table": "delivery_artifact", "reason": "license_status_column_missing"}
    ]


def test_license_syncs_library_model(lib):
    created = _register(
        lib,
        "/library/loras",
        {"name": "License LoRA", "path": "models/loras/license-lora.safetensors"},
    ).json()
    mid = created["id"]
    response = lib.client.post(
        BASE + f"/library/assets/{mid}/license",
        json={
            "license_status": "restricted",
            "evidence": {"license": "internal-only"},
            "notes": "cannot be used for external export",
            "expected_version": 1,
        },
        headers=auth(lib, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["synced"] == ["library_model"]
    assert body["model"]["license_status"] == "restricted"
    assert body["model"]["license"]["evidence"] == {"license": "internal-only"}
    assert body["model"]["version"] == 2
    fetched = lib.client.get(
        BASE + f"/library/loras/{mid}", headers=auth(lib, "reader")
    ).json()
    assert fetched["license_status"] == "restricted"
    assert fetched["license"]["verified_by"] == "producer"

    stale = lib.client.post(
        BASE + f"/library/assets/{mid}/license",
        json={"license_status": "verified", "expected_version": 1},
        headers=auth(lib, "producer"),
    )
    assert stale.status_code == 409 and stale.json()["code"] == "stale_version"
