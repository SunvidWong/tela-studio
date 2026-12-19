"""Training skill PATCH (metadata only, trigger_word conflict check, scopes)."""

from __future__ import annotations

import json

from test_training_support import (  # noqa: F401
    BASE,
    auth,
    ctx,
    headers,
)


def skill_body(**overrides):
    body = {
        "name": "Ollie Style LoRA",
        "kind": "lora",
        "base_model": "Qwen-Image-2.1",
        "semver": "1.0.0",
        "trigger_word": "ollie_style",
        "recommended_strength": 0.75,
        "compatible_engine_versions": ["tela 0.5.20"],
        "known_failures": ["extra fingers"],
        "prohibited_uses": ["real person likeness"],
        "license": "internal-owner-approved",
    }
    body.update(overrides)
    return body


def create_skill(ctx, token: str = "trainer", key: str | None = None, **overrides):
    response = ctx.client.post(
        BASE + "/training/skills",
        json=skill_body(**overrides),
        headers=headers(ctx, token, key),
    )
    assert response.status_code == 201, response.text
    return response.json()


def patch_skill(ctx, skill_id: str, body, *, token="trainer", key=None):
    return ctx.client.patch(
        BASE + f"/training/skills/{skill_id}",
        json=body,
        headers=headers(ctx, token, key),
    )


def _event_payloads(ctx, kind: str) -> list[dict]:
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT payload_json FROM event WHERE type=? ORDER BY cursor", (kind,)
        ).fetchall()
    return [json.loads(row["payload_json"]) for row in rows]


