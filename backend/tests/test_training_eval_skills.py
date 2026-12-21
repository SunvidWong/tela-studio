"""Holdout evaluation, skill lifecycle, trigger_word conflicts, promote/bake/retire."""

from __future__ import annotations

from test_training_support import (  # noqa: F401
    BASE,
    approve_approval,
    auth,
    create_dataset,
    ctx,
    headers,
    make_frozen_dataset,
    make_succeeded_job,
)

from app.training import (
    DEFAULT_EVAL_SEED,
    CommandTrainerAdapter,
    FakeEvaluator,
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
        "known_failures": ["extra fingers", "busy background"],
        "prohibited_uses": ["real person likeness", "medical imagery"],
        "license": "internal-owner-approved",
    }
    body.update(overrides)
    return body


def create_skill(ctx, token: str = "trainer", key: str | None = None, **overrides):
    return ctx.client.post(
        BASE + "/training/skills",
        json=skill_body(**overrides),
        headers=headers(ctx, token, key),
    )


def evaluate_job(ctx, job_id: str, token: str = "trainer", **body):
    return ctx.client.post(
        BASE + f"/training/jobs/{job_id}/eval",
        json=body or None,
        headers=headers(ctx, token),
    )


def test_eval_metrics_fixed_seed_independent_and_validation(ctx):
    _frozen, job = make_succeeded_job(ctx)
    job_id = job["id"]
    first = evaluate_job(ctx, job_id)
    assert first.status_code == 200, first.text
    eval_1 = first.json()
    assert eval_1["id"].startswith("trev_")
    assert eval_1["job_id"] == job_id
    assert eval_1["seed"] == DEFAULT_EVAL_SEED
    assert eval_1["sample_count"] == 12
    assert len(eval_1["eval_set"]) == 12
    assert eval_1["verdict"] == "pass"
    assert eval_1["thresholds_met"] is True
    for key in (
        "style_consistency",
        "character_consistency",
        "qa_pass_rate",
        "fail_recall",
    ):
        value = eval_1["metrics"][key]
        assert isinstance(value, float) and 0.0 <= value <= 1.0
        assert value >= eval_1["thresholds"][key]
    assert eval_1["ab_blind_review"]["required"] is True
    assert eval_1["ab_blind_review"]["blind"] is True
    assert eval_1["ab_blind_review"]["completed"] is False
    assert eval_1["ab_blind_review"]["flag"] is True
    assert eval_1["metrics"]["ab_blind_review_required"] is True
    assert eval_1["metrics"]["ab_blind_review_completed"] is False
    assert eval_1["evaluator"]["independent"] is True
    assert eval_1["evaluator"]["self_evaluated"] is False
    assert eval_1["evaluator"]["name"] == "fake-independent-evaluator"
    assert eval_1["self_evaluated"] is False
    assert eval_1["metrics"]["self_evaluated"] is False
    assert eval_1["sample_path"]

    # Same holdout prompts + fixed seed => identical deterministic metrics.
    second = evaluate_job(ctx, job_id)
    assert second.status_code == 200
    eval_2 = second.json()
    assert eval_2["id"] != eval_1["id"]
    assert eval_2["metrics"] == eval_1["metrics"]
    assert eval_2["eval_set_hash"] == eval_1["eval_set_hash"]
    assert eval_2["seed"] == eval_1["seed"]

    prompts = [f"3dsrx, Ollie holdout prompt number {index}" for index in range(10)]
    custom_1 = evaluate_job(ctx, job_id, eval_set=prompts, seed=42)
    custom_2 = evaluate_job(ctx, job_id, eval_set=prompts, seed=42)
    assert custom_1.status_code == 200, custom_1.text
    assert custom_1.json()["sample_count"] == 10
    assert custom_1.json()["seed"] == 42
    assert custom_1.json()["metrics"] == custom_2.json()["metrics"]
    assert custom_1.json()["eval_set_hash"] == custom_2.json()["eval_set_hash"]
    other_seed = evaluate_job(ctx, job_id, eval_set=prompts, seed=43)
    assert other_seed.status_code == 200
    assert other_seed.json()["seed"] == 43
    assert other_seed.json()["eval_set_hash"] != custom_1.json()["eval_set_hash"]

    too_few = evaluate_job(ctx, job_id, eval_set=prompts[:9])
    assert too_few.status_code == 422
    too_many = evaluate_job(
        ctx, job_id, eval_set=prompts + [f"extra prompt {i}" for i in range(11)]
    )
    assert too_many.status_code == 422

    # Review scope may evaluate too.
    review_eval = evaluate_job(ctx, job_id, token="reviewer", seed=7)
    assert review_eval.status_code == 200, review_eval.text

    # A queued / non-succeeded job cannot be evaluated.
    frozen2 = make_frozen_dataset(ctx)
    queued = ctx.client.post(
        BASE + "/training/jobs",
        json={
            "dataset_id": frozen2.dataset_id,
            "skill_type": "style",
            "base_model": "MiniMax-H3-Base-FL2VA",
            "auto_start": False,
        },
        headers=headers(ctx, "trainer"),
    )
    assert queued.status_code == 202
    queued_eval = evaluate_job(ctx, queued.json()["id"])
    assert queued_eval.status_code == 409
    assert queued_eval.json()["code"] == "job_not_succeeded"

    # The evaluator cannot be the trainer object (no self-evaluation).
    ctx.adapters.evaluator = ctx.adapters.trainer
    self_eval = evaluate_job(ctx, job_id)
    assert self_eval.status_code == 409
    assert self_eval.json()["code"] == "self_evaluation_forbidden"
    ctx.adapters.evaluator = FakeEvaluator()


