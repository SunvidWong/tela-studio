"""External export gates (approval/no secrets), auth scopes, errors and schema helpers."""

from __future__ import annotations

import json

from test_training_support import (  # noqa: F401
    BASE,
    add_item,
    approve_approval,
    auth,
    create_dataset,
    create_job,
    ctx,
    dataset_body,
    headers,
    make_frozen_dataset,
    make_succeeded_job,
    register_approved,
    register_rejected,
)

from app.core.db import Database
from app.training import include_training_router
from app.training.migrations import SCHEMA_VERSION, apply, ensure_schema


def _skill_body(**overrides):
    body = {
        "name": "Export LoRA",
        "kind": "lora",
        "base_model": "MiniMax-H3-Base-FL2VA",
        "semver": "1.0.0",
        "trigger_word": "export_lora",
        "recommended_strength": 0.8,
        "compatible_engine_versions": ["tela 0.5.20"],
        "known_failures": [],
        "prohibited_uses": ["real person likeness"],
        "license": "internal-owner-approved",
    }
    body.update(overrides)
    return body


def _create_skill(ctx, token="trainer", **overrides):
    return ctx.client.post(
        BASE + "/training/skills",
        json=_skill_body(**overrides),
        headers=headers(ctx, token),
    )


def _eval_job(ctx, job_id: str, token: str = "trainer", **body):
    return ctx.client.post(
        BASE + f"/training/jobs/{job_id}/eval",
        json=body or None,
        headers=headers(ctx, token),
    )