def test_skill_patch_metadata_trigger_conflict_and_events(ctx):
    skill = create_skill(ctx)
    sid = skill["id"]
    assert skill["version"] == 1
    assert skill["tags"] == []
    assert skill["status"] == "draft"

    patched = patch_skill(
        ctx,
        sid,
        {
            "expected_version": 1,
            "recommended_strength": 0.65,
            "compatible_engine_versions": ["tela 0.5.20", "tela 0.5.21"],
            "known_failures": ["blurry hands", "warm color drift"],
            "prohibited_uses": ["real person likeness", "medical imagery"],
            "notes": "tuned after A/B review",
            "tags": ["ollie", "3d-style"],
            "license": "CC-BY-4.0",
        },
    )
    assert patched.status_code == 200, patched.text
    view = patched.json()
    assert view["version"] == 2
    assert view["status"] == "draft"
    assert view["recommended_strength"] == 0.65
    assert view["compatible_engine_versions"] == ["tela 0.5.20", "tela 0.5.21"]
    assert view["known_failures"] == ["blurry hands", "warm color drift"]
    assert view["prohibited_uses"] == ["real person likeness", "medical imagery"]
    assert view["notes"] == "tuned after A/B review"
    assert view["tags"] == ["ollie", "3d-style"]
    assert view["license"] == "CC-BY-4.0"
    assert view["model_card"]["tags"] == ["ollie", "3d-style"]
    assert view["model_card"]["recommended_strength"] == 0.65
    assert view["model_card"]["license"] == "CC-BY-4.0"
    assert _event_payloads(ctx, "skill.updated")[-1]["changed"] == [
        "compatible_engine_versions",
        "known_failures",
        "license",
        "notes",
        "prohibited_uses",
        "recommended_strength",
        "tags",
    ]
    fetched = ctx.client.get(
        BASE + f"/training/skills/{sid}", headers=auth(ctx, "reader")
    ).json()
    assert fetched["tags"] == ["ollie", "3d-style"]
    assert fetched["notes"] == "tuned after A/B review"

    stale = patch_skill(ctx, sid, {"expected_version": 1, "notes": "stale"})
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 2

    # trigger_word can be updated when free and must pass the conflict check.
    renamed = patch_skill(ctx, sid, {"trigger_word": "ollie_style_v2"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["trigger_word"] == "ollie_style_v2"
    assert renamed.json()["version"] == 3
    assert _event_payloads(ctx, "skill.updated")[-1]["trigger_word"] == "ollie_style_v2"

    other = create_skill(
        ctx, name="Pinch Style LoRA", semver="2.0.0", trigger_word="pinch_style"
    )
    conflict = patch_skill(ctx, sid, {"trigger_word": "PINCH_STYLE"})
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "trigger_word_conflict"
    assert conflict.json()["details"]["conflict"]["skill_id"] == other["id"]
    unchanged = ctx.client.get(
        BASE + f"/training/skills/{sid}", headers=auth(ctx, "reader")
    ).json()
    assert unchanged["trigger_word"] == "ollie_style_v2"
    assert unchanged["version"] == 3

    # Status/eval/promote/identity fields can never be patched.
    forbidden = (
        {"status": "promoted"},
        {"status": "draft"},
        {"kind": "baked_checkpoint"},
        {"base_model": "H3"},
        {"semver": "2.0.0"},
        {"name": "Other"},
        {"model_sha256": "a" * 64},
        {"config_hash": "a" * 64},
        {"dataset_id": "ds1"},
        {"training_job_id": "job1"},
        {"eval_id": "trev_1"},
        {"approval_id": "apr_1"},
        {"promoted_by": "someone"},
        {},
        {"trigger_word": None},
        {"license": None},
        {"tags": None},
        {"compatible_engine_versions": {"bad": "type"}},
        {"known_failures": [1, 2]},
        {"recommended_strength": 3},
        {"recommended_strength": None},
        {"trigger_word": "has space"},
        {"notes": "x" * 2001},
        {"tags": [f"tag{i}" for i in range(31)]},
        {"expected_version": 0},
    )
    for payload in forbidden:
        response = patch_skill(ctx, sid, payload)
        assert response.status_code == 422, (payload, response.text)
    current = ctx.client.get(
        BASE + f"/training/skills/{sid}", headers=auth(ctx, "reader")
    ).json()
    assert current["version"] == 3
    assert current["status"] == "draft"
    assert current["kind"] == "lora"
    assert current["base_model"] == "Qwen-Image-2.1"

    # Notes can be cleared with an explicit null; empty list fields accept [].
    cleared = patch_skill(ctx, sid, {"notes": None, "tags": []})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["notes"] is None
    assert cleared.json()["tags"] == []
    assert cleared.json()["version"] == 4

    # Promote flow cannot be bypassed: status is unchanged and promote still needs eval.
    promote = ctx.client.post(
        BASE + f"/training/skills/{sid}/promote",
        json={"expected_version": 4},
        headers=auth(ctx, "trainer"),
    )
    assert promote.status_code == 409
    assert promote.json()["code"] == "evaluation_required"
    after = ctx.client.get(
        BASE + f"/training/skills/{sid}", headers=auth(ctx, "reader")
    ).json()
    assert after["status"] == "draft"

    # Idempotency-Key replays the response and does not bump twice.
    idem = {"notes": "idempotent notes"}
    first = patch_skill(ctx, sid, idem, key="skill-patch-1")
    second = patch_skill(ctx, sid, idem, key="skill-patch-1")
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["version"] == 5
    assert second.json()["version"] == 5
    conflict_key = patch_skill(
        ctx, sid, {"notes": "different"}, key="skill-patch-1"
    )
    assert conflict_key.status_code == 409
    assert conflict_key.json()["code"] == "idempotency_conflict"


def test_skill_patch_scopes_auth_and_missing(ctx):
    skill = create_skill(ctx)
    sid = skill["id"]

    assert (
        ctx.client.patch(BASE + f"/training/skills/{sid}", json={"notes": "x"}).status_code
        == 401
    )
    for role in ("reader", "producer", "outsider"):
        denied = patch_skill(ctx, sid, {"notes": "denied"}, token=role)
        assert denied.status_code == 403, (role, denied.text)

    allowed_reader = patch_skill(ctx, sid, {"notes": "admin edit"}, token="admin")
    assert allowed_reader.status_code == 200, allowed_reader.text
    assert allowed_reader.json()["notes"] == "admin edit"
    assert allowed_reader.json()["version"] == 2

    missing = patch_skill(ctx, "skl_missing", {"notes": "ghost"})
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"

    # Validation errors surface as the unified invalid_input shape.
    invalid = patch_skill(ctx, sid, {"recommended_strength": "strong"})
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_input"
