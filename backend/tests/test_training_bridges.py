"""Tests for the training bridge CLIs and the real-subprocess adapter contract.

Covers ``scripts/adapters/ai_toolkit_trainer.py`` and
``scripts/adapters/training_eval.py``:

* ai-toolkit JSON config generation for Qwen-Image 2.1 and MiniMax-H3,
* dataset materialisation from a frozen Tela dataset manifest,
* a real subprocess smoke (fake ai-toolkit ``run.py`` + real
  ``CommandTrainerAdapter``) proving the JSONL/result.json contract end to end,
* the structural evaluator (safetensors header parsing, sha integrity, prompt
  set checks) through a real subprocess and ``CommandEvaluatorAdapter``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import struct
import sys
import time
from pathlib import Path

import pytest

from app.training import (
    CommandEvaluatorAdapter,
    CommandTrainerAdapter,
    TrainingFailed,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TRAINER_SCRIPT = REPO_ROOT / "scripts" / "adapters" / "ai_toolkit_trainer.py"
EVAL_SCRIPT = REPO_ROOT / "scripts" / "adapters" / "training_eval.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trainer_bridge = _load(TRAINER_SCRIPT, "tela_ai_toolkit_trainer_bridge")
eval_bridge = _load(EVAL_SCRIPT, "tela_training_eval_bridge")


def _write_safetensors(path: Path, tensors: dict[str, tuple[str, list[int], bytes]]) -> None:
    header: dict[str, object] = {}
    payload = bytearray()
    for name, (dtype, shape, data) in tensors.items():
        start = len(payload)
        payload.extend(data)
        header[name] = {
            "dtype": dtype,
            "shape": shape,
            "data_offsets": [start, len(payload)],
        }
    raw = json.dumps(header, separators=(",", ":")).encode("utf8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<Q", len(raw)) + raw + bytes(payload))


def _frozen_manifest(root: Path, items: list[dict]) -> Path:
    manifest = {
        "manifest_version": 1,
        "dataset_id": "ds_smoke",
        "name": "Smoke Dataset",
        "items": items,
        "splits": {
            "train": [item["id"] for item in items if item.get("split", "train") == "train"],
            "val": [item["id"] for item in items if item.get("split") == "val"],
        },
        "manifest_hash": "manifest-hash-smoke",
    }
    path = root / "manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "job_id": "trj_smoke",
                "manifest_hash": "manifest-hash-smoke",
                "dataset_id": "ds_smoke",
                "snapshot": manifest,
            }
        ),
        encoding="utf8",
    )
    return path


def test_ai_toolkit_build_config_qwen_and_h3(tmp_path):
    request = {
        "job_id": "trj_001",
        "config": {
            "steps": 4,
            "rank": 8,
            "alpha": 16,
            "lr": 0.0002,
            "batch": 2,
            "seed": 7,
        },
    }
    qwen = trainer_bridge.build_config(
        request,
        dataset_dir=tmp_path / "dataset",
        training_folder=tmp_path / "out",
        arch="qwen_image_2",
        base_model="Comfy-Org/Qwen-Image-2.1",
        trigger_word="mychar",
        env={},
    )
    assert qwen["job"] == "extension"
    config = qwen["config"]
    assert config["name"] == "tela_trj_001"
    process = config["process"][0]
    assert process["network"] == {"type": "lora", "linear": 8, "linear_alpha": 16}
    assert process["train"]["steps"] == 4
    assert process["train"]["batch_size"] == 2
    assert process["train"]["lr"] == 0.0002
    assert process["train"]["disable_sampling"] is True
    assert process["save"]["save_every"] == 4
    assert process["datasets"][0]["folder_path"] == str(tmp_path / "dataset")
    assert process["datasets"][0]["trigger_word"] == "mychar"
    assert process["model"] == {
        "name_or_path": "Comfy-Org/Qwen-Image-2.1",
        "arch": "qwen_image_2",
        "quantize": True,
        "quantize_te": True,
    }
    assert process["seed"] == 7

    h3 = trainer_bridge.build_config(
        request,
        dataset_dir=tmp_path / "dataset",
        training_folder=tmp_path / "out",
        arch="minimax_h3",
        base_model="Comfy-Org/MiniMax-H3",
        trigger_word="3dsrx",
        env={
            "TELA_AI_TOOLKIT_DIT_PATH": r"D:\models\dit.safetensors",
            "TELA_AI_TOOLKIT_TEXT_ENCODER_PATH": r"D:\models\te.safetensors",
            "TELA_AI_TOOLKIT_VIDEO_VAE_PATH": r"D:\models\v.safetensors",
            "TELA_AI_TOOLKIT_AUDIO_VAE_PATH": r"D:\models\a.safetensors",
            "TELA_AI_TOOLKIT_SAVE_EVERY": "2",
            "TELA_AI_TOOLKIT_SAMPLING": "1",
        },
    )
    h3_model = h3["config"]["process"][0]["model"]
    assert h3_model["arch"] == "minimax_h3"
    assert h3_model["quantize"] is True
    assert h3_model["qtype"] == "convrot8"
    assert h3_model["quantize_te"] is True
    assert h3_model["qtype_te"] == "nvfp4"
    assert h3_model["model_kwargs"] == {
        "partition": "fl2va_pruned",
        "dit_fl2va_pruned_path": r"D:\models\dit.safetensors",
        "text_encoder_path": r"D:\models\te.safetensors",
        "video_vae_path": r"D:\models\v.safetensors",
        "audio_vae_path": r"D:\models\a.safetensors",
    }
    assert h3["config"]["process"][0]["save"]["save_every"] == 2
    assert "disable_sampling" not in h3["config"]["process"][0]["train"]
    assert "sample" in h3["config"]["process"][0]


def test_ai_toolkit_prepare_dataset_materialises_media_and_captions(tmp_path):
    data_root = tmp_path
    image_one = data_root / "assets" / "one.png"
    image_two = data_root / "assets" / "two.jpg"
    image_one.parent.mkdir(parents=True)
    image_one.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    image_two.write_bytes(b"\xff\xd8\xff\xe0fake")
    manifest_path = _frozen_manifest(
        data_root,
        [
            {
                "id": "i1",
                "split": "train",
                "path": "assets/one.png",
                "caption": "white shirt portrait",
                "tags": ["a"],
            },
            {
                "id": "i2",
                "split": "train",
                "path": str(image_two),
                "caption": "mychar already tagged",
                "tags": [],
            },
            {"id": "i3", "split": "val", "path": "assets/one.png", "caption": "val"},
            {"id": "i4", "split": "train", "negative": True, "path": "assets/one.png"},
        ],
    )
    dataset_dir = tmp_path / "run" / "dataset"
    prepared = trainer_bridge._prepare_dataset(
        {"manifest_path": str(manifest_path), "data_root": str(data_root)},
        data_root=data_root,
        dataset_dir=dataset_dir,
        trigger_word="mychar",
    )
    assert len(prepared) == 2
    assert (dataset_dir / "0001.png").is_file()
    assert (dataset_dir / "0002.jpg").is_file()
    assert (dataset_dir / "0001.txt").read_text(encoding="utf8") == "mychar, white shirt portrait\n"
    assert (dataset_dir / "0002.txt").read_text(encoding="utf8") == "mychar already tagged\n"
    assert prepared[0]["source_path"] == str(image_one.resolve())

    bad_manifest = _frozen_manifest(
        tmp_path / "bad",
        [{"id": "i9", "split": "train", "path": "assets/missing.png", "caption": "x"}],
    )
    with pytest.raises(trainer_bridge.BridgeError) as excinfo:
        trainer_bridge._prepare_dataset(
            {"manifest_path": str(bad_manifest), "data_root": str(tmp_path)},
            data_root=tmp_path,
            dataset_dir=tmp_path / "bad" / "dataset",
            trigger_word="t",
        )
    assert excinfo.value.exit_code == 2
    assert "does not exist" in str(excinfo.value)

    outside = tmp_path.parent / "outside.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\noutside")
    escape_manifest = _frozen_manifest(
        tmp_path / "escape",
        [{"id": "i10", "split": "train", "path": str(outside), "caption": "x"}],
    )
    with pytest.raises(trainer_bridge.BridgeError) as escape:
        trainer_bridge._prepare_dataset(
            {"manifest_path": str(escape_manifest), "data_root": str(tmp_path)},
            data_root=tmp_path,
            dataset_dir=tmp_path / "escape" / "dataset",
            trigger_word="t",
        )
    assert escape.value.exit_code == 2
    assert "escapes data_root" in str(escape.value)


def _make_fake_ai_toolkit(root: Path) -> Path:
    """Create a fake ai-toolkit checkout that writes a tiny LoRA."""

    if os.name == "nt":
        python_dir = root / ".venv" / "Scripts"
        python_dir.mkdir(parents=True)
        python_exe = python_dir / "python.exe"
        try:
            python_exe.symlink_to(Path(sys.executable))
        except OSError:
            pytest.skip("Windows fake ai-toolkit venv needs symlink privileges")
        # A Windows venv python (redirector) needs the sibling pyvenv.cfg to
        # locate its base installation; without it the child exits 106.
        (root / ".venv" / "pyvenv.cfg").write_text(
            f"home = {Path(sys.base_prefix)}\n"
            "include-system-site-packages = false\n"
            f"version = {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}\n",
            encoding="utf8",
        )
    else:
        python_dir = root / ".venv" / "bin"
        python_dir.mkdir(parents=True)
        (python_dir / "python").symlink_to(Path(sys.executable))
    (root / "run.py").write_text(
        "\n".join(
            [
                "import json, pathlib, sys",
                "cfg = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf8'))",
                "conf = cfg['config']",
                "name = conf['name']",
                "proc = conf['process'][0]",
                "folder = pathlib.Path(proc['training_folder']) / name",
                "folder.mkdir(parents=True, exist_ok=True)",
                "steps = int(proc['train']['steps'])",
                "print('Caching text embeddings to disk: 100%|##| 2/2 [00:00<00:00, 99.0it/s]', flush=True)",
                "for step in range(1, steps + 1):",
                "    print(f'{name}: {int(step / steps * 100)}%|#| {step}/{steps} [00:00, 1.0it/s]', flush=True)",
                "step_file = folder / f'{name}_000000001.safetensors'",
                "step_file.write_bytes(b'fake-step-checkpoint')",
                "print(f'Saved checkpoint to {step_file}', flush=True)",
                "final = folder / f'{name}.safetensors'",
                "final.write_bytes(b'fake-loRA-weights')",
                "print(f'Saved checkpoint to {final}', flush=True)",
            ]
        )
        + "\n",
        encoding="utf8",
    )
    return root


def test_ai_toolkit_trainer_real_subprocess_through_command_adapter(tmp_path, monkeypatch):
    data_root = tmp_path
    image = data_root / "assets" / "shot.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\x89PNG\r\n\x1a\nfake-image")
    manifest_path = _frozen_manifest(
        data_root,
        [
            {
                "id": "i1",
                "split": "train",
                "path": "assets/shot.png",
                "caption": "ollie on the beach",
                "tags": ["ollie"],
            }
        ],
    )
    fake_root = _make_fake_ai_toolkit(tmp_path / "fake-aitk")
    for name in (
        "TELA_AI_TOOLKIT_ROOT",
        "TELA_AI_TOOLKIT_PYTHON",
        "TELA_AI_TOOLKIT_ARCH",
        "TELA_AI_TOOLKIT_BASE",
        "TELA_AI_TOOLKIT_TRIGGER",
        "TELA_AI_TOOLKIT_SAVE_EVERY",
        "TELA_AI_TOOLKIT_SAMPLING",
        "TELA_AI_TOOLKIT_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TELA_AI_TOOLKIT_ROOT", str(fake_root))
    monkeypatch.setenv("TELA_AI_TOOLKIT_ARCH", "qwen_image_2")
    monkeypatch.setenv("TELA_AI_TOOLKIT_BASE", "Comfy-Org/Qwen-Image-2.1")
    monkeypatch.setenv("TELA_AI_TOOLKIT_SAVE_EVERY", "1")

    adapter = CommandTrainerAdapter(
        data_root=data_root,
        command=[
            sys.executable,
            str(TRAINER_SCRIPT),
            "--request",
            "{request_json}",
        ],
        workdir="training/runs",
        timeout=120,
    )
    job = {
        "id": "trj_bridge",
        "dataset_id": "ds_smoke",
        "manifest_hash": "manifest-hash-smoke",
        "config_hash": "config-hash-smoke",
        "config": {"steps": 2, "rank": 8, "alpha": 16, "lr": 0.0001, "batch": 1, "seed": 42},
        "base_model": "Comfy-Org/Qwen-Image-2.1",
        "base_checkpoint": "qwen_image_2.1_int8_convrot.safetensors",
        "skill_type": "style",
        "skill_name": "ollie_style",
        "latest_checkpoint": None,
    }
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))["snapshot"]
    prepared = adapter.prepare(job, manifest)
    emitted: list[tuple[str, dict]] = []
    result = adapter.run(job, prepared, lambda kind, payload: emitted.append((kind, payload)))
    assert result.status == "succeeded"
    assert result.metrics["simulated"] is False
    assert result.metrics["trainer_mode"] == "command"
    assert result.metrics["steps"] == 2
    assert result.metrics["configured_steps"] == 2
    assert result.checkpoint_count >= 1
    assert result.model_sha256 == hashlib.sha256(b"fake-loRA-weights").hexdigest()
    assert result.artifact["placeholder"] is False
    assert result.artifact["path"].endswith("training/runs/trj_bridge/output/lora.safetensors")
    run_dir = Path(prepared["run_dir"])
    artifact = run_dir / "output" / "lora.safetensors"
    assert artifact.read_bytes() == b"fake-loRA-weights"
    assert (run_dir / "result.json").is_file()
    ai_config = json.loads((run_dir / "ai_toolkit_config.json").read_text(encoding="utf8"))
    assert ai_config["config"]["name"] == "tela_trj_bridge"
    assert ai_config["config"]["process"][0]["train"]["steps"] == 2
    assert (run_dir / "dataset" / "0001.png").is_file()
    assert (run_dir / "dataset" / "0001.txt").read_text(encoding="utf8").startswith("ollie_style")
    assert (run_dir / "ai_toolkit.log").is_file()
    progress = [payload for kind, payload in emitted if kind == "progress"]
    assert [item["step"] for item in progress] == [1, 2]
    assert progress[-1]["progress"] == 100.0
    checkpoints = [payload for kind, payload in emitted if kind == "checkpoint"]
    assert checkpoints
    assert {item["step"] for item in checkpoints} == {1, 2}
    assert all(item["placeholder"] is False for item in checkpoints)
    assert result.env_lock["artifact_sha256"] == result.model_sha256


def test_ai_toolkit_trainer_dry_run_cli(tmp_path):
    data_root = tmp_path
    image = data_root / "one.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    manifest_path = _frozen_manifest(
        data_root,
        [{"id": "i1", "split": "train", "path": "one.png", "caption": "hello"}],
    )
    run_dir = data_root / "run"
    request = {
        "job_id": "trj_dry",
        "config": {"steps": 1, "rank": 4, "alpha": 4},
        "manifest_path": str(manifest_path),
        "data_root": str(data_root),
        "run_dir": str(run_dir),
        "output_dir": str(run_dir / "output"),
        "checkpoint_dir": str(run_dir / "checkpoints"),
    }
    fake_root = _make_fake_ai_toolkit(tmp_path / "fake-aitk")
    request_path = data_root / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf8")
    import subprocess

    completed = subprocess.run(
        [
            sys.executable,
            str(TRAINER_SCRIPT),
            "--request",
            str(request_path),
            "--root",
            str(fake_root),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    plan = json.loads(completed.stdout.strip().splitlines()[-1])
    assert plan["type"] == "plan"
    assert plan["dry_run"] is True
    assert plan["steps"] == 1
    assert Path(plan["config_path"]).is_file()
    assert not (run_dir / "result.json").exists()


def test_step_file_regex_ignores_timestamp_suffixed_job_names():
    assert trainer_bridge._STEP_FILE_RE.search("tela_trj_1_000001800.safetensors")
    assert not trainer_bridge._STEP_FILE_RE.search(
        "tela_trj_h3_smoke_20261222053009.safetensors"
    )


def test_ai_toolkit_build_config_invalid_numbers_raise_request_error(tmp_path):
    base = {
        "job_id": "trj_badcfg",
        "config": {},
    }
    for bad_config in (
        {"steps": "many"},
        {"steps": 0},
        {"rank": True},
        {"lr": "fast"},
        {"save_every": "often"},
    ):
        request = {**base, "config": bad_config}
        with pytest.raises(trainer_bridge.BridgeError) as excinfo:
            trainer_bridge.build_config(
                request,
                dataset_dir=tmp_path / "dataset",
                training_folder=tmp_path / "out",
                arch="qwen_image_2",
                base_model="Comfy-Org/Qwen-Image-2.1",
                trigger_word="t",
                env={},
            )
        assert excinfo.value.exit_code == 2


def test_ai_toolkit_child_env_falls_back_to_data_root_hf_and_cache_dir(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(trainer_bridge, "_WINDOWS_HF_CANDIDATES", ())
    monkeypatch.delenv("TELA_AI_TOOLKIT_HF_HOME", raising=False)
    monkeypatch.delenv("TELA_AI_TOOLKIT_CACHE_DIR", raising=False)
    monkeypatch.delenv("TELA_AI_TOOLKIT_HF_ENDPOINT", raising=False)
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    root = _make_fake_ai_toolkit(tmp_path / "aitk")
    child = trainer_bridge._child_env(
        request={},
        data_root=tmp_path,
        root=root,
        env={},
    )
    if os.name == "nt" and not str(tmp_path).isascii():
        expected_cache = root / ".tela-cache"
    else:
        expected_cache = tmp_path / "cache"
    expected_hf = expected_cache / "hf"
    assert child["HF_HOME"] == str(expected_hf)
    assert expected_hf.is_dir()
    assert child["HF_HUB_CACHE"] == str(expected_hf / "hub")
    assert child["TRITON_CACHE_DIR"] == str(expected_cache / "triton")
    assert child["TORCHINDUCTOR_CACHE_DIR"] == str(expected_cache / "torchinductor")

    custom_cache = tmp_path / "ascii-cache"
    child2 = trainer_bridge._child_env(
        request={},
        data_root=tmp_path,
        root=root,
        env={"TELA_AI_TOOLKIT_CACHE_DIR": str(custom_cache)},
    )
    assert child2["HF_HOME"] == str(custom_cache / "hf")
    assert child2["TRITON_CACHE_DIR"] == str(custom_cache / "triton")


def test_ai_toolkit_run_child_timeout_kills_silent_child(tmp_path):
    root = tmp_path / "slow-aitk"
    root.mkdir()
    (root / "run.py").write_text(
        "import time\nprint('started', flush=True)\ntime.sleep(30)\n",
        encoding="utf8",
    )
    log_path = tmp_path / "slow.log"
    started = time.time()
    with pytest.raises(trainer_bridge.BridgeError) as excinfo:
        trainer_bridge._run_child(
            [sys.executable, "run.py"],
            cwd=root,
            env=dict(os.environ),
            log_path=log_path,
            total_steps=1,
            output_root=tmp_path / "out",
            timeout=0.5,
            run_name="slow",
        )
    elapsed = time.time() - started
    assert excinfo.value.exit_code == 3
    assert "timed out" in str(excinfo.value)
    assert elapsed < 10
    assert "started" in log_path.read_text(encoding="utf8")


def test_training_eval_structural_metrics_and_cli(tmp_path):
    artifact = tmp_path / "models" / "loras" / "lora.safetensors"
    _write_safetensors(
        artifact,
        {
            "blocks.0.attn.lora_down.weight": ("F16", [4, 8], b"\x00" * 64),
            "blocks.0.attn.lora_up.weight": ("F16", [8, 4], b"\x00" * 64),
            "blocks.1.mlp.lora_A.weight": ("BF16", [2, 16], b"\x00" * 64),
            "blocks.1.mlp.lora_B.weight": ("BF16", [16, 2], b"\x00" * 64),
        },
    )
    sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    prompts = [f"3dsrx, Ollie scene number {index}." for index in range(10)]
    payload = {
        "job_id": "trj_bridge",
        "skill_id": "skl_1",
        "model_sha256": sha,
        "trigger_word": "3dsrx",
        "data_root": str(tmp_path),
        "artifact_path": "models/loras/lora.safetensors",
        "eval_set": prompts,
        "sample_count": len(prompts),
        "seed": 123,
        "eval_set_hash": "eval-hash",
    }
    result = eval_bridge.evaluate_request(payload)
    assert result["metrics"] == {
        "structural_artifact_integrity": 1.0,
        "structural_lora_pair_consistency": 1.0,
        "structural_trigger_coverage": 1.0,
        "structural_prompt_set_validation": 1.0,
    }
    assert result["proxy_quality_scores"] == {
        "style_consistency": 1.0,
        "character_consistency": 1.0,
        "qa_pass_rate": 1.0,
        "fail_recall": 1.0,
    }
    assert result["score_grade"] == "structural"
    assert result["quality_judgement"] is False
    assert result["structural_only"] is True
    assert "style_consistency" not in result["metrics"]
    assert result["sample_count"] == 10
    assert result["seed"] == 123
    assert result["ab_blind_review_required"] is True
    assert result["ab_blind_review_completed"] is False
    details = result["details"]
    assert details["method"] == "structural_smoke_v1"
    assert details["score_grade"] == "structural"
    assert details["quality_judgement"] is False
    assert details["tensor_summary"]["tensor_count"] == 4
    assert details["tensor_summary"]["lora_pairs"] == 2
    assert details["tensor_summary"]["lora_pairs_consistent"] == 2
    assert details["artifact"]["sha_matches"] is True
    assert all(item["ok"] for item in details["checks"])
    assert details["evaluated_at"] != payload["seed"]
    assert "T" in details["evaluated_at"]

    with pytest.raises(eval_bridge.EvalError) as mismatch:
        eval_bridge.evaluate_request(payload | {"model_sha256": "0" * 64})
    assert mismatch.value.exit_code == 3
    assert "sha256 mismatch" in str(mismatch.value)

    no_trigger = list(prompts)
    no_trigger[0] = "a beach scene without the word"
    partial = eval_bridge.evaluate_request(payload | {"eval_set": no_trigger})
    assert partial["metrics"]["structural_trigger_coverage"] == 0.9
    assert partial["proxy_quality_scores"]["character_consistency"] == 0.9

    broken = tmp_path / "broken.safetensors"
    broken.write_bytes(b"not-a-safetensors-file")
    with pytest.raises(eval_bridge.EvalError) as broken_error:
        eval_bridge.evaluate_request(
            payload
            | {
                "artifact_path": "broken.safetensors",
                "model_sha256": hashlib.sha256(broken.read_bytes()).hexdigest(),
            }
        )
    assert broken_error.value.exit_code == 3
    assert "invalid safetensors" in str(broken_error.value)

    empty = tmp_path / "empty.safetensors"
    empty.write_bytes(b"")
    with pytest.raises(eval_bridge.EvalError) as empty_error:
        eval_bridge.evaluate_request(
            payload
            | {
                "artifact_path": "empty.safetensors",
                "model_sha256": hashlib.sha256(b"").hexdigest(),
            }
        )
    assert empty_error.value.exit_code == 3
    assert "empty" in str(empty_error.value)

    with pytest.raises(eval_bridge.EvalError) as escape_error:
        eval_bridge.evaluate_request(payload | {"artifact_path": "../outside.safetensors"})
    assert escape_error.value.exit_code == 3
    assert "escapes" in str(escape_error.value)

    import subprocess

    out_path = tmp_path / "metrics.json"
    request_path = tmp_path / "eval_request.json"
    request_path.write_text(json.dumps(payload), encoding="utf8")
    completed = subprocess.run(
        [
            sys.executable,
            str(EVAL_SCRIPT),
            "--request",
            str(request_path),
            "--out-path",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    stdout_summary = json.loads(completed.stdout.strip())
    assert stdout_summary["metrics"]["structural_artifact_integrity"] == 1.0
    written = json.loads(out_path.read_text(encoding="utf8"))
    assert written["metrics"] == result["metrics"]
    assert written["details"]["method"] == "structural_smoke_v1"
    assert written["score_grade"] == "structural"
    assert written["quality_judgement"] is False

    bad_request = tmp_path / "bad_eval_request.json"
    bad_request.write_text(
        json.dumps(payload | {"model_sha256": "0" * 64}), encoding="utf8"
    )
    failed = subprocess.run(
        [
            sys.executable,
            str(EVAL_SCRIPT),
            "--request",
            str(bad_request),
            "--out-path",
            str(tmp_path / "bad_metrics.json"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert failed.returncode == 3
    assert "sha256 mismatch" in failed.stderr
    assert not (tmp_path / "bad_metrics.json").exists()


def test_training_eval_real_subprocess_through_command_evaluator(tmp_path, monkeypatch):
    data_root = tmp_path
    artifact = data_root / "training" / "runs" / "trj_eval" / "output" / "lora.safetensors"
    _write_safetensors(
        artifact,
        {
            "blocks.0.attn.lora_down.weight": ("F16", [4, 8], b"\x00" * 64),
            "blocks.0.attn.lora_up.weight": ("F16", [8, 4], b"\x00" * 64),
        },
    )
    sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
    adapter = CommandEvaluatorAdapter(
        data_root=data_root,
        command=[
            sys.executable,
            str(EVAL_SCRIPT),
            "--request",
            "{request_json}",
            "--out-path",
            "{out_path}",
        ],
        timeout=60,
    )
    job = {
        "id": "trj_eval",
        "artifact_json": json.dumps(
            {"kind": "lora", "path": "training/runs/trj_eval/output/lora.safetensors", "model_sha256": sha}
        ),
        "model_sha256": sha,
        "skill_type": "style",
        "base_model": "Comfy-Org/Qwen-Image-2.1",
        "base_checkpoint": "qwen_image_2.1_int8_convrot.safetensors",
        "dataset_id": "ds_smoke",
    }
    request = {
        "skill_id": "skl_eval",
        "trigger_word": "3dsrx",
        "eval_set": [f"3dsrx, prompt {index}" for index in range(10)],
        "sample_count": 10,
        "seed": 321,
        "eval_set_hash": "hash-321",
        "baseline_metrics": None,
    }
    result = adapter.evaluate(job, request)
    assert result["metrics"] == {}
    assert result["structural_metrics"] == {
        "structural_artifact_integrity": 1.0,
        "structural_lora_pair_consistency": 1.0,
        "structural_trigger_coverage": 1.0,
        "structural_prompt_set_validation": 1.0,
    }
    assert result["evaluation_grade"] == "structural"
    assert result["quality_judgement"] is False
    assert result["structural_only"] is True
    assert result["structural_promote_override"] is False
    assert result["seed"] == 321
    assert result["eval_set_hash"] == "hash-321"
    assert result["evaluator"]["command"] is True
    assert result["evaluator"]["evaluation_grade"] == "structural"
    assert result["evaluator"]["quality_judgement"] is False
    assert result["evaluator"]["structural_only"] is True
    assert result["ab_blind_review_required"] is True
    assert result["self_evaluated"] is False
    run_request = json.loads(
        (data_root / "training" / "evals" / "runs").glob("eval_*/request.json").__next__().read_text(
            encoding="utf8"
        )
    )
    assert run_request["trigger_word"] == "3dsrx"
    assert run_request["artifact_path"] == "training/runs/trj_eval/output/lora.safetensors"
    assert run_request["model_sha256"] == sha

    # Explicit opt-in turns the proxy values into quality-named smoke scores.
    monkeypatch.setenv("TELA_EVALUATOR_ALLOW_STRUCTURAL_PROMOTE", "1")
    overridden = adapter.evaluate(job, request)
    assert overridden["metrics"] == {
        "style_consistency": 1.0,
        "character_consistency": 1.0,
        "qa_pass_rate": 1.0,
        "fail_recall": 1.0,
    }
    assert overridden["structural_promote_override"] is True
    assert overridden["structural_only"] is True
    assert overridden["evaluation_grade"] == "structural"
    assert overridden["evaluator"]["structural_promote_override"] is True

    # A swapped/corrupted artifact must fail the evaluator subprocess.
    bad_job = dict(job, model_sha256="0" * 64)
    with pytest.raises(TrainingFailed) as failed_eval:
        adapter.evaluate(bad_job, request)
    assert failed_eval.value.code == "evaluator_failed"
    assert "sha256 mismatch" in failed_eval.value.detail or "exited with 3" in failed_eval.value.detail


def test_command_trainer_request_contract_includes_data_root_and_env(tmp_path):
    captured: dict = {}

    class Runner:
        def __call__(self, argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
            captured["argv"] = list(argv)
            captured["stdin"] = json.loads(stdin_data)
            captured["env"] = dict(env or {})
            from app.jobs.subprocess_runner import ProcessResult

            return ProcessResult(args=(), returncode=1, stdout="", stderr="boom", duration=0.01)

    adapter = CommandTrainerAdapter(
        data_root=tmp_path,
        command=["trainer.py", "--request", "{request_json}"],
        runner=Runner(),
        workdir="training/runs",
    )
    job = {
        "id": "trj_contract",
        "dataset_id": "ds_1",
        "manifest_hash": "mh",
        "config_hash": "ch",
        "config": {"steps": 1},
        "base_model": "b",
        "base_checkpoint": "c",
        "skill_type": "style",
        "skill_name": "s",
    }
    prepared = adapter.prepare(job, {"manifest_hash": "mh", "items": []})
    with pytest.raises(TrainingFailed):
        adapter.run(job, prepared, lambda kind, payload: None)
    assert captured["stdin"]["data_root"] == str(tmp_path.resolve())
    assert captured["env"]["TELA_TRAINER_DATA_ROOT"] == str(tmp_path.resolve())
    assert (Path(prepared["run_dir"]) / "request.json").is_file()
    assert os.path.isabs(captured["argv"][2])
