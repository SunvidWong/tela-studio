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
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from app.audio_api import (
    CommandTTSProvider,
    CommandVoiceDesigner,
    load_command_config,
)
from app.audio_api.adapters import TTSRequest, VoiceDesignRequest
from app.audio_api.audio_probe import parse_wav_duration
from app.core.config import Settings
from app.jobs.subprocess_runner import ProcessResult

REPO_ROOT = Path(__file__).resolve().parents[2]
QWEN_PATH = REPO_ROOT / "scripts" / "adapters" / "qwen3_tts_local.py"

PROMPT_ENV = (
    "TELA_QWEN_TTS_MODEL_DIR",
    "TELA_QWEN_TTS_IMPL_DIR",
    "TELA_QWEN_TTS_VOICE_INSTRUCTION",
    "TELA_TTS_VOICE_INSTRUCTION",
    "TELA_QWEN_TTS_DESIGN_TEXT",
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
    assert prompt["impl_dir"].endswith("qwen3_tts\\impl")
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

    # Explicit option wins over env, request description is the last fallback.
    prompt = qwen.resolve_prompt(
        {"text": "Hello.", "description": "desc voice"},
        capability="tts",
        voice_instruction="cli instruction",
    )
    assert prompt["instruction"] == "cli instruction"
    monkeypatch.delenv("TELA_QWEN_TTS_VOICE_INSTRUCTION")
    prompt = qwen.resolve_prompt({"text": "Hello.", "description": "desc voice"}, capability="tts")
    assert prompt["instruction"] == "desc voice"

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


def test_command_tts_provider_uses_instruction_description_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_TTS_CMD",
        json.dumps(["shared-python", str(QWEN_PATH), "--out-path", "{out_path}"]),
    )
    monkeypatch.delenv("TELA_QWEN_TTS_VOICE_INSTRUCTION", raising=False)
    monkeypatch.delenv("TELA_TTS_VOICE_INSTRUCTION", raising=False)
    samples, sample_rate = tone(0.2)
    seen = {}

    def fake_generator(prompt):
        seen.update(prompt)
        return samples, sample_rate

    monkeypatch.setattr(qwen, "generate_audio", fake_generator)
    config = load_command_config(Settings(data_root=tmp_path), "tts")
    provider = CommandTTSProvider(config, runner=_cli_runner(qwen, monkeypatch))
    provider.synthesize(TTSRequest(text="Hello.", voice_id="v1", language="en"))
    assert "front-centered" in seen["instruction"]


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
