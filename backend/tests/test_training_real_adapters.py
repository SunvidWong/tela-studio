"""Real training adapter tests (command trainer/evaluator/baker, no real GPU)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.gpu_lease import GpuLeaseManager
from app.jobs.subprocess_runner import ProcessResult
from app.training import (
    CommandBakerAdapter,
    CommandEvaluatorAdapter,
    CommandTrainerAdapter,
    CoreTrainingGpuLeaseClient,
    FakeBaker,
    FakeEvaluator,
    FakeTrainer,
    TrainingCancelled,
    TrainingFailed,
    build_training_adapters,
    resolve_training_modes,
)


def proc(
    returncode: int | None = 0,
    *,
    stdout: str = "",
    stderr: str = "",
    timed_out: bool = False,
    cancelled: bool = False,
) -> ProcessResult:
    return ProcessResult(
        args=(),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        duration=0.01,
        timed_out=timed_out,
        cancelled=cancelled,
    )


def _same_path(actual: str | Path, expected: Path) -> bool:
    """True when *actual* names *expected*, even through a Windows ASCII alias."""

    actual_path = Path(actual)
    expected_path = Path(expected)
    try:
        if os.path.samefile(actual_path, expected_path):
            return True
    except OSError:
        pass
    try:
        return actual_path.resolve() == expected_path.resolve()
    except OSError:
        return actual_path == expected_path


def _assert_baker_argv(argv: list[str], *, base: Path, output: Path, lora: Path) -> None:
    assert argv[:3] == ["tela", "quantize", "--in"]
    assert _same_path(argv[3], base)
    assert argv[4] == "-o"
    assert _same_path(argv[5], output)
    assert argv[6:8] == ["--format", "int4"]
    assert argv[8] == "--lora"
    lora_arg, strength, mode = argv[9].rsplit(":", 2)
    assert _same_path(lora_arg, lora)
    assert (strength, mode) == ("1", "fold")
    assert len(argv) == 10


class RecordingRunner:
    def __init__(self, behavior):
        self.behavior = behavior
        self.calls: list[dict] = []

    def __call__(self, argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        call = {
            "argv": list(argv),
            "stdin_data": stdin_data,
            "env": dict(env or {}),
            "cwd": Path(cwd) if cwd is not None else None,
            "timeout": timeout,
            "cancel": cancel,
        }
        self.calls.append(call)
        return self.behavior(call)


def _job(job_id: str = "trj_test", **overrides):
    job = {
        "id": job_id,
        "dataset_id": "ds_1",
        "manifest_hash": "manifest-hash-1",
        "config_hash": "config-hash-1",
        "config": {"steps": 2, "rank": 8, "alpha": 16, "lr": 0.0001, "batch": 1, "seed": 42},
        "base_model": "MiniMax-H3-Base-FL2VA",
        "base_checkpoint": "h3-int4-v1.3.safetensors",
        "skill_type": "style",
        "skill_name": "Ollie Style",
        "latest_checkpoint": None,
    }
    job.update(overrides)
    return job


def test_command_trainer_prepare_writes_env_lock_manifest_and_dirs(tmp_path, monkeypatch):
    env_lock_source = lambda: {  # noqa: E731
        "pip_freeze": ["torch==2.9.0", "diffusers==0.36.0"],
        "api_key": "sk-do-not-store",
        "cuda": "12.8",
        "python": "3.12.9",
        "trainer_commit": "deadbeef",
        "gpu": {"devices": ["RTX 6000D"], "vram_mb": 85651},
    }
    adapter = CommandTrainerAdapter(
        data_root=tmp_path,
        command=["trainer.py", "--config", "{request_json}"],
        workdir="training/runs",
        env_lock_provider=env_lock_source,
    )
    job = _job()
    manifest = {"manifest_hash": "manifest-hash-1", "items": [{"id": "i1"}]}
    prepared = adapter.prepare(job, manifest)
    run_dir = Path(prepared["run_dir"])
    assert run_dir.is_dir() and run_dir.is_relative_to(tmp_path)
    assert run_dir == (tmp_path / "training" / "runs" / "trj_test").resolve()
    manifest_path = run_dir / "manifest.json"
    assert manifest_path.is_file()
    manifest_doc = json.loads(manifest_path.read_text(encoding="utf8"))
    assert manifest_doc["manifest_hash"] == "manifest-hash-1"
    assert manifest_doc["snapshot"]["items"] == [{"id": "i1"}]
    env_lock_path = run_dir / "env.lock"
    assert env_lock_path.is_file()
    env_lock_text = env_lock_path.read_text(encoding="utf8")
    env_lock = json.loads(env_lock_text)
    assert env_lock["pip_freeze"] == ["torch==2.9.0", "diffusers==0.36.0"]
    assert env_lock["trainer"] == "command-trainer"
    assert env_lock["trainer_version"] == "command"
    assert env_lock["trainer_commit"] == "deadbeef"
    assert env_lock["cuda"] == "12.8"
    assert env_lock["python"] == "3.12.9"
    assert env_lock["gpu"]["devices"] == ["RTX 6000D"]
    assert env_lock["manifest_hash"] == "manifest-hash-1"
    assert env_lock["manifest_path"].endswith("training/runs/trj_test/manifest.json")
    assert env_lock["config_hash"] == "config-hash-1"
    assert env_lock["api_key"] == "***redacted***"
    assert "sk-do-not-store" not in env_lock_text
    assert (run_dir / "checkpoints").is_dir()
    assert (run_dir / "output").is_dir()
    assert prepared["manifest_hash"] == "manifest-hash-1"
    assert prepared["env_lock"]["manifest_hash"] == "manifest-hash-1"


def test_command_trainer_pip_freeze_file_and_env_fields(tmp_path, monkeypatch):
    pip_file = tmp_path / "env" / "pip.txt"
    pip_file.parent.mkdir(parents=True)
    pip_file.write_text("torch==2.9.0\nsafetensors==0.6.2\n", encoding="utf8")
    monkeypatch.setenv("TELA_TRAINER_PIP_FREEZE_FILE", "env/pip.txt")
    monkeypatch.setenv("TELA_TRAINER_CUDA", "13.3")
    monkeypatch.setenv("TELA_TRAINER_COMMIT", "cafebabe")
    monkeypatch.setenv("TELA_TRAINER_GPU_INFO", json.dumps({"devices": ["RTX 6000D"]}))
    monkeypatch.setenv("TELA_TRAINER_PYTHON_VERSION", "3.12.11")
    adapter = CommandTrainerAdapter(data_root=tmp_path, command=["trainer.py"])
    lock = adapter.env_lock()
    assert lock["pip_freeze"] == ["torch==2.9.0", "safetensors==0.6.2"]
    assert lock["pip_freeze_source"] == "env/pip.txt"
    assert lock["cuda"] == "13.3"
    assert lock["trainer_commit"] == "cafebabe"
    assert lock["gpu"] == {"devices": ["RTX 6000D"]}
    assert lock["python"] == "3.12.11"


def test_command_trainer_run_success_progress_checkpoints_artifact_and_logs(tmp_path):
    captured: dict = {}

    def behavior(call):
        captured.update(call)
        request = json.loads(call["stdin_data"])
        run_dir = Path(request["run_dir"])
        assert call["cwd"] == run_dir
        checkpoint = run_dir / "checkpoints" / "step_0001.safetensors"
        checkpoint.write_bytes(b"checkpoint-bytes")
        output = run_dir / "output" / "lora.safetensors"
        output.write_bytes(b"model-weights")
        stdout = "\n".join(
            [
                json.dumps({"type": "progress", "step": 1, "total_steps": 2, "loss": 0.5}),
                json.dumps(
                    {
                        "type": "checkpoint",
                        "step": 1,
                        "path": str(checkpoint),
                        "epoch": 1,
                        "metrics": {"loss": 0.5},
                    }
                ),
                json.dumps({"type": "progress", "step": 2, "total_steps": 2, "loss": 0.25}),
            ]
        )
        return proc(stdout=stdout, stderr="stderr-line")

    adapter = CommandTrainerAdapter(
        data_root=tmp_path,
        command=[
            "trainer.py",
            "--job",
            "{job_id}",
            "--manifest",
            "{manifest_path}",
            "--out",
            "{output_dir}",
            "--resume",
            "{resume_from}",
        ],
        workdir="training/runs",
        timeout=9,
        runner=RecordingRunner(behavior),
        env_lock_provider=lambda: {"pip_freeze": ["torch==2.9.0"], "cuda": "13.3"},
    )
    job = _job(
        latest_checkpoint="training/runs/trj_test/checkpoints/step_0000.safetensors"
    )
    prepared = adapter.prepare(job, {"manifest_hash": "manifest-hash-1", "items": []})
    emitted: list[tuple[str, dict]] = []
    result = adapter.run(job, prepared, lambda kind, payload: emitted.append((kind, payload)))
    run_dir = Path(prepared["run_dir"])
    assert captured["argv"][:3] == ["trainer.py", "--job", "trj_test"]
    assert captured["argv"][4] == str(run_dir / "manifest.json")
    assert captured["argv"][6] == str(run_dir / "output")
    assert captured["argv"][8] == job["latest_checkpoint"]
    assert captured["timeout"] == 9
    assert captured["env"]["TMP"] == str((tmp_path / "temp").resolve())
    assert captured["env"]["HF_HOME"] == str((tmp_path / "cache" / "hf").resolve())
    assert captured["env"]["TELA_TRAINER_JOB_ID"] == "trj_test"
    assert captured["env"]["TELA_TRAINER_RUN_DIR"] == str(run_dir)
    assert captured["env"]["TELA_TRAINER_RESUME_FROM"] == job["latest_checkpoint"]
    request = json.loads(captured["stdin_data"])
    assert request["job_id"] == "trj_test"
    assert request["resume_from"] == job["latest_checkpoint"]
    assert request["config"]["steps"] == 2
    assert (run_dir / "request.json").is_file()
    assert (run_dir / "stdout.log").read_text(encoding="utf8").startswith("{")
    assert (run_dir / "stderr.log").read_text(encoding="utf8") == "stderr-line"
    kinds = [kind for kind, _ in emitted]
    assert kinds == ["progress", "checkpoint", "progress"]
    assert emitted[0][1]["step"] == 1 and emitted[0][1]["loss"] == 0.5
    assert emitted[2][1]["progress"] == 100.0 and emitted[2][1]["loss"] == 0.25
    checkpoint_payload = emitted[1][1]
    assert checkpoint_payload["path"] == (
        "training/runs/trj_test/checkpoints/step_0001.safetensors"
    )
    assert checkpoint_payload["sha256"] == hashlib.sha256(b"checkpoint-bytes").hexdigest()
    assert checkpoint_payload["size_bytes"] == len(b"checkpoint-bytes")
    assert checkpoint_payload["placeholder"] is False
    assert checkpoint_payload["metrics"] == {"loss": 0.5}
    assert result.status == "succeeded"
    assert result.checkpoint_count == 1
    assert result.metrics["simulated"] is False
    assert result.metrics["trainer_mode"] == "command"
    assert result.metrics["final_loss"] == 0.25
    assert result.metrics["train_loss"] == [0.5, 0.25]
    assert result.metrics["steps"] == 2
    assert result.model_sha256 == hashlib.sha256(b"model-weights").hexdigest()
    assert result.artifact["path"] == "training/runs/trj_test/output/lora.safetensors"
    assert result.artifact["placeholder"] is False
    assert result.artifact["size_bytes"] == len(b"model-weights")
    assert result.artifact["model_sha256"] == result.model_sha256
    assert result.env_lock["manifest_hash"] == "manifest-hash-1"
    assert result.env_lock["artifact_sha256"] == result.model_sha256


def test_command_trainer_text_progress_stdout_and_result_json(tmp_path):
    def behavior(call):
        request = json.loads(call["stdin_data"])
        run_dir = Path(request["run_dir"])
        (run_dir / "output").mkdir(parents=True, exist_ok=True)
        (run_dir / "output" / "lora.safetensors").write_bytes(b"weights")
        (run_dir / "result.json").write_text(
            json.dumps(
                {
                    "metrics": {"final_loss": 0.1, "custom": 7},
                    "artifact": {"path": "output/lora.safetensors"},
                    "model_sha256": hashlib.sha256(b"weights").hexdigest(),
                }
            ),
            encoding="utf8",
        )
        return proc(stdout="step=1/2 loss=0.4\nstep=2/2 loss=0.2\n")

    adapter = CommandTrainerAdapter(
        data_root=tmp_path,
        command=["trainer.py"],
        runner=RecordingRunner(behavior),
        env_lock_provider=lambda: {},
    )
    job = _job()
    prepared = adapter.prepare(job, {"manifest_hash": "manifest-hash-1"})
    emitted: list[tuple[str, dict]] = []
    result = adapter.run(job, prepared, lambda kind, payload: emitted.append((kind, payload)))
    assert [payload["step"] for kind, payload in emitted if kind == "progress"] == [1, 2]
    assert [payload["loss"] for kind, payload in emitted if kind == "progress"] == [0.4, 0.2]
    assert result.metrics["custom"] == 7
    assert result.metrics["final_loss"] == 0.1
    assert result.model_sha256 == hashlib.sha256(b"weights").hexdigest()


def test_command_trainer_failure_timeout_cancel_missing_and_sandbox(tmp_path, monkeypatch):
    def make_adapter(behavior, **kwargs):
        return CommandTrainerAdapter(
            data_root=tmp_path,
            command=kwargs.pop("command", ["trainer.py"]),
            runner=RecordingRunner(behavior),
            env_lock_provider=lambda: {},
            **kwargs,
        )

    job = _job()
    manifest = {"manifest_hash": "manifest-hash-1"}

    failed_adapter = make_adapter(
        lambda call: proc(
            returncode=3,
            stdout=json.dumps({"type": "progress", "step": 1, "total_steps": 2, "loss": 0.9}),
            stderr="CUDA out of memory during step 1",
        )
    )
    prepared = failed_adapter.prepare(job, manifest)
    emitted: list[tuple[str, dict]] = []
    with pytest.raises(TrainingFailed) as failed:
        failed_adapter.run(job, prepared, lambda kind, payload: emitted.append((kind, payload)))
    assert failed.value.code == "trainer_failed"
    assert failed.value.step == 1
    assert "CUDA out of memory" in failed.value.detail
    assert emitted and emitted[0][0] == "progress"
    assert (Path(prepared["run_dir"]) / "stderr.log").is_file()

    timeout_adapter = make_adapter(lambda call: proc(None, timed_out=True))
    prepared = timeout_adapter.prepare(job, manifest)
    with pytest.raises(TrainingFailed) as timeout:
        timeout_adapter.run(job, prepared, lambda kind, payload: None)
    assert timeout.value.code == "trainer_timeout"

    cancel_adapter = make_adapter(lambda call: proc(None, cancelled=True))
    prepared = cancel_adapter.prepare(job, manifest)
    with pytest.raises(TrainingCancelled):
        cancel_adapter.run(job, prepared, lambda kind, payload: None)

    calls: list[int] = []
    pre_cancelled = make_adapter(
        lambda call: calls.append(1) or proc(), cancel_check=lambda: True
    )
    prepared = pre_cancelled.prepare(job, manifest)
    with pytest.raises(TrainingCancelled):
        pre_cancelled.run(job, prepared, lambda kind, payload: None)
    assert calls == []

    monkeypatch.delenv("TELA_TRAINER_CMD", raising=False)
    unconfigured = CommandTrainerAdapter(data_root=tmp_path)
    prepared = unconfigured.prepare(job, manifest)
    with pytest.raises(TrainingFailed) as no_cmd:
        unconfigured.run(job, prepared, lambda kind, payload: None)
    assert no_cmd.value.code == "trainer_not_configured"

    missing_exe = make_adapter(lambda call: (_ for _ in ()).throw(FileNotFoundError()))
    prepared = missing_exe.prepare(job, manifest)
    with pytest.raises(TrainingFailed) as no_exe:
        missing_exe.run(job, prepared, lambda kind, payload: None)
    assert no_exe.value.code == "trainer_not_configured"

    missing_artifact = make_adapter(lambda call: proc(stdout=""))
    prepared = missing_artifact.prepare(job, manifest)
    with pytest.raises(TrainingFailed) as artifact:
        missing_artifact.run(job, prepared, lambda kind, payload: None)
    assert artifact.value.code == "artifact_missing"

    def mismatch_behavior(call):
        request = json.loads(call["stdin_data"])
        run_dir = Path(request["run_dir"])
        (run_dir / "output").mkdir(parents=True, exist_ok=True)
        (run_dir / "output" / "lora.safetensors").write_bytes(b"weights")
        (run_dir / "result.json").write_text(
            json.dumps({"model_sha256": "0" * 64, "metrics": {}}), encoding="utf8"
        )
        return proc()

    mismatch = make_adapter(mismatch_behavior)
    prepared = mismatch.prepare(job, manifest)
    with pytest.raises(TrainingFailed) as sha_exc:
        mismatch.run(job, prepared, lambda kind, payload: None)
    assert sha_exc.value.code == "artifact_sha_mismatch"

    missing_ckpt = make_adapter(
        lambda call: proc(
            stdout=json.dumps(
                {
                    "type": "checkpoint",
                    "step": 1,
                    "path": "training/runs/trj_test/checkpoints/step_0001.safetensors",
                }
            )
        )
    )
    prepared = missing_ckpt.prepare(job, manifest)
    with pytest.raises(TrainingFailed) as ckpt_exc:
        missing_ckpt.run(job, prepared, lambda kind, payload: None)
    assert ckpt_exc.value.code == "checkpoint_missing"

    escape_ckpt = make_adapter(
        lambda call: proc(
            stdout=json.dumps(
                {
                    "type": "checkpoint",
                    "step": 1,
                    "path": str(tmp_path.parent / "escape.safetensors"),
                }
            )
        )
    )
    prepared = escape_ckpt.prepare(job, manifest)
    with pytest.raises(TrainingFailed) as escape_exc:
        escape_ckpt.run(job, prepared, lambda kind, payload: None)
    assert escape_exc.value.code == "invalid_checkpoint_path"

    traversal = CommandTrainerAdapter(
        data_root=tmp_path, command=["trainer.py"], workdir="../escape"
    )
    with pytest.raises(TrainingFailed) as path_exc:
        traversal.prepare(job, manifest)
    assert path_exc.value.code == "invalid_path"


def test_command_trainer_no_shell_injection_and_resume_export_hooks(tmp_path):
    malicious = '"; touch pwned && echo $(whoami)'
    captured: dict = {}

    def behavior(call):
        captured.update(call)
        request = json.loads(call["stdin_data"])
        run_dir = Path(request["run_dir"])
        (run_dir / "output").mkdir(parents=True, exist_ok=True)
        (run_dir / "output" / "lora.safetensors").write_bytes(b"weights")
        return proc()

    command = json.dumps(["trainer.py", "--note", malicious, "--job", "{job_id}"])
    adapter = CommandTrainerAdapter(
        data_root=tmp_path,
        command=command,
        runner=RecordingRunner(behavior),
        env_lock_provider=lambda: {"cuda": "13.3"},
    )
    job = _job(latest_checkpoint="training/runs/trj_test/checkpoints/step_0001.safetensors")
    prepared = adapter.prepare(job, {"manifest_hash": "manifest-hash-1"})
    result = adapter.run(job, prepared, lambda kind, payload: None)
    assert captured["argv"][:3] == ["trainer.py", "--note", malicious]
    assert not (tmp_path / "pwned").exists()
    exported = adapter.export(job, prepared, result)
    assert exported["trainer"] == "command-trainer"
    assert exported["contains_model_weights"] is False
    assert exported["placeholder"] is False
    assert exported["model_sha256"] == result.model_sha256
    assert exported["env_lock"]["cuda"] == "13.3"

    resume_adapter = CommandTrainerAdapter(
        data_root=tmp_path,
        command=["trainer.py"],
        runner=RecordingRunner(behavior),
        env_lock_provider=lambda: {},
    )
    prepared = resume_adapter.prepare(job, {"manifest_hash": "manifest-hash-1"})
    resumed = resume_adapter.resume(job, prepared, lambda kind, payload: None)
    assert resumed.status == "succeeded"


def test_command_evaluator_out_file_stdout_and_failures(tmp_path, monkeypatch):
    seen: list[dict] = []

    def out_file_behavior(call):
        seen.append(call)
        argv = call["argv"]
        out_path = Path(argv[argv.index("--out") + 1])
        out_path.write_text(
            json.dumps(
                {
                    "metrics": {
                        "style_consistency": 0.91,
                        "character_consistency": 0.88,
                        "qa_pass_rate": 0.86,
                        "fail_recall": 0.80,
                    }
                }
            ),
            encoding="utf8",
        )
        return proc()

    adapter = CommandEvaluatorAdapter(
        data_root=tmp_path,
        command=["eval.py", "--out", "{out_path}", "--seed", "{seed}"],
        runner=RecordingRunner(out_file_behavior),
    )
    job = {"id": "trj_eval", "model_sha256": "a" * 64}
    request = {
        "eval_set": ["p1", "p2"],
        "sample_count": 2,
        "seed": 123,
        "eval_set_hash": "hash-eval",
        "baseline_metrics": {"style_consistency": 0.7},
        "skill_id": "skl_1",
    }
    result = adapter.evaluate(job, request)
    assert result["metrics"]["style_consistency"] == 0.91
    assert result["metrics"]["fail_recall"] == 0.80
    assert result["sample_count"] == 2
    assert result["seed"] == 123
    assert result["eval_set_hash"] == "hash-eval"
    assert result["ab_blind_review_required"] is True
    assert result["ab_blind_review_completed"] is False
    assert result["self_evaluated"] is False
    assert result["evaluator"]["name"] == "command-evaluator"
    assert result["evaluator"]["command"] is True
    assert seen[0]["argv"][-1] == "123"
    eval_request = json.loads(seen[0]["stdin_data"])
    assert eval_request["seed"] == 123
    assert eval_request["eval_set"] == ["p1", "p2"]
    assert eval_request["model_sha256"] == "a" * 64
    assert seen[0]["env"]["TELA_EVALUATOR_SEED"] == "123"
    assert str(Path(seen[0]["env"]["TELA_EVALUATOR_RUN_DIR"])).startswith(str(tmp_path))

    def stdout_behavior(call):
        return proc(
            stdout=(
                "starting\n"
                + json.dumps(
                    {
                        "metrics": {
                            "style_consistency": 0.8,
                            "character_consistency": 0.8,
                            "qa_pass_rate": 0.82,
                            "fail_recall": 0.75,
                        }
                    }
                )
            )
        )

    stdout_adapter = CommandEvaluatorAdapter(
        data_root=tmp_path,
        command=["eval.py"],
        runner=RecordingRunner(stdout_behavior),
    )
    stdout_result = stdout_adapter.evaluate(job, request)
    assert stdout_result["metrics"]["qa_pass_rate"] == 0.82
    assert stdout_result["seed"] == 123

    for behavior, code in (
        (lambda call: proc(stdout="not json at all"), "evaluator_invalid_output"),
        (lambda call: proc(stdout=json.dumps({"metrics": {"other": 1}})), "evaluator_invalid_output"),
        (lambda call: proc(returncode=2, stderr="eval crashed"), "evaluator_failed"),
        (lambda call: proc(None, timed_out=True), "evaluator_timeout"),
    ):
        bad = CommandEvaluatorAdapter(
            data_root=tmp_path,
            command=["eval.py"],
            runner=RecordingRunner(behavior),
        )
        with pytest.raises(TrainingFailed) as excinfo:
            bad.evaluate(job, request)
        assert excinfo.value.code == code

    monkeypatch.delenv("TELA_EVALUATOR_CMD", raising=False)
    unconfigured = CommandEvaluatorAdapter(data_root=tmp_path)
    with pytest.raises(TrainingFailed) as no_cmd:
        unconfigured.evaluate(job, request)
    assert no_cmd.value.code == "evaluator_not_configured"


def test_command_baker_dry_run_execute_argv_and_failures(tmp_path, monkeypatch):
    base_dir = tmp_path / "models" / "h3" / "diffusion_models"
    base_dir.mkdir(parents=True)
    base_file = base_dir / "minimax_h3_fl2va_int8.safetensors"
    base_file.write_bytes(b"base-model")
    lora_dir = tmp_path / "models" / "loras" / "trj_bake"
    lora_dir.mkdir(parents=True)
    lora_file = lora_dir / "lora.safetensors"
    lora_file.write_bytes(b"lora-weights")
    lora_sha = hashlib.sha256(b"lora-weights").hexdigest()
    skill = {
        "id": "skl_bake",
        "name": "Bake Skill",
        "model_sha256": lora_sha,
        "lora_path": "models/loras/trj_bake/lora.safetensors",
        "semver": "1.0.0",
        "trigger_word": "bake_trigger",
        "base_model": "MiniMax-H3-Base-FL2VA",
    }
    request = {"quant": "int4", "base_checkpoint": base_file.name}
    expected_output = (
        tmp_path / "models" / "loras" / "baked" / "skl_bake" / "int4.safetensors"
    ).resolve()

    runner = RecordingRunner(lambda call: (_ for _ in ()).throw(AssertionError("not called")))
    dry = CommandBakerAdapter(
        data_root=tmp_path, tela_bin="tela", dry_run=True, runner=runner
    )
    plan = dry.bake(skill, request)
    assert plan["kind"] == "bake_plan"
    assert plan["planned"] is True and plan["placeholder"] is False
    assert plan["model_sha256"] is None
    assert plan["path"] == "models/loras/baked/skl_bake/int4.safetensors"
    _assert_baker_argv(
        plan["command"],
        base=base_file.resolve(),
        output=expected_output,
        lora=lora_file.resolve(),
    )
    assert plan["metadata"]["dry_run"] is True
    assert plan["metadata"]["real_model_modified"] is False
    assert not expected_output.exists()
    assert runner.calls == []

    def execute_behavior(call):
        argv = call["argv"]
        output = Path(argv[argv.index("-o") + 1])
        output.write_bytes(b"baked-weights")
        return proc(stdout="quantized")

    execute_runner = RecordingRunner(execute_behavior)
    executed = CommandBakerAdapter(
        data_root=tmp_path, tela_bin="tela", dry_run=False, runner=execute_runner
    )
    baked = executed.bake(skill, request)
    assert baked["kind"] == "baked_checkpoint"
    assert baked["planned"] is False and baked["placeholder"] is False
    assert baked["model_sha256"] == hashlib.sha256(b"baked-weights").hexdigest()
    assert baked["size_bytes"] == len(b"baked-weights")
    _assert_baker_argv(
        baked["command"],
        base=base_file.resolve(),
        output=expected_output,
        lora=lora_file.resolve(),
    )
    assert baked["metadata"]["real_model_modified"] is True
    assert expected_output.read_bytes() == b"baked-weights"
    _assert_baker_argv(
        execute_runner.calls[0]["argv"],
        base=base_file.resolve(),
        output=expected_output,
        lora=lora_file.resolve(),
    )
    assert execute_runner.calls[0]["env"]["TMP"] == str((tmp_path / "temp").resolve())
    assert execute_runner.calls[0]["env"]["TELA_BAKER_QUANT"] == "int4"
    assert execute_runner.calls[0]["env"]["TELA_BAKER_FORMAT"] == "int4"
    assert execute_runner.calls[0]["env"]["TELA_BAKER_LORA"] == str(lora_file.resolve())
    assert baked["metadata"]["lora_path"] == "models/loras/trj_bake/lora.safetensors"
    assert baked["metadata"]["lora_sha256"] == lora_sha

    nvfp4 = CommandBakerAdapter(
        data_root=tmp_path, tela_bin="tela", dry_run=True, runner=runner
    )
    nvfp4_plan = nvfp4.bake(skill, {"quant": "nvfp4", "base_checkpoint": base_file.name})
    assert nvfp4_plan["command"][nvfp4_plan["command"].index("--format") + 1] == "nvfp4"
    assert nvfp4_plan["path"].endswith("/nvfp4.safetensors")

    unsupported = CommandBakerAdapter(
        data_root=tmp_path, tela_bin="tela", dry_run=True, runner=runner
    )
    with pytest.raises(TrainingFailed) as bad_quant:
        unsupported.bake(skill, request | {"quant": "int8"})
    assert bad_quant.value.code == "invalid_quant"

    no_lora = dict(skill)
    no_lora.pop("lora_path")
    with pytest.raises(TrainingFailed) as lora_missing:
        unsupported.bake(no_lora, request)
    assert lora_missing.value.code == "lora_missing"

    bad_sha = dict(skill, model_sha256="c" * 64)
    with pytest.raises(TrainingFailed) as sha_mismatch:
        unsupported.bake(bad_sha, request)
    assert sha_mismatch.value.code == "lora_sha_mismatch"

    empty_lora = lora_dir / "empty.safetensors"
    empty_lora.write_bytes(b"")
    empty_skill = dict(
        skill,
        lora_path="models/loras/trj_bake/empty.safetensors",
        model_sha256=hashlib.sha256(b"").hexdigest(),
    )
    with pytest.raises(TrainingFailed) as lora_empty:
        unsupported.bake(empty_skill, request)
    assert lora_empty.value.code == "lora_empty"

    for bad_lora_path in (
        "../escape.safetensors",
        str(tmp_path.parent / "outside.safetensors"),
        "C:/secret.safetensors",
    ):
        with pytest.raises(TrainingFailed) as escaped_lora:
            unsupported.bake(dict(skill, lora_path=bad_lora_path), request)
        assert escaped_lora.value.code == "invalid_path", bad_lora_path

    for bad_mode in ("ref", ""):
        bad_mode_adapter = CommandBakerAdapter(
            data_root=tmp_path,
            tela_bin="tela",
            dry_run=True,
            runner=runner,
            lora_mode=bad_mode,
        )
        with pytest.raises(TrainingFailed) as invalid_mode:
            bad_mode_adapter.bake(skill, request)
        assert invalid_mode.value.code == "invalid_lora_mode"
    monkeypatch.setenv("TELA_BAKER_LORA_MODE", "ref")
    with pytest.raises(TrainingFailed) as invalid_env_mode:
        CommandBakerAdapter(
            data_root=tmp_path, tela_bin="tela", dry_run=True, runner=runner
        ).bake(skill, request)
    assert invalid_env_mode.value.code == "invalid_lora_mode"
    monkeypatch.delenv("TELA_BAKER_LORA_MODE", raising=False)

    missing_models = CommandBakerAdapter(
        data_root=tmp_path,
        tela_bin="tela",
        dry_run=True,
        runner=runner,
        models_dir="models/missing",
    )
    with pytest.raises(TrainingFailed) as models_missing:
        missing_models.bake(skill, request)
    assert models_missing.value.code == "models_dir_missing"
    models_ok = CommandBakerAdapter(
        data_root=tmp_path,
        tela_bin="tela",
        dry_run=True,
        runner=runner,
        models_dir="models/h3",
    )
    models_plan = models_ok.bake(skill, request)
    models_flag = models_plan["command"].index("--models")
    assert _same_path(
        models_plan["command"][models_flag + 1],
        (tmp_path / "models" / "h3").resolve(),
    )

    qwen_skill = dict(skill, base_model="Qwen-Image-2.1")
    with pytest.raises(TrainingFailed) as incompatible:
        unsupported.bake(qwen_skill, request)
    assert incompatible.value.code == "incompatible_base"
    qwen_base = base_dir / "qwen_image_2.1_int8_convrot.safetensors"
    qwen_base.write_bytes(b"qwen-base")
    with pytest.raises(TrainingFailed) as incompatible2:
        unsupported.bake(skill, request | {"base_checkpoint": qwen_base.name})
    assert incompatible2.value.code == "incompatible_base"

    missing_base = CommandBakerAdapter(
        data_root=tmp_path, tela_bin="tela", dry_run=True, runner=runner
    )
    with pytest.raises(TrainingFailed) as missing:
        missing_base.bake(skill, request | {"base_checkpoint": "missing.safetensors"})
    assert missing.value.code == "base_checkpoint_missing"

    with pytest.raises(TrainingFailed) as traversal:
        missing_base.bake(skill, request | {"base_checkpoint": "../escape.safetensors"})
    assert traversal.value.code == "invalid_path"

    missing_exe = CommandBakerAdapter(
        data_root=tmp_path,
        tela_bin="tela",
        dry_run=False,
        runner=RecordingRunner(lambda call: (_ for _ in ()).throw(FileNotFoundError())),
    )
    with pytest.raises(TrainingFailed) as no_bin:
        missing_exe.bake(skill, request)
    assert no_bin.value.code == "baker_not_configured"

    failed_bake = CommandBakerAdapter(
        data_root=tmp_path,
        tela_bin="tela",
        dry_run=False,
        runner=RecordingRunner(lambda call: proc(returncode=1, stderr="quantize failed")),
    )
    with pytest.raises(TrainingFailed) as failed:
        failed_bake.bake(skill, request)
    assert failed.value.code == "baker_failed"
    assert "quantize failed" in failed.value.detail

    no_output = CommandBakerAdapter(
        data_root=tmp_path,
        tela_bin="tela",
        dry_run=False,
        runner=RecordingRunner(lambda call: proc()),
    )
    if expected_output.exists():
        expected_output.unlink()
    with pytest.raises(TrainingFailed) as missing_output:
        no_output.bake(skill, request)
    assert missing_output.value.code == "bake_output_missing"

    monkeypatch.setenv("TELA_BAKER_OUTPUT_DIR", "../escape")
    escaped = CommandBakerAdapter(
        data_root=tmp_path, tela_bin="tela", dry_run=True, runner=runner
    )
    with pytest.raises(TrainingFailed) as output_escape:
        escaped.bake(skill, request)
    assert output_escape.value.code == "invalid_path"


def test_core_training_gpu_lease_client_exclusive_hook():
    manager = GpuLeaseManager()
    client = CoreTrainingGpuLeaseClient(manager)
    lease = client.acquire("trj_1", vram_mb=80000, mode="exclusive")
    assert lease["mode"] == "exclusive"
    assert lease["lease_token"] in manager.active
    with pytest.raises(TrainingFailed) as busy:
        client.acquire("trj_2", vram_mb=80000, mode="exclusive")
    assert busy.value.code == "gpu_busy"
    assert client.release(lease["lease_token"]) is True
    assert lease["lease_token"] not in manager.active
    assert client.history[-1]["event"] == "release"
    assert client.history[-1]["released"] is True


def test_training_factory_defaults_command_mix_and_evaluator_fallback(tmp_path, monkeypatch):
    for name in (
        "TELA_TRAINING_ADAPTER",
        "TELA_TRAINER_ADAPTER",
        "TELA_EVALUATOR_ADAPTER",
        "TELA_BAKER_ADAPTER",
        "TELA_EVALUATOR_CMD",
        "TELA_TRAINER_CMD",
        "TELA_TRAINING_GPU_LEASE",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(data_root=tmp_path)
    assert resolve_training_modes(settings) == {
        "training": "mock",
        "trainer": "mock",
        "evaluator": "mock",
        "baker": "mock",
    }
    defaults = build_training_adapters(settings)
    assert isinstance(defaults.trainer, FakeTrainer)
    assert isinstance(defaults.evaluator, FakeEvaluator)
    assert isinstance(defaults.baker, FakeBaker)

    monkeypatch.setenv("TELA_TRAINING_ADAPTER", "command")
    monkeypatch.setenv("TELA_TRAINER_CMD", json.dumps(["trainer.py"]))
    monkeypatch.setenv("TELA_EVALUATOR_ADAPTER", "mock")
    mixed = build_training_adapters(settings)
    assert isinstance(mixed.trainer, CommandTrainerAdapter)
    assert isinstance(mixed.evaluator, FakeEvaluator)
    assert isinstance(mixed.baker, CommandBakerAdapter)

    monkeypatch.setenv("TELA_EVALUATOR_ADAPTER", "command")
    # Evaluator mode command without TELA_EVALUATOR_CMD falls back to FakeEvaluator.
    fallback = build_training_adapters(settings)
    assert isinstance(fallback.evaluator, FakeEvaluator)
    monkeypatch.setenv("TELA_EVALUATOR_CMD", json.dumps(["eval.py"]))
    configured = build_training_adapters(settings)
    assert isinstance(configured.evaluator, CommandEvaluatorAdapter)

    monkeypatch.setenv("TELA_TRAINING_GPU_LEASE", "core")
    core_lease = build_training_adapters(settings)
    assert isinstance(core_lease.gpu_lease, CoreTrainingGpuLeaseClient)

    monkeypatch.setenv("TELA_TRAINING_ADAPTER", "bogus")
    with pytest.raises(ValueError):
        resolve_training_modes(settings)