def test_eval_gate_skill_status_and_manual_promotion(ctx):
    _frozen, job = make_succeeded_job(ctx)
    job_id = job["id"]

    draft = create_skill(
        ctx,
        name="Ollie Style LoRA",
        training_job_id=job_id,
        semver="1.0.0",
        trigger_word="ollie_style",
    )
    assert draft.status_code == 201, draft.text
    skill = draft.json()
    skill_id = skill["id"]
    assert skill_id.startswith("skl_")
    assert skill["status"] == "draft"
    assert skill["last_eval"] is None
    assert skill["training_job_id"] == job_id
    assert skill["model_sha256"] == job["model_sha256"]
    assert skill["config_hash"] == job["config_hash"]
    assert skill["recommended_strength"] == 0.75
    assert skill["compatible_engine_versions"] == ["tela 0.5.20"]
    assert skill["known_failures"] == ["extra fingers", "busy background"]
    assert skill["prohibited_uses"] == ["real person likeness", "medical imagery"]
    assert skill["model_card"]["trigger_word"] == "ollie_style"
    assert skill["trigger_word_conflict"] is False

    # Promoting before any evaluation is refused.
    early = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer"),
    )
    assert early.status_code == 409
    assert early.json()["code"] == "evaluation_required"

    # Creating a skill directly as evaluated without eval is refused.
    fake_eval = create_skill(
        ctx,
        name="Unevaluated Skill",
        semver="1.0.0",
        trigger_word="unevaluated_trigger",
        base_model="Qwen-Image-2.1",
        status="evaluated",
    )
    assert fake_eval.status_code == 409
    assert fake_eval.json()["code"] == "evaluation_required"

    # Creating directly as promoted is a validation error (422).
    promoted_create = create_skill(
        ctx,
        name="Illegal Status",
        semver="1.0.0",
        trigger_word="illegal_status",
        status="promoted",
    )
    assert promoted_create.status_code == 422

    # Evaluation attaches to the skill and marks it evaluated (but NOT promoted).
    evaluated = evaluate_job(ctx, job_id, skill_id=skill_id)
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()["skill_id"] == skill_id
    refreshed = ctx.client.get(
        BASE + f"/training/skills/{skill_id}", headers=auth(ctx, "trainer")
    ).json()
    assert refreshed["status"] == "evaluated"
    assert refreshed["last_eval_id"] == evaluated.json()["id"]
    assert refreshed["last_eval"]["verdict"] == "pass"
    current_version = refreshed["version"]

    # Trainer token without approval cannot promote (auto training approval pending).
    pending = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        json={"expected_version": current_version},
        headers=headers(ctx, "trainer"),
    )
    assert pending.status_code == 409
    assert pending.json()["code"] == "approval_pending"

    # Owner approves the training request via the shared approval queue.
    approval_id = job["approval_id"]
    approved = approve_approval(ctx, approval_id)
    assert approved.status_code == 200, approved.text
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        json={"expected_version": current_version},
        headers=headers(ctx, "trainer", "promote-1"),
    )
    assert promoted.status_code == 200, promoted.text
    view = promoted.json()
    assert view["status"] == "promoted"
    assert view["promoted_by"] == "trainer"
    assert view["promoted_at"]
    assert view["approval_id"] == approval_id
    assert view["version"] == current_version + 1
    assert view["model_card"]["status"] == "promoted"
    assert view["model_card"]["eval_summary"]["verdict"] == "pass"

    events = ctx.client.get(
        BASE + "/events?since=0", headers=auth(ctx, "reader_all")
    )
    assert events.status_code == 200
    assert '"type":"skill.promoted"' in events.text.replace(" ", "")
    promoted_event = [
        chunk
        for chunk in events.text.splitlines()
        if "skill.promoted" in chunk
    ]
    assert promoted_event

    twice = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote", headers=auth(ctx, "trainer")
    )
    assert twice.status_code == 409
    assert twice.json()["code"] == "already_promoted"

    # Listing / filtering and series visibility.
    listed = ctx.client.get(
        BASE + "/training/skills",
        params={"trigger_word": "ollie_style"},
        headers=auth(ctx, "trainer"),
    )
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [skill_id]
    outsider = ctx.client.get(
        BASE + "/training/skills", headers=auth(ctx, "outsider")
    )
    assert outsider.status_code == 200
    assert outsider.json() == []

    # Retire ends availability and emits skill.retired.
    retired = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/retire",
        json={"reason": "superseded by v2"},
        headers=headers(ctx, "trainer"),
    )
    assert retired.status_code == 200, retired.text
    assert retired.json()["status"] == "retired"
    assert retired.json()["retire_reason"] == "superseded by v2"
    assert retired.json()["retired_at"]
    again = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/retire", headers=auth(ctx, "trainer")
    )
    assert again.status_code == 409
    assert again.json()["code"] == "already_retired"
    events_after = ctx.client.get(
        BASE + "/events?since=0", headers=auth(ctx, "reader_all")
    )
    assert "skill.retired" in events_after.text


