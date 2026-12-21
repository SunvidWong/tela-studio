"""API-level quality-grade promotion gate tests (paired A/B VLM contract)."""

from __future__ import annotations

import hashlib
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
from app.training.quality import quality_thresholds

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"gate-png-payload"

ENV_KEYS = (
    "TELA_QUALITY_MIN_SAMPLES",
    "TELA_QUALITY_MIN_SCORE",
    "TELA_QUALITY_MIN_WIN_RATE",
    "TELA_QUALITY_MIN_DIMENSION_SCORE",
    "TELA_QUALITY_MIN_SCORE_DELTA",
    "TELA_QUALITY_MIN_ORDER_CONSISTENCY",
    "TELA_QUALITY_ALLOW_CALLER_PAIRS",
    "TELA_QUALITY_ALLOW_SINGLE_ORDER",
    "TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE",
)


def proc(returncode: int = 0, *, stdout: str = "", stderr: str = "") -> ProcessResult:
    return ProcessResult(
        args=(), returncode=returncode, stdout=stdout, stderr=stderr, duration=0.01
    )


def _clear_quality_env(monkeypatch):
    for name in ENV_KEYS:
        monkeypatch.delenv(name, raising=False)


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


def _quality_output(
    *,
    sample_count: int = 4,
    paired: bool = True,
    quality_judgement: bool = True,
    sample_provenance: str = "job_artifacts",
    provenance_bound: float = 1.0,
    manifest_sha256: str | None = None,
    image_sha256s: list[dict] | None = None,
    candidate_wins: int | None = None,
    base_wins: int | None = None,
    ties: int = 0,
    mean_score: float = 0.82,
    base_mean: float = 0.70,
    min_dimension: float = 0.78,
    dims: dict | None = None,
    order_consistency: float = 1.0,
    bidirectional: float = 1.0,
    metrics_overrides: dict | None = None,
    score_grade: str = "quality",
) -> dict:
    if candidate_wins is None:
        candidate_wins = 3 if sample_count == 4 else sample_count
    if base_wins is None:
        base_wins = sample_count - candidate_wins - ties
    win_rate = round((candidate_wins + 0.5 * ties) / sample_count, 4)
    strict_win_rate = round(candidate_wins / sample_count, 4)
    dim_values = dims or {
        "aesthetics": 0.80,
        "character_consistency": 0.86,
        "integrity": 0.84,
        "text_watermark": 0.78,
        "coherence": 0.82,
    }
    inconsistent_pairs = round((1.0 - order_consistency) * sample_count)
    metrics = {
        "quality_mean_score": mean_score,
        "quality_base_mean_score": base_mean,
        "quality_score_delta": round(mean_score - base_mean, 4),
        "quality_min_dimension_score": min_dimension,
        "quality_win_rate": win_rate,
        "quality_strict_win_rate": strict_win_rate,
        **{f"quality_{key}": value for key, value in dim_values.items()},
        "quality_order_consistency": order_consistency,
        "quality_provenance_bound": provenance_bound,
        "quality_bidirectional": bidirectional,
        "quality_sample_count": sample_count,
        "quality_paired_comparison": 1.0 if paired else 0.0,
        "quality_candidate_wins": candidate_wins,
        "quality_base_wins": base_wins,
        "quality_ties": ties,
        "quality_unique_image_count": 2 * sample_count,
        "quality_inconsistent_pairs": inconsistent_pairs,
    }
    if metrics_overrides:
        metrics.update(metrics_overrides)
    return {
        "score_grade": score_grade,
        "quality_judgement": quality_judgement,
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
        "quality_provenance": {
            "sample_provenance": sample_provenance,
            "samples_manifest_sha256": manifest_sha256,
            "image_sha256s": image_sha256s or [],
        },
        "details": {"method": "quality_vlm_paired_ab_v1", "vlm_judge": True},
    }