def test_export_gate_and_no_secrets(ctx):
    register_approved(
        ctx,
        "render",
        "p1",
        path="projects/ollie/EP02/clips/clip01_v1.mp4",
        content="export-approved-1",
        caption="Ollie approved clip",
    )
    register_rejected(
        ctx,
        "render",
        "n1",
        path="projects/ollie/EP02/clips/clip_bad_v1.mp4",
        content="export-rejected-1",
    )
    dataset = create_dataset(
        ctx,
        name="Export Dataset",
        license="internal-owner-approved",
        consent={"allow_training": True, "signed_by": "owner"},
    )
    assert dataset.status_code == 201
    dataset_id = dataset.json()["id"]
    assert add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="p1",
        split="train",
        caption="Ollie approved clip",
    ).status_code == 201
    negative = add_item(
        ctx,
        dataset_id,
        source_type="render",
        source_id="n1",
        negative=True,
        caption="Rejected clip",
    )
    assert negative.status_code == 201
    negative_id = negative.json()["id"]
    assert ctx.client.post(
        BASE + f"/training/datasets/{dataset_id}/snapshot",
        headers=headers(ctx, "trainer"),
    ).status_code == 200

    job_response = create_job(
        ctx,
        dataset_id,
        env_lock={
            "pip_freeze": ["torch==2.9.0"],
            "api_key": "sk-supersecret-token",
            "cuda": "13.3",
        },
        config={
            "rank": 8,
            "alpha": 16,
            "steps": 4,
            "lr": 0.0001,
            "batch": 2,
            "num_ctx": 8192,
            "simulate": {"steps": 2},
        },
    )
    assert job_response.status_code == 202, job_response.text
    job = job_response.json()
    assert job["status"] == "succeeded"
    assert job["env_lock"]["api_key"] == "***redacted***"
    assert "sk-supersecret-token" not in job_response.text
    job_secret_row = ctx.client.get(
        BASE + f"/training/jobs/{job['id']}", headers=auth(ctx, "trainer")
    )
    assert "sk-supersecret-token" not in job_secret_row.text

    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    evaluation = _eval_job(ctx, job["id"])
    assert evaluation.status_code == 200, evaluation.text
    skill = _create_skill(
        ctx,
        name="Export LoRA",
        training_job_id=job["id"],
        status="evaluated",
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer"),
    )
    assert promoted.status_code == 200, promoted.text
    baked = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/bake",
        json={"quant": "int4"},
        headers=headers(ctx, "trainer", "bake-export"),
    )
    assert baked.status_code == 200, baked.text

    exported = ctx.client.get(
        BASE + f"/training/skills/{skill_id}/export", headers=auth(ctx, "trainer")
    )
    assert exported.status_code == 200, exported.text
    package = exported.json()
    assert package["export_version"] == 1
    assert package["export_id"].startswith("exp_")
    assert package["approved"] is True
    assert package["contains_secrets"] is False
    assert package["skill"]["id"] == skill_id
    assert package["skill"]["status"] == "promoted"
    assert package["dataset"]["id"] == dataset_id
    assert package["dataset"]["approved_only"] is True
    assert package["dataset"]["contains_unapproved"] is False
    assert package["dataset"]["license"] == "internal-owner-approved"
    assert package["dataset"]["consent"]["allow_training"] is True
    train_ids = {item["id"] for item in package["dataset"]["items"]}
    assert negative_id not in train_ids
    neg_items = package["dataset"]["negative_items"]
    assert [item["id"] for item in neg_items] == [negative_id]
    assert neg_items[0]["eval_only"] is True
    assert all(item["negative"] is False for item in package["dataset"]["items"])
    assert all(len(item["sha256"]) == 64 for item in package["dataset"]["items"])
    assert package["training_job"]["id"] == job["id"]
    assert package["training_job"]["env_lock"]["api_key"] == "***redacted***"
    assert any(item["kind"] == "baked_checkpoint" for item in package["artifacts"])
    assert package["approval"]["status"] == "approved"
    assert package["approval"]["id"] == job["approval_id"]
    assert package["external_gpu"]["owner_approval_required"] is True
    serialized = json.dumps(package, ensure_ascii=False)
    assert "sk-supersecret-token" not in serialized
    assert "supersecret" not in serialized

    # alias query parameter and unknown approval id.
    alias = ctx.client.get(
        BASE + f"/training/skills/{skill_id}/export",
        params={"approval_id": job["approval_id"]},
        headers=auth(ctx, "trainer"),
    )
    assert alias.status_code == 200
    missing_alias = ctx.client.get(
        BASE + f"/training/skills/{skill_id}/export",
        params={"approval_request_id": "apr_missing"},
        headers=auth(ctx, "trainer"),
    )
    assert missing_alias.status_code == 404
    assert missing_alias.json()["code"] == "not_found"
    both = ctx.client.get(
        BASE + f"/training/skills/{skill_id}/export",
        params={"approval_id": job["approval_id"], "approval_request_id": "apr_other"},
        headers=auth(ctx, "trainer"),
    )
    assert both.status_code == 422
    assert both.json()["code"] == "invalid_input"

    # Read scope cannot export.
    reader = ctx.client.get(
        BASE + f"/training/skills/{skill_id}/export", headers=auth(ctx, "reader")
    )
    assert reader.status_code == 403
    assert reader.json()["code"] == "forbidden"

    # Draft / unevaluated skill cannot export, even with train scope.
    draft = _create_skill(
        ctx,
        name="Draft Export",
        semver="1.0.0",
        trigger_word="draft_export",
        base_model="MiniMax-H3-Base-FL2VA",
    )
    assert draft.status_code == 201
    draft_export = ctx.client.get(
        BASE + f"/training/skills/{draft.json()['id']}/export",
        headers=auth(ctx, "trainer"),
    )
    assert draft_export.status_code == 409
    assert draft_export.json()["code"] == "skill_not_promoted"

    # Second promoted skill (admin bypass) has only a pending training approval:
    # export is blocked until an approved external_export request exists.
    _frozen2, job2 = make_succeeded_job(ctx)
    assert _eval_job(ctx, job2["id"]).status_code == 200
    skill2 = _create_skill(
        ctx,
        name="Gate LoRA",
        semver="1.0.0",
        trigger_word="gate_lora",
        training_job_id=job2["id"],
    )
    assert skill2.status_code == 201
    skill2_id = skill2.json()["id"]
    admin_promote = ctx.client.post(
        BASE + f"/training/skills/{skill2_id}/promote", headers=auth(ctx, "admin")
    )
    assert admin_promote.status_code == 200, admin_promote.text

    blocked = ctx.client.get(
        BASE + f"/training/skills/{skill2_id}/export", headers=auth(ctx, "trainer")
    )
    assert blocked.status_code in (409, 403)
    assert blocked.json()["code"] in ("approval_pending", "approval_required")

    pending_approval = ctx.client.post(
        BASE + "/approvals",
        json={"type": "external_export", "target": skill2_id, "payload": {}},
        headers=auth(ctx, "trainer"),
    )
    assert pending_approval.status_code == 201
    pending_id = pending_approval.json()["id"]
    still_pending = ctx.client.get(
        BASE + f"/training/skills/{skill2_id}/export",
        params={"approval_request_id": pending_id},
        headers=auth(ctx, "trainer"),
    )
    assert still_pending.status_code == 409
    assert still_pending.json()["code"] == "approval_pending"

    assert approve_approval(ctx, pending_id, approve=False).status_code == 200
    rejected_export = ctx.client.get(
        BASE + f"/training/skills/{skill2_id}/export",
        params={"approval_request_id": pending_id},
        headers=auth(ctx, "trainer"),
    )
    assert rejected_export.status_code == 403
    assert rejected_export.json()["code"] == "approval_rejected"

    export_approval = ctx.client.post(
        BASE + "/approvals",
        json={"type": "external_export", "target": skill2_id, "payload": {}},
        headers=auth(ctx, "trainer"),
    )
    export_approval_id = export_approval.json()["id"]
    assert approve_approval(ctx, export_approval_id).status_code == 200
    allowed_export = ctx.client.get(
        BASE + f"/training/skills/{skill2_id}/export",
        params={"approval_request_id": export_approval_id},
        headers=auth(ctx, "trainer"),
    )
    assert allowed_export.status_code == 200, allowed_export.text
    assert allowed_export.json()["approval"]["id"] == export_approval_id
    assert allowed_export.json()["contains_secrets"] is False


