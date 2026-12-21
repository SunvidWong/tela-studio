"""Tests for scripts/adapters/whisper_faster.py (offline faster-whisper CLI).

No faster-whisper / torch import happens in most tests: the heavy model call is
either monkeypatched or replaced by a tiny fake package on PYTHONPATH for a
real subprocess + WhisperCliProvider integration run.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

from app.delivery.transcript import WhisperCliProvider

REPO_ROOT = Path(__file__).resolve().parents[2]
WHISPER_PATH = REPO_ROOT / "scripts" / "adapters" / "whisper_faster.py"

ENV_NAMES = (
    "TELA_WHISPER_MODEL_DIR",
    "TELA_WHISPER_MODEL",
    "TELA_WHISPER_HF_HUB",
    "TELA_WHISPER_DEVICE",
    "TELA_WHISPER_COMPUTE_TYPE",
    "TELA_WHISPER_BEAM_SIZE",
    "TELA_WHISPER_LANGUAGE",
)


def _load():
    spec = importlib.util.spec_from_file_location("tela_whisper_faster", WHISPER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


whisper = _load()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _make_model_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "model.bin").write_bytes(b"\x00" * 8)
    (root / "config.json").write_text("{}", encoding="utf8")
    return root


def _make_audio(tmp_path: Path, name: str = "final_mix.wav") -> Path:
    audio = tmp_path / name
    audio.write_bytes(b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 32)
    return audio


def test_language_code_mapping():
    assert whisper.language_code("en") == "en"
    assert whisper.language_code("English") == "en"
    assert whisper.language_code("en-US") == "en"
    assert whisper.language_code("ZH") == "zh"
    assert whisper.language_code("ja") == "ja"
    assert whisper.language_code("") is None
    assert whisper.language_code("auto") is None
    assert whisper.language_code(None) is None
    assert whisper.language_code("xx-custom") == "xx-custom"


def test_resolve_model_dir_explicit_and_named_hf_cache(tmp_path, monkeypatch):
    explicit = _make_model_dir(tmp_path / "explicit")
    assert whisper.resolve_model_dir(model_dir=str(explicit)) == explicit

    hub = tmp_path / "hub"
    small = _make_model_dir(hub / "models--Systran--faster-whisper-small.en" / "snapshots" / "abc123")
    (hub / "models--Systran--faster-whisper-small.en" / "refs").mkdir(parents=True)
    (hub / "models--Systran--faster-whisper-small.en" / "refs" / "main").write_text(
        "abc123\n", encoding="utf8"
    )
    medium = _make_model_dir(hub / "models--Systran--faster-whisper-medium" / "snapshots" / "def456")

    assert whisper.resolve_model_dir(model="small.en", hf_hub=str(hub)) == small
    assert whisper.resolve_model_dir(model="SMALL-EN", hf_hub=str(hub)) == small
    assert whisper.resolve_model_dir(model="medium", hf_hub=str(hub)) == medium

    monkeypatch.setenv("TELA_WHISPER_HF_HUB", str(hub))
    assert whisper.resolve_model_dir(model="medium") == medium
    monkeypatch.setenv("TELA_WHISPER_MODEL_DIR", str(explicit))
    assert whisper.resolve_model_dir() == explicit

    monkeypatch.delenv("TELA_WHISPER_MODEL_DIR")
    with pytest.raises(whisper.BridgeError):
        whisper.resolve_model_dir(model="large-v3", hf_hub=str(hub))

    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    with pytest.raises(whisper.BridgeError):
        whisper.resolve_model_dir(model_dir=str(incomplete))


def test_english_only_model_rejects_non_english_language(tmp_path):
    audio = _make_audio(tmp_path)
    hub = tmp_path / "hub"
    small_en = _make_model_dir(
        hub / "models--Systran--faster-whisper-small.en" / "snapshots" / "abc"
    )
    medium = _make_model_dir(
        hub / "models--Systran--faster-whisper-medium" / "snapshots" / "def"
    )
    assert whisper.model_is_english_only(small_en, "small.en") is True
    assert whisper.model_is_english_only(medium, "medium") is False

    with pytest.raises(whisper.BridgeError) as excinfo:
        whisper.resolve_prompt(
            audio=str(audio),
            model="small.en",
            hf_hub=str(hub),
            language="zh",
        )
    assert "English-only" in str(excinfo.value)
    assert "medium" in str(excinfo.value)

    prompt = whisper.resolve_prompt(
        audio=str(audio), model="medium", hf_hub=str(hub), language="zh"
    )
    assert prompt["language"] == "zh" and prompt["english_only"] is False
    prompt = whisper.resolve_prompt(
        audio=str(audio), model="small.en", hf_hub=str(hub), language="en"
    )
    assert prompt["language"] == "en" and prompt["english_only"] is True
    prompt = whisper.resolve_prompt(
        audio=str(audio), model="small.en", hf_hub=str(hub)
    )
    assert prompt["language"] is None and prompt["english_only"] is True
    with pytest.raises(whisper.BridgeError):
        whisper.resolve_prompt(
            audio=str(audio), model_dir=str(small_en), language="Chinese"
        )


def test_resolve_prompt_validates_audio_and_options(tmp_path, monkeypatch):
    audio = _make_audio(tmp_path)
    model = _make_model_dir(tmp_path / "small")
    prompt = whisper.resolve_prompt(audio=str(audio), model_dir=str(model))
    assert prompt["audio"] == str(audio)
    assert prompt["model_dir"] == str(model)
    assert prompt["language"] is None
    assert prompt["device"] == "cpu" and prompt["compute_type"] == "int8"
    assert prompt["beam_size"] == 5

    prompt = whisper.resolve_prompt(
        audio=str(audio),
        model_dir=str(model),
        language="en",
        device="cuda",
        beam_size=2,
    )
    assert prompt["language"] == "en"
    assert prompt["compute_type"] == "float16"
    assert prompt["beam_size"] == 2

    monkeypatch.setenv("TELA_WHISPER_BEAM_SIZE", "not-a-number")
    with pytest.raises(whisper.BridgeError):
        whisper.resolve_prompt(audio=str(audio), model_dir=str(model))
    monkeypatch.setenv("TELA_WHISPER_BEAM_SIZE", "3")
    assert whisper.resolve_prompt(audio=str(audio), model_dir=str(model))["beam_size"] == 3

    with pytest.raises(whisper.BridgeError):
        whisper.resolve_prompt(audio="", model_dir=str(model))
    with pytest.raises(whisper.BridgeError):
        whisper.resolve_prompt(audio=str(tmp_path / "missing.wav"), model_dir=str(model))
    with pytest.raises(whisper.BridgeError):
        whisper.resolve_prompt(audio=str(audio), model_dir=str(model), device="tpu")


def test_transcribe_with_fake_faster_whisper(monkeypatch):
    calls: dict = {}

    class FakeSegment:
        def __init__(self, start, end, text, avg_logprob=None):
            self.start = start
            self.end = end
            self.text = text
            if avg_logprob is not None:
                self.avg_logprob = avg_logprob

    class FakeInfo:
        language = "en"
        duration = 12.25

    class FakeModel:
        def __init__(self, model_dir, device, compute_type):
            calls["init"] = (model_dir, device, compute_type)

        def transcribe(self, audio, language=None, beam_size=5, word_timestamps=False):
            calls["transcribe"] = (audio, language, beam_size, word_timestamps)
            return (
                [
                    FakeSegment(0.5, 1.9, " Hello Ollie! ", -0.12),
                    FakeSegment(2.0, 2.0, "tiny"),
                    FakeSegment(2.5, 3.0, "   "),
                    FakeSegment(4.0, 6.5, "Let's learn English."),
                ],
                FakeInfo(),
            )

    fake_module = types.SimpleNamespace(WhisperModel=FakeModel)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_module)

    payload = whisper.transcribe(
        {
            "audio": "C:/tmp/final_mix.wav",
            "model_dir": "C:/models/small.en",
            "language": "en",
            "device": "cpu",
            "compute_type": "int8",
            "beam_size": 3,
        }
    )
    assert calls["init"] == ("C:/models/small.en", "cpu", "int8")
    assert calls["transcribe"] == ("C:/tmp/final_mix.wav", "en", 3, False)
    assert payload["provider"] == "faster-whisper"
    assert payload["language"] == "en"
    assert payload["duration_sec"] == 12.25
    assert payload["segments"] == [
        {"start": 0.5, "end": 1.9, "text": "Hello Ollie!", "avg_logprob": -0.12},
        {"start": 2.0, "end": 2.01, "text": "tiny"},
        {"start": 4.0, "end": 6.5, "text": "Let's learn English."},
    ]


def test_transcribe_import_and_model_errors_are_exit_3(monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    with pytest.raises(whisper.TranscribeError):
        whisper.transcribe(
            {
                "audio": "a.wav",
                "model_dir": "m",
                "language": None,
                "device": "cpu",
                "compute_type": "int8",
                "beam_size": 5,
            }
        )

    class BoomModel:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("bad weights")

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=BoomModel))
    with pytest.raises(whisper.TranscribeError):
        whisper.transcribe(
            {
                "audio": "a.wav",
                "model_dir": "m",
                "language": None,
                "device": "cpu",
                "compute_type": "int8",
                "beam_size": 5,
            }
        )


def test_main_prints_json_and_writes_out_dir(tmp_path, monkeypatch, capsys):
    audio = _make_audio(tmp_path)
    model = _make_model_dir(tmp_path / "small")
    payload = {
        "provider": "faster-whisper",
        "model_dir": str(model),
        "language": "en",
        "duration_sec": 12.25,
        "segments": [{"start": 0.0, "end": 1.0, "text": "Hello!"}],
    }
    captured: dict = {}

    def fake_transcribe(prompt):
        captured["prompt"] = prompt
        return payload

    monkeypatch.setattr(whisper, "transcribe", fake_transcribe)
    out_dir = tmp_path / "out"
    code = whisper.main(
        [
            "--audio",
            str(audio),
            "--model-dir",
            str(model),
            "--language",
            "en",
            "--out-dir",
            str(out_dir),
        ]
    )
    assert code == 0
    assert captured["prompt"]["audio"] == str(audio)
    stdout = capsys.readouterr().out.strip()
    assert json.loads(stdout) == payload
    written = out_dir / f"{audio.stem}.json"
    assert written.is_file()
    assert json.loads(written.read_text(encoding="utf8")) == payload

    # Provider appends --output_dir/--output_format when argv[0] looks like whisper.
    provider_out = tmp_path / "provider-out"
    code = whisper.main(
        [
            "--audio",
            str(audio),
            "--model-dir",
            str(model),
            "--output_dir",
            str(provider_out),
            "--output_format",
            "json",
        ]
    )
    assert code == 0
    capsys.readouterr()
    assert json.loads((provider_out / f"{audio.stem}.json").read_text(encoding="utf8")) == payload
    srt_out = tmp_path / "srt-out"
    code = whisper.main(
        [
            "--audio",
            str(audio),
            "--model-dir",
            str(model),
            "--output-dir",
            str(srt_out),
            "--output-format",
            "srt",
        ]
    )
    assert code == 0
    capsys.readouterr()
    srt_text = (srt_out / f"{audio.stem}.srt").read_text(encoding="utf8")
    assert "00:00:00,000 --> 00:00:01,000" in srt_text and "Hello!" in srt_text
    code = whisper.main(
        [
            "--audio",
            str(audio),
            "--model-dir",
            str(model),
            "--output_format",
            "docx",
        ]
    )
    assert code == 2
    assert "unsupported output format" in capsys.readouterr().err

    code = whisper.main(["--model-dir", str(model)])
    assert code == 2
    assert "audio" in capsys.readouterr().err

    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf8")
    code = whisper.main(
        ["--audio", str(audio), "--model-dir", str(model), "--out-dir", str(blocker)]
    )
    assert code == 4
    assert "whisper_faster error" in capsys.readouterr().err


def _fake_package(root: Path) -> Path:
    package = root / "faster_whisper"
    package.mkdir(parents=True)
    package.joinpath("__init__.py").write_text(
        "class _Seg:\n"
        "    def __init__(self, start, end, text):\n"
        "        self.start = start\n"
        "        self.end = end\n"
        "        self.text = text\n"
        "\n"
        "class _Info:\n"
        "    language = 'en'\n"
        "    duration = 2.5\n"
        "\n"
        "class WhisperModel:\n"
        "    def __init__(self, model_dir, device, compute_type):\n"
        "        self.args = (model_dir, device, compute_type)\n"
        "    def transcribe(self, audio, language=None, beam_size=5, word_timestamps=False):\n"
        "        assert audio.endswith('.wav')\n"
        "        return [_Seg(0.0, 1.0, 'Hello!'), _Seg(1.0, 2.5, 'Look, a starfish.')], _Info()\n",
        encoding="utf8",
    )
    return root


def test_real_subprocess_and_whisper_cli_provider_integration(tmp_path):
    audio = _make_audio(tmp_path)
    model = _make_model_dir(tmp_path / "small")
    fake_root = _fake_package(tmp_path / "fakepkg")
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = str(fake_root)
    command = [
        sys.executable,
        str(WHISPER_PATH),
        "--model-dir",
        str(model),
        "--audio",
        "{audio}",
    ]
    provider = WhisperCliProvider(command, timeout=60, env=env)
    segments = provider.transcribe(str(audio), language="en")
    assert [item["text"] for item in segments] == ["Hello!", "Look, a starfish."]
    assert segments[0]["start_sec"] == 0.0 and segments[0]["end_sec"] == 1.0
    assert segments[1]["start_sec"] == 1.0 and segments[1]["end_sec"] == 2.5