def _server_manifest(
    ctx,
    job_id: str,
    artifact_sha256: str,
    count: int = 4,
) -> dict:
    canonical = (
        ctx.tmp_path
        / "training"
        / "jobs"
        / job_id
        / "quality_samples"
    )
    canonical.mkdir(parents=True, exist_ok=True)
    samples = []
    image_shas = []
    for index in range(count):
        base = canonical / f"base_{index}.png"
        candidate = canonical / f"candidate_{index}.png"
        base.write_bytes(PNG_BYTES + f"base-{index}".encode())
        candidate.write_bytes(PNG_BYTES + f"cand-{index}".encode())
        base_sha = hashlib.sha256(base.read_bytes()).hexdigest()
        candidate_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
        sample_id = f"pair_{index}"
        samples.append(
            {
                "id": sample_id,
                "prompt": f"Ollie server prompt {index}",
                "base_image": str(base.relative_to(ctx.tmp_path)),
                "candidate_image": str(candidate.relative_to(ctx.tmp_path)),
                "base_sha256": base_sha,
                "candidate_sha256": candidate_sha,
            }
        )
        image_shas.append(
            {
                "id": sample_id,
                "base_image_sha256": base_sha,
                "candidate_image_sha256": candidate_sha,
            }
        )
    document = {
        "source": "server_sampled",
        "job_id": job_id,
        "artifact_sha256": artifact_sha256,
        "sampler": "test-sampler",
        "samples": samples,
    }
    manifest_bytes = (
        json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf8")
    manifest_path = canonical / "manifest.json"
    manifest_path.write_bytes(manifest_bytes)
    return {
        "manifest_rel": manifest_path.relative_to(ctx.tmp_path).as_posix(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "samples": samples,
        "image_sha256s": image_shas,
    }


def _caller_pairs(ctx, count: int = 4) -> tuple[list[dict], list[dict]]:
    pairs = []
    image_shas = []
    for index in range(count):
        base = ctx.tmp_path / "samples" / f"base_{index}.png"
        candidate = ctx.tmp_path / "samples" / f"candidate_{index}.png"
        base.parent.mkdir(parents=True, exist_ok=True)
        base.write_bytes(PNG_BYTES + f"caller-base-{index}".encode())
        candidate.write_bytes(PNG_BYTES + f"caller-cand-{index}".encode())
        sample_id = f"caller_{index}"
        pairs.append(
            {
                "id": sample_id,
                "prompt": f"ollie caller prompt {index}",
                "base_image": f"samples/base_{index}.png",
                "candidate_image": f"samples/candidate_{index}.png",
            }
        )
        image_shas.append(
            {
                "id": sample_id,
                "base_image_sha256": hashlib.sha256(base.read_bytes()).hexdigest(),
                "candidate_image_sha256": hashlib.sha256(
                    candidate.read_bytes()
                ).hexdigest(),
            }
        )
    return pairs, image_shas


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


def test_quality_eval_api_promotes_with_job_bound_paired_vlm_grade(ctx, monkeypatch):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    server = _server_manifest(ctx, job["id"], job["model_sha256"])
    output_box = [
        _quality_output(
            manifest_sha256=server["manifest_sha256"],
            image_sha256s=server["image_sha256s"],
        )
    ]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    response = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "samples_manifest": server["manifest_rel"],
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
    assert view["thresholds"]["quality_score_delta"] == 0.0
    assert view["thresholds"]["quality_order_consistency"] == 0.50
    assert view["thresholds"]["quality_sample_count"] == 4.0
    assert view["thresholds"]["quality_paired_comparison"] == 1.0
    assert view["thresholds"]["quality_provenance_bound"] == 1.0
    assert view["metrics"]["quality_mean_score"] == 0.82
    assert view["metrics"]["quality_win_rate"] == 0.75
    assert view["metrics"]["quality_character_consistency"] == 0.86
    assert view["metrics"]["quality_sample_count"] == 4
    assert view["metrics"]["quality_paired_comparison"] == 1.0
    assert view["metrics"]["quality_provenance_bound"] == 1.0
    assert view["metrics"]["quality_bidirectional"] == 1.0
    assert view["metrics"]["quality_order_consistency"] == 1.0
    assert view["metrics"]["quality_sample_provenance"] == "job_artifacts"
    assert (
        view["metrics"]["quality_samples_manifest_sha256"]
        == server["manifest_sha256"]
    )
    assert view["metrics"]["quality_image_sha256s"] == server["image_sha256s"]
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
    assert view["evaluator"]["sample_provenance"] == "job_artifacts"
    assert len(seen) == 1
    assert seen[0]["request"]["samples_manifest"] == server["manifest_rel"]
    assert seen[0]["request"]["sample_pairs"] == []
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


def test_quality_eval_caller_supplied_blocked_by_default_and_allowed_by_env(
    ctx, monkeypatch
):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    pairs, image_shas = _caller_pairs(ctx)
    output_box = [
        _quality_output(
            sample_provenance="caller_supplied",
            provenance_bound=0.0,
            manifest_sha256=None,
            image_sha256s=image_shas,
        )
    ]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    blocked = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": pairs},
        headers=headers(ctx, "trainer", "eval-caller-1"),
    )
    assert blocked.status_code == 200, blocked.text
    view = blocked.json()
    assert view["evaluation_grade"] == "quality"
    assert view["verdict"] == "fail"
    assert view["thresholds_met"] is False
    assert view["thresholds"]["quality_provenance_bound"] == 1.0
    assert view["metrics"]["quality_provenance_bound"] == 0.0
    assert view["metrics"]["quality_sample_provenance"] == "caller_supplied"
    assert view["metrics"]["quality_samples_manifest_sha256"] is None
    assert view["metrics"]["quality_image_sha256s"] == image_shas
    skill_after = ctx.client.get(
        BASE + f"/training/skills/{skill['id']}", headers=auth(ctx, "trainer")
    ).json()
    assert skill_after["status"] == "draft"
    promote_blocked = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-caller-1"),
    )
    assert promote_blocked.status_code == 409
    assert promote_blocked.json()["code"] == "evaluation_below_threshold"

    monkeypatch.setenv("TELA_QUALITY_ALLOW_CALLER_PAIRS", "1")
    allowed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "sample_pairs": pairs},
        headers=headers(ctx, "trainer", "eval-caller-2"),
    )
    assert allowed.status_code == 200, allowed.text
    allowed_view = allowed.json()
    assert allowed_view["thresholds"]["quality_provenance_bound"] == 0.0
    assert allowed_view["verdict"] == "pass"
    assert allowed_view["thresholds_met"] is True
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-caller-2"),
    )
    assert promoted.status_code == 200, promoted.text


