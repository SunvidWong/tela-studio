"""Tests for scripts/adapters/comfyui_audio.py (ComfyUI command-adapter bridge).

The bridge talks to ComfyUI over HTTP.  Tests never open a socket: the module's
``http_post_json`` / ``http_get_json`` / ``http_get_bytes`` helpers are
monkeypatched, and the real ``CommandMusicProvider`` / ``CommandSFXProvider``
code path is exercised through an injected runner that calls the bridge's
``main`` in-process.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.audio_api import (
    CommandMusicProvider,
    CommandVoiceDesigner,
    load_command_config,
)
from app.audio_api.adapters import MusicRequest, VoiceDesignRequest
from app.audio_api.audio_probe import encode_wav_header, parse_wav_duration
from app.core.config import Settings
from app.jobs.subprocess_runner import ProcessResult

REPO_ROOT = Path(__file__).resolve().parents[2]
BRIDGE_PATH = REPO_ROOT / "scripts" / "adapters" / "comfyui_audio.py"


def _load_bridge():
    spec = importlib.util.spec_from_file_location("tela_comfyui_audio_bridge", BRIDGE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = _load_bridge()


def wav_bytes(duration: float = 2.0, *, sample_rate: int = 24000) -> bytes:
    data_size = int(sample_rate * 2 * duration)
    return encode_wav_header(sample_rate=sample_rate, data_size=data_size) + b"\x00" * data_size


def _patch_comfy(monkeypatch, audio: bytes, *, outputs=None, status=None):
    calls: dict = {}
    history = {
        "pid-1": {
            "status": status or {"status_str": "success", "completed": True},
            "outputs": outputs
            if outputs is not None
            else {
                "9": {
                    "audio": [
                        {
                            "filename": "tela-music_00001.flac",
                            "subfolder": "audio",
                            "type": "output",
                        }
                    ]
                }
            },
        }
    }

    def fake_post(url, payload, timeout=60.0):
        calls["post"] = {"url": url, "payload": payload}
        return {"prompt_id": "pid-1", "number": 1, "node_errors": {}}

    def fake_get(url, timeout=60.0):
        calls.setdefault("gets", []).append(url)
        return history if "/history/" in url else {}

    def fake_bytes(url, timeout=120.0):
        calls["bytes_url"] = url
        return audio

    monkeypatch.setattr(bridge, "http_post_json", fake_post)
    monkeypatch.setattr(bridge, "http_get_json", fake_get)
    monkeypatch.setattr(bridge, "http_get_bytes", fake_bytes)
    return calls


# ---------------------------------------------------------------------------
# workflow builders
# ---------------------------------------------------------------------------


def test_build_music_workflow_minimax_music3_defaults(monkeypatch):
    for name in (
        "TELA_COMFYUI_MUSIC_UNET",
        "TELA_COMFYUI_MUSIC_CLIP",
        "TELA_COMFYUI_MUSIC_VAE",
        "TELA_COMFYUI_MUSIC_STEPS",
        "TELA_COMFYUI_MUSIC_CFG",
        "TELA_COMFYUI_SEED",
    ):
        monkeypatch.delenv(name, raising=False)
    workflow, meta = bridge.build_music_workflow(
        {
            "prompt": "Cheerful ukulele storytime music",
            "style": "playful",
            "lyrics": "",
            "bpm": 96,
            "duration_sec": 12.25,
            "instrumental": True,
        },
        seed=4242,
        prefix="audio/tela-music-out",
    )
    assert workflow["1"]["class_type"] == "UNETLoader"
    assert workflow["1"]["inputs"]["unet_name"] == r"H3\minimax_music3_dit_fp16.safetensors"
    assert workflow["2"]["inputs"]["type"] == "minimax"
    assert workflow["3"]["inputs"]["vae_name"] == "minimax_music3_dav.safetensors"
    encode = workflow["4"]["inputs"]
    assert encode["clip"] == ["2", 0]
    assert "Cheerful ukulele storytime music" in encode["caption"]
    assert "playful" in encode["caption"]
    assert "96 BPM" in encode["caption"]
    assert "Instrumental, no vocals" in encode["caption"]
    assert encode["max_duration"] == 12.25 and encode["seed"] == 4242
    sampler = workflow["7"]["inputs"]
    assert sampler["positive"] == ["4", 0] and sampler["negative"] == ["5", 0]
    assert sampler["latent_image"] == ["6", 0]
    assert workflow["6"]["inputs"]["seconds"] == ["4", 1]
    assert workflow["8"]["inputs"]["vae"] == ["3", 0]
    assert workflow["9"]["inputs"]["audio"] == ["8", 0]
    assert workflow["9"]["inputs"]["format"] == "flac"
    assert meta["workflow"] == "minimax_music3"
    assert meta["seed"] == 4242 and meta["steps"] == 30


def test_build_music_workflow_env_overrides_and_clamp(monkeypatch):
    monkeypatch.setenv("TELA_COMFYUI_MUSIC_STEPS", "18")
    monkeypatch.setenv("TELA_COMFYUI_MUSIC_CFG", "2.5")
    monkeypatch.setenv("TELA_COMFYUI_MUSIC_UNET", r"custom\music.safetensors")
    workflow, meta = bridge.build_music_workflow(
        {
            "prompt": "dark synth",
            "style": None,
            "lyrics": "[verse]\nla la",
            "duration_sec": 900,
            "instrumental": False,
        },
        seed=7,
    )
    assert workflow["1"]["inputs"]["unet_name"] == r"custom\music.safetensors"
    assert workflow["7"]["inputs"]["steps"] == 18
    assert workflow["7"]["inputs"]["cfg"] == 2.5
    assert workflow["4"]["inputs"]["cfg_scale"] == 2.5
    assert workflow["4"]["inputs"]["lyrics"] == "[verse]\nla la"
    assert workflow["4"]["inputs"]["max_duration"] == 360.0
    assert "Instrumental" not in workflow["4"]["inputs"]["caption"]
    assert meta["steps"] == 18 and meta["instrumental"] is False


def test_build_sfx_workflow_moss_soundeffect_v2(monkeypatch):
    monkeypatch.delenv("TELA_COMFYUI_SFX_STEPS", raising=False)
    workflow, meta = bridge.build_sfx_workflow(
        {"prompt": "cartoon door knock", "style": "close", "duration_sec": 4.0},
        seed=99,
        prefix="audio/tela-sfx-out",
    )
    engine = workflow["1"]["inputs"]
    assert workflow["1"]["class_type"] == "MossSoundEffectV2EngineNode"
    assert engine["model"] == "MOSS-SoundEffect-v2.0"
    assert engine["inference_steps"] == 100 and engine["cfg_scale"] == 4.0
    node = workflow["2"]["inputs"]
    assert workflow["2"]["class_type"] == "UnifiedSoundEffectsNode"
    assert node["TTS_engine"] == ["1", 0]
    assert "cartoon door knock" in node["description"]
    assert node["duration_seconds"] == 4.0 and node["seed"] == 99
    assert workflow["3"]["inputs"]["audio"] == ["2", 0]
    assert meta["workflow"] == "moss_soundeffect_v2"


def test_build_sfx_workflow_clamps_duration_and_requires_prompt():
    workflow, _ = bridge.build_sfx_workflow(
        {"prompt": "thunder", "duration_sec": 0.01}, seed=1
    )
    assert workflow["2"]["inputs"]["duration_seconds"] == 0.5
    workflow, _ = bridge.build_sfx_workflow(
        {"prompt": "thunder", "duration_sec": 9999}, seed=1
    )
    assert workflow["2"]["inputs"]["duration_seconds"] == 300.0
    with pytest.raises(bridge.BridgeError):
        bridge.build_sfx_workflow({"prompt": "  "}, seed=1)


def test_build_tts_workflow_tts_and_voice_design(monkeypatch):
    monkeypatch.delenv("TELA_COMFYUI_TTS_MODEL_VARIANT", raising=False)
    monkeypatch.delenv("TELA_COMFYUI_TTS_RUNTIME_MODE", raising=False)
    workflow, meta = bridge.build_tts_workflow(
        {"text": "Hello Ollie.", "language": "en"},
        seed=12345,
        capability="tts",
        voice_instruction="A bright child voice, front-centered.",
    )
    engine = workflow["1"]["inputs"]
    assert workflow["1"]["class_type"] == "Qwen3TTSEngineNode"
    assert engine["model_variant"] == "local:Qwen3-TTS-12Hz-1.7B-VoiceDesign"
    assert engine["language"] == "English"
    assert engine["runtime_mode"] == "⚠️ Shared Runtime"
    assert engine["use_torch_compile"] is False
    designer = workflow["2"]["inputs"]
    assert designer["TTS_engine"] == ["1", 0]
    assert designer["reference_text"] == "Hello Ollie."
    assert "front-centered" in designer["voice_instruction"]
    assert designer["seed"] == 12345
    assert workflow["3"]["inputs"]["audio"] == ["2", 1]
    assert meta["workflow"] == "qwen3_tts_voicedesign"

    design_workflow, design_meta = bridge.build_tts_workflow(
        {
            "name": "Ollie",
            "description": "A bright child voice.",
            "language": "zh",
            "role": "ollie",
        },
        seed=7,
        capability="voice_design",
        design_text="Preview line.",
        model_variant="Voice Design - 1.7B VoiceDesign",
        runtime_mode="main",
    )
    assert design_workflow["2"]["inputs"]["reference_text"] == "Preview line."
    assert design_workflow["2"]["inputs"]["voice_instruction"] == "A bright child voice."
    assert design_workflow["1"]["inputs"]["language"] == "Chinese"
    assert design_workflow["1"]["inputs"]["runtime_mode"] == "Main Environment"
    assert design_meta["capability"] == "voice_design"

    with pytest.raises(bridge.BridgeError):
        bridge.build_tts_workflow({"text": ""}, seed=1, capability="tts")


# ---------------------------------------------------------------------------
# request / output helpers
# ---------------------------------------------------------------------------


def test_find_audio_output_and_sniff_format():
    entry = {
        "outputs": {
            "10": {"text": ["hello"]},
            "9": {"audio": [{"filename": "a.flac", "subfolder": "audio", "type": "output"}]},
        }
    }
    found = bridge.find_audio_output(entry)
    assert found == {
        "filename": "a.flac",
        "subfolder": "audio",
        "type": "output",
        "node_id": "9",
    }
    with pytest.raises(bridge.BridgeError):
        bridge.find_audio_output({"outputs": {"9": {"text": ["x"]}}})
    assert bridge.sniff_format(b"RIFF1234WAVE") == "wav"
    assert bridge.sniff_format(b"fLaC....") == "flac"
    assert bridge.sniff_format(b"OggS....") == "ogg"
    assert bridge.sniff_format(b"ID3....") == "mp3"
    assert bridge.sniff_format(b"junk") == "bin"


def test_sniff_format_sees_mp3_frame_sync():
    assert bridge.sniff_format(b"\xff\xfb\x90\x00" + b"\x00" * 16) == "mp3"


def test_load_request_prefers_file_over_stdin(tmp_path, monkeypatch):
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps({"prompt": "from file"}), encoding="utf8")
    assert bridge.load_request(str(request_path), use_stdin=False)["prompt"] == "from file"
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]", encoding="utf8")
    with pytest.raises(bridge.BridgeError):
        bridge.load_request(str(bad), use_stdin=False)


def test_load_request_falls_back_to_stdin_and_rejects_empty(tmp_path, monkeypatch):
    import io

    monkeypatch.delenv("TELA_ADAPTER_REQUEST_JSON", raising=False)
    monkeypatch.setattr(bridge.sys, "stdin", io.StringIO('{"prompt": "from stdin"}'))
    assert bridge.load_request(None, use_stdin=True)["prompt"] == "from stdin"
    monkeypatch.setattr(bridge.sys, "stdin", io.StringIO("   "))
    with pytest.raises(bridge.BridgeError) as excinfo:
        bridge.load_request(str(tmp_path / "missing.json"), use_stdin=False)
    assert "no request JSON" in str(excinfo.value)


def test_seed_resolution_env(monkeypatch):
    monkeypatch.delenv("TELA_COMFYUI_SEED", raising=False)
    first = bridge._seed_for("music", {"seed": 1})
    assert isinstance(first, int) and first > 0
    monkeypatch.setenv("TELA_COMFYUI_SEED", "777")
    assert bridge._seed_for("music", {}) == 777
    # TTS keeps the same designed voice across lines.
    assert bridge._seed_for("tts", {"index": 1}) == 777
    assert bridge._seed_for("tts", {"index": 3}) == 777


# ---------------------------------------------------------------------------
# run_bridge: fake ComfyUI HTTP
# ---------------------------------------------------------------------------


def test_run_bridge_music_writes_audio_sidecar_and_metadata(tmp_path, monkeypatch):
    audio = wav_bytes(2.5)
    calls = _patch_comfy(monkeypatch, audio)
    out_path = tmp_path / "library" / "music" / "out.wav"
    summary = bridge.run_bridge(
        capability="music",
        out_path=out_path,
        request={
            "prompt": "sunny ukulele",
            "style": "bright",
            "bpm": 110,
            "duration_sec": 2.5,
            "instrumental": True,
        },
        server="http://127.0.0.1:18788",
        timeout=30,
        poll_interval=0.01,
    )
    assert out_path.is_file() and out_path.read_bytes() == audio
    assert summary["ok"] is True and summary["prompt_id"] == "pid-1"
    assert summary["duration_sec"] == 2.5 and summary["source_format"] == "wav"
    posted = calls["post"]
    assert posted["url"] == "http://127.0.0.1:18788/prompt"
    assert posted["payload"]["prompt"]["9"]["inputs"]["filename_prefix"].startswith(
        "audio/tela-music-out"
    )
    assert "filename=tela-music_00001.flac" in calls["bytes_url"]
    assert "subfolder=audio" in calls["bytes_url"]
    sidecar = json.loads(Path(str(out_path) + ".json").read_text(encoding="utf8"))
    assert sidecar["duration_sec"] == 2.5
    assert sidecar["request_id"] == "pid-1"
    assert sidecar["model_snapshot"] == "minimax_music3@comfyui"
    assert sidecar["usage"]["calls"] == 1
    comfy = sidecar["metadata"]["comfyui"]
    assert comfy["prompt_id"] == "pid-1"
    assert comfy["workflow"] == "minimax_music3"
    assert comfy["server"] == "http://127.0.0.1:18788"
    assert comfy["audio_format"] == "wav"
    assert comfy["output"]["filename"] == "tela-music_00001.flac"
    assert sidecar["metadata"]["source_format"] == "wav"


def test_run_bridge_sfx_uses_sfx_workflow(tmp_path, monkeypatch):
    audio = wav_bytes(1.0)
    calls = _patch_comfy(monkeypatch, audio)
    out_path = tmp_path / "out.wav"
    summary = bridge.run_bridge(
        capability="sfx",
        out_path=out_path,
        request={"prompt": "door knock", "duration_sec": 1.0},
        server="http://127.0.0.1:18788",
        timeout=30,
        poll_interval=0.01,
    )
    prompt = calls["post"]["payload"]["prompt"]
    assert prompt["1"]["class_type"] == "MossSoundEffectV2EngineNode"
    assert summary["workflow"] == "moss_soundeffect_v2"


def test_run_bridge_reports_comfy_error_status(tmp_path, monkeypatch):
    audio = wav_bytes(1.0)
    _patch_comfy(
        monkeypatch,
        audio,
        status={
            "status_str": "error",
            "completed": False,
            "messages": [["execution_error", {"exception_message": "boom"}]],
        },
    )
    with pytest.raises(bridge.BridgeError) as excinfo:
        bridge.run_bridge(
            capability="music",
            out_path=tmp_path / "out.wav",
            request={"prompt": "x", "duration_sec": 1},
            server="http://127.0.0.1:18788",
            timeout=5,
            poll_interval=0.01,
        )
    assert "ComfyUI prompt failed" in str(excinfo.value)


def test_submit_prompt_surfaces_node_errors(monkeypatch):
    monkeypatch.setattr(
        bridge,
        "http_post_json",
        lambda url, payload, timeout=60.0: {
            "prompt_id": "pid-1",
            "node_errors": {"4": {"errors": ["bad clip"]}},
        },
    )
    with pytest.raises(bridge.BridgeError) as excinfo:
        bridge.submit_prompt("http://127.0.0.1:1", {"1": {}})
    assert "node errors" in str(excinfo.value)


def test_wait_for_history_timeout_without_network(monkeypatch):
    clock = {"now": 0.0}

    monkeypatch.setattr(bridge, "http_get_json", lambda url, timeout=60.0: {})
    with pytest.raises(bridge.BridgeError) as excinfo:
        bridge.wait_for_history(
            "http://127.0.0.1:1",
            "pid-1",
            timeout=3.0,
            poll_interval=1.0,
            sleep=lambda _: clock.__setitem__("now", clock["now"] + 1.0),
            monotonic=lambda: clock["now"],
        )
    assert "timed out" in str(excinfo.value)


def test_write_audio_output_rejects_unknown_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "find_ffmpeg", lambda explicit=None: None)
    with pytest.raises(bridge.BridgeError):
        bridge.write_audio_output(b"not audio", tmp_path / "out.wav")
    with pytest.raises(bridge.BridgeError) as excinfo:
        bridge.write_audio_output(b"fLaC" + b"\x00" * 64, tmp_path / "out.wav")
    assert "ffmpeg" in str(excinfo.value)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_write_audio_output_converts_flac_to_wav_with_ffmpeg(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    source = tmp_path / "tone.flac"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.6",
            "-ac",
            "1",
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    out_path = tmp_path / "converted.wav"
    result = bridge.write_audio_output(source.read_bytes(), out_path, ffmpeg=ffmpeg)
    assert result["source_format"] == "flac"
    assert result["duration_sec"] == pytest.approx(0.6, abs=0.05)
    data = out_path.read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    assert parse_wav_duration(data) == pytest.approx(0.6, abs=0.05)
    assert not list(tmp_path.glob("_comfy_source_*"))


# ---------------------------------------------------------------------------
# CLI main + real CommandMusicProvider / CommandVoiceDesigner integration
# ---------------------------------------------------------------------------


def test_cli_main_prints_json_and_writes_output(tmp_path, monkeypatch, capsys):
    audio = wav_bytes(1.5)
    _patch_comfy(monkeypatch, audio)
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps({"prompt": "calm piano", "duration_sec": 1.5}), encoding="utf8"
    )
    out_path = tmp_path / "out.wav"
    code = bridge.main(
        [
            "--out-path",
            str(out_path),
            "--capability",
            "music",
            "--request-json",
            str(request_path),
            "--server",
            "http://127.0.0.1:18788",
            "--timeout",
            "10",
            "--poll-interval",
            "0.01",
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert summary["ok"] is True and summary["duration_sec"] == 1.5
    assert out_path.is_file()


def test_cli_main_errors_on_missing_prompt(tmp_path, capsys):
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps({"prompt": ""}), encoding="utf8")
    code = bridge.main(
        [
            "--out-path",
            str(tmp_path / "out.wav"),
            "--capability",
            "music",
            "--request-json",
            str(request_path),
            "--server",
            "http://127.0.0.1:18788",
        ]
    )
    assert code == 2
    assert "prompt" in capsys.readouterr().err


def _bridge_runner(module, monkeypatch):
    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        args = [
            "--out-path",
            env["TELA_ADAPTER_OUT_PATH"],
            "--capability",
            env["TELA_ADAPTER_CAPABILITY"],
            "--request-json",
            env["TELA_ADAPTER_REQUEST_JSON"],
            "--server",
            "http://127.0.0.1:18788",
            "--timeout",
            "10",
            "--poll-interval",
            "0.01",
        ]
        import io
        from contextlib import redirect_stderr, redirect_stdout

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


def test_command_music_provider_with_comfyui_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_MUSIC_CMD",
        json.dumps(["bridge-python", str(BRIDGE_PATH), "--out-path", "{out_path}"]),
    )
    audio = wav_bytes(3.0)
    calls = _patch_comfy(monkeypatch, audio)
    config = load_command_config(Settings(data_root=tmp_path), "music")
    provider = CommandMusicProvider(config, runner=_bridge_runner(bridge, monkeypatch))
    result = provider.generate(
        MusicRequest(
            kind="music",
            prompt="upbeat children's theme",
            style="bright",
            bpm=110,
            duration_sec=3.0,
            instrumental=True,
            episode_id="ep1",
        )
    )
    assert result.audio == audio and result.duration_sec == 3.0
    assert result.metadata["adapter_mode"] == "command"
    assert result.metadata["placeholder"] is False
    assert result.metadata["real"] is True
    assert result.metadata["capability"] == "music"
    assert result.metadata["comfyui"]["prompt_id"] == "pid-1"
    assert result.metadata["requested_duration_sec"] == 3.0
    assert result.request_id == "pid-1"
    assert result.model_snapshot == "minimax_music3@comfyui"
    assert calls["post"]["payload"]["prompt"]["9"]["class_type"] == "SaveAudioAdvanced"
    run_dir = (tmp_path / result.metadata["run_dir"]).resolve()
    assert run_dir.is_relative_to(tmp_path.resolve())
    assert run_dir.name.startswith("run_")
    assert (run_dir / "request.json").is_file()
    assert (run_dir / "stdout.log").read_text(encoding="utf8").strip()


def test_command_sfx_provider_with_comfyui_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_SFX_CMD",
        json.dumps(["bridge-python", str(BRIDGE_PATH), "--out-path", "{out_path}"]),
    )
    audio = wav_bytes(1.0)
    calls = _patch_comfy(monkeypatch, audio)
    config = load_command_config(Settings(data_root=tmp_path), "sfx")
    provider = CommandMusicProvider(config, runner=_bridge_runner(bridge, monkeypatch))
    result = provider.generate(
        MusicRequest(kind="sfx", prompt="door knock", duration_sec=1.0)
    )
    assert result.metadata["capability"] == "sfx"
    assert result.metadata["placeholder"] is False
    assert calls["post"]["payload"]["prompt"]["1"]["class_type"] == "MossSoundEffectV2EngineNode"


def test_command_voice_designer_with_comfyui_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_VOICE_DESIGN_CMD",
        json.dumps(["bridge-python", str(BRIDGE_PATH), "--out-path", "{out_path}"]),
    )
    audio = wav_bytes(2.0)
    calls = _patch_comfy(monkeypatch, audio)
    config = load_command_config(Settings(data_root=tmp_path), "voice_design")
    provider = CommandVoiceDesigner(config, runner=_bridge_runner(bridge, monkeypatch))
    result = provider.design(
        VoiceDesignRequest(
            name="Ollie",
            description="A bright child voice, front-centered.",
            language="en",
            role="ollie",
            style="cheerful",
        )
    )
    assert result.audio == audio
    assert result.metadata["placeholder"] is False
    assert result.metadata["adapter_mode"] == "command"
    prompt = calls["post"]["payload"]["prompt"]
    assert prompt["1"]["class_type"] == "Qwen3TTSEngineNode"
    assert prompt["2"]["inputs"]["voice_instruction"] == "A bright child voice, front-centered."