def test_export_blocks_unlicensed_or_revoked_consent_material(ctx):
    for index, (license_name, consent, expected_code) in enumerate((
        ("unlicensed", {"allow_training": True}, "license_not_exportable"),
        ("internal", {"revoked": True}, "consent_not_exportable"),
    )):
        _frozen, job = make_succeeded_job(
            ctx,
            dataset_overrides={
                "name": f"Blocked {expected_code} {index}",
                "license": license_name,
                "consent": consent,
            },
        )
        assert _eval_job(ctx, job["id"]).status_code == 200
        skill = _create_skill(
            ctx,
            name=f"Blocked Export {index}",
            semver=f"1.0.{index}",
            trigger_word=f"blocked_export_{index}",
            training_job_id=job["id"],
        )
        assert skill.status_code == 201
        skill_id = skill.json()["id"]
        assert ctx.client.post(
            BASE + f"/training/skills/{skill_id}/promote", headers=auth(ctx, "admin")
        ).status_code == 200
        approval = ctx.client.post(
            BASE + "/approvals",
            json={"type": "external_export", "target": skill_id, "payload": {}},
            headers=auth(ctx, "trainer"),
        )
        approval_id = approval.json()["id"]
        assert approve_approval(ctx, approval_id).status_code == 200
        response = ctx.client.get(
            BASE + f"/training/skills/{skill_id}/export",
            params={"approval_request_id": approval_id},
            headers=auth(ctx, "trainer"),
        )
        assert response.status_code == 409, response.text
        assert response.json()["code"] == expected_code


def test_auth_scopes_unified_errors_and_validation(ctx):
    unauth = ctx.client.get(BASE + "/training/datasets")
    assert unauth.status_code == 401
    body = unauth.json()
    assert body["code"] == "unauthorized"
    assert set(body) == {"code", "message", "details", "request_id"}
    assert "X-Request-ID" in unauth.headers

    read_create = ctx.client.post(
        BASE + "/training/datasets",
        json=dataset_body(),
        headers=auth(ctx, "reader"),
    )
    assert read_create.status_code == 403
    assert read_create.json()["code"] == "forbidden"

    producer_jobs = ctx.client.post(
        BASE + "/training/jobs",
        json={"dataset_id": "ds_x"},
        headers=auth(ctx, "producer"),
    )
    assert producer_jobs.status_code == 403

    reviewer_eval = ctx.client.post(
        BASE + "/training/jobs/trj_missing/eval", headers=auth(ctx, "reviewer")
    )
    assert reviewer_eval.status_code == 404
    assert reviewer_eval.json()["code"] == "not_found"
    assert reviewer_eval.json()["details"]["resource"] == "training_job"

    # Series-scoped trainer only sees its own series.
    s1 = create_dataset(ctx, name="Series One")
    assert s1.status_code == 201
    s2 = create_dataset(ctx, name="Series Two", series_id="s2")
    assert s2.status_code == 201
    s2_id = s2.json()["id"]
    hidden = ctx.client.get(
        BASE + f"/training/datasets/{s2_id}", headers=auth(ctx, "trainer_s1")
    )
    assert hidden.status_code == 403
    scoped_list = ctx.client.get(
        BASE + "/training/datasets", headers=auth(ctx, "trainer_s1")
    )
    assert {item["id"] for item in scoped_list.json()} == {s1.json()["id"]}

    # Missing/unknown resources -> 404 with resource detail.
    for path, resource in (
        ("/training/datasets/ds_missing", "dataset"),
        ("/training/jobs/trj_missing", "training_job"),
        ("/training/skills/skl_missing", "skill"),
    ):
        response = ctx.client.get(BASE + path, headers=auth(ctx, "trainer"))
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"
        assert response.json()["details"]["resource"] == resource

    dataset_id = s1.json()["id"]
    missing_kind = ctx.client.post(
        BASE + "/training/datasets",
        json={"name": "No kind", "series_id": "s1"},
        headers=auth(ctx, "trainer"),
    )
    assert missing_kind.status_code == 422
    assert missing_kind.json()["code"] == "invalid_input"
    extra_field = ctx.client.post(
        BASE + "/training/datasets",
        json={**dataset_body(), "unknown_field": True},
        headers=auth(ctx, "trainer"),
    )
    assert extra_field.status_code == 422
    bad_source = add_item(
        ctx, dataset_id, source_type="bogus", source_id="x"
    )
    assert bad_source.status_code == 422
    assert bad_source.json()["code"] == "invalid_input"
    bad_ctx = create_job(
        ctx, dataset_id, config={"steps": 2, "num_ctx": 100}
    )
    assert bad_ctx.status_code == 422

    blank_key = create_dataset(ctx, key="   ")
    assert blank_key.status_code == 422
    assert blank_key.json()["code"] == "invalid_key"