def test_quality_eval_baseline_quality_metrics_are_enforced(ctx, monkeypatch):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    server = _server_manifest(ctx, job["id"], job["model_sha256"])
    output_box = [
        _quality_output(
            manifest_sha256=server["manifest_sha256"],
            image_sha256s=server["image_sha256s"],
        )
    ]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)
    response = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "samples_manifest": server["manifest_rel"],
            "baseline_metrics": {
                "quality_mean_score": 0.90,
                "quality_win_rate": 0.80,
            },
        },
        headers=headers(ctx, "trainer", "eval-quality-baseline-1"),
    )
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["verdict"] == "fail"
    assert view["thresholds_met"] is False
    comparison = view["baseline_comparison"]
    assert comparison["quality_mean_score"]["beats"] is False
    assert comparison["quality_win_rate"]["beats"] is False
    skill_after = ctx.client.get(
        BASE + f"/training/skills/{skill['id']}", headers=auth(ctx, "trainer")
    ).json()
    assert skill_after["status"] == "draft"
    blocked = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-quality-baseline-1"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "evaluation_below_threshold"


def test_quality_eval_below_threshold_blocks_promote_and_env_is_configurable(
    ctx, monkeypatch
):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    server = _server_manifest(ctx, job["id"], job["model_sha256"])
    low = _quality_output(
        candidate_wins=2,
        base_wins=2,
        ties=0,
        mean_score=0.50,
        base_mean=0.50,
        min_dimension=0.50,
        dims={
            "aesthetics": 0.50,
            "character_consistency": 0.50,
            "integrity": 0.50,
            "text_watermark": 0.50,
            "coherence": 0.50,
        },
        order_consistency=0.75,
        manifest_sha256=server["manifest_sha256"],
        image_sha256s=server["image_sha256s"],
    )
    output_box = [low]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    failed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "samples_manifest": server["manifest_rel"]},
        headers=headers(ctx, "trainer", "eval-quality-low-1"),
    )
    assert failed.status_code == 200, failed.text
    view = failed.json()
    assert view["verdict"] == "fail"
    assert view["thresholds_met"] is False
    assert view["evaluation_grade"] == "quality"
    assert view["metrics"]["quality_order_consistency"] == 0.75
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

    monkeypatch.setenv("TELA_QUALITY_MIN_SCORE", "0.45")
    monkeypatch.setenv("TELA_QUALITY_MIN_WIN_RATE", "0.45")
    monkeypatch.setenv("TELA_QUALITY_MIN_DIMENSION_SCORE", "0.45")
    passed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "samples_manifest": server["manifest_rel"]},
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


