"""API-level quality-grade promotion gate tests (paired A/B VLM contract)."""

from __future__ import annotations

import json
from pathlib import Path

from test_training_support import (  # noqa: F401
    BASE,
    approve_approval,
    auth,
    ctx,
    headers,
    make_succeeded_job,
)

from app.jobs.subprocess_runner import ProcessResult
from app.training import (
    CommandEvaluatorAdapter,
    EvaluatorCommandConfig,
    TrainingAdapters,
)


def proc(returncode: int = 0, *, stdout: str = "", stderr: str = "") -> ProcessResult:
    return ProcessResult(
        args=(), returncode=returncode, stdout=stdout, stderr=stderr, duration=0.01
    )


def _replace_adapters(ctx, **overrides):
    old = ctx.app.state.training_adapters
    new = TrainingAdapters(
        source_lookup=old.source_lookup,
        trainer=overrides.get("trainer", old.trainer),
        evaluator=overrides.get("evaluator", old.evaluator),
        baker=overrides.get("baker", old.baker),
        gpu_lease=overrides.get("gpu_lease", old.gpu_lease),
        thresholds=overrides.get("thresholds", old.thresholds),
    )
    ctx.app.state.training_adapters = new
    ctx.adapters = new
    return new


def _quality_output(**overrides) -> dict:
    metrics = {
        "quality_mean_score": 0.82,
        "quality_base_mean_score": 0.70,
        "quality_score_delta": 0.12,
        "quality_min_dimension_score": 0.76,
        "quality_win_rate": 0.75,
        "quality_strict_win_rate": 0.75,
        "quality_aesthetics": 0.84,
        "quality_character_consistency": 0.86,
        "quality_integrity": 0.80,
        "quality_text_watermark": 0.78,
        "quality_coherence": 0.82,
        "quality_sample_count": 4,
        "quality_paired_comparison": 1.0,
        "quality_candidate_wins": 3,
        "quality_base_wins": 1,
        "quality_ties": 0,
    }
    paired = overrides.pop("paired_comparison", True)
    sample_count = overrides.pop("sample_count", 4)
    metrics.update(overrides)
    metrics["quality_sample_count"] = sample_count
    metrics["quality_paired_comparison"] = 1.0 if paired else 0.0
    return {
        "score_grade": "quality",
        "quality_judgement": True,
        "structural_only": False,
        "vlm_judge": True,
        "paired_comparison": paired,
        "sample_count": sample_count,
        "seed": 123,
        "eval_set_hash": "quality-hash",
        "ab_blind_review_required": True,
        "ab_blind_review_completed": False,
        "self_evaluated": False,
        "metrics": metrics,
        "details": {"method": "quality_vlm_paired_ab_v1", "vlm_judge": True},
    }


def _install_evaluator(ctx, output_box: list[dict], seen: list[dict]):
    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        argv_list = list(argv)
        out_path = Path(argv_list[argv_list.index("--out-path") + 1])
        seen.append(
            {
                "argv": argv_list,
                "request": json.loads(stdin_data) if stdin_data else {},
                "env": dict(env or {}),
            }
        )
        out_path.write_text(json.dumps(output_box[0]), encoding="utf8")
        return proc()

    evaluator = CommandEvaluatorAdapter(
        config=EvaluatorCommandConfig(
            command_raw=json.dumps(
                [
                    "quality_eval.py",
                    "--request",
                    "{request_json}",
                    "--out-path",
                    "{out_path}",
                ]
            ),
            workdir="training/evals/runs",
            timeout=60.0,
            data_root=ctx.tmp_path,
            use_stdin=True,
            name="command-quality-evaluator",
            version="1.0.0",
        ),
        runner=runner,
    )
    _replace_adapters(ctx, evaluator=evaluator)
    return evaluator