def test_low_eval_blocks_promote_and_baseline_comparison(ctx):
    _frozen, job = make_succeeded_job(ctx)
    ctx.adapters.evaluator = FakeEvaluator(
        {
            "style_consistency": 0.2,
            "character_consistency": 0.3,
            "qa_pass_rate": 0.4,
            "fail_recall": 0.1,
        }
    )
    low = evaluate_job(
        ctx,
        job["id"],
        baseline_metrics={"style_consistency": 0.95},
    )
    assert low.status_code == 200, low.text
    low_view = low.json()
    assert low_view["verdict"] == "fail"
    assert low_view["thresholds_met"] is False
    assert low_view["baseline_comparison"]["style_consistency"]["beats"] is False
    assert low_view["metrics"]["style_consistency"] == 0.2

    draft = create_skill(
        ctx,
        name="Low Eval Skill",
        training_job_id=job["id"],
        semver="1.0.0",
        trigger_word="low_eval_trigger",
    )
    assert draft.status_code == 201, draft.text
    skill_id = draft.json()["id"]
    assert draft.json()["status"] == "draft"

    # Even an admin cannot skip the evaluation threshold.
    promote = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "admin"),
    )
    assert promote.status_code == 409
    assert promote.json()["code"] == "evaluation_below_threshold"

    evaluated_create = create_skill(
        ctx,
        name="Low Eval Evaluated",
        training_job_id=job["id"],
        semver="1.0.0",
        trigger_word="low_eval_trigger_2",
        status="evaluated",
    )
    assert evaluated_create.status_code == 409
    assert evaluated_create.json()["code"] == "evaluation_below_threshold"
    ctx.adapters.evaluator = FakeEvaluator()