def test_quality_threshold_overrides_cannot_loosen_fixed_gates(ctx, monkeypatch):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    server = _server_manifest(ctx, job["id"], job["model_sha256"])
    ctx.adapters.thresholds = {
        "quality_paired_comparison": 0.0,
        "quality_provenance_bound": 0.0,
        "quality_sample_count": 0.0,
        "quality_mean_score": 0.1,
        "quality_win_rate": 0.1,
        "quality_min_dimension_score": 0.1,
        "quality_score_delta": -0.1,
        "quality_order_consistency": 0.0,
        "quality_bidirectional": 0.0,
    }
    thresholds = quality_thresholds(ctx.adapters, env={})
    assert thresholds["quality_paired_comparison"] == 1.0
    assert thresholds["quality_provenance_bound"] == 1.0
    assert thresholds["quality_bidirectional"] == 1.0
    assert thresholds["quality_sample_count"] == 4.0
    assert thresholds["quality_mean_score"] == 0.1
    assert thresholds["quality_win_rate"] == 0.1
    assert thresholds["quality_min_dimension_score"] == 0.1
    assert thresholds["quality_score_delta"] == -0.1
    assert thresholds["quality_order_consistency"] == 0.0
    # Explicit caller-pair opt-in lowers only the provenance threshold.
    assert (
        quality_thresholds(
            ctx.adapters, env={"TELA_QUALITY_ALLOW_CALLER_PAIRS": "1"}
        )["quality_provenance_bound"]
        == 0.0
    )
    assert (
        quality_thresholds(
            ctx.adapters, env={"TELA_QUALITY_ALLOW_CALLER_PAIRS": "1"}
        )["quality_paired_comparison"]
        == 1.0
    )
    assert (
        quality_thresholds(
            ctx.adapters, env={"TELA_QUALITY_ALLOW_SINGLE_ORDER": "1"}
        )["quality_bidirectional"]
        == 0.0
    )

    output_box = [
        _quality_output(
            candidate_wins=2,
            base_wins=2,
            ties=0,
            mean_score=0.50,
            base_mean=0.50,
            min_dimension=0.50,
            dims={
                "aesthetics": 0.50,
                "character_consistency": 0.50,
                "integrity": 0.50,
                "text_watermark": 0.50,
                "coherence": 0.50,
            },
            order_consistency=0.75,
            manifest_sha256=server["manifest_sha256"],
            image_sha256s=server["image_sha256s"],
        )
    ]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)
    evaluated = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "samples_manifest": server["manifest_rel"]},
        headers=headers(ctx, "trainer", "eval-override-1"),
    )
    assert evaluated.status_code == 200, evaluated.text
    view = evaluated.json()
    assert view["thresholds"]["quality_paired_comparison"] == 1.0
    assert view["thresholds"]["quality_provenance_bound"] == 1.0
    assert view["thresholds"]["quality_sample_count"] == 4.0
    assert view["thresholds"]["quality_bidirectional"] == 1.0
    assert view["verdict"] == "pass"

    ctx.adapters.thresholds = {
        **ctx.adapters.thresholds,
        "quality_mean_score": 1.5,
    }
    invalid_override = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "samples_manifest": server["manifest_rel"]},
        headers=headers(ctx, "trainer", "eval-override-2"),
    )
    assert invalid_override.status_code == 500
    assert invalid_override.json()["code"] == "quality_config_invalid"