def _create_skill(ctx, job):
    response = ctx.client.post(
        BASE + "/training/skills",
        json={
            "name": "Quality VLM LoRA",
            "kind": "lora",
            "base_model": "Comfy-Org/Qwen-Image-2.1",
            "semver": "1.0.0",
            "trigger_word": "quality_vlm",
            "training_job_id": job["id"],
            "license": "internal-owner-approved",
        },
        headers=headers(ctx, "trainer", "skill-quality-1"),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _sample_pairs(count: int = 4) -> list[dict]:
    return [
        {
            "id": f"pair_{index}",
            "prompt": f"ollie, prompt {index}",
            "base_image": f"samples/base_{index}.png",
            "candidate_image": f"samples/candidate_{index}.png",
        }
        for index in range(count)
    ]


def test_quality_eval_api_promotes_with_paired_vlm_grade(ctx, monkeypatch):
    for name in (
        "TELA_QUALITY_MIN_SAMPLES",
        "TELA_QUALITY_MIN_SCORE",
        "TELA_QUALITY_MIN_WIN_RATE",
        "TELA_QUALITY_MIN_DIMENSION_SCORE",
    ):
        monkeypatch.delenv(name, raising=False)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    output_box = [_quality_output()]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    pairs = _sample_pairs()
    response = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "sample_pairs": pairs,
            "samples_manifest": "quality/pairs.json",
        },
        headers=headers(ctx, "trainer", "eval-quality-1"),
    )
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["verdict"] == "pass"
    assert view["thresholds_met"] is True
    assert view["evaluation_grade"] == "quality"
    assert view["structural_only"] is False
    assert view["thresholds"]["quality_mean_score"] == 0.70
    assert view["thresholds"]["quality_win_rate"] == 0.60
    assert view["thresholds"]["quality_min_dimension_score"] == 0.60
    assert view["thresholds"]["quality_sample_count"] == 4.0
    assert view["thresholds"]["quality_paired_comparison"] == 1.0
    assert view["metrics"]["quality_mean_score"] == 0.82
    assert view["metrics"]["quality_win_rate"] == 0.75
    assert view["metrics"]["quality_character_consistency"] == 0.86
    assert view["metrics"]["quality_sample_count"] == 4
    assert view["metrics"]["quality_paired_comparison"] == 1.0
    assert view["metrics"]["paired_comparison"] is True
    assert view["metrics"]["sample_count"] == 4
    assert view["sample_count"] == 4
    assert view["metrics"]["evaluation_grade"] == "quality"
    assert view["metrics"]["quality_judgement"] is True
    for legacy_key in (
        "style_consistency",
        "character_consistency",
        "qa_pass_rate",
        "fail_recall",
    ):
        assert view["metrics"][legacy_key] == 0.0
    assert view["evaluator"]["name"] == "command-quality-evaluator"
    assert view["evaluator"]["evaluation_grade"] == "quality"
    assert view["evaluator"]["quality_judgement"] is True
    assert view["evaluator"]["vlm_judge"] is True
    assert view["evaluator"]["paired_comparison"] is True
    assert view["evaluator"]["method"] == "quality_vlm_paired_ab_v1"
    assert len(seen) == 1
    assert seen[0]["request"]["sample_pairs"] == pairs
    assert seen[0]["request"]["samples_manifest"] == "quality/pairs.json"
    assert seen[0]["request"]["eval_set"]

    refreshed = ctx.client.get(
        BASE + f"/training/skills/{skill['id']}", headers=auth(ctx, "trainer")
    ).json()
    assert refreshed["status"] == "evaluated"
    assert refreshed["last_eval"]["verdict"] == "pass"
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-quality-1"),
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["status"] == "promoted"


