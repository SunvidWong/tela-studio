"""Tests for scripts/adapters/comfyui_audio.py (ComfyUI command-adapter bridge).

The bridge talks to ComfyUI over HTTP.  Most tests monkeypatch the module's
``http_post_json`` / ``http_get_json`` / ``http_get_bytes`` helpers and drive
the real ``CommandMusicProvider`` / ``CommandVoiceDesigner`` code path through
an injected runner that calls the bridge's ``main`` in-process.  One smoke test
spawns the real CLI subprocess through ``run_process`` against a loopback
``http.server`` double, so argv/env propagation and exit codes are covered too.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


def _patch_comfy(
    monkeypatch,
    audio: bytes,
    *,
    outputs=None,
    status=None,
    history=None,
    prompt_id: str = "pid-1",
):
    calls: dict = {}
    if history is None:
        history = {
            prompt_id: {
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
        calls.setdefault("posts", []).append({"url": url, "payload": payload})
        if url.endswith("/prompt"):
            calls["post"] = {"url": url, "payload": payload}
            return {"prompt_id": prompt_id, "number": 1, "node_errors": {}}
        return {"ok": True}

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
    assert (
        design_workflow["2"]["inputs"]["voice_instruction"]
        == "A bright child voice., ollie"
    )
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
    assert (
        prompt["2"]["inputs"]["voice_instruction"]
        == "A bright child voice, front-centered., ollie, cheerful"
    )


# ---------------------------------------------------------------------------
# P1-1: voice map resolution (voice_id / speaker)
# ---------------------------------------------------------------------------


def test_voice_map_file_and_inline_loading(tmp_path):
    entries, source = bridge.load_voice_map(None)
    assert entries == {} and source is None
    map_file = tmp_path / "voices.json"
    map_file.write_text(
        json.dumps(
            {
                "voice_ollie": {
                    "instruction": "A bright child voice.",
                    "seed": 11,
                    "language": "en",
                },
                "narrator": {"instruction": "A warm adult narrator.", "seed": 22},
            }
        ),
        encoding="utf8",
    )
    entries, source = bridge.load_voice_map(str(map_file))
    assert source == str(map_file)
    assert entries["voice_ollie"] == {
        "instruction": "A bright child voice.",
        "seed": 11,
        "language": "en",
    }
    assert entries["narrator"]["seed"] == 22
    inline, inline_source = bridge.load_voice_map('{"v1": {"instruction": "Inline."}}')
    assert inline == {"v1": {"instruction": "Inline."}} and inline_source == "inline"

    with pytest.raises(bridge.BridgeError):
        bridge.load_voice_map(str(tmp_path / "missing.json"))
    for bad in (
        "not json",
        "[]",
        '{"v1": "text"}',
        '{"v1": {"instruction": 5}}',
        '{"v1": {"seed": "abc"}}',
        '{"v1": {"seed": 0}}',
        '{"v1": {"language": 3}}',
    ):
        with pytest.raises(bridge.BridgeError):
            bridge.load_voice_map(bad)


def test_resolve_tts_voice_voice_id_speaker_and_warnings(monkeypatch):
    for name in (
        "TELA_COMFYUI_TTS_VOICE_INSTRUCTION",
        "TELA_TTS_VOICE_INSTRUCTION",
        "TELA_COMFYUI_SEED",
    ):
        monkeypatch.delenv(name, raising=False)
    voice_map = {
        "voice_ollie": {"instruction": "Child voice.", "seed": 7, "language": "en"},
        "ollie": {"instruction": "Speaker-keyed child voice.", "seed": 9},
    }
    by_id = bridge.resolve_tts_voice(
        {"voice_id": "voice_ollie", "speaker": "ollie"},
        voice_map=voice_map,
        voice_map_source="map.json",
        default_seed=12345,
    )
    assert by_id["resolved_by"] == "voice_id"
    assert by_id["instruction"] == "Child voice." and by_id["seed"] == 7
    assert by_id["language"] == "en" and by_id["warning"] is None
    assert by_id["voice_id"] == "voice_ollie" and by_id["speaker"] == "ollie"

    by_speaker = bridge.resolve_tts_voice(
        {"voice_id": "unknown", "speaker": "ollie"},
        voice_map=voice_map,
        voice_map_source="map.json",
        default_seed=12345,
    )
    assert by_speaker["resolved_by"] == "speaker"
    assert by_speaker["seed"] == 9
    assert "speaker-keyed" in by_speaker["instruction"].lower()

    missing = bridge.resolve_tts_voice(
        {"voice_id": "voice_ghost"},
        voice_map=voice_map,
        voice_map_source="map.json",
        voice_instruction="Fallback global voice.",
        default_seed=99,
    )
    assert missing["resolved_by"] == "default" and missing["seed"] == 99
    assert missing["instruction"] == "Fallback global voice."
    assert "not found in voice map" in missing["warning"]

    no_map = bridge.resolve_tts_voice(
        {"voice_id": "voice_ollie"},
        voice_map=None,
        voice_map_source=None,
        default_seed=12345,
    )
    assert no_map["resolved_by"] == "default"
    assert "no voice map configured" in no_map["warning"]
    assert "front-centered" in no_map["instruction"]

    monkeypatch.setenv("TELA_COMFYUI_TTS_VOICE_INSTRUCTION", "Env global voice.")
    env_default = bridge.resolve_tts_voice({}, default_seed=12345)
    assert env_default["instruction"] == "Env global voice."
    assert env_default["resolved_by"] == "default"


def test_build_tts_workflow_applies_voice_map_and_records_meta():
    workflow, meta = bridge.build_tts_workflow(
        {"text": "Hello.", "voice_id": "voice_ollie", "speaker": "ollie", "language": "en"},
        seed=12345,
        capability="tts",
        voice_map={
            "voice_ollie": {"instruction": "Child voice.", "seed": 555, "language": "zh"}
        },
        voice_map_source="voices.json",
    )
    designer = workflow["2"]["inputs"]
    assert designer["voice_instruction"] == "Child voice."
    assert designer["seed"] == 555
    assert workflow["1"]["inputs"]["language"] == "Chinese"
    assert meta["seed"] == 555
    assert meta["voice_resolved_by"] == "voice_id"
    assert meta["voice_id"] == "voice_ollie" and meta["speaker"] == "ollie"
    assert meta["voice_warning"] is None
    assert meta["voice_map_source"] == "voices.json"


# ---------------------------------------------------------------------------
# P1-3: loopback-only ComfyUI URL
# ---------------------------------------------------------------------------


def test_validate_server_loopback_only_and_remote_optin(monkeypatch):
    monkeypatch.delenv("TELA_COMFYUI_ALLOW_REMOTE", raising=False)
    monkeypatch.delenv("TELA_AUDIO_ALLOW_ONLINE", raising=False)
    assert bridge.validate_server("http://127.0.0.1:18788/") == "http://127.0.0.1:18788"
    assert bridge.validate_server("http://localhost:8188") == "http://localhost:8188"
    assert bridge.validate_server("http://[::1]:8188") == "http://[::1]:8188"
    for bad in (
        "http://192.168.1.10:8188",
        "https://comfy.example.com",
        "http://192.168.1.5:8188",
        "ftp://127.0.0.1:21",
        "http://user:pass@127.0.0.1:8188",
        "http://127.0.0.1:8188?x=1",
        "http://127.0.0.1:8188#frag",
        "",
    ):
        with pytest.raises(bridge.BridgeError):
            bridge.validate_server(bad)
    monkeypatch.setenv("TELA_COMFYUI_ALLOW_REMOTE", "1")
    assert (
        bridge.validate_server("http://192.168.1.10:8188")
        == "http://192.168.1.10:8188"
    )
    monkeypatch.delenv("TELA_COMFYUI_ALLOW_REMOTE")
    monkeypatch.setenv("TELA_AUDIO_ALLOW_ONLINE", "true")
    assert bridge.validate_server("http://192.168.1.10:8188") == "http://192.168.1.10:8188"


def test_run_bridge_rejects_remote_server_before_any_request(tmp_path, monkeypatch):
    calls = _patch_comfy(monkeypatch, wav_bytes(1.0))
    with pytest.raises(bridge.BridgeError):
        bridge.run_bridge(
            capability="music",
            out_path=tmp_path / "out.wav",
            request={"prompt": "x", "duration_sec": 1},
            server="http://192.168.1.10:8188",
            timeout=5,
        )
    assert "posts" not in calls


# ---------------------------------------------------------------------------
# P1-2: cancel ComfyUI prompt on timeout / interrupt / error
# ---------------------------------------------------------------------------


def test_compute_wait_timeout_clamps_to_adapter_timeout(monkeypatch):
    monkeypatch.delenv("TELA_ADAPTER_TIMEOUT", raising=False)
    monkeypatch.delenv("TELA_COMFYUI_TIMEOUT", raising=False)
    assert bridge.compute_wait_timeout(None) == 1500.0
    assert bridge.compute_wait_timeout(42.0) == 42.0
    monkeypatch.setenv("TELA_COMFYUI_TIMEOUT", "900")
    assert bridge.compute_wait_timeout(None) == 900.0
    monkeypatch.setenv("TELA_ADAPTER_TIMEOUT", "600")
    assert bridge.compute_wait_timeout(None) == 570.0
    assert bridge.compute_wait_timeout(100.0) == 100.0
    monkeypatch.setenv("TELA_ADAPTER_TIMEOUT", "10")
    assert bridge.compute_wait_timeout(None) == 5.0
    monkeypatch.setenv("TELA_ADAPTER_TIMEOUT", "abc")
    with pytest.raises(bridge.BridgeError):
        bridge.compute_wait_timeout(None)


def test_run_bridge_timeout_cancels_comfyui_prompt(tmp_path, monkeypatch):
    calls = _patch_comfy(monkeypatch, wav_bytes(1.0), history={})
    out_path = tmp_path / "out.wav"
    with pytest.raises(bridge.BridgeTimeout) as excinfo:
        bridge.run_bridge(
            capability="music",
            out_path=out_path,
            request={"prompt": "slow music", "duration_sec": 1},
            server="http://127.0.0.1:18788",
            timeout=0.05,
            poll_interval=0.01,
        )
    assert excinfo.value.exit_code == bridge.EXIT_COMFY_ERROR == 3
    post_urls = [item["url"] for item in calls["posts"]]
    assert post_urls[0].endswith("/prompt")
    assert any(url.endswith("/api/jobs/pid-1/cancel") for url in post_urls)
    marker = json.loads((tmp_path / "comfyui_prompt.json").read_text(encoding="utf8"))
    assert marker["status"] == "cancelled"
    assert marker["prompt_id"] == "pid-1"
    assert marker["cancellation"]["cancelled"] is True
    assert not out_path.exists()


def test_cancel_prompt_falls_back_to_queue_and_interrupt_and_never_raises(monkeypatch):
    seen: list[dict] = []

    class _FakeResponse:
        pass

    def fake_post(url, payload, timeout=60.0):
        seen.append({"url": url, "payload": payload})
        if "api/jobs" in url:
            raise urllib.error.HTTPError(
                url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b"nope")
            )
        if url.endswith("/interrupt"):
            raise OSError("connection reset")
        return None

    monkeypatch.setattr(bridge, "http_post_json", fake_post)
    result = bridge.cancel_prompt("http://127.0.0.1:18788", "pid-9")
    assert [item["url"].rsplit("/", 1)[-1] for item in seen] == [
        "cancel",
        "queue",
        "interrupt",
    ]
    assert seen[1]["payload"] == {"delete": ["pid-9"]}
    assert seen[2]["payload"] == {"prompt_id": "pid-9"}
    assert result["cancelled"] is True
    attempts = {item["endpoint"]: item for item in result["attempts"]}
    assert attempts["api/jobs/cancel"]["ok"] is False
    assert attempts["queue"]["ok"] is True
    assert attempts["interrupt"]["ok"] is False


def test_cancel_prompt_all_endpoints_failing_reports_not_cancelled(monkeypatch):
    def failing(url, payload, timeout=60.0):
        raise OSError("down")

    monkeypatch.setattr(bridge, "http_post_json", failing)
    result = bridge.cancel_prompt("http://127.0.0.1:18788", "pid-1")
    assert result["cancelled"] is False
    assert len(result["attempts"]) == 3
    assert all(item["ok"] is False for item in result["attempts"])


def test_run_bridge_keyboard_interrupt_cancels_prompt(tmp_path, monkeypatch):
    calls = _patch_comfy(monkeypatch, wav_bytes(1.0))

    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(bridge, "wait_for_history", interrupted)
    with pytest.raises(KeyboardInterrupt):
        bridge.run_bridge(
            capability="sfx",
            out_path=tmp_path / "out.wav",
            request={"prompt": "knock", "duration_sec": 1},
            server="http://127.0.0.1:18788",
            timeout=5,
            poll_interval=0.01,
        )
    urls = [item["url"] for item in calls["posts"]]
    assert any(url.endswith("/api/jobs/pid-1/cancel") for url in urls)
    marker = json.loads((tmp_path / "comfyui_prompt.json").read_text(encoding="utf8"))
    assert marker["status"] == "cancelled"


def test_run_bridge_success_does_not_call_cancel(tmp_path, monkeypatch):
    calls = _patch_comfy(monkeypatch, wav_bytes(1.0))
    bridge.run_bridge(
        capability="music",
        out_path=tmp_path / "out.wav",
        request={"prompt": "x", "duration_sec": 1},
        server="http://127.0.0.1:18788",
        timeout=5,
        poll_interval=0.01,
    )
    urls = [item["url"] for item in calls["posts"]]
    assert urls == ["http://127.0.0.1:18788/prompt"]
    marker = json.loads((tmp_path / "comfyui_prompt.json").read_text(encoding="utf8"))
    assert marker["status"] == "succeeded"


def test_provider_env_includes_adapter_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "TELA_MUSIC_CMD",
        json.dumps(["bridge-python", str(BRIDGE_PATH), "--out-path", "{out_path}"]),
    )
    seen_env: dict = {}

    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        seen_env.update(env or {})
        return ProcessResult(
            args=tuple(argv), returncode=1, stdout="", stderr="stop", duration=0.01
        )

    config = load_command_config(Settings(data_root=tmp_path), "music")
    assert config.timeout == 120.0
    provider = CommandMusicProvider(config, runner=runner)
    with pytest.raises(Exception):
        provider.generate(MusicRequest(kind="music", prompt="x"))
    assert seen_env["TELA_ADAPTER_TIMEOUT"] == "120"


# ---------------------------------------------------------------------------
# P2-4 / P2-5 / P2-6 / P2-10: error paths, ffmpeg timeout, exit codes, CLI
# ---------------------------------------------------------------------------


def test_submit_prompt_unreachable_and_http_400_raise_comfy_error(monkeypatch):
    def unreachable(url, payload, timeout=60.0):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(bridge, "http_post_json", unreachable)
    with pytest.raises(bridge.ComfyError) as excinfo:
        bridge.submit_prompt("http://127.0.0.1:18788", {"1": {}})
    assert excinfo.value.exit_code == 3

    def bad_request(url, payload, timeout=60.0):
        raise urllib.error.HTTPError(
            url,
            400,
            "Bad Request",
            hdrs=None,
            fp=io.BytesIO(b'{"error": "invalid prompt"}'),
        )

    monkeypatch.setattr(bridge, "http_post_json", bad_request)
    with pytest.raises(bridge.ComfyError) as excinfo:
        bridge.submit_prompt("http://127.0.0.1:18788", {"1": {}})
    assert "HTTP 400" in str(excinfo.value)
    assert "invalid prompt" in str(excinfo.value)


def test_download_output_http_failure_raises_comfy_error(monkeypatch):
    def failing(url, timeout=120.0):
        raise urllib.error.HTTPError(
            url, 500, "Server Error", hdrs=None, fp=io.BytesIO(b"boom")
        )

    monkeypatch.setattr(bridge, "http_get_bytes", failing)
    with pytest.raises(bridge.ComfyError) as excinfo:
        bridge.download_output(
            "http://127.0.0.1:18788",
            {"filename": "a.flac", "subfolder": "audio", "type": "output"},
        )
    assert "HTTP 500" in str(excinfo.value)
    assert excinfo.value.exit_code == 3


def test_wait_for_history_retries_network_errors_then_succeeds(monkeypatch):
    attempts: list[str] = []

    def flaky(url, timeout=60.0):
        attempts.append(url)
        if len(attempts) == 1:
            raise urllib.error.URLError("temporary")
        return {
            "pid-1": {
                "status": {"status_str": "success", "completed": True},
                "outputs": {"9": {"audio": [{"filename": "a.flac"}]}},
            }
        }

    monkeypatch.setattr(bridge, "http_get_json", flaky)
    entry = bridge.wait_for_history(
        "http://127.0.0.1:18788",
        "pid-1",
        timeout=5,
        poll_interval=0.01,
        sleep=lambda _: None,
    )
    assert len(attempts) == 2
    assert entry["outputs"]["9"]["audio"][0]["filename"] == "a.flac"


def test_ffmpeg_timeout_becomes_output_error(tmp_path, monkeypatch):
    def hanging(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=kwargs.get("timeout"))

    monkeypatch.setattr(bridge.subprocess, "run", hanging)
    with pytest.raises(bridge.OutputError) as excinfo:
        bridge._convert_with_ffmpeg(
            tmp_path / "src.flac", tmp_path / "out.wav", "ffmpeg", timeout=1
        )
    assert "timed out" in str(excinfo.value)
    assert excinfo.value.exit_code == 4


def test_main_exit_codes_request_config_comfy_output(tmp_path, monkeypatch, capsys):
    # Exit 2: request/config error (missing prompt).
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

    # Exit 2: non-loopback server rejected.
    request_ok = tmp_path / "ok.json"
    request_ok.write_text(
        json.dumps({"prompt": "calm music", "duration_sec": 1}), encoding="utf8"
    )
    code = bridge.main(
        [
            "--out-path",
            str(tmp_path / "out.wav"),
            "--capability",
            "music",
            "--request-json",
            str(request_ok),
            "--server",
            "http://192.168.1.10:8188",
        ]
    )
    assert code == 2
    assert "loopback" in capsys.readouterr().err

    # Exit 3: ComfyUI wait timeout (history never completes).
    _patch_comfy(monkeypatch, wav_bytes(1.0), history={})
    code = bridge.main(
        [
            "--out-path",
            str(tmp_path / "out.wav"),
            "--capability",
            "music",
            "--request-json",
            str(request_ok),
            "--server",
            "http://127.0.0.1:18788",
            "--timeout",
            "0.05",
            "--poll-interval",
            "0.01",
        ]
    )
    assert code == 3
    assert "timed out" in capsys.readouterr().err

    # Exit 4: unreadable audio output.
    _patch_comfy(monkeypatch, b"not-audio-at-all")
    code = bridge.main(
        [
            "--out-path",
            str(tmp_path / "out2.wav"),
            "--capability",
            "music",
            "--request-json",
            str(request_ok),
            "--server",
            "http://127.0.0.1:18788",
            "--timeout",
            "5",
            "--poll-interval",
            "0.01",
        ]
    )
    assert code == 4
    assert "not a recognized audio file" in capsys.readouterr().err


def test_main_voice_instruction_arg_is_not_stored_in_environ(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.delenv("TELA_COMFYUI_TTS_VOICE_INSTRUCTION", raising=False)
    monkeypatch.delenv("TELA_COMFYUI_TTS_VOICE_MAP", raising=False)
    monkeypatch.delenv("TELA_TTS_VOICE_MAP", raising=False)
    audio = wav_bytes(1.0)
    calls = _patch_comfy(monkeypatch, audio)
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps({"text": "Hello Ollie.", "voice_id": "voice_ollie"}),
        encoding="utf8",
    )
    code = bridge.main(
        [
            "--out-path",
            str(tmp_path / "tts.wav"),
            "--capability",
            "tts",
            "--request-json",
            str(request_path),
            "--server",
            "http://127.0.0.1:18788",
            "--timeout",
            "5",
            "--poll-interval",
            "0.01",
            "--voice-instruction",
            "CLI child voice.",
        ]
    )
    assert code == 0
    capsys.readouterr()
    assert "TELA_COMFYUI_TTS_VOICE_INSTRUCTION" not in os.environ
    designer = calls["post"]["payload"]["prompt"]["2"]["inputs"]
    assert designer["voice_instruction"] == "CLI child voice."
    sidecar = json.loads(
        (tmp_path / "tts.wav.json").read_text(encoding="utf8")
    )
    assert sidecar["metadata"]["voice_warning"].startswith("no voice map configured")
    assert sidecar["metadata"]["comfyui"]["voice_resolved_by"] == "default"


def test_cli_main_restores_signal_handlers(tmp_path, monkeypatch, capsys):
    if not hasattr(signal, "SIGINT"):
        pytest.skip("SIGINT required")
    _patch_comfy(monkeypatch, wav_bytes(1.0))
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps({"prompt": "calm", "duration_sec": 1}), encoding="utf8"
    )
    before = signal.getsignal(signal.SIGINT)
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
            "--timeout",
            "5",
            "--poll-interval",
            "0.01",
        ]
    )
    assert code == 0
    capsys.readouterr()
    assert signal.getsignal(signal.SIGINT) is before


def _serve_fake_comfy(wav: bytes):
    """Tiny loopback ComfyUI double for the real-subprocess smoke test."""

    state: dict = {"requests": [], "prompt_payload": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):  # pragma: no cover - silence test output
            return

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            state["requests"].append(("POST", self.path))
            if self.path == "/prompt":
                state["prompt_payload"] = json.loads(raw.decode("utf8"))
                payload = {"prompt_id": "real-pid-1", "number": 1, "node_errors": {}}
                self._send(200, json.dumps(payload).encode("utf8"), "application/json")
                return
            self._send(200, b"{}", "application/json")

        def do_GET(self):
            state["requests"].append(("GET", self.path))
            if self.path.startswith("/history/real-pid-1"):
                payload = {
                    "real-pid-1": {
                        "status": {"status_str": "success", "completed": True},
                        "outputs": {
                            "9": {
                                "audio": [
                                    {
                                        "filename": "tela-music-out.flac",
                                        "subfolder": "audio",
                                        "type": "output",
                                    }
                                ]
                            }
                        },
                    }
                }
                self._send(200, json.dumps(payload).encode("utf8"), "application/json")
                return
            if self.path.startswith("/view"):
                self._send(200, wav, "audio/wav")
                return
            self._send(404, b"{}", "application/json")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, state


def test_real_subprocess_with_local_comfyui_http_server(tmp_path, monkeypatch):
    """Spawn the real bridge CLI through the real command runner (no mocks)."""

    wav = wav_bytes(1.5)
    server, thread, state = _serve_fake_comfy(wav)
    try:
        port = server.server_address[1]
        monkeypatch.setenv(
            "TELA_MUSIC_CMD",
            json.dumps(
                [
                    sys.executable,
                    str(BRIDGE_PATH),
                    "--out-path",
                    "{out_path}",
                    "--capability",
                    "music",
                    "--server",
                    f"http://127.0.0.1:{port}",
                ]
            ),
        )
        monkeypatch.setenv("TELA_MUSIC_CMD_TIMEOUT", "60")
        monkeypatch.setenv("TELA_COMFYUI_TIMEOUT", "30")
        config = load_command_config(Settings(data_root=tmp_path), "music")
        provider = CommandMusicProvider(config)
        result = provider.generate(
            MusicRequest(
                kind="music",
                prompt="real subprocess smoke",
                duration_sec=1.5,
                instrumental=True,
            )
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert result.audio == wav
    assert result.duration_sec == 1.5
    assert result.metadata["adapter_mode"] == "command"
    assert result.metadata["placeholder"] is False
    assert result.metadata["comfyui"]["prompt_id"] == "real-pid-1"
    assert result.metadata["comfyui"]["server"] == f"http://127.0.0.1:{port}"
    run_dir = (tmp_path / result.metadata["run_dir"]).resolve()
    marker = json.loads((run_dir / "comfyui_prompt.json").read_text(encoding="utf8"))
    assert marker["status"] == "succeeded"
    paths = [path for _method, path in state["requests"]]
    assert "/prompt" in paths
    assert any(path.startswith("/history/real-pid-1") for path in paths)
    assert any(path.startswith("/view?") for path in paths)
    assert state["prompt_payload"]["prompt"]["9"]["class_type"] == "SaveAudioAdvanced"
    assert (run_dir / "stdout.log").read_text(encoding="utf8").strip()