def test_quality_eval_single_order_requires_explicit_opt_in(ctx, monkeypatch):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    server = _server_manifest(ctx, job["id"], job["model_sha256"])
    output_box = [
        _quality_output(
            bidirectional=0.0,
            order_consistency=1.0,
            manifest_sha256=server["manifest_sha256"],
            image_sha256s=server["image_sha256s"],
        )
    ]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)
    blocked = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "samples_manifest": server["manifest_rel"]},
        headers=headers(ctx, "trainer", "eval-single-order-1"),
    )
    assert blocked.status_code == 200, blocked.text
    view = blocked.json()
    assert view["thresholds"]["quality_bidirectional"] == 1.0
    assert view["metrics"]["quality_bidirectional"] == 0.0
    assert view["verdict"] == "fail"
    assert view["thresholds_met"] is False
    skill_after = ctx.client.get(
        BASE + f"/training/skills/{skill['id']}", headers=auth(ctx, "trainer")
    ).json()
    assert skill_after["status"] == "draft"
    promote_blocked = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-single-order-1"),
    )
    assert promote_blocked.status_code == 409
    assert promote_blocked.json()["code"] == "evaluation_below_threshold"

    monkeypatch.setenv("TELA_QUALITY_ALLOW_SINGLE_ORDER", "1")
    allowed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"], "samples_manifest": server["manifest_rel"]},
        headers=headers(ctx, "trainer", "eval-single-order-2"),
    )
    assert allowed.status_code == 200, allowed.text
    allowed_view = allowed.json()
    assert allowed_view["thresholds"]["quality_bidirectional"] == 0.0
    assert allowed_view["verdict"] == "pass"
    assert allowed_view["thresholds_met"] is True
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-single-order-2"),
    )
    assert promoted.status_code == 200, promoted.text


def test_quality_eval_api_rejects_unpaired_too_few_and_bad_provenance(
    ctx, monkeypatch
):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    server = _server_manifest(ctx, job["id"], job["model_sha256"], count=4)
    output_box = [
        _quality_output(
            paired=False,
            manifest_sha256=server["manifest_sha256"],
            image_sha256s=server["image_sha256s"],
        )
    ]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    unpaired = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "samples_manifest": server["manifest_rel"],
        },
        headers=headers(ctx, "trainer", "eval-quality-bad-1"),
    )
    assert unpaired.status_code == 502
    assert unpaired.json()["code"] == "evaluator_invalid_output"
    assert "paired_comparison" in unpaired.json()["details"]["detail"]

    server2 = _server_manifest(ctx, job["id"], job["model_sha256"], count=2)
    output_box[0] = _quality_output(
        sample_count=2,
        candidate_wins=2,
        base_wins=0,
        ties=0,
        manifest_sha256=server2["manifest_sha256"],
        image_sha256s=server2["image_sha256s"],
    )
    too_few = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "samples_manifest": server2["manifest_rel"],
        },
        headers=headers(ctx, "trainer", "eval-quality-bad-2"),
    )
    assert too_few.status_code == 502
    assert too_few.json()["code"] == "evaluator_invalid_output"
    assert "at least 4" in too_few.json()["details"]["detail"]

    monkeypatch.setenv("TELA_QUALITY_MIN_SAMPLES", "2")
    accepted = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "samples_manifest": server2["manifest_rel"],
        },
        headers=headers(ctx, "trainer", "eval-quality-bad-3"),
    )
    assert accepted.status_code == 200, accepted.text
    accepted_view = accepted.json()
    assert accepted_view["thresholds"]["quality_sample_count"] == 2.0
    assert accepted_view["metrics"]["quality_sample_count"] == 2
    assert accepted_view["sample_count"] == 2
    assert accepted_view["thresholds_met"] is True

    def drop_dimension():
        out = _quality_output(
            sample_count=2,
            candidate_wins=2,
            base_wins=0,
            ties=0,
            manifest_sha256=server2["manifest_sha256"],
            image_sha256s=server2["image_sha256s"],
        )
        out["metrics"].pop("quality_coherence")
        return out

    output_box[0] = drop_dimension()
    missing_dim = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "samples_manifest": server2["manifest_rel"],
        },
        headers=headers(ctx, "trainer", "eval-quality-bad-4"),
    )
    assert missing_dim.status_code == 502
    assert missing_dim.json()["code"] == "evaluator_invalid_output"
    assert "quality_coherence" in missing_dim.json()["details"]["detail"]

    monkeypatch.delenv("TELA_QUALITY_MIN_SAMPLES")
    server4 = _server_manifest(ctx, job["id"], job["model_sha256"], count=4)
    output_box[0] = _quality_output(
        sample_provenance="caller_supplied",
        provenance_bound=0.0,
        manifest_sha256=None,
        image_sha256s=server4["image_sha256s"],
    )
    bad_provenance = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={
            "skill_id": skill["id"],
            "samples_manifest": server4["manifest_rel"],
        },
        headers=headers(ctx, "trainer", "eval-quality-bad-5"),
    )
    assert bad_provenance.status_code == 502
    assert bad_provenance.json()["code"] == "evaluator_invalid_output"
    assert "provenance" in bad_provenance.json()["details"]["detail"]