def test_quality_eval_below_threshold_blocks_promote_and_env_is_configurable(
    ctx, monkeypatch
):
    for name in (
        "TELA_QUALITY_MIN_SAMPLES",
        "TELA_QUALITY_MIN_SCORE",
        "TELA_QUALITY_MIN_WIN_RATE",
        "TELA_QUALITY_MIN_DIMENSION_SCORE",
    ):
        monkeypatch.delenv(name, raising=False)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    low = _quality_output(
        quality_mean_score=0.50,
        quality_min_dimension_score=0.50,
        quality_win_rate=0.50,
        quality_strict_win_rate=0.50,
        quality_aesthetics=0.50,
        quality_character_consistency=0.50,
        quality_integrity=0.50,
        quality_text_watermark=0.50,
        quality_coherence=0.50,
    )
    output_box = [low]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    failed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs()},
        headers=headers(ctx, "trainer", "eval-quality-low-1"),
    )
    assert failed.status_code == 200, failed.text
    view = failed.json()
    assert view["verdict"] == "fail"
    assert view["thresholds_met"] is False
    assert view["evaluation_grade"] == "quality"
    blocked = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-quality-low-1"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "evaluation_below_threshold"
    skill_view = ctx.client.get(
        BASE + f"/training/skills/{skill['id']}", headers=auth(ctx, "trainer")
    ).json()
    assert skill_view["status"] == "draft"

    # Lower env thresholds make the same quality scores pass.
    monkeypatch.setenv("TELA_QUALITY_MIN_SCORE", "0.45")
    monkeypatch.setenv("TELA_QUALITY_MIN_WIN_RATE", "0.45")
    monkeypatch.setenv("TELA_QUALITY_MIN_DIMENSION_SCORE", "0.45")
    passed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs()},
        headers=headers(ctx, "trainer", "eval-quality-low-2"),
    )
    assert passed.status_code == 200, passed.text
    passed_view = passed.json()
    assert passed_view["verdict"] == "pass"
    assert passed_view["thresholds_met"] is True
    assert passed_view["thresholds"]["quality_mean_score"] == 0.45
    assert passed_view["thresholds"]["quality_win_rate"] == 0.45
    assert passed_view["thresholds"]["quality_min_dimension_score"] == 0.45
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-quality-low-2"),
    )
    assert promoted.status_code == 200, promoted.text

    # adapters.thresholds quality_* overrides are honoured too.
    passed_again = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs()},
        headers=headers(ctx, "trainer", "eval-quality-low-3"),
    )
    assert passed_again.status_code == 200
    ctx.adapters.thresholds = {**ctx.adapters.thresholds, "quality_mean_score": 0.9}
    overridden = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs()},
        headers=headers(ctx, "trainer", "eval-quality-low-4"),
    )
    assert overridden.status_code == 200
    assert overridden.json()["thresholds"]["quality_mean_score"] == 0.9
    assert overridden.json()["thresholds_met"] is False
    assert overridden.json()["verdict"] == "fail"


def test_quality_eval_api_rejects_unpaired_or_too_few_samples(ctx, monkeypatch):
    for name in (
        "TELA_QUALITY_MIN_SAMPLES",
        "TELA_QUALITY_MIN_SCORE",
        "TELA_QUALITY_MIN_WIN_RATE",
        "TELA_QUALITY_MIN_DIMENSION_SCORE",
    ):
        monkeypatch.delenv(name, raising=False)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    output_box = [_quality_output(paired_comparison=False)]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    unpaired = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs()},
        headers=headers(ctx, "trainer", "eval-quality-bad-1"),
    )
    assert unpaired.status_code == 502
    assert unpaired.json()["code"] == "evaluator_invalid_output"
    assert "paired_comparison" in unpaired.json()["details"]["detail"]

    output_box[0] = _quality_output(sample_count=2)
    too_few = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs(2)},
        headers=headers(ctx, "trainer", "eval-quality-bad-2"),
    )
    assert too_few.status_code == 502
    assert too_few.json()["code"] == "evaluator_invalid_output"
    assert "at least 4" in too_few.json()["details"]["detail"]

    # Lowering the minimum sample env makes 2 pairs acceptable and records the gate.
    monkeypatch.setenv("TELA_QUALITY_MIN_SAMPLES", "2")
    accepted = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs(2)},
        headers=headers(ctx, "trainer", "eval-quality-bad-3"),
    )
    assert accepted.status_code == 200, accepted.text
    accepted_view = accepted.json()
    assert accepted_view["thresholds"]["quality_sample_count"] == 2.0
    assert accepted_view["metrics"]["quality_sample_count"] == 2
    assert accepted_view["sample_count"] == 2
    assert accepted_view["thresholds_met"] is True

    # Missing rubric dimension keys are rejected as invalid evaluator output.
    def drop_dimension():
        out = _quality_output()
        out["metrics"].pop("quality_coherence")
        return out

    output_box[0] = drop_dimension()
    missing_dim = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": _sample_pairs()},
        headers=headers(ctx, "trainer", "eval-quality-bad-4"),
    )
    assert missing_dim.status_code == 502
    assert missing_dim.json()["code"] == "evaluator_invalid_output"
    assert "quality_coherence" in missing_dim.json()["details"]["detail"]
