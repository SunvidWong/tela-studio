"""Tests for scripts/adapters/qwen3_tts_local.py (local Qwen3-TTS bridge).

No torch / qwen_tts import happens: the heavy ``generate_audio`` step is
monkeypatched, while the request resolution, WAV writer, sidecar and the real
``CommandTTSProvider`` / ``CommandVoiceDesigner`` integration run for real.
"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from app.audio_api import (
    CommandTTSProvider,
    CommandVoiceCloner,
    CommandVoiceDesigner,
    load_command_config,
)
from app.audio_api.adapters import TTSRequest, VoiceCloneRequest, VoiceDesignRequest
from app.audio_api.audio_probe import parse_wav_duration
from app.core.config import Settings
from app.jobs.subprocess_runner import ProcessResult

REPO_ROOT = Path(__file__).resolve().parents[2]
QWEN_PATH = REPO_ROOT / "scripts" / "adapters" / "qwen3_tts_local.py"

PROMPT_ENV = (
    "TELA_QWEN_TTS_MODEL_DIR",
    "TELA_QWEN_TTS_BASE_MODEL_DIR",
    "TELA_QWEN_TTS_CLONE_MODEL_DIR",
    "TELA_QWEN_TTS_IMPL_DIR",
    "TELA_QWEN_TTS_VOICE_INSTRUCTION",
    "TELA_TTS_VOICE_INSTRUCTION",
    "TELA_QWEN_TTS_VOICE_MAP",
    "TELA_TTS_VOICE_MAP",
    "TELA_QWEN_TTS_DESIGN_TEXT",
    "TELA_QWEN_TTS_CLONE_TEXT",
    "TELA_QWEN_TTS_CLONE_REF_TEXT",
    "TELA_QWEN_TTS_CLONE_REF_AUDIO",
    "TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY",
    "TELA_QWEN_TTS_CLONE_LANGUAGE",
    "TELA_DATA_ROOT",
    "TELA_WORKBENCH_ROOT",
    "TELA_QWEN_TTS_SEED",
    "TELA_QWEN_TTS_DEVICE",
    "TELA_QWEN_TTS_DTYPE",
    "TELA_QWEN_TTS_MAX_NEW_TOKENS",
)


def _load():
    spec = importlib.util.spec_from_file_location("tela_qwen3_tts_local", QWEN_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


qwen = _load()


def tone(seconds: float = 1.0, sample_rate: int = 24000, amplitude: float = 0.5):
    count = int(seconds * sample_rate)
    return [amplitude * math.sin(2 * math.pi * 220 * i / sample_rate) for i in range(count)], sample_rate


@pytest.fixture(autouse=True)
def _clean_prompt_env(monkeypatch):
    for name in PROMPT_ENV:
        monkeypatch.delenv(name, raising=False)


def test_language_label_mapping():
    assert qwen.language_label("en") == "English"
    assert qwen.language_label("English") == "English"
    assert qwen.language_label("ZH") == "Chinese"
    assert qwen.language_label("ja") == "Japanese"
    assert qwen.language_label(None) == "Auto"
    assert qwen.language_label("klingon") == "Auto"


def test_resolve_prompt_tts_defaults_and_env_override(monkeypatch):
    prompt = qwen.resolve_prompt(
        {"text": "Hi Ollie.", "voice_id": "voice_1"},
        capability="tts",
    )
    assert prompt["capability"] == "tts"
    assert prompt["text"] == "Hi Ollie."
    assert prompt["language"] == "Auto"
    assert prompt["seed"] == 12345
    assert prompt["model_dir"].endswith("Qwen3-TTS-12Hz-1.7B-VoiceDesign")
    assert prompt["impl_dir"].replace("\\", "/").endswith("qwen3_tts/impl")
    assert prompt["device"] == "cuda:0" and prompt["dtype"] == "bfloat16"
    assert prompt["max_new_tokens"] == 2048
    assert "front-centered" in prompt["instruction"]

    monkeypatch.setenv("TELA_QWEN_TTS_VOICE_INSTRUCTION", "Ollie child voice, clear.")
    monkeypatch.setenv("TELA_QWEN_TTS_SEED", "777")
    prompt = qwen.resolve_prompt(
        {"text": "Hello.", "language": "en"}, capability="tts"
    )
    assert prompt["instruction"] == "Ollie child voice, clear."
    assert prompt["seed"] == 777
    assert prompt["language"] == "English"

    # Explicit option wins over env; without a voice map the default is used.
    prompt = qwen.resolve_prompt(
        {"text": "Hello.", "voice_id": "voice_ollie"},
        capability="tts",
        voice_instruction="cli instruction",
    )
    assert prompt["instruction"] == "cli instruction"
    assert prompt["resolved_by"] == "default"
    assert "no voice map configured" in prompt["voice_warning"]
    monkeypatch.delenv("TELA_QWEN_TTS_VOICE_INSTRUCTION")
    prompt = qwen.resolve_prompt({"text": "Hello."}, capability="tts")
    assert "front-centered" in prompt["instruction"]
    assert prompt["resolved_by"] == "default"

    with pytest.raises(qwen.BridgeError):
        qwen.resolve_prompt({"text": "  "}, capability="tts")


def test_resolve_prompt_voice_design_uses_description_and_design_text(monkeypatch):
    prompt = qwen.resolve_prompt(
        {
            "name": "Ollie",
            "description": "A bright child voice.",
            "language": "zh",
            "role": "ollie",
            "style": "cheerful",
        },
        capability="voice_design",
    )
    assert prompt["capability"] == "voice_design"
    assert prompt["instruction"] == "A bright child voice., ollie, cheerful"
    assert prompt["text"] == qwen.DEFAULT_DESIGN_TEXT
    assert prompt["language"] == "Chinese"

    monkeypatch.setenv("TELA_QWEN_TTS_DESIGN_TEXT", "Env design sentence.")
    prompt = qwen.resolve_prompt(
        {"description": "Voice X"}, capability="voice_design", design_text="CLI sentence."
    )
    assert prompt["text"] == "CLI sentence."
    prompt = qwen.resolve_prompt({"description": "Voice X"}, capability="voice_design")
    assert prompt["text"] == "Env design sentence."

    with pytest.raises(qwen.BridgeError):
        qwen.resolve_prompt({"description": " "}, capability="voice_design")
    with pytest.raises(qwen.BridgeError):
        qwen.resolve_prompt({"text": "x"}, capability="music")


def test_waveform_stats_levels():
    stats = qwen.waveform_stats([])
    assert stats["samples"] == 0 and stats["peak_dbfs"] is None
    stats = qwen.waveform_stats([0.0] * 100)
    assert stats["peak_dbfs"] == -180.0 and stats["rms_dbfs"] == -180.0
    stats = qwen.waveform_stats([1.0, -1.0] * 50)
    assert stats["peak_dbfs"] == 0.0 and stats["rms_dbfs"] == 0.0
    stats = qwen.waveform_stats([0.5, -0.5] * 50)
    assert stats["peak_dbfs"] == pytest.approx(-6.02, abs=0.01)
    assert stats["rms_dbfs"] == pytest.approx(-6.02, abs=0.01)
    assert stats["samples"] == 100


def test_write_wav_roundtrip(tmp_path):
    samples, sample_rate = tone(0.5)
    out = tmp_path / "nested" / "voice.wav"
    qwen.write_wav(out, samples, sample_rate)
    data = out.read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    assert qwen.wav_duration_seconds(out) == pytest.approx(0.5, abs=0.001)
    assert parse_wav_duration(data) == pytest.approx(0.5, abs=0.001)


def test_run_bridge_writes_sidecar_with_measured_duration(tmp_path):
    samples, sample_rate = tone(1.25)

    def fake_generator(prompt):
        assert prompt["text"] == "Hi! I'm Ollie."
        assert prompt["language"] == "English"
        assert prompt["seed"] == 12345
        return samples, sample_rate

    out_path = tmp_path / "library" / "voices" / "ollie.wav"
    summary = qwen.run_bridge(
        capability="tts",
        out_path=out_path,
        request={"text": "Hi! I'm Ollie.", "language": "en", "voice_id": "voice_1"},
        prompt_options={
            "voice_instruction": "A bright child voice, front-centered, clear.",
            "model_dir": r"D:\models\Qwen3-TTS-12Hz-1.7B-VoiceDesign",
        },
        generator=fake_generator,
    )
    assert summary["ok"] is True
    assert summary["duration_sec"] == pytest.approx(1.25, abs=0.001)
    assert summary["sample_rate"] == 24000 and summary["language"] == "English"
    assert summary["peak_dbfs"] <= 0.0 and summary["rms_dbfs"] <= 0.0
    assert out_path.is_file() and out_path.stat().st_size > 1000
    sidecar = json.loads(Path(str(out_path) + ".json").read_text(encoding="utf8"))
    assert sidecar["duration_sec"] == pytest.approx(1.25, abs=0.001)
    assert sidecar["model_snapshot"] == "Qwen3-TTS-12Hz-1.7B-VoiceDesign@local"
    assert sidecar["usage"]["calls"] == 1
    meta = sidecar["metadata"]
    assert meta["engine"] == "qwen3_tts_local"
    assert meta["capability"] == "tts"
    assert meta["sample_rate"] == 24000
    assert meta["seed"] == 12345
    assert meta["language"] == "English"
    assert meta["instruction"] == "A bright child voice, front-centered, clear."
    assert meta["text"] == "Hi! I'm Ollie."
    assert meta["samples"] == len(samples)
    assert meta["peak_dbfs"] == summary["peak_dbfs"]
    assert meta["audio_format"] == "wav"


def test_cli_main_success_and_error_paths(tmp_path, monkeypatch, capsys):
    samples, sample_rate = tone(0.4)
    monkeypatch.setattr(qwen, "generate_audio", lambda prompt: (samples, sample_rate))
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps({"text": "Hello Ollie.", "language": "en"}), encoding="utf8"
    )
    out_path = tmp_path / "out.wav"
    code = qwen.main(
        [
            "--out-path",
            str(out_path),
            "--capability",
            "tts",
            "--request-json",
            str(request_path),
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summary["ok"] is True and summary["duration_sec"] == pytest.approx(0.4, abs=0.001)
    assert out_path.is_file()

    def boom(prompt):
        raise qwen.BridgeError("model load failed")

    monkeypatch.setattr(qwen, "generate_audio", boom)
    code = qwen.main(
        [
            "--out-path",
            str(tmp_path / "out2.wav"),
            "--request-json",
            str(request_path),
        ]
    )
    assert code == 2
    assert "model load failed" in capsys.readouterr().err

    code = qwen.main(["--request-json", str(request_path)])
    assert code == 2
    assert "--out-path" in capsys.readouterr().err


def test_load_request_stdin_and_empty(tmp_path, monkeypatch):
    monkeypatch.delenv("TELA_ADAPTER_REQUEST_JSON", raising=False)
    monkeypatch.setattr(qwen.sys, "stdin", io.StringIO('{"text": "from stdin"}'))
    assert qwen.load_request(None, use_stdin=True)["text"] == "from stdin"
    monkeypatch.setattr(qwen.sys, "stdin", io.StringIO(""))
    with pytest.raises(qwen.BridgeError):
        qwen.load_request(str(tmp_path / "missing.json"), use_stdin=False)
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf8")
    with pytest.raises(qwen.BridgeError):
        qwen.load_request(str(bad), use_stdin=False)


def _cli_runner(module, monkeypatch):
    """Runner that executes the bridge CLI in-process (no subprocess/torch)."""

    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        args = [
            "--out-path",
            env["TELA_ADAPTER_OUT_PATH"],
            "--capability",
            env["TELA_ADAPTER_CAPABILITY"],
            "--request-json",
            env["TELA_ADAPTER_REQUEST_JSON"],
        ]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = module.main(args)
        return ProcessResult(
            args=tuple(argv),
            returncode=code,
            stdout=out.getvalue(),
            stderr=err.getvalue(),
            duration=0.01,
        )

    return runner


def test_command_tts_provider_with_qwen3_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_TTS_CMD",
        json.dumps(["shared-python", str(QWEN_PATH), "--out-path", "{out_path}"]),
    )
    monkeypatch.setenv("TELA_QWEN_TTS_VOICE_INSTRUCTION", "Bright child voice.")
    samples, sample_rate = tone(1.0)

    def fake_generator(prompt):
        assert prompt["text"] == "Hi! I'm Ollie."
        assert prompt["language"] == "English"
        assert prompt["instruction"] == "Bright child voice."
        return samples, sample_rate

    monkeypatch.setattr(qwen, "generate_audio", fake_generator)
    config = load_command_config(Settings(data_root=tmp_path), "tts")
    provider = CommandTTSProvider(config, runner=_cli_runner(qwen, monkeypatch))
    monkeypatch.setenv("TELA_QWEN_TTS_SEED", "12345")
    result = provider.synthesize(
        TTSRequest(
            text="Hi! I'm Ollie.",
            voice_id="voice_ollie",
            language="en",
            index=1,
            speaker="ollie",
            target_duration_sec=1.05,
        )
    )
    assert result.duration_sec == pytest.approx(1.0, abs=0.001)
    assert result.provider == "command-qwen3-tts"
    meta = result.metadata
    assert meta["adapter_mode"] == "command"
    assert meta["placeholder"] is False and meta["real"] is True
    assert meta["engine"] == "qwen3_tts_local"
    assert meta["capability"] == "tts"
    assert meta["voice_id"] == "voice_ollie"
    assert meta["language"] == "en"
    assert meta["speaker"] == "ollie"
    assert meta["sample_rate"] == 24000
    assert meta["seed"] == 12345
    assert meta["audio_format"] == "wav"
    assert meta["words"] is None
    run_dir = (tmp_path / meta["run_dir"]).resolve()
    assert run_dir.is_relative_to(tmp_path.resolve())
    assert run_dir.name.startswith("run_")
    assert (run_dir / "request.json").is_file()
    request_json = json.loads((run_dir / "request.json").read_text(encoding="utf8"))
    assert request_json["text"] == "Hi! I'm Ollie."
    assert request_json["target_duration_sec"] == 1.05
    assert (run_dir / "stdout.log").read_text(encoding="utf8").strip()


def test_command_tts_provider_default_instruction_without_voice_map(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_TTS_CMD",
        json.dumps(["shared-python", str(QWEN_PATH), "--out-path", "{out_path}"]),
    )
    monkeypatch.delenv("TELA_QWEN_TTS_VOICE_INSTRUCTION", raising=False)
    monkeypatch.delenv("TELA_TTS_VOICE_INSTRUCTION", raising=False)
    monkeypatch.delenv("TELA_QWEN_TTS_VOICE_MAP", raising=False)
    monkeypatch.delenv("TELA_TTS_VOICE_MAP", raising=False)
    samples, sample_rate = tone(0.2)
    seen = {}

    def fake_generator(prompt):
        seen.update(prompt)
        return samples, sample_rate

    monkeypatch.setattr(qwen, "generate_audio", fake_generator)
    config = load_command_config(Settings(data_root=tmp_path), "tts")
    provider = CommandTTSProvider(config, runner=_cli_runner(qwen, monkeypatch))
    result = provider.synthesize(TTSRequest(text="Hello.", voice_id="v1", language="en"))
    assert "front-centered" in seen["instruction"]
    assert seen["voice_id"] == "v1" and seen["resolved_by"] == "default"
    assert "no voice map configured" in result.metadata["voice_warning"]
    run_dir = (tmp_path / result.metadata["run_dir"]).resolve()
    assert "warning" in (run_dir / "stderr.log").read_text(encoding="utf8")


def test_command_voice_designer_with_qwen3_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_VOICE_DESIGN_CMD",
        json.dumps(["shared-python", str(QWEN_PATH), "--out-path", "{out_path}"]),
    )
    samples, sample_rate = tone(2.0)
    seen = {}

    def fake_generator(prompt):
        seen.update(prompt)
        return samples, sample_rate

    monkeypatch.setattr(qwen, "generate_audio", fake_generator)
    config = load_command_config(Settings(data_root=tmp_path), "voice_design")
    provider = CommandVoiceDesigner(config, runner=_cli_runner(qwen, monkeypatch))
    result = provider.design(
        VoiceDesignRequest(
            name="Ollie",
            description="A bright child voice, clear, front-centered.",
            language="en",
            role="ollie",
            style="cheerful",
        )
    )
    assert result.provider == "command-qwen3-tts-design"
    assert result.metadata["adapter_mode"] == "command"
    assert result.metadata["placeholder"] is False
    assert result.metadata["fake"] is False
    assert result.metadata["engine"] == "qwen3_tts_local"
    assert result.metadata["capability"] == "voice_design"
    assert seen["capability"] == "voice_design"
    assert seen["text"] == qwen.DEFAULT_DESIGN_TEXT
    assert "bright child voice" in seen["instruction"]
    assert "cheerful" in seen["instruction"]
    assert seen["language"] == "English"
    assert result.metadata["audio_format"] == "wav"


# ---------------------------------------------------------------------------
# P1-1: voice map (voice_id / speaker) resolution
# ---------------------------------------------------------------------------


def test_load_voice_map_and_resolve_prompt_per_voice(tmp_path):
    entries, source = qwen.load_voice_map(None)
    assert entries == {} and source is None
    map_file = tmp_path / "voices.json"
    map_file.write_text(
        json.dumps(
            {
                "voice_ollie": {
                    "instruction": "A bright child voice, clear.",
                    "seed": 11,
                    "language": "en",
                },
                "narrator": {"instruction": "A warm adult narrator.", "seed": 22},
            }
        ),
        encoding="utf8",
    )
    entries, source = qwen.load_voice_map(str(map_file))
    assert source == str(map_file) and entries["voice_ollie"]["seed"] == 11

    prompt = qwen.resolve_prompt(
        {"text": "Hi Ollie.", "voice_id": "voice_ollie", "speaker": "ollie"},
        capability="tts",
        voice_map=entries,
        voice_map_source=source,
    )
    assert prompt["instruction"] == "A bright child voice, clear."
    assert prompt["seed"] == 11 and prompt["language"] == "English"
    assert prompt["resolved_by"] == "voice_id" and prompt["voice_warning"] is None
    assert prompt["voice_id"] == "voice_ollie" and prompt["speaker"] == "ollie"
    assert prompt["voice_map_source"] == source

    by_speaker = qwen.resolve_prompt(
        {"text": "Once upon a time.", "voice_id": "voice_unknown", "speaker": "narrator"},
        capability="tts",
        voice_map=entries,
        voice_map_source=source,
    )
    assert by_speaker["resolved_by"] == "speaker"
    assert by_speaker["seed"] == 22
    assert by_speaker["instruction"] == "A warm adult narrator."

    missing = qwen.resolve_prompt(
        {"text": "Hello.", "voice_id": "voice_ghost"},
        capability="tts",
        voice_instruction="Global fallback.",
        voice_map=entries,
        voice_map_source=source,
    )
    assert missing["resolved_by"] == "default" and missing["seed"] == 12345
    assert missing["instruction"] == "Global fallback."
    assert "not found in voice map" in missing["voice_warning"]

    for bad in ("not json", "[]", '{"v": {"seed": "x"}}', '{"v": {"seed": -1}}'):
        with pytest.raises(qwen.BridgeError):
            qwen.load_voice_map(bad)
    with pytest.raises(qwen.BridgeError):
        qwen.load_voice_map(str(tmp_path / "missing.json"))


def test_command_tts_provider_voice_map_per_character(tmp_path, monkeypatch):
    map_file = tmp_path / "voices.json"
    map_file.write_text(
        json.dumps(
            {
                "voice_ollie": {"instruction": "Ollie child voice.", "seed": 11},
                "voice_narrator": {"instruction": "Narrator adult voice.", "seed": 22},
            }
        ),
        encoding="utf8",
    )
    monkeypatch.setenv(
        "TELA_TTS_CMD",
        json.dumps(["shared-python", str(QWEN_PATH), "--out-path", "{out_path}"]),
    )
    monkeypatch.setenv("TELA_QWEN_TTS_VOICE_MAP", str(map_file))
    samples, sample_rate = tone(0.3)
    seen: list[dict] = []

    def fake_generator(prompt):
        seen.append(dict(prompt))
        return samples, sample_rate

    monkeypatch.setattr(qwen, "generate_audio", fake_generator)
    config = load_command_config(Settings(data_root=tmp_path), "tts")
    provider = CommandTTSProvider(config, runner=_cli_runner(qwen, monkeypatch))
    ollie = provider.synthesize(
        TTSRequest(
            text="Hi! I'm Ollie.",
            voice_id="voice_ollie",
            speaker="ollie",
            language="en",
            index=0,
        )
    )
    narrator = provider.synthesize(
        TTSRequest(
            text="Welcome to the show.",
            voice_id="voice_narrator",
            speaker="narrator",
            language="en",
            index=1,
        )
    )
    assert [item["instruction"] for item in seen] == [
        "Ollie child voice.",
        "Narrator adult voice.",
    ]
    assert [item["seed"] for item in seen] == [11, 22]
    assert ollie.metadata["voice_resolved_by"] == "voice_id"
    assert narrator.metadata["voice_resolved_by"] == "voice_id"
    assert ollie.metadata["voice_warning"] is None
    assert ollie.metadata["seed"] == 11 and narrator.metadata["seed"] == 22
    assert ollie.metadata["voice_id"] == "voice_ollie"
    assert narrator.metadata["speaker"] == "narrator"
    for job in (ollie, narrator):
        run_dir = (tmp_path / job.metadata["run_dir"]).resolve()
        sidecar = json.loads((run_dir / "out.wav.json").read_text(encoding="utf8"))
        assert sidecar["metadata"]["voice_resolved_by"] == "voice_id"
        assert sidecar["metadata"]["voice_map_source"] == str(map_file)


def test_command_tts_provider_unmapped_voice_warns_in_stderr(tmp_path, monkeypatch):
    map_file = tmp_path / "voices.json"
    map_file.write_text(
        json.dumps({"voice_ollie": {"instruction": "Ollie voice.", "seed": 11}}),
        encoding="utf8",
    )
    monkeypatch.setenv(
        "TELA_TTS_CMD",
        json.dumps(["shared-python", str(QWEN_PATH), "--out-path", "{out_path}"]),
    )
    monkeypatch.setenv("TELA_TTS_VOICE_MAP", str(map_file))
    samples, sample_rate = tone(0.2)
    seen: dict = {}

    def fake_generator(prompt):
        seen.update(prompt)
        return samples, sample_rate

    monkeypatch.setattr(qwen, "generate_audio", fake_generator)
    config = load_command_config(Settings(data_root=tmp_path), "tts")
    provider = CommandTTSProvider(config, runner=_cli_runner(qwen, monkeypatch))
    result = provider.synthesize(
        TTSRequest(text="Hello.", voice_id="voice_ghost", language="en")
    )
    assert seen["resolved_by"] == "default"
    assert "not found in voice map" in result.metadata["voice_warning"]
    run_dir = (tmp_path / result.metadata["run_dir"]).resolve()
    assert "voice 'voice_ghost' not found in voice map" in (
        run_dir / "stderr.log"
    ).read_text(encoding="utf8")


def test_main_voice_map_arg_and_env_precedence(tmp_path, monkeypatch, capsys):
    samples, sample_rate = tone(0.2)
    monkeypatch.setattr(qwen, "generate_audio", lambda prompt: (samples, sample_rate))
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps({"text": "Hello.", "voice_id": "voice_ollie"}), encoding="utf8"
    )
    env_map = tmp_path / "env_voices.json"
    env_map.write_text(
        json.dumps({"voice_ollie": {"instruction": "Env map voice.", "seed": 5}}),
        encoding="utf8",
    )
    cli_map = tmp_path / "cli_voices.json"
    cli_map.write_text(
        json.dumps({"voice_ollie": {"instruction": "CLI map voice.", "seed": 9}}),
        encoding="utf8",
    )
    monkeypatch.setenv("TELA_QWEN_TTS_VOICE_MAP", str(env_map))
    out_path = tmp_path / "out.wav"
    code = qwen.main(
        [
            "--out-path",
            str(out_path),
            "--request-json",
            str(request_path),
            "--voice-map",
            str(cli_map),
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summary["seed"] == 9 and summary["voice_resolved_by"] == "voice_id"
    sidecar = json.loads(Path(str(out_path) + ".json").read_text(encoding="utf8"))
    assert sidecar["metadata"]["instruction"] == "CLI map voice."

    code = qwen.main(
        [
            "--out-path",
            str(tmp_path / "out2.wav"),
            "--request-json",
            str(request_path),
            "--voice-map",
            str(tmp_path / "missing.json"),
        ]
    )
    assert code == 2
    assert "voice map file not found" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# P2-5 / P2-10: exit codes, env parsing, real subprocess
# ---------------------------------------------------------------------------


def test_invalid_seed_env_is_request_error(tmp_path, monkeypatch, capsys):
    samples, sample_rate = tone(0.2)
    monkeypatch.setattr(qwen, "generate_audio", lambda prompt: (samples, sample_rate))
    monkeypatch.setenv("TELA_QWEN_TTS_SEED", "not-a-number")
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps({"text": "Hello."}), encoding="utf8")
    code = qwen.main(
        ["--out-path", str(tmp_path / "out.wav"), "--request-json", str(request_path)]
    )
    assert code == 2
    assert "TELA_QWEN_TTS_SEED must be an integer" in capsys.readouterr().err
    assert not (tmp_path / "out.wav").exists()


def test_invalid_max_new_tokens_env_is_request_error(monkeypatch):
    monkeypatch.setenv("TELA_QWEN_TTS_MAX_NEW_TOKENS", "many")
    with pytest.raises(qwen.BridgeError):
        qwen.resolve_prompt({"text": "Hello."}, capability="tts")


def test_generation_and_output_error_exit_codes(tmp_path, monkeypatch, capsys):
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps({"text": "Hello."}), encoding="utf8")

    def failing_generator(prompt):
        raise qwen.GenerationError("model load failed")

    monkeypatch.setattr(qwen, "generate_audio", failing_generator)
    code = qwen.main(
        ["--out-path", str(tmp_path / "a.wav"), "--request-json", str(request_path)]
    )
    assert code == 3
    assert "model load failed" in capsys.readouterr().err

    samples, sample_rate = tone(0.1)
    monkeypatch.setattr(qwen, "generate_audio", lambda prompt: (samples, sample_rate))

    def failing_writer(out_path, samples, sample_rate):
        raise qwen.OutputError("disk full")

    monkeypatch.setattr(qwen, "write_audio_file", failing_writer)
    code = qwen.main(
        ["--out-path", str(tmp_path / "b.wav"), "--request-json", str(request_path)]
    )
    assert code == 4
    assert "disk full" in capsys.readouterr().err


def test_write_wav_error_becomes_output_error(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("x", encoding="utf8")
    with pytest.raises(qwen.OutputError) as excinfo:
        qwen.write_wav(blocker / "out.wav", [0.0, 0.1], 24000)
    assert excinfo.value.exit_code == 4


def test_real_subprocess_cli_imports_and_reports_generation_error(tmp_path):
    """Spawn the real script with the current interpreter (no torch/qwen_tts here)."""

    import subprocess
    import sys

    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps({"text": "Hello Ollie.", "voice_id": "voice_ollie"}),
        encoding="utf8",
    )
    out_path = tmp_path / "out.wav"
    proc = subprocess.run(
        [
            sys.executable,
            str(QWEN_PATH),
            "--out-path",
            str(out_path),
            "--request-json",
            str(request_path),
            "--model-dir",
            str(tmp_path / "no-such-model"),
            "--impl-dir",
            str(tmp_path / "no-such-impl"),
            "--device",
            "cpu",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 3, proc.stderr[-500:]
    assert "qwen3_tts_local error:" in proc.stderr
    assert not out_path.exists()


# ---------------------------------------------------------------------------
# Voice clone (Qwen3-TTS Base)
# ---------------------------------------------------------------------------


def test_resolve_prompt_voice_clone_modes_and_model_dir(tmp_path, monkeypatch):
    ref_audio = tmp_path / "ref.wav"
    ref_audio.write_bytes(b"RIFF")
    prompt = qwen.resolve_prompt(
        {"voice_id": "voice_ollie", "ref_audio_path": str(ref_audio)},
        capability="voice_clone",
    )
    assert prompt["capability"] == "voice_clone"
    assert prompt["text"] == qwen.DEFAULT_CLONE_TEXT
    assert prompt["ref_audio_path"] == str(ref_audio)
    assert prompt["ref_text"] is None
    assert prompt["x_vector_only_mode"] is True
    assert prompt["resolved_by"] == "clone"
    assert prompt["voice_id"] == "voice_ollie"
    assert "Qwen3-TTS-12Hz-1.7B-Base" in prompt["model_dir"]
    assert prompt["language"] == "Auto"

    prompt = qwen.resolve_prompt(
        {
            "ref_audio_path": str(ref_audio),
            "ref_text": "Hello from the reference clip.",
            "description": "Ollie reference",
            "style": "cheerful",
            "language": "en",
        },
        capability="voice_clone",
    )
    assert prompt["ref_text"] == "Hello from the reference clip."
    assert prompt["x_vector_only_mode"] is False
    assert prompt["language"] == "English"
    assert prompt["instruction"] == "Ollie reference cheerful"
    assert prompt["description"] == "Ollie reference"

    monkeypatch.setenv("TELA_QWEN_TTS_CLONE_REF_TEXT", "Env ref text.")
    monkeypatch.setenv("TELA_QWEN_TTS_CLONE_TEXT", "Env clone sentence.")
    monkeypatch.setenv("TELA_QWEN_TTS_CLONE_LANGUAGE", "zh")
    monkeypatch.setenv("TELA_QWEN_TTS_BASE_MODEL_DIR", r"D:\models\qwen-base")
    monkeypatch.setenv("TELA_QWEN_TTS_MODEL_DIR", r"D:\models\voicedesign")
    prompt = qwen.resolve_prompt(
        {"ref_audio_path": str(ref_audio), "voice_id": "v2"}, capability="voice_clone"
    )
    assert prompt["text"] == "Env clone sentence."
    # A bare global REF_TEXT must not be paired with an arbitrary request ref audio.
    assert prompt["ref_text"] is None
    assert prompt["x_vector_only_mode"] is True
    assert "ignored TELA_QWEN_TTS_CLONE_REF_TEXT" in prompt["clone_warning"]
    assert prompt["language"] == "Chinese"
    assert prompt["model_dir"] == r"D:\models\qwen-base"

    monkeypatch.setenv("TELA_QWEN_TTS_CLONE_REF_AUDIO", str(tmp_path / "other.wav"))
    prompt = qwen.resolve_prompt(
        {"ref_audio_path": str(ref_audio)}, capability="voice_clone"
    )
    assert prompt["ref_text"] is None and prompt["x_vector_only_mode"] is True
    assert "ignored TELA_QWEN_TTS_CLONE_REF_TEXT" in prompt["clone_warning"]

    monkeypatch.setenv("TELA_QWEN_TTS_CLONE_REF_AUDIO", str(ref_audio))
    prompt = qwen.resolve_prompt(
        {"ref_audio_path": str(ref_audio)}, capability="voice_clone"
    )
    assert prompt["ref_text"] == "Env ref text."
    assert prompt["x_vector_only_mode"] is False
    assert "matches ref_audio_path" in prompt["clone_warning"]

    monkeypatch.setenv("TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY", "1")
    prompt = qwen.resolve_prompt(
        {"ref_audio_path": str(ref_audio)}, capability="voice_clone"
    )
    assert prompt["x_vector_only_mode"] is True
    prompt = qwen.resolve_prompt(
        {"ref_audio_path": str(ref_audio)},
        capability="voice_clone",
        x_vector_only_mode=False,
        ref_text="Explicit ref.",
        clone_text="Explicit sentence.",
        base_model_dir=r"D:\models\explicit",
    )
    assert prompt["x_vector_only_mode"] is False
    assert prompt["text"] == "Explicit sentence."
    assert prompt["model_dir"] == r"D:\models\explicit"

    with pytest.raises(qwen.BridgeError):
        qwen.resolve_prompt({"voice_id": "v1"}, capability="voice_clone")
    monkeypatch.delenv("TELA_QWEN_TTS_CLONE_REF_TEXT")
    monkeypatch.delenv("TELA_QWEN_TTS_CLONE_REF_AUDIO")
    with pytest.raises(qwen.BridgeError):
        qwen.resolve_prompt(
            {"ref_audio_path": str(ref_audio)},
            capability="voice_clone",
            x_vector_only_mode=False,
        )


def test_voice_clone_model_precedence_and_base_config_validation(tmp_path, monkeypatch):
    ref_audio = tmp_path / "ref.wav"
    ref_audio.write_bytes(b"RIFF")
    voice_design = tmp_path / "voicedesign"
    voice_design.mkdir()
    (voice_design / "config.json").write_text(
        json.dumps({"tts_model_type": "voice_design"}), encoding="utf8"
    )
    base = tmp_path / "base"
    base.mkdir()
    (base / "config.json").write_text(
        json.dumps({"tts_model_type": "base"}), encoding="utf8"
    )

    with pytest.raises(qwen.BridgeError) as excinfo:
        qwen.resolve_prompt(
            {"ref_audio_path": str(ref_audio)},
            capability="voice_clone",
            model_dir=str(voice_design),
        )
    assert "tts_model_type" in str(excinfo.value)

    prompt = qwen.resolve_prompt(
        {"ref_audio_path": str(ref_audio)},
        capability="voice_clone",
        model_dir=str(base),
    )
    assert prompt["model_dir"] == str(base)

    # TELA_QWEN_TTS_BASE_MODEL_DIR wins over a reused --model-dir.
    monkeypatch.setenv("TELA_QWEN_TTS_BASE_MODEL_DIR", str(base))
    prompt = qwen.resolve_prompt(
        {"ref_audio_path": str(ref_audio)},
        capability="voice_clone",
        model_dir=str(voice_design),
    )
    assert prompt["model_dir"] == str(base)


def test_generate_audio_voice_clone_calls_base_model(tmp_path, monkeypatch):
    import sys
    import types

    calls: dict = {}

    class FakeModel:
        def generate_voice_clone(self, **kwargs):
            calls["clone"] = kwargs
            return [[0.25, -0.25, 0.5]], 24000

        def generate_voice_design(self, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("voice_clone must not call generate_voice_design")

    class FakeQwen:
        @staticmethod
        def from_pretrained(model_dir, device_map=None, dtype=None):
            calls["from_pretrained"] = (model_dir, device_map)
            return FakeModel()

    class FakeCuda:
        @staticmethod
        def is_available():
            return False

    fake_torch = types.SimpleNamespace(
        bfloat16="bf16",
        manual_seed=lambda seed: calls.__setitem__("seed", seed),
        cuda=FakeCuda(),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "qwen_tts", types.SimpleNamespace(Qwen3TTSModel=FakeQwen))
    monkeypatch.setattr(qwen.sys, "path", list(sys.path))
    ref_audio = tmp_path / "ref.wav"
    ref_audio.write_bytes(b"RIFF")
    prompt = qwen.resolve_prompt(
        {
            "voice_id": "voice_ollie",
            "ref_audio_path": str(ref_audio),
            "language": "en",
        },
        capability="voice_clone",
        model_dir=str(tmp_path / "base-model"),
        impl_dir=str(tmp_path / "impl"),
        device="cpu",
        seed=777,
        ref_text="Reference line.",
    )
    samples, sample_rate = qwen.generate_audio(prompt)
    assert list(samples) == [0.25, -0.25, 0.5]
    assert sample_rate == 24000
    assert calls["seed"] == 777
    assert calls["from_pretrained"] == (str(tmp_path / "base-model"), "cpu")
    clone_kwargs = calls["clone"]
    assert clone_kwargs["text"] == qwen.DEFAULT_CLONE_TEXT
    assert clone_kwargs["language"] == "English"
    assert clone_kwargs["ref_audio"] == str(ref_audio)
    assert clone_kwargs["ref_text"] == "Reference line."
    assert clone_kwargs["x_vector_only_mode"] is False
    assert clone_kwargs["max_new_tokens"] == 2048


def test_run_bridge_voice_clone_sidecar(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_DATA_ROOT", str(tmp_path))
    samples, sample_rate = tone(1.5)
    ref_audio = tmp_path / "library" / "voices" / "ref.wav"
    ref_audio.parent.mkdir(parents=True)
    ref_audio.write_bytes(b"RIFF")
    seen = {}

    def fake_generator(prompt):
        seen.update(prompt)
        return samples, sample_rate

    out_path = tmp_path / "library" / "voices" / "voice_ollie_clone.wav"
    summary = qwen.run_bridge(
        capability="voice_clone",
        out_path=out_path,
        request={
            "voice_id": "voice_ollie",
            "ref_audio_path": str(ref_audio),
            "description": "Ollie reference",
        },
        prompt_options={
            "model_dir": r"D:\hub\models--Qwen--Qwen3-TTS-12Hz-1.7B-Base\snapshots\abc",
        },
        generator=fake_generator,
    )
    assert summary["ok"] is True
    assert summary["capability"] == "voice_clone"
    assert summary["ref_audio_path"] == "library/voices/ref.wav"
    assert summary["x_vector_only_mode"] is True
    assert summary["clone_warning"] is None
    assert seen["capability"] == "voice_clone"
    sidecar = json.loads(Path(str(out_path) + ".json").read_text(encoding="utf8"))
    assert sidecar["model_snapshot"] == "Qwen3-TTS-12Hz-1.7B-Base@local"
    meta = sidecar["metadata"]
    assert meta["capability"] == "voice_clone"
    assert meta["cloned"] is True
    assert meta["clone_mode"] == "x_vector_only"
    assert meta["ref_audio_path"] == "library/voices/ref.wav"
    assert meta["ref_text"] is None
    assert meta["x_vector_only_mode"] is True
    assert meta["description"] == "Ollie reference"
    assert meta["text"] == qwen.DEFAULT_CLONE_TEXT
    assert qwen.display_path(str(tmp_path / "library" / "voices" / "ref.wav")) == (
        "library/voices/ref.wav"
    )
    assert qwen.display_path("/elsewhere/outside.wav") == "outside.wav"


@pytest.mark.skipif(os.name != "nt", reason="Windows POSIX-path fallback only")
def test_display_path_treats_posix_absolute_path_as_external_on_windows():
    assert qwen.display_path("/elsewhere/outside.wav") == "outside.wav"
    assert qwen.display_path("/elsewhere/nested/voice.wav") == "voice.wav"


def test_run_bridge_rejects_silent_output(tmp_path):
    out_path = tmp_path / "silent.wav"
    with pytest.raises(qwen.OutputError) as excinfo:
        qwen.run_bridge(
            capability="tts",
            out_path=out_path,
            request={"text": "Hello."},
            prompt_options={"model_dir": "M", "impl_dir": "I", "device": "cpu"},
            generator=lambda prompt: ([0.0] * 24000, 24000),
        )
    assert excinfo.value.exit_code == 4
    assert "silent" in str(excinfo.value)
    assert not out_path.exists()


def test_command_voice_cloner_with_qwen3_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("TELA_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv(
        "TELA_VOICE_CLONE_CMD",
        json.dumps(["shared-python", str(QWEN_PATH), "--out-path", "{out_path}"]),
    )
    samples, sample_rate = tone(1.25)
    seen = {}

    def fake_generator(prompt):
        seen.update(prompt)
        return samples, sample_rate

    monkeypatch.setattr(qwen, "generate_audio", fake_generator)
    ref_dir = tmp_path / "library" / "voices"
    ref_dir.mkdir(parents=True)
    ref_path = ref_dir / "ollie_ref.wav"
    ref_path.write_bytes(b"RIFF")
    config = load_command_config(Settings(data_root=tmp_path), "voice_clone")
    cloner = CommandVoiceCloner(config, runner=_cli_runner(qwen, monkeypatch))
    result = cloner.clone(
        VoiceCloneRequest(
            voice_id="voice_ollie",
            ref_audio_path="library/voices/ollie_ref.wav",
            description="Ollie reference voice",
            style="cheerful",
            ref_text="Hello from the Ollie reference clip.",
        )
    )
    assert result.provider == "command-qwen3-tts-clone"
    assert result.model == "qwen3-tts-clone"
    assert result.audio[:4] == b"RIFF"
    assert parse_wav_duration(result.audio) == pytest.approx(1.25, abs=0.001)
    assert seen["capability"] == "voice_clone"
    assert seen["ref_audio_path"] == str(ref_path.resolve())
    assert seen["voice_id"] == "voice_ollie"
    assert seen["ref_text"] == "Hello from the Ollie reference clip."
    assert seen["x_vector_only_mode"] is False
    meta = result.metadata
    assert meta["adapter_mode"] == "command"
    assert meta["placeholder"] is False and meta["real"] is True
    assert meta["engine"] == "qwen3_tts_local"
    assert meta["capability"] == "voice_clone"
    assert meta["cloned"] is True
    assert meta["voice_id"] == "voice_ollie"
    assert meta["reference"] == "library/voices/ollie_ref.wav"
    assert meta["ref_audio_path"] == "library/voices/ollie_ref.wav"
    assert meta["clone_mode"] == "icl"
    assert meta["ref_text"] == "Hello from the Ollie reference clip."
    assert meta["description"] == "Ollie reference voice"
    run_dir = (tmp_path / meta["run_dir"]).resolve()
    request_json = json.loads((run_dir / "request.json").read_text(encoding="utf8"))
    assert request_json["ref_audio_path"] == str(ref_path.resolve())
    assert request_json["ref_text"] == "Hello from the Ollie reference clip."
    assert request_json["capability"] == "voice_clone"

    with pytest.raises(Exception) as excinfo:
        cloner.clone(VoiceCloneRequest(voice_id="voice_ollie", ref_audio_path=None))
    assert getattr(excinfo.value, "code", None) == "reference_audio_required"


def test_resolve_prompt_request_seed_override_wins_for_rerun():
    prompt = qwen.resolve_prompt(
        {"text": "Hi", "voice_id": "voice_ollie"},
        voice_map={"voice_ollie": {"instruction": "Ollie.", "seed": 11}},
        seed_override=77,
    )
    assert prompt["seed"] == 77
    # Without an explicit override the voice-map seed still wins (existing rule).
    from_map = qwen.resolve_prompt(
        {"text": "Hi", "voice_id": "voice_ollie"},
        voice_map={"voice_ollie": {"instruction": "Ollie.", "seed": 11}},
    )
    assert from_map["seed"] == 11