def test_quality_legacy_grade_blocked_by_default_and_env_override(ctx, monkeypatch):
    _clear_quality_env(monkeypatch)
    _frozen, job = make_succeeded_job(ctx)
    skill = _create_skill(ctx, job)
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    legacy_metrics = {
        "style_consistency": 0.92,
        "character_consistency": 0.90,
        "qa_pass_rate": 0.88,
        "fail_recall": 0.85,
    }
    output_box = [
        {
            "score_grade": "quality",
            "metrics": dict(legacy_metrics),
            "details": {"method": "legacy_eval_v1"},
        }
    ]
    seen: list[dict] = []
    _install_evaluator(ctx, output_box, seen)

    rejected = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"]},
        headers=headers(ctx, "trainer", "eval-legacy-1"),
    )
    assert rejected.status_code == 502
    assert rejected.json()["code"] == "evaluator_invalid_output"
    assert "legacy score keys" in rejected.json()["details"]["detail"]

    output_box[0] = {
        "metrics": dict(legacy_metrics),
        "details": {"method": "legacy_eval_v1"},
    }
    legacy_eval = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"]},
        headers=headers(ctx, "trainer", "eval-legacy-2"),
    )
    assert legacy_eval.status_code == 200, legacy_eval.text
    view = legacy_eval.json()
    assert view["evaluation_grade"] == "legacy"
    assert view["verdict"] == "legacy_only"
    assert view["thresholds_met"] is False
    assert view["metrics"]["quality_judgement"] is False
    assert view["evaluator"]["quality_judgement"] is False
    assert view["metrics"]["legacy_only"] is True
    assert view["metrics"]["legacy_promote_override"] is False
    assert view["legacy_only"] is True
    assert view["legacy_promote_override"] is False
    skill_after = ctx.client.get(
        BASE + f"/training/skills/{skill['id']}", headers=auth(ctx, "trainer")
    ).json()
    assert skill_after["status"] == "draft"
    blocked = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-legacy-1"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "evaluation_legacy_only"

    monkeypatch.setenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE", "1")
    allowed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill["id"]},
        headers=headers(ctx, "trainer", "eval-legacy-3"),
    )
    assert allowed.status_code == 200, allowed.text
    allowed_view = allowed.json()
    assert allowed_view["evaluation_grade"] == "legacy"
    assert allowed_view["verdict"] == "pass"
    assert allowed_view["thresholds_met"] is True
    assert allowed_view["metrics"]["legacy_promote_override"] is True
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill['id']}/promote",
        headers=headers(ctx, "trainer", "promote-legacy-2"),
    )
    assert promoted.status_code == 200, promoted.text