def test_training_migrations_idempotent_and_router_idempotent(ctx, tmp_path):
    db = Database(tmp_path / "schema.db")
    db.init()
    with db.write() as conn:
        apply(conn)
        apply(conn)
    with db.write() as conn:
        conn.execute("DELETE FROM training_schema")
    ensure_schema(db)
    with db.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {
            "dataset",
            "dataset_item",
            "training_job",
            "skill",
            "approval_request",
            "training_checkpoint",
            "training_eval",
            "skill_bake",
            "training_schema",
        } <= tables

        def columns(table):
            return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}

        assert {"kind", "manifest_hash", "manifest_json", "version", "frozen_at"} <= columns("dataset")
        assert {"source_type", "source_id", "sha256", "split", "negative", "source_review_id"} <= columns("dataset_item")
        assert {
            "trainer_adapter",
            "trainer_version",
            "config_hash",
            "gpu_lease_token",
            "approval_status",
            "model_sha256",
        } <= columns("training_job")
        assert {
            "kind",
            "trigger_word",
            "known_failures_json",
            "baked_json",
            "promoted_at",
            "version",
        } <= columns("skill")
        assert {"payload_json", "decided_at", "updated_at"} <= columns("approval_request")
        assert conn.execute("SELECT COUNT(*) FROM training_schema WHERE name=?", (SCHEMA_VERSION,)).fetchone()[0] == 1
        assert [row["name"] for row in conn.execute("SELECT name FROM migrations")] == [
            "0001_initial.sql"
        ]

    # include_training_router is idempotent and exposes the full route set.
    app = ctx.app
    before = len(app.routes)
    include_training_router(app)
    include_training_router(app)
    assert len(app.routes) == before
    paths = app.openapi()["paths"]
    expected = [
        "/api/v1/training/datasets",
        "/api/v1/training/datasets/{dataset_id}",
        "/api/v1/training/datasets/{dataset_id}/items",
        "/api/v1/training/datasets/{dataset_id}/snapshot",
        "/api/v1/training/datasets/{dataset_id}/manifest",
        "/api/v1/training/datasets/{dataset_id}/export-manifest",
        "/api/v1/training/jobs",
        "/api/v1/training/jobs/{job_id}",
        "/api/v1/training/jobs/{job_id}/cancel",
        "/api/v1/training/jobs/{job_id}/checkpoints",
        "/api/v1/training/jobs/{job_id}/eval",
        "/api/v1/training/skills",
        "/api/v1/training/skills/{skill_id}",
        "/api/v1/training/skills/{skill_id}/promote",
        "/api/v1/training/skills/{skill_id}/bake",
        "/api/v1/training/skills/{skill_id}/retire",
        "/api/v1/training/skills/{skill_id}/export",
    ]
    for path in expected:
        assert path in paths, path
    operation_ids = [
        operation["operationId"]
        for methods in paths.values()
        for operation in methods.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    assert len(operation_ids) == len(set(operation_ids))