def test_skill_semver_trigger_conflict_series_conflict_and_admin_promote(ctx):
    first = create_skill(
        ctx,
        name="Style One",
        semver="1.0.0",
        trigger_word="style_one",
        base_model="Qwen-Image-2.1",
    )
    assert first.status_code == 201, first.text
    assert first.json()["status"] == "draft"
    assert first.json()["kind"] == "lora"
    assert first.json()["base_model"] == "Qwen-Image-2.1"

    bad_semver = create_skill(
        ctx, name="Bad Semver", semver="1.0", trigger_word="bad_semver"
    )
    assert bad_semver.status_code == 422
    bad_trigger = create_skill(
        ctx, name="Bad Trigger", semver="1.0.0", trigger_word="bad trigger!"
    )
    assert bad_trigger.status_code == 422
    bad_kind = create_skill(
        ctx,
        name="Bad Kind",
        semver="1.0.0",
        trigger_word="bad_kind",
        kind="magic",
    )
    assert bad_kind.status_code == 422

    conflict = create_skill(
        ctx, name="Style Two", semver="1.0.0", trigger_word="style_one"
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "trigger_word_conflict"
    assert conflict.json()["details"]["conflict"]["type"] == "skill"

    version_conflict = create_skill(
        ctx, name="Style One", semver="1.0.0", trigger_word="style_one_v2"
    )
    assert version_conflict.status_code == 409
    assert version_conflict.json()["code"] == "skill_version_conflict"

    # A trigger word matching an existing series style_lora (e.g. 3dsrx) conflicts.
    with ctx.app.state.db.write() as db:
        db.execute("UPDATE series SET style_lora='3dsrx' WHERE id='s1'")
    series_conflict = create_skill(
        ctx, name="3D Style", semver="1.0.0", trigger_word="3dsrx"
    )
    assert series_conflict.status_code == 409
    assert series_conflict.json()["code"] == "trigger_word_conflict"
    assert series_conflict.json()["details"]["conflict"]["type"] == "series"
    with ctx.app.state.db.write() as db:
        db.execute("UPDATE series SET style_lora=NULL WHERE id='s1'")

    # New semver for the same skill name is allowed.
    v2 = create_skill(
        ctx, name="Style One", semver="1.0.1", trigger_word="style_one_v2"
    )
    assert v2.status_code == 201, v2.text

    # Admin promote path still requires a passing evaluation and no trigger conflict.
    _frozen, job = make_succeeded_job(ctx)
    evaluation = evaluate_job(ctx, job["id"])
    assert evaluation.status_code == 200
    make_skill = create_skill(
        ctx,
        name="Admin Promoted",
        semver="2.0.0",
        trigger_word="admin_promoted",
        training_job_id=job["id"],
    )
    assert make_skill.status_code == 201, make_skill.text
    skill_id = make_skill.json()["id"]

    with ctx.app.state.db.write() as db:
        db.execute("UPDATE series SET style_lora='admin_promoted' WHERE id='s1'")
    blocked = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "admin"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "trigger_word_conflict"
    with ctx.app.state.db.write() as db:
        db.execute("UPDATE series SET style_lora=NULL WHERE id='s1'")

    stale = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        json={"expected_version": 99},
        headers=headers(ctx, "admin"),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"

    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        json={"expected_version": 1},
        headers=headers(ctx, "admin"),
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["status"] == "promoted"
    assert promoted.json()["promoted_by"] == "admin"

    unknown = ctx.client.get(
        BASE + "/training/skills/skl_missing", headers=auth(ctx, "trainer")
    )
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "not_found"


def test_bake_fake_adapter_only_after_promotion(ctx):
    _frozen, job = make_succeeded_job(ctx)
    assert evaluate_job(ctx, job["id"]).status_code == 200
    skill = create_skill(
        ctx,
        name="Bake Skill",
        semver="1.0.0",
        trigger_word="bake_trigger",
        training_job_id=job["id"],
        status="evaluated",
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    assert skill.json()["status"] == "evaluated"

    not_promoted = create_skill(
        ctx, name="Not Promoted", semver="1.0.0", trigger_word="not_promoted"
    )
    assert not_promoted.status_code == 201
    rejected_bake = ctx.client.post(
        BASE + f"/training/skills/{not_promoted.json()['id']}/bake",
        headers=auth(ctx, "trainer"),
    )
    assert rejected_bake.status_code == 409
    assert rejected_bake.json()["code"] == "skill_not_promoted"

    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer"),
    )
    assert promoted.status_code == 200, promoted.text
    model_sha = promoted.json()["model_sha256"]

    body = {"quant": "int4", "base_checkpoint": "h3-int4-v1.3.safetensors"}
    baked = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/bake",
        json=body,
        headers=headers(ctx, "trainer", "bake-1"),
    )
    assert baked.status_code == 200, baked.text
    bake = baked.json()
    assert bake["id"].startswith("bake_")
    assert bake["skill_id"] == skill_id
    assert bake["kind"] == "baked_checkpoint"
    assert bake["quant"] == "int4"
    assert bake["placeholder"] is True
    assert bake["lora_sha256"] == model_sha
    assert len(bake["model_sha256"]) == 64
    assert bake["path"].startswith("models/loras/baked/")
    assert bake["checkpoint_path"] == bake["path"]
    assert bake["baked_checkpoint"] == bake["path"]
    assert bake["command"][:2] == ["tela", "quantize"]
    assert bake["command"][2:4] == ["--in", "h3-int4-v1.3.safetensors"]
    assert bake["command"][4] == "-o"
    assert bake["command"][6:8] == ["--format", "int4"]
    assert bake["command"][8] == "--lora"
    assert bake["command"][9].endswith(":1:fold")
    assert bake["metadata"]["real_model_modified"] is False

    replay = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/bake",
        json=body,
        headers=headers(ctx, "trainer", "bake-1"),
    )
    assert replay.status_code == 200
    assert replay.json() == bake
    conflict = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/bake",
        json={"quant": "nvfp4"},
        headers=headers(ctx, "trainer", "bake-1"),
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"
    invalid_quant = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/bake",
        json={"quant": "int8"},
        headers=headers(ctx, "trainer", "bake-invalid-quant"),
    )
    assert invalid_quant.status_code == 422

    fetched = ctx.client.get(
        BASE + f"/training/skills/{skill_id}", headers=auth(ctx, "trainer")
    )
    assert fetched.status_code == 200
    assert fetched.json()["baked"]["id"] == bake["id"]
    assert fetched.json()["baked"]["path"] == bake["path"]
    assert fetched.json()["version"] == promoted.json()["version"] + 1
    assert "skill.baked" in ctx.client.get(
        BASE + "/events?since=0", headers=auth(ctx, "reader_all")
    ).text


