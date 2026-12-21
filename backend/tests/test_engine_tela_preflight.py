"""Preflight tests for tela serve presets / H3 model families (#57d)."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from app.engine.tela_preflight import (
    COMPATIBLE_FL2VA_CHECKPOINT_HINT,
    COMPATIBLE_PRESET_HINT,
    EXPECTED_FAMILY,
    EXPECTED_H3_BLOCKS,
    FAMILY_COMFY_REF2VA_V2,
    FAMILY_COMFY_UNKNOWN,
    build_serve_command,
    classify_h3_model_family,
    collect_block_indices,
    detect_missing_block,
    detect_trim_block_count,
    main,
    parse_preset_text,
    preflight_preset,
    preflight_serve_profile,
    read_safetensors_header,
    run_preflight_serve,
)


def _write_safetensors(path: Path, tensor_names: list[str]) -> Path:
    header = {
        name: {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}
        for name in tensor_names
    }
    raw = json.dumps(header).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(struct.pack("<Q", len(raw)))
        handle.write(raw)
        handle.write(b"\x00\x00")
    return path


def _preset(path: Path, checkpoint: str, *, lora: str = "none") -> Path:
    path.write_text(
        "# test preset\n"
        f"checkpoint={checkpoint}\n"
        f"lora={lora}\n"
        "knots=1.0,0.5,0.0\n"
        "spark=on\n",
        encoding="utf-8",
    )
    return path


def _models(tmp_path: Path) -> Path:
    models = tmp_path / "models" / "h3"
    (models / "diffusion_models").mkdir(parents=True)
    (models / "loras").mkdir(parents=True)
    (models / "vae").mkdir(parents=True)
    return models


def test_parse_preset_text_and_errors():
    values = parse_preset_text(
        "# comment\ncheckpoint='good.safetensors'\nlora=none\nspark=on\n"
    )
    assert values == {"checkpoint": "good.safetensors", "lora": "none", "spark": "on"}
    assert parse_preset_text("# only a comment\nspark=on\n") == {"spark": "on"}
    with pytest.raises(ValueError, match="expected key=value"):
        parse_preset_text("checkpoint=a.safetensors\nnot a pair\n")


def test_classify_h3_model_family():
    good = classify_h3_model_family(
        ["adaln_t_table", "blocks.0.attn.qkv_proj.weight_scale"]
    )
    assert good == (EXPECTED_FAMILY, True, False)
    bad = classify_h3_model_family(
        [
            "model.diffusion_model.time_embedder.weight",
            "model.diffusion_model.blocks.0.adaln_proj.linear.weight_scale",
        ]
    )
    assert bad == (FAMILY_COMFY_REF2VA_V2, False, True)
    assert classify_h3_model_family(["foo.bar"]) == ("unknown", False, False)
    assert classify_h3_model_family(
        ["model.diffusion_model.foo.weight"]
    ) == ("h3-comfy-unknown", False, False)


def _trim_tensor_names(blocks: int = 42) -> list[str]:
    names = ["adaln_t_table"]
    for index in range(blocks):
        names.append(f"blocks.{index}.attn.qkv_proj.weight_scale")
        names.append(f"blocks.{index}.mlp.fc1.weight_scale")
    # Refiner blocks must not be mistaken for main diffusion blocks.
    names.append("token_refiner.blocks.0.attn.qkv_proj.weight_scale")
    names.append("token_refiner.blocks.1.attn.qkv_proj.weight_scale")
    return names


def _h3_tensor_names(blocks: int = EXPECTED_H3_BLOCKS) -> list[str]:
    names = ["adaln_t_table"]
    for index in range(blocks):
        names.append(f"blocks.{index}.attn.tag.weight_scale")
    return names


def test_collect_and_detect_trim_block_layout():
    names = _trim_tensor_names(42)
    indices = collect_block_indices(names)
    assert indices == tuple(range(42))
    assert detect_trim_block_count(indices) == 42
    assert detect_trim_block_count(tuple(range(EXPECTED_H3_BLOCKS))) is None
    assert detect_trim_block_count((0,)) is None
    assert detect_missing_block(indices) == 42
    assert detect_missing_block(tuple(i for i in range(50) if i != 7)) == 7
    assert detect_missing_block(tuple(range(EXPECTED_H3_BLOCKS))) is None
    assert detect_missing_block((0,)) is None
    # Prefixed Comfy-style block names are also inspected.
    prefixed = collect_block_indices(
        [
            "model.diffusion_model.blocks.0.attn.weight",
            "model.diffusion_model.blocks.41.attn.weight",
        ]
    )
    assert prefixed == (0, 41)
    assert detect_trim_block_count(prefixed) is None  # non-contiguous


def test_preflight_rejects_42_block_trim_checkpoint(tmp_path):
    models = _models(tmp_path)
    checkpoint = _write_safetensors(
        models / "diffusion_models" / "fastvideo_fasth3_trim_8step_int8_convrot.safetensors",
        _trim_tensor_names(42),
    )
    preset = _preset(
        tmp_path / "fasth3-trim.txt",
        checkpoint.name,
        lora="3dsrx_3d_animation_style_h3.safetensors:1",
    )
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is False
    assert result.code == "trim_checkpoint_unsupported"
    assert result.actual_family == EXPECTED_FAMILY
    assert result.block_count == 42
    assert result.expected_block_count == EXPECTED_H3_BLOCKS
    assert result.missing_block == 42
    assert result.block_indices[-1] == 41
    error = result.error or ""
    assert "42 个主 blocks" in error and "blocks.42" in error
    assert "50-block" in error and "trim checkpoint" in error
    assert COMPATIBLE_FL2VA_CHECKPOINT_HINT in error
    assert "no tensor blocks.42" in error
    assert result.hints
    assert any(COMPATIBLE_FL2VA_CHECKPOINT_HINT in hint for hint in result.hints)

    doc = result.to_dict()
    assert doc["block_indices"] == list(range(42))
    assert doc["missing_block"] == 42
    assert doc["hints"]

    calls: list[list[str]] = []
    bad_result, bad_code = run_preflight_serve(
        preset,
        models_dir=models,
        runner=lambda argv: calls.append(list(argv)) or 0,
    )
    assert bad_result.ok is False and bad_code == 2
    assert calls == []

    serve_result = preflight_serve_profile(
        type(
            "Profile",
            (),
            {
                "preset": str(preset),
                "checkpoint": None,
                "models_dir": str(models),
                "env": (),
                "loras": (),
            },
        )()
    )
    assert serve_result is not None
    assert serve_result.ok is False
    assert serve_result.code == "trim_checkpoint_unsupported"


def test_preflight_accepts_50_block_tela_checkpoint(tmp_path):
    models = _models(tmp_path)
    checkpoint = _write_safetensors(
        models / "diffusion_models" / "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
        _h3_tensor_names(EXPECTED_H3_BLOCKS),
    )
    preset = _preset(
        tmp_path / "m0-fl2va-pruned-int8.txt",
        checkpoint.name,
        lora="3dsrx_3d_animation_style_h3.safetensors:1",
    )
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is True and result.error is None
    assert result.block_count == EXPECTED_H3_BLOCKS
    assert result.missing_block is None
    assert result.block_indices == tuple(range(EXPECTED_H3_BLOCKS))


def test_preflight_rejects_missing_middle_block_and_trim_without_adaln(tmp_path):
    models = _models(tmp_path)
    missing_middle = _write_safetensors(
        models / "diffusion_models" / "missing-block.safetensors",
        ["adaln_t_table"]
        + [
            f"blocks.{index}.attn.qkv_proj.weight_scale"
            for index in range(EXPECTED_H3_BLOCKS)
            if index != 7
        ],
    )
    result = preflight_preset(
        _preset(tmp_path / "missing-middle.txt", missing_middle.name),
        models_dir=models,
    )
    assert result.ok is False
    assert result.code == "trim_checkpoint_unsupported"
    assert result.block_count == 49
    assert result.missing_block == 7
    error = result.error or ""
    assert "主 blocks 不完整" in error
    assert "blocks.7" in error and "no tensor blocks.7" in error

    # A trim checkpoint from a recognised Comfy H3 family without adaln_t_table
    # must report the trim layout instead of the generic incompatible family hint.
    no_adaln = _write_safetensors(
        models / "diffusion_models" / "trim-no-adaln.safetensors",
        [
            f"model.diffusion_model.blocks.{index}.attn.qkv_proj.weight_scale"
            for index in range(42)
        ],
    )
    trim_result = preflight_preset(
        _preset(tmp_path / "trim-no-adaln.txt", no_adaln.name),
        models_dir=models,
    )
    assert trim_result.ok is False
    assert trim_result.code == "trim_checkpoint_unsupported"
    assert trim_result.actual_family == FAMILY_COMFY_UNKNOWN
    assert trim_result.block_count == 42
    assert trim_result.missing_block == 42
    assert "no tensor blocks.42" in (trim_result.error or "")
    assert "h3-comfy-unknown" in (trim_result.error or "")
    assert "兜底" in (trim_result.error or "")


@pytest.mark.parametrize("block_count", [4, 42, 49])
def test_preflight_unknown_family_contiguous_bare_blocks_fails_open(
    tmp_path, block_count
):
    models = _models(tmp_path)
    unknown = _write_safetensors(
        models / "diffusion_models" / f"unknown-{block_count}-blocks.safetensors",
        [
            f"blocks.{index}.attn.qkv_proj.weight_scale"
            for index in range(block_count)
        ]
        + ["final_layer.weight"],
    )
    preset = _preset(tmp_path / f"unknown-{block_count}.txt", unknown.name)

    # CLI preset diagnosis does not misclassify the unknown family as a trim
    # checkpoint; it falls through to the generic family mismatch.
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is False
    assert result.code == "incompatible_model_family"
    assert result.actual_family == "unknown"
    assert result.block_count == block_count
    assert result.missing_block is None
    assert "trim checkpoint" not in (result.error or "")

    # Serve preflight is fail-open for unknown families: the manager lets the
    # engine report the incompatibility instead of blocking the spawn.
    serve_result = preflight_serve_profile(
        _serve_profile(preset=str(preset), models_dir=models)
    )
    assert serve_result is None
    checkpoint_result = preflight_serve_profile(
        _serve_profile(checkpoint=unknown.name, models_dir=models)
    )
    assert checkpoint_result is None


def test_preflight_serve_profile_checkpoint_mode_and_missing_files(tmp_path):
    models = _models(tmp_path)
    trim = _write_safetensors(
        models / "diffusion_models" / "fastvideo_fasth3_trim_8step_int8_convrot.safetensors",
        _trim_tensor_names(42),
    )
    profile = type(
        "Profile",
        (),
        {
            "preset": None,
            "checkpoint": trim.name,
            "models_dir": str(models),
            "env": (),
            "loras": (),
        },
    )()
    result = preflight_serve_profile(profile)
    assert result is not None and result.ok is False
    assert result.code == "trim_checkpoint_unsupported"
    assert result.missing_block == 42

    missing = type(
        "Profile",
        (),
        {
            "preset": "D:/does/not/exist/preset.txt",
            "checkpoint": "not-on-disk.safetensors",
            "models_dir": str(models),
            "env": (),
            "loras": (),
        },
    )()
    assert preflight_serve_profile(missing) is None


def _serve_profile(preset=None, checkpoint=None, models_dir=None):
    return type(
        "Profile",
        (),
        {
            "preset": preset,
            "checkpoint": checkpoint,
            "models_dir": str(models_dir) if models_dir is not None else None,
            "env": (),
            "loras": (),
        },
    )()


def test_preflight_serve_profile_fails_open_for_uninspectable_or_unknown(tmp_path):
    models = _models(tmp_path)
    corrupt = models / "diffusion_models" / "broken-or-gguf.safetensors"
    corrupt.write_bytes(b"GGUF\x03\x00\x00\x00not-json")
    assert (
        preflight_serve_profile(
            _serve_profile(checkpoint=corrupt.name, models_dir=models)
        )
        is None
    )
    assert (
        preflight_serve_profile(
            _serve_profile(
                preset=str(_preset(tmp_path / "corrupt.txt", corrupt.name)),
                models_dir=models,
            )
        )
        is None
    )

    unknown = _write_safetensors(
        models / "diffusion_models" / "unknown-family.safetensors",
        ["foo.weight", "bar.weight"],
    )
    assert (
        preflight_serve_profile(
            _serve_profile(checkpoint=unknown.name, models_dir=models)
        )
        is None
    )

    invalid_preset = tmp_path / "invalid.txt"
    invalid_preset.write_text(
        "checkpoint=unknown-family.safetensors\nnot-a-key-value-pair\n",
        encoding="utf-8",
    )
    assert (
        preflight_serve_profile(
            _serve_profile(preset=str(invalid_preset), models_dir=models)
        )
        is None
    )


def test_preflight_accepts_single_tensor_adapter(tmp_path):
    models = _models(tmp_path)
    checkpoint = _write_safetensors(
        models / "diffusion_models" / "minimax_h3_ref2va_pruned_int8_convrot.safetensors",
        ["adaln_t_table", "blocks.0.attn.qkv_proj.weight_scale"],
    )
    preset = _preset(
        tmp_path / "m0-ref2va-pruned-int8.txt",
        checkpoint.name,
        lora="pika_h3_flex_ref2va_v1_bf16.safetensors:1",
    )
    _write_safetensors(
        models / "loras" / "pika_h3_flex_ref2va_v1_bf16.safetensors",
        ["lora_A.weight"],
    )
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is True and result.error is None
    assert result.preset_name == preset.name
    assert result.checkpoint == checkpoint.name
    assert result.checkpoint_path == str(checkpoint.resolve())
    assert result.expected_family == EXPECTED_FAMILY
    assert result.actual_family == EXPECTED_FAMILY
    assert result.tensor_count == 2 and result.has_adaln_t_table is True
    assert result.has_time_embedder is False
    assert result.lora == ("pika_h3_flex_ref2va_v1_bf16.safetensors:1",)
    assert result.warnings == ()


def test_preflight_uses_env_models_dir(tmp_path):
    models = _models(tmp_path)
    _write_safetensors(
        models / "diffusion_models" / "good.safetensors", ["adaln_t_table"]
    )
    preset = _preset(tmp_path / "good.txt", "good.safetensors")
    result = preflight_preset(preset, env={"TELA_MODELS": str(models)})
    assert result.ok is True
    assert result.models_dir == str(models)


def test_preflight_rejects_incompatible_comfy_ref2va_v2_family(tmp_path):
    models = _models(tmp_path)
    checkpoint = _write_safetensors(
        models / "diffusion_models" / "Minimax-h3_Singularity_ref2va_v2_int8.safetensors",
        [
            "model.diffusion_model.time_embedder.weight",
            "model.diffusion_model.blocks.0.adaln_proj.linear.weight_scale",
            "model.diffusion_model.blocks.1.adaln_proj.linear.weight_scale",
        ],
    )
    preset = _preset(
        tmp_path / "m0-singularity-ref2va-v2.txt",
        checkpoint.name,
        lora="pika_h3_flex_ref2va_v1_bf16.safetensors:1",
    )
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is False
    assert result.code == "incompatible_model_family"
    assert result.expected_family == EXPECTED_FAMILY
    assert result.actual_family == FAMILY_COMFY_REF2VA_V2
    assert result.tensor_count == 3
    assert result.has_adaln_t_table is False and result.has_time_embedder is True
    error = result.error or ""
    assert "expected model family 'h3-tela'" in error
    assert "actual model family 'h3-comfy-ref2va-v2'" in error
    assert checkpoint.name in error
    assert "time_embedder" in error and "adaln_t_table" in error
    assert COMPATIBLE_PRESET_HINT in error


def test_preflight_rejects_trim_for_recognised_comfy_ref2va_v2_family(tmp_path):
    models = _models(tmp_path)
    checkpoint = _write_safetensors(
        models / "diffusion_models" / "comfy-trim-ref2va-v2.safetensors",
        ["model.diffusion_model.time_embedder.weight"]
        + [
            f"model.diffusion_model.blocks.{index}.adaln_proj.linear.weight_scale"
            for index in range(42)
        ],
    )
    preset = _preset(tmp_path / "comfy-trim.txt", checkpoint.name)
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is False
    assert result.code == "trim_checkpoint_unsupported"
    assert result.actual_family == FAMILY_COMFY_REF2VA_V2
    assert result.block_count == 42
    assert result.missing_block == 42
    assert "no tensor blocks.42" in (result.error or "")


def test_preflight_missing_checkpoint_preset_and_invalid_header(tmp_path):
    models = _models(tmp_path)
    missing = preflight_preset(
        _preset(tmp_path / "missing.txt", "nope.safetensors"), models_dir=models
    )
    assert missing.ok is False and missing.code == "checkpoint_not_found"
    assert "nope.safetensors" in (missing.error or "")
    assert "diffusion_models" in (missing.error or "")

    absent = preflight_preset(tmp_path / "absent.txt", models_dir=models)
    assert absent.ok is False and absent.code == "preset_not_found"

    bad_preset = tmp_path / "bad.txt"
    bad_preset.write_text("checkpoint=good.safetensors\nnot-a-key-value-pair\n", encoding="utf-8")
    invalid = preflight_preset(bad_preset, models_dir=models)
    assert invalid.ok is False and invalid.code == "invalid_preset"

    bad_header = models / "diffusion_models" / "broken.safetensors"
    bad_header.write_bytes(b"\x01\x02\x03")
    broken = preflight_preset(
        _preset(tmp_path / "broken.txt", "broken.safetensors"), models_dir=models
    )
    assert broken.ok is False and broken.code == "invalid_safetensors"
    assert "broken.safetensors" in (broken.error or "")

    with pytest.raises(ValueError):
        read_safetensors_header(bad_header)


def test_preflight_warns_for_missing_lora_but_accepts_checkpoint(tmp_path):
    models = _models(tmp_path)
    _write_safetensors(
        models / "diffusion_models" / "good.safetensors", ["adaln_t_table"]
    )
    preset = _preset(
        tmp_path / "good.txt",
        "good.safetensors",
        lora="missing_lora.safetensors:1",
    )
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is True
    assert result.lora == ("missing_lora.safetensors:1",)
    assert result.warnings and "lora not found" in result.warnings[0]
    assert "missing_lora.safetensors" in result.warnings[0]


def test_preflight_preset_without_checkpoint_is_not_rejected(tmp_path):
    models = _models(tmp_path)
    preset = tmp_path / "anyflow2-t2va.txt"
    preset.write_text("# built-in preset without checkpoint\nlora=none\nspark=on\n", encoding="utf-8")
    result = preflight_preset(preset, models_dir=models)
    assert result.ok is True and result.error is None
    assert result.code is None
    assert result.checkpoint is None
    assert result.actual_family is None
    assert result.lora == ()
    assert result.warnings
    assert "no checkpoint" in result.warnings[0]


def test_preflight_handles_utf8_bom_gbk_and_bad_encoding(tmp_path):
    models = _models(tmp_path)
    _write_safetensors(
        models / "diffusion_models" / "good.safetensors", ["adaln_t_table"]
    )
    bom_preset = tmp_path / "bom.txt"
    bom_preset.write_bytes(
        "\ufeff# BOM preset\ncheckpoint=good.safetensors\nlora=none\n".encode("utf-8")
    )
    bom_result = preflight_preset(bom_preset, models_dir=models)
    assert bom_result.ok is True and bom_result.checkpoint == "good.safetensors"

    gbk_preset = tmp_path / "gbk.txt"
    gbk_preset.write_bytes(
        "# 中文注释\ncheckpoint=good.safetensors\nlora=none\n".encode("gb18030")
    )
    gbk_result = preflight_preset(gbk_preset, models_dir=models)
    assert gbk_result.ok is True and gbk_result.checkpoint == "good.safetensors"

    bad_preset = tmp_path / "bad_encoding.txt"
    bad_preset.write_bytes(b"\xff\xfe\x00\x00checkpoint=good.safetensors\n")
    # Invalid UTF-16-ish bytes are not valid UTF-8/GB18030: return a structured
    # error instead of raising UnicodeDecodeError.
    bad_result = preflight_preset(bad_preset, models_dir=models)
    assert bad_result.ok is False
    assert bad_result.code == "invalid_preset_encoding"
    assert "UTF-8" in (bad_result.error or "")


def test_preflight_cli_json_and_serve_gate(tmp_path, capsys):
    models = _models(tmp_path)
    _write_safetensors(
        models / "diffusion_models" / "good.safetensors",
        ["adaln_t_table", "blocks.0.weight"],
    )
    good_preset = _preset(tmp_path / "good.txt", "good.safetensors")
    bad_checkpoint = _write_safetensors(
        models / "diffusion_models" / "bad.safetensors",
        ["model.diffusion_model.time_embedder.weight"],
    )
    bad_preset = _preset(tmp_path / "bad.txt", bad_checkpoint.name)

    assert main(["--preset", str(good_preset), "--models", str(models), "--json"]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is True and payload["actual_family"] == EXPECTED_FAMILY

    assert main(["--preset", str(bad_preset), "--models", str(models), "--json"]) == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert payload["code"] == "incompatible_model_family"
    assert payload["expected_family"] == EXPECTED_FAMILY
    assert payload["actual_family"] == FAMILY_COMFY_REF2VA_V2
    assert "expected model family" in captured.err
    assert "actual model family" in captured.err

    calls: list[list[str]] = []

    def fake_runner(argv):
        calls.append(list(argv))
        return 0

    result, code = run_preflight_serve(
        good_preset,
        models_dir=models,
        tela="tela.exe",
        listen="127.0.0.1:18767",
        runner=fake_runner,
    )
    assert result.ok is True and code == 0
    assert calls and calls[0][:4] == [
        "tela.exe",
        "serve",
        "--preset",
        str(good_preset.resolve()),
    ]
    assert calls[0][calls[0].index("--listen") + 1] == "127.0.0.1:18767"
    assert calls[0][calls[0].index("--models") + 1] == str(models)
    assert build_serve_command(result, tela="tela", listen="127.0.0.1:8765")[0] == "tela"

    bad_calls: list[list[str]] = []
    bad_result, bad_code = run_preflight_serve(
        bad_preset,
        models_dir=models,
        runner=lambda argv: bad_calls.append(list(argv)) or 0,
    )
    assert bad_result.ok is False and bad_code == 2
    assert bad_calls == []  # serve is never launched on preflight failure


def test_repo_ref2va_preset_matches_compatible_checkpoint():
    repo_root = Path(__file__).resolve().parents[2]
    preset_path = repo_root / "config" / "tela-presets" / "m0-ref2va-pruned-int8.txt"
    assert preset_path.is_file()
    values = parse_preset_text(preset_path.read_text(encoding="utf-8"))
    assert (
        values["checkpoint"]
        == "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
    )
    assert values["lora"] == "pika_h3_flex_ref2va_v1_bf16.safetensors:1"
    assert values["knots"] == "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0"
    assert values["spark"] == "on"
