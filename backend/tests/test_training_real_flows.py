"""Training API flows with real command adapters (injected runners, no GPU)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from test_training_support import (  # noqa: F401
    BASE,
    approve_approval,
    auth,
    create_job,
    ctx,
    events_since,
    headers,
    make_frozen_dataset,
    make_succeeded_job,
    same_path,
)

from app.jobs.subprocess_runner import ProcessResult
from app.training import (
    CommandBakerAdapter,
    CommandEvaluatorAdapter,
    CommandTrainerAdapter,
    TrainingAdapters,
)


def proc(returncode: int = 0, *, stdout: str = "", stderr: str = "") -> ProcessResult:
    return ProcessResult(
        args=(), returncode=returncode, stdout=stdout, stderr=stderr, duration=0.01
    )


class RecordingLease:
    def __init__(self):
        self.acquired: list[tuple[str, int, str]] = []
        self.released: list[str] = []
        self.active: dict[str, dict] = {}

    def acquire(self, job_id: str, *, vram_mb: int = 80000, mode: str = "exclusive"):
        self.acquired.append((job_id, int(vram_mb), mode))
        token = f"lease_{job_id}"
        record = {
            "id": f"glease_{job_id[-8:]}",
            "lease_token": token,
            "job_id": job_id,
            "vram_mb": int(vram_mb),
            "mode": mode,
            "state": "active",
        }
        self.active[token] = record
        return dict(record)

    def release(self, token: str) -> bool:
        self.released.append(token)
        self.active.pop(token, None)
        return True


def _replace_adapters(ctx, **overrides):
    old = ctx.app.state.training_adapters
    new = TrainingAdapters(
        source_lookup=old.source_lookup,
        trainer=overrides.get("trainer", old.trainer),
        evaluator=overrides.get("evaluator", old.evaluator),
        baker=overrides.get("baker", old.baker),
        gpu_lease=overrides.get("gpu_lease", old.gpu_lease),
        thresholds=old.thresholds,
    )
    ctx.app.state.training_adapters = new
    ctx.adapters = new
    return new


def _skill_body(**overrides):
    body = {
        "name": "Command Bake LoRA",
        "kind": "lora",
        "base_model": "MiniMax-H3-Base-FL2VA",
        "semver": "1.0.0",
        "trigger_word": "command_bake",
        "license": "internal-owner-approved",
    }
    body.update(overrides)
    return body


def test_command_trainer_job_api_success_checkpoints_gpu_lease_and_approval_gate(ctx):
    frozen = make_frozen_dataset(ctx)
    runner_calls: list[dict] = []

    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        request = json.loads(stdin_data)
        runner_calls.append({"argv": list(argv), "request": request, "env": dict(env or {})})
        run_dir = Path(request["run_dir"])
        checkpoint = run_dir / "checkpoints" / "step_0001.safetensors"
        checkpoint.write_bytes(b"checkpoint-1")
        artifact = run_dir / "output" / "lora.safetensors"
        artifact.write_bytes(b"trained-lora-weights")
        stdout = "\n".join(
            [
                json.dumps({"type": "progress", "step": 1, "total_steps": 2, "loss": 0.5}),
                json.dumps(
                    {
                        "type": "checkpoint",
                        "step": 1,
                        "path": str(checkpoint),
                        "metrics": {"loss": 0.5},
                    }
                ),
                json.dumps({"type": "progress", "step": 2, "total_steps": 2, "loss": 0.2}),
            ]
        )
        return proc(stdout=stdout)

    trainer = CommandTrainerAdapter(
        data_root=ctx.tmp_path,
        command=[
            "trainer.py",
            "--request",
            "{request_json}",
            "--out",
            "{output_dir}",
            "--ckpt",
            "{checkpoint_dir}",
        ],
        workdir="training/runs",
        runner=runner,
        env_lock_provider=lambda: {
            "pip_freeze": ["torch==2.9.0"],
            "cuda": "12.8",
            "python": "3.12.9",
            "trainer_commit": "abc123",
        },
    )
    lease = RecordingLease()
    _replace_adapters(ctx, trainer=trainer, gpu_lease=lease)

    blocked = create_job(
        ctx,
        frozen.dataset_id,
        require_approval=True,
        config={"steps": 2},
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "approval_required"
    assert runner_calls == []
    assert lease.acquired == []

    response = create_job(
        ctx,
        frozen.dataset_id,
        config={
            "rank": 8,
            "alpha": 16,
            "steps": 2,
            "lr": 0.0001,
            "batch": 1,
            "num_ctx": 8192,
            "seed": 42,
        },
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["status"] == "succeeded"
    assert job["trainer_adapter"] == "command-trainer"
    assert job["metrics"]["simulated"] is False
    assert job["metrics"]["trainer_mode"] == "command"
    assert job["metrics"]["final_loss"] == 0.2
    assert job["result"]["simulated"] is False
    assert job["model_sha256"] == hashlib.sha256(b"trained-lora-weights").hexdigest()
    assert job["artifact"]["placeholder"] is False
    assert job["artifact"]["path"].endswith("/output/lora.safetensors")
    assert job["checkpoint_count"] == 1
    assert job["env_lock"]["cuda"] == "12.8"
    assert job["env_lock"]["trainer_commit"] == "abc123"
    assert job["env_lock"]["artifact_sha256"] == job["model_sha256"]
    assert job["gpu"]["leased"] is False
    assert len(runner_calls) == 1
    assert runner_calls[0]["request"]["job_id"] == job["id"]
    assert runner_calls[0]["env"]["TELA_TRAINER_JOB_ID"] == job["id"]
    assert lease.acquired == [(job["id"], 80000, "exclusive")]
    assert lease.released == [f"lease_{job['id']}"]
    assert lease.active == {}

    checkpoints = ctx.client.get(
        BASE + f"/training/jobs/{job['id']}/checkpoints",
        headers=auth(ctx, "trainer"),
    )
    assert checkpoints.status_code == 200
    items = checkpoints.json()
    assert len(items) == 1
    assert items[0]["placeholder"] is False
    assert items[0]["step"] == 1
    assert items[0]["sha256"] == hashlib.sha256(b"checkpoint-1").hexdigest()
    assert items[0]["path"].endswith(".safetensors")
    assert items[0]["meta_path"]
    artifact_path = ctx.tmp_path / job["artifact"]["path"]
    assert artifact_path.read_bytes() == b"trained-lora-weights"
    checkpoint_file = ctx.tmp_path / items[0]["path"]
    assert checkpoint_file.read_bytes() == b"checkpoint-1"
    events = [event for event in events_since(ctx) if event["target"] == job["id"]]
    kinds = [event["type"] for event in events]
    assert kinds.count("training.progress") == 2
    assert kinds.count("training.checkpoint") == 1
    assert kinds[-1] == "training.done"
    assert "training.failed" not in kinds


def test_command_trainer_unconfigured_job_fails_without_fake_success(ctx, monkeypatch):
    frozen = make_frozen_dataset(ctx)
    monkeypatch.delenv("TELA_TRAINER_CMD", raising=False)
    trainer = CommandTrainerAdapter(data_root=ctx.tmp_path)
    _replace_adapters(ctx, trainer=trainer)
    response = create_job(ctx, frozen.dataset_id)
    assert response.status_code == 202
    job = response.json()
    assert job["status"] == "failed"
    assert job["error_code"] == "trainer_not_configured"
    assert job["model_sha256"] is None
    assert job["checkpoint_count"] == 0
    events = [event for event in events_since(ctx) if event["target"] == job["id"]]
    kinds = [event["type"] for event in events]
    assert "training.failed" in kinds
    assert "training.done" not in kinds


def test_command_evaluator_api_preserves_seed_holdout_and_ab_flags(ctx, monkeypatch):
    monkeypatch.delenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE", raising=False)
    _frozen, job = make_succeeded_job(ctx)
    seen: list[dict] = []

    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        argv_list = list(argv)
        out_path = Path(argv_list[argv_list.index("--out") + 1])
        seen.append(
            {
                "argv": argv_list,
                "request": json.loads(stdin_data),
                "env": dict(env or {}),
            }
        )
        out_path.write_text(
            json.dumps(
                {
                    "metrics": {
                        "style_consistency": 0.92,
                        "character_consistency": 0.87,
                        "qa_pass_rate": 0.85,
                        "fail_recall": 0.79,
                    }
                }
            ),
            encoding="utf8",
        )
        return proc()

    evaluator = CommandEvaluatorAdapter(
        data_root=ctx.tmp_path,
        command=["eval.py", "--out", "{out_path}", "--seed", "{seed}"],
        runner=runner,
    )
    _replace_adapters(ctx, evaluator=evaluator)
    response = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json=None,
        headers=headers(ctx, "trainer", "eval-cmd-1"),
    )
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["evaluation_grade"] == "legacy"
    assert view["verdict"] == "legacy_only" and view["thresholds_met"] is False
    assert view["metrics"]["style_consistency"] == 0.92
    assert view["metrics"]["fail_recall"] == 0.79
    assert view["metrics"]["seed"] == view["seed"]
    assert view["sample_count"] == 12
    assert view["metrics"]["ab_blind_review_required"] is True
    assert view["metrics"]["ab_blind_review_completed"] is False
    assert view["self_evaluated"] is False and view["metrics"]["self_evaluated"] is False
    assert view["evaluator"]["name"] == "command-evaluator"
    assert view["evaluator"]["independent"] is True
    assert view["evaluator"]["command"] is True
    assert len(seen) == 1
    assert seen[0]["argv"][-1] == str(view["seed"])
    assert seen[0]["request"]["seed"] == view["seed"]
    assert len(seen[0]["request"]["eval_set"]) == 12
    assert seen[0]["request"]["eval_set_hash"] == view["eval_set_hash"]
    assert seen[0]["env"]["TELA_EVALUATOR_SEED"] == str(view["seed"])

    # Legacy command-evaluator scores only pass with explicit env opt-in.
    monkeypatch.setenv("TELA_EVALUATOR_ALLOW_LEGACY_PROMOTE", "1")
    legacy_allowed = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json=None,
        headers=headers(ctx, "trainer", "eval-cmd-legacy-ok"),
    )
    assert legacy_allowed.status_code == 200, legacy_allowed.text
    allowed_view = legacy_allowed.json()
    assert allowed_view["evaluation_grade"] == "legacy"
    assert allowed_view["legacy_promote_override"] is True
    assert allowed_view["verdict"] == "pass"
    assert allowed_view["thresholds_met"] is True
    assert len(seen) == 2

    monkeypatch.delenv("TELA_EVALUATOR_CMD", raising=False)
    _replace_adapters(ctx, evaluator=CommandEvaluatorAdapter(data_root=ctx.tmp_path))
    missing = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json=None,
        headers=headers(ctx, "trainer", "eval-cmd-2"),
    )
    assert missing.status_code == 503
    assert missing.json()["code"] == "evaluator_not_configured"


def test_command_baker_api_dry_run_and_missing_base_structured_error(ctx):
    _frozen, job = make_succeeded_job(ctx)
    evaluated = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json=None,
        headers=headers(ctx, "trainer"),
    )
    assert evaluated.status_code == 200, evaluated.text
    skill = ctx.client.post(
        BASE + "/training/skills",
        json=_skill_body(training_job_id=job["id"], status="evaluated"),
        headers=headers(ctx, "trainer", "skill-cmd-1"),
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    assert approve_approval(ctx, job["approval_id"]).status_code == 200
    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=auth(ctx, "trainer"),
    )
    assert promoted.status_code == 200, promoted.text

    base_dir = ctx.tmp_path / "models" / "h3" / "diffusion_models"
    base_dir.mkdir(parents=True, exist_ok=True)
    (base_dir / "h3-int4-v1.3.safetensors").write_bytes(b"base-checkpoint")
    lora_rel = str(job["artifact"]["path"])
    lora_path = ctx.tmp_path / lora_rel
    lora_path.parent.mkdir(parents=True, exist_ok=True)
    lora_path.write_bytes(b"trained-lora-weights")
    lora_sha = hashlib.sha256(b"trained-lora-weights").hexdigest()
    with ctx.app.state.db.write() as db:
        db.execute(
            "UPDATE skill SET model_sha256=? WHERE id=?",
            (lora_sha, skill_id),
        )
    runner_calls: list[int] = []
    baker = CommandBakerAdapter(
        data_root=ctx.tmp_path,
        tela_bin="tela",
        dry_run=True,
        runner=lambda *a, **k: runner_calls.append(1),
    )
    _replace_adapters(ctx, baker=baker)
    response = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/bake",
        json={"quant": "int4", "base_checkpoint": "h3-int4-v1.3.safetensors"},
        headers=headers(ctx, "trainer", "bake-cmd-1"),
    )
    assert response.status_code == 200, response.text
    bake = response.json()
    assert bake["kind"] == "bake_plan"
    assert bake["planned"] is True and bake["placeholder"] is False
    assert bake["model_sha256"] is None
    assert bake["command"][:2] == ["tela", "quantize"]
    assert bake["command"][2] == "--in"
    assert same_path(
        bake["command"][3], (base_dir / "h3-int4-v1.3.safetensors").resolve()
    )
    assert bake["command"][4] == "-o"
    assert same_path(
        bake["command"][5],
        (ctx.tmp_path / "models/loras/baked" / skill_id / "int4.safetensors").resolve(),
    )
    assert bake["command"][6:8] == ["--format", "int4"]
    assert bake["command"][8] == "--lora"
    lora_arg, strength, mode = bake["command"][9].rsplit(":", 2)
    assert same_path(lora_arg, lora_path.resolve())
    assert (strength, mode) == ("1", "fold")
    assert bake["lora_sha256"] == lora_sha
    assert bake["metadata"]["dry_run"] is True
    assert bake["metadata"]["real_model_modified"] is False
    assert runner_calls == []
    fetched = ctx.client.get(
        BASE + f"/training/skills/{skill_id}", headers=auth(ctx, "trainer")
    )
    assert fetched.json()["baked"]["planned"] is True
    assert fetched.json()["baked"]["placeholder"] is False
    baked_events = [
        event for event in events_since(ctx) if event["type"] == "skill.baked"
    ]
    assert baked_events[-1]["payload"]["placeholder"] is False
    assert baked_events[-1]["payload"]["planned"] is True

    missing = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/bake",
        json={"quant": "int4", "base_checkpoint": "missing-base.safetensors"},
        headers=headers(ctx, "trainer", "bake-cmd-2"),
    )
    assert missing.status_code == 409
    assert missing.json()["code"] == "base_checkpoint_missing"


def test_structural_evaluator_cannot_promote_without_explicit_override(ctx, monkeypatch):
    _frozen, job = make_succeeded_job(ctx)
    monkeypatch.delenv("TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE", raising=False)

    def structural_runner(
        argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None
    ):
        argv_list = list(argv)
        out_path = Path(argv_list[argv_list.index("--out-path") + 1])
        out_path.write_text(
            json.dumps(
                {
                    "score_grade": "structural",
                    "quality_judgement": False,
                    "structural_only": True,
                    "metrics": {
                        "structural_artifact_integrity": 1.0,
                        "structural_lora_pair_consistency": 1.0,
                        "structural_trigger_coverage": 1.0,
                        "structural_prompt_set_validation": 1.0,
                    },
                    "proxy_quality_scores": {
                        "style_consistency": 1.0,
                        "character_consistency": 1.0,
                        "qa_pass_rate": 1.0,
                        "fail_recall": 1.0,
                    },
                    "sample_count": 12,
                    "seed": 123,
                    "eval_set_hash": "struct-eval-hash",
                    "ab_blind_review_required": True,
                    "ab_blind_review_completed": False,
                    "self_evaluated": False,
                }
            ),
            encoding="utf8",
        )
        return proc()

    evaluator = CommandEvaluatorAdapter(
        data_root=ctx.tmp_path,
        command=["eval.py", "--request", "{request_json}", "--out-path", "{out_path}"],
        runner=structural_runner,
    )
    _replace_adapters(ctx, evaluator=evaluator)
    skill = ctx.client.post(
        BASE + "/training/skills",
        json={
            "name": "Structural Smoke LoRA",
            "kind": "lora",
            "base_model": "Comfy-Org/Qwen-Image-2.1",
            "semver": "0.1.0",
            "trigger_word": "struct_smoke",
            "training_job_id": job["id"],
            "license": "internal-owner-approved",
        },
        headers=headers(ctx, "trainer", "skill-struct-1"),
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    assert approve_approval(ctx, job["approval_id"]).status_code == 200

    evaluated = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill_id},
        headers=headers(ctx, "trainer", "eval-struct-1"),
    )
    assert evaluated.status_code == 200, evaluated.text
    view = evaluated.json()
    assert view["verdict"] == "structural_only"
    assert view["thresholds_met"] is False
    assert view["evaluation_grade"] == "structural"
    assert view["structural_only"] is True
    assert view["structural_promote_override"] is False
    assert view["evaluator"]["evaluation_grade"] == "structural"
    assert view["evaluator"]["quality_judgement"] is False
    assert view["metrics"]["evaluation_grade"] == "structural"
    assert view["metrics"]["quality_judgement"] is False
    assert view["metrics"]["structural_only"] is True
    assert view["metrics"]["structural_promote_override"] is False
    assert view["metrics"]["structural_metrics"]["structural_artifact_integrity"] == 1.0
    for key in ("style_consistency", "character_consistency", "qa_pass_rate", "fail_recall"):
        assert view["metrics"][key] == 0.0
    skill_after = ctx.client.get(
        BASE + f"/training/skills/{skill_id}", headers=auth(ctx, "trainer")
    )
    assert skill_after.json()["status"] == "draft"

    blocked = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer", "promote-struct-1"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "evaluation_structural_only"

    monkeypatch.setenv("TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE", "1")
    overridden = ctx.client.post(
        BASE + f"/training/jobs/{job['id']}/eval",
        json={"skill_id": skill_id},
        headers=headers(ctx, "trainer", "eval-struct-2"),
    )
    assert overridden.status_code == 200, overridden.text
    override_view = overridden.json()
    assert override_view["verdict"] == "pass"
    assert override_view["thresholds_met"] is True
    assert override_view["evaluation_grade"] == "structural"
    assert override_view["structural_promote_override"] is True
    assert override_view["metrics"]["style_consistency"] == 1.0
    assert override_view["metrics"]["structural_promote_override"] is True
    assert override_view["evaluator"]["structural_promote_override"] is True

    promoted = ctx.client.post(
        BASE + f"/training/skills/{skill_id}/promote",
        headers=headers(ctx, "trainer", "promote-struct-2"),
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["status"] == "promoted"