def test_command_trainer_with_fake_evaluator_cannot_promote(ctx, monkeypatch):
    monkeypatch.delenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE", raising=False)
    monkeypatch.delenv("TELA_QUALITY_ALLOW_CALLER_PAIRS", raising=False)
    _frozen, job = make_succeeded_job(ctx)
    skill = create_skill(
        ctx,
        name="Fake Evaluator Gate",
        training_job_id=job["id"],
        semver="1.0.0",
        trigger_word="fake_eval_gate",
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    ctx.adapters.trainer = CommandTrainerAdapter(
        data_root=ctx.tmp_path, command=["trainer.py"]
    )
    ctx.adapters.evaluator = FakeEvaluator()
    evaluated = evaluate_job(ctx, job["id"], skill_id=skill_id)
    assert evaluated.status_code == 200, evaluated.text
    view = evaluated.json()
    assert view["evaluation_grade"] == "fake"
    assert view["verdict"] == "fake_only"
    assert view["thresholds_met"] is False
    assert view["metrics"]["fake_only"] is True
    assert view["metrics"]["fake_promote_allowed"] is False
    assert view["evaluator"]["evaluation_grade"] == "fake"
    assert view["evaluator"]["fake_only"] is True
    skill_after = ctx.client.get(
        BASE + f"/training/skills/{skill_id}", headers=auth(ctx, "trainer")
    ).json()
    assert skill_after["status"] == "draft"
    blocked = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer", "promote-fake-1"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "evaluation_fake_only"
    # Even the legacy opt-in cannot promote fake evaluator output.
    monkeypatch.setenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE", "1")
    still_blocked = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer", "promote-fake-2"),
    )
    assert still_blocked.status_code == 409
    assert still_blocked.json()["code"] == "evaluation_fake_only"


def test_in_process_evaluator_without_grade_defaults_to_legacy(ctx, monkeypatch):
    monkeypatch.delenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE", raising=False)

    class LegacyEvaluator:
        name = "custom-legacy-evaluator"
        version = "1.0.0"

        def evaluate(self, job, request):
            return {
                "style_consistency": 0.91,
                "character_consistency": 0.90,
                "qa_pass_rate": 0.89,
                "fail_recall": 0.88,
            }

    _frozen, job = make_succeeded_job(ctx)
    skill = create_skill(
        ctx,
        name="Legacy In Process",
        training_job_id=job["id"],
        semver="1.0.0",
        trigger_word="legacy_in_process",
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    ctx.adapters.evaluator = LegacyEvaluator()
    evaluated = evaluate_job(ctx, job["id"], skill_id=skill_id)
    assert evaluated.status_code == 200, evaluated.text
    view = evaluated.json()
    assert view["evaluation_grade"] == "legacy"
    assert view["verdict"] == "legacy_only"
    assert view["thresholds_met"] is False
    assert view["metrics"]["legacy_only"] is True
    assert view["metrics"]["legacy_promote_override"] is False
    blocked = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer", "promote-legacy-inproc-1"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "evaluation_legacy_only"


def test_in_process_evaluator_quality_grade_without_quality_metrics_rejected(ctx):
    class BadQualityEvaluator:
        name = "bad-quality-evaluator"
        version = "1.0.0"

        def evaluate(self, job, request):
            return {
                "evaluation_grade": "quality",
                "quality_judgement": True,
                "style_consistency": 0.91,
                "character_consistency": 0.90,
                "qa_pass_rate": 0.89,
                "fail_recall": 0.88,
            }

    _frozen, job = make_succeeded_job(ctx)
    ctx.adapters.evaluator = BadQualityEvaluator()
    evaluated = evaluate_job(ctx, job["id"])
    assert evaluated.status_code == 502
    assert evaluated.json()["code"] == "evaluator_invalid_output"
    assert "quality_*" in evaluated.json()["details"]["detail"]
