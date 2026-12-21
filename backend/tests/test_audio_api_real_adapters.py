"""Real (HTTP / command) audio adapter tests: never touch the network or GPU."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from app.audio_api import (
    AdapterEgressBlocked,
    AdapterNotConfigured,
    AdapterOutputTooLarge,
    AdapterTimeout,
    AudioAdapters,
    CommandMusicProvider,
    CommandTTSProvider,
    CommandVoiceCloner,
    CommandVoiceDesigner,
    HttpMusicProvider,
    HttpTTSProvider,
    HttpVoiceCloner,
    HttpVoiceDesigner,
    build_audio_adapters,
    load_command_config,
    load_http_config,
    resolve_audio_modes,
)
from app.audio_api.adapters import (
    MusicRequest,
    TTSRequest,
    VoiceCloneRequest,
    VoiceDesignRequest,
)
from app.audio_api.audio_probe import encode_wav_header, parse_wav_duration
from app.audio_api.errors import (
    AdapterBadOutput,
    AdapterCancelled,
    AdapterError,
)
from app.core.config import Settings
from app.jobs.subprocess_runner import ProcessResult, run_process


def wav_bytes(duration: float = 1.0, *, sample_rate: int = 8000) -> bytes:
    data_size = int(sample_rate * 2 * duration)
    return encode_wav_header(sample_rate=sample_rate, data_size=data_size) + b"\x00" * data_size


def _http_provider(monkeypatch, tmp_path, capability, handler, env_extra=None, cls=None):
    prefix = {
        "music": "MUSIC",
        "sfx": "SFX",
        "tts": "TTS",
        "voice_design": "VOICE_DESIGN",
        "voice_clone": "VOICE_CLONE",
    }[capability]
    monkeypatch.setenv(f"TELA_{prefix}_API_URL", "http://127.0.0.1:9999/audio")
    for key, value in (env_extra or {}).items():
        monkeypatch.setenv(key, value)
    settings = Settings(data_root=tmp_path)
    config = load_http_config(settings, capability)
    transport = httpx.MockTransport(handler)
    provider_cls = cls or {
        "music": HttpMusicProvider,
        "sfx": HttpMusicProvider,
        "tts": HttpTTSProvider,
        "voice_design": HttpVoiceDesigner,
        "voice_clone": HttpVoiceCloner,
    }[capability]
    return provider_cls(config, transport=transport), config


def test_http_music_json_base64_auth_metadata_and_no_secret_leak(monkeypatch, tmp_path):
    secret = "sk-super-secret-value"
    monkeypatch.setenv("TELA_TEST_AUDIO_KEY", secret)
    seen: list[httpx.Request] = []
    audio = wav_bytes(2.5)
    body = {
        "audio_base64": base64.b64encode(audio).decode("ascii"),
        "duration_sec": 2.5,
        "lufs": -16.0,
        "true_peak_db": -1.0,
        "request_id": "req-123",
        "usage": {"seconds": 3, "calls": 1},
        "cost_microcredits": 12345,
        "model_snapshot": "ace-step-1.5@sha256:abc",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    provider, config = _http_provider(
        monkeypatch,
        tmp_path,
        "music",
        handler,
        {
            "TELA_MUSIC_API_KEY_SECRET": "TELA_TEST_AUDIO_KEY",
            "TELA_MUSIC_HTTP_FIELD_MAP": json.dumps({"prompt": "text_prompt"}),
            "TELA_MUSIC_HTTP_EXTRA_JSON": json.dumps({"seed": 7}),
        },
    )
    result = provider.generate(
        MusicRequest(
            kind="music",
            prompt="sunny ukulele",
            duration_sec=2.5,
            style="upbeat",
            bpm=110,
            episode_id="ep1",
        )
    )
    assert result.audio == audio
    assert result.duration_sec == 2.5
    assert result.lufs == -16.0 and result.true_peak_db == -1.0
    assert result.request_id == "req-123"
    assert result.cost_microcredits == 12345
    assert result.usage.seconds == 3 and result.usage.calls == 1
    assert result.model_snapshot == "ace-step-1.5@sha256:abc"
    assert result.metadata["adapter_mode"] == "http"
    assert result.metadata["placeholder"] is False
    assert result.metadata["real"] is True
    assert result.metadata["audio_format"] == "wav"
    assert result.metadata["sha256"] == hashlib.sha256(audio).hexdigest()
    assert seen[0].headers["authorization"] == "Bearer " + secret
    request_body = json.loads(seen[0].content)
    assert request_body["text_prompt"] == "sunny ukulele"
    assert request_body["seed"] == 7
    assert request_body["model"] == "ace-step-1.5"
    assert request_body["duration_sec"] == 2.5
    assert secret not in json.dumps(result.metadata)
    assert secret not in repr(config)
    assert secret not in repr(config.secret)


def test_http_music_binary_wav_and_audio_url_download(monkeypatch, tmp_path):
    audio = wav_bytes(1.25)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.method == "POST":
            if str(request.url).endswith("/json"):
                return httpx.Response(
                    200,
                    json={"audio_url": "http://127.0.0.1:9999/files/out.wav"},
                )
            return httpx.Response(
                200,
                content=audio,
                headers={"content-type": "audio/wav", "x-request-id": "bin-1"},
            )
        return httpx.Response(200, content=audio, headers={"content-type": "audio/wav"})

    provider, _ = _http_provider(monkeypatch, tmp_path, "music", handler)
    result = provider.generate(MusicRequest(kind="music", prompt="x", duration_sec=1.25))
    assert result.audio == audio and result.duration_sec == 1.25
    assert result.request_id == "bin-1"
    assert result.metadata["audio_format"] == "wav"

    monkeypatch.setenv("TELA_MUSIC_API_URL", "http://127.0.0.1:9999/json")
    json_provider = HttpMusicProvider(
        load_http_config(Settings(data_root=tmp_path), "music"),
        transport=httpx.MockTransport(handler),
    )
    downloaded = json_provider.generate(MusicRequest(kind="music", prompt="y", duration_sec=1.25))
    assert downloaded.audio == audio
    assert "http://127.0.0.1:9999/files/out.wav" in calls


def test_http_music_egress_blocked_by_default_and_secret_missing(monkeypatch, tmp_path):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=wav_bytes(1.0), headers={"content-type": "audio/wav"})

    monkeypatch.setenv("TELA_MUSIC_API_URL", "https://api.example.com/audio")
    settings = Settings(data_root=tmp_path)
    provider = HttpMusicProvider(
        load_http_config(settings, "music"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AdapterEgressBlocked) as excinfo:
        provider.generate(MusicRequest(kind="music", prompt="x"))
    assert excinfo.value.code == "adapter_egress_blocked" and calls == []

    monkeypatch.setenv("TELA_AUDIO_ALLOW_ONLINE", "1")
    allowed = HttpMusicProvider(
        load_http_config(settings, "music"),
        transport=httpx.MockTransport(handler),
    )
    assert allowed.local is False
    allowed_result = allowed.generate(MusicRequest(kind="music", prompt="x"))
    assert allowed_result.duration_sec == 1.0 and calls == ["https://api.example.com/audio"]

    monkeypatch.setenv("TELA_MUSIC_API_URL", "http://127.0.0.1:9999/audio")
    monkeypatch.setenv("TELA_MUSIC_API_KEY_SECRET", "TELA_MISSING_SECRET_NAME")
    missing = HttpMusicProvider(
        load_http_config(settings, "music"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AdapterNotConfigured) as missing_exc:
        missing.generate(MusicRequest(kind="music", prompt="x"))
    assert missing_exc.value.code == "adapter_not_configured"


def test_http_timeout_error_status_and_size_mapping(monkeypatch, tmp_path):
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    provider, _ = _http_provider(monkeypatch, tmp_path, "music", timeout_handler)
    with pytest.raises(AdapterTimeout) as timeout_exc:
        provider.generate(MusicRequest(kind="music", prompt="x"))
    assert timeout_exc.value.code == "provider_timeout"

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="internal secret-ish details")

    provider, _ = _http_provider(monkeypatch, tmp_path, "music", error_handler)
    with pytest.raises(AdapterError) as error_exc:
        provider.generate(MusicRequest(kind="music", prompt="x"))
    assert error_exc.value.code == "provider_http_error"
    assert "secret-ish" not in str(error_exc.value)

    def large_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=wav_bytes(2.0), headers={"content-type": "audio/wav"}
        )

    provider, _ = _http_provider(
        monkeypatch,
        tmp_path,
        "music",
        large_handler,
        {"TELA_MUSIC_MAX_AUDIO_BYTES": "128"},
    )
    with pytest.raises(AdapterOutputTooLarge) as large_exc:
        provider.generate(MusicRequest(kind="music", prompt="x"))
    assert large_exc.value.code == "adapter_output_too_large"

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"audio_base64": "!!!not-base64!!!"})

    provider, _ = _http_provider(monkeypatch, tmp_path, "music", bad_handler)
    with pytest.raises(AdapterBadOutput):
        provider.generate(MusicRequest(kind="music", prompt="x"))

    monkeypatch.delenv("TELA_MUSIC_API_URL", raising=False)
    missing_url = HttpMusicProvider(load_http_config(Settings(data_root=tmp_path), "music"))
    with pytest.raises(AdapterNotConfigured) as url_exc:
        missing_url.generate(MusicRequest(kind="music", prompt="x"))
    assert url_exc.value.code == "adapter_not_configured"


def test_http_tts_openai_style_words_and_duration(monkeypatch, tmp_path):
    audio = wav_bytes(1.5)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "headers": dict(request.headers),
                "body": json.loads(request.content),
            }
        )
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(audio).decode("ascii"),
                "duration_sec": 1.5,
                "words": [
                    {"word": "Hello", "start": 0.0, "end": 0.5},
                    {"word": "Ollie", "start": 0.5, "end": 1.0},
                ],
                "request_id": "tts-1",
                "usage": {"seconds": 2, "calls": 1},
            },
        )

    provider, _ = _http_provider(
        monkeypatch,
        tmp_path,
        "tts",
        handler,
        {
            "TELA_TTS_SPEED": "1.1",
            "TELA_TTS_AUDIO_FORMAT": "wav",
            "TELA_AUDIO_AUTH_HEADER": "x-api-key",
            "TELA_AUDIO_AUTH_SCHEME": "",
            "TELA_TTS_API_KEY_SECRET": "TELA_TTS_TEST_KEY",
            "TELA_TTS_TEST_KEY": "raw-key-123",
        },
    )
    result = provider.synthesize(
        TTSRequest(text="Hello Ollie", voice_id="voice_1", language="en", index=2)
    )
    assert result.audio == audio and result.duration_sec == 1.5
    assert result.metadata["words"] == [
        {"word": "Hello", "start": 0.0, "end": 0.5},
        {"word": "Ollie", "start": 0.5, "end": 1.0},
    ]
    assert result.metadata["cues"] == result.metadata["words"]
    assert result.metadata["adapter_mode"] == "http"
    assert seen[0]["headers"]["x-api-key"] == "raw-key-123"
    assert seen[0]["body"]["input"] == "Hello Ollie"
    assert seen[0]["body"]["voice"] == "voice_1"
    assert seen[0]["body"]["language"] == "en"
    assert seen[0]["body"]["response_format"] == "wav"
    assert seen[0]["body"]["speed"] == 1.1
    assert "raw-key-123" not in json.dumps(result.metadata)


def test_http_tts_binary_wav_and_missing_duration_error(monkeypatch, tmp_path):
    audio = wav_bytes(0.75)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=audio, headers={"content-type": "audio/wav"}
        )

    provider, _ = _http_provider(monkeypatch, tmp_path, "tts", handler)
    result = provider.synthesize(
        TTSRequest(text="Hi", voice_id="v", language="en")
    )
    assert result.audio == audio
    assert result.duration_sec == 0.75

    def mp3_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"ID3" + b"\x00" * 64, headers={"content-type": "audio/mpeg"}
        )

    provider, _ = _http_provider(monkeypatch, tmp_path, "tts", mp3_handler)
    with pytest.raises(AdapterBadOutput) as excinfo:
        provider.synthesize(TTSRequest(text="Hi", voice_id="v", language="en"))
    assert "duration" in excinfo.value.detail


def test_http_voice_design_metadata_audio_and_clone_reference(monkeypatch, tmp_path):
    frontend_audio = wav_bytes(0.5)
    seen: list[dict] = []

    def design_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "style": "warm",
                "tags": ["storyteller"],
                "description": "gentle narrator",
                "audio_base64": base64.b64encode(frontend_audio).decode("ascii"),
                "request_id": "design-1",
                "usage": {"seconds": 1, "calls": 1},
            },
        )

    designer, _ = _http_provider(monkeypatch, tmp_path, "voice_design", design_handler)
    design = designer.design(
        VoiceDesignRequest(
            name="Narrator",
            description="gentle narrator",
            language="en",
            role="narrator",
            style="warm",
        )
    )
    assert design.audio == frontend_audio
    assert design.metadata["adapter_mode"] == "http"
    assert design.metadata["real"] is True and design.metadata["fake"] is False
    assert design.metadata["style"] == "warm"
    assert design.metadata["tags"] == ["storyteller"]
    assert design.metadata["audio_format"] == "wav"
    assert seen[0]["description"] == "gentle narrator"
    assert seen[0]["name"] == "Narrator"

    def metadata_only_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"style": "bright", "language": "en"})

    metadata_designer, _ = _http_provider(
        monkeypatch, tmp_path, "voice_design", metadata_only_handler
    )
    meta_result = metadata_designer.design(
        VoiceDesignRequest(name="Bright", description="bright voice", language="en")
    )
    assert meta_result.audio is None
    assert meta_result.metadata["style"] == "bright"
    assert meta_result.metadata["placeholder"] is False

    ref_path = tmp_path / "library" / "voices" / "ref.wav"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    ref_audio = wav_bytes(1.0)
    ref_path.write_bytes(ref_audio)
    clone_calls: list[dict] = []

    def clone_handler(request: httpx.Request) -> httpx.Response:
        clone_calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(frontend_audio).decode("ascii"),
                "cloned": True,
                "request_id": "clone-1",
            },
        )

    cloner, _ = _http_provider(
        monkeypatch,
        tmp_path,
        "voice_clone",
        clone_handler,
        {"TELA_VOICE_CLONE_INLINE_REF": "1"},
    )
    clone = cloner.clone(
        VoiceCloneRequest(
            voice_id="voice_1",
            ref_audio_path="library/voices/ref.wav",
            description="clone me",
            style="energetic",
        )
    )
    assert clone.audio == frontend_audio
    assert clone.metadata["cloned"] is True
    assert clone.metadata["real"] is True
    assert base64.b64decode(clone_calls[0]["ref_audio_base64"]) == ref_audio
    assert clone_calls[0]["ref_audio_path"] == "library/voices/ref.wav"

    with pytest.raises(AdapterError) as missing_ref:
        cloner.clone(VoiceCloneRequest(voice_id="voice_1", ref_audio_path=None))
    assert missing_ref.value.code == "reference_audio_required"
    with pytest.raises(AdapterError) as escape_ref:
        cloner.clone(VoiceCloneRequest(voice_id="voice_1", ref_audio_path="../outside.wav"))
    assert escape_ref.value.code == "invalid_path"


def _command_env(monkeypatch, command: str, **extra):
    monkeypatch.setenv("TELA_MUSIC_CMD", command)
    for key, value in extra.items():
        monkeypatch.setenv(key, value)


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


def _ok_process(stdout: str = "", stderr: str = "") -> ProcessResult:
    return ProcessResult(
        args=(), returncode=0, stdout=stdout, stderr=stderr, duration=0.01
    )


def test_command_music_argv_env_output_sidecar_and_paths(monkeypatch, tmp_path):
    command = json.dumps(
        [
            "local-ace-step",
            "--prompt",
            "{prompt}",
            "--kind",
            "{kind}",
            "--duration",
            "{duration_sec}",
            "--out",
            "{out_path}",
            "--model",
            "{model}",
        ]
    )
    _command_env(monkeypatch, command, TELA_MUSIC_MODEL="ace-step-1.5-local")
    audio = wav_bytes(2.0)
    sidecar_holder: dict[str, Path] = {}

    def behavior(call):
        out_path = Path(call["env"]["TELA_ADAPTER_OUT_PATH"])
        out_path.write_bytes(audio)
        Path(str(out_path) + ".json").write_text(
            json.dumps(
                {
                    "lufs": -16.0,
                    "true_peak_db": -1.0,
                    "request_id": "cmd-1",
                    "usage": {"seconds": 2, "calls": 1},
                    "cost_microcredits": 42,
                    "metadata": {"note": "local"},
                }
            ),
            encoding="utf8",
        )
        sidecar_holder["out"] = out_path
        return _ok_process("done")

    runner = RecordingRunner(behavior)
    config = load_command_config(Settings(data_root=tmp_path), "music")
    provider = CommandMusicProvider(config, runner=runner)
    result = provider.generate(
        MusicRequest(
            kind="music",
            prompt="happy flute song",
            style="bright",
            bpm=120,
            duration_sec=2.0,
            episode_id="ep1",
        )
    )
    assert result.audio == audio
    assert result.duration_sec == 2.0
    assert result.lufs == -16.0 and result.true_peak_db == -1.0
    assert result.request_id == "cmd-1"
    assert result.usage.seconds == 2 and result.cost_microcredits == 42
    assert result.metadata["adapter_mode"] == "command"
    assert result.metadata["placeholder"] is False and result.metadata["real"] is True
    assert result.metadata["note"] == "local"
    assert result.metadata["command"][0] == "local-ace-step"
    call = runner.calls[0]
    assert call["argv"][:9] == [
        "local-ace-step",
        "--prompt",
        "happy flute song",
        "--kind",
        "music",
        "--duration",
        "2",
        "--out",
        str(sidecar_holder["out"]),
    ]
    assert call["stdin_data"] is None
    assert call["env"]["TELA_WORKBENCH_ROOT"] == str(tmp_path.resolve())
    assert call["env"]["TMP"] == str((tmp_path / "temp").resolve())
    assert call["env"]["HF_HOME"] == str((tmp_path / "cache" / "hf").resolve())
    assert call["env"]["TELA_ADAPTER_CAPABILITY"] == "music"
    assert call["env"]["TELA_ADAPTER_OUT_PATH"] == str(sidecar_holder["out"])
    assert call["cwd"] == sidecar_holder["out"].parent
    assert sidecar_holder["out"].is_relative_to(tmp_path)
    assert (sidecar_holder["out"].parent / "request.json").is_file()
    assert (sidecar_holder["out"].parent / "stdout.log").read_text(encoding="utf8") == "done"
    assert (sidecar_holder["out"].parent / "stderr.log").is_file()
    assert parse_wav_duration(audio) == 2.0


def test_command_tts_stdin_json_no_out_arg_and_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv("TELA_TTS_CMD_STDIN", "1")
    monkeypatch.setenv("TELA_TTS_CMD", json.dumps(["local-tts", "--stdin"]))
    audio = wav_bytes(1.25)

    def behavior(call):
        request = json.loads(call["stdin_data"])
        Path(request["out_path"]).write_bytes(audio)
        Path(request["out_path"] + ".json").write_text(
            json.dumps(
                {
                    "words": [{"word": "Hi", "start": 0.0, "end": 0.4}],
                    "request_id": "tts-cmd-1",
                    "duration_sec": 1.25,
                }
            ),
            encoding="utf8",
        )
        return _ok_process()

    runner = RecordingRunner(behavior)
    config = load_command_config(Settings(data_root=tmp_path), "tts")
    provider = CommandTTSProvider(config, runner=runner)
    result = provider.synthesize(
        TTSRequest(
            text="Hi there",
            voice_id="voice_1",
            language="zh",
            index=1,
            speaker="ollie",
            target_duration_sec=1.5,
        )
    )
    assert result.audio == audio and result.duration_sec == 1.25
    assert result.metadata["words"] == [{"word": "Hi", "start": 0.0, "end": 0.4}]
    request = json.loads(runner.calls[0]["stdin_data"])
    assert request["text"] == "Hi there"
    assert request["voice_id"] == "voice_1"
    assert request["language"] == "zh"
    assert request["speaker"] == "ollie"
    assert request["target_duration_sec"] == 1.5
    assert request["out_path"].endswith(".wav")
    assert runner.calls[0]["argv"] == ["local-tts", "--stdin"]


def test_command_voice_design_and_clone(monkeypatch, tmp_path):
    audio = wav_bytes(0.8)
    ref_path = tmp_path / "library" / "voices" / "ref.wav"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    ref_path.write_bytes(wav_bytes(1.0))

    def behavior(call):
        argv = call["argv"]
        out_path = Path(argv[argv.index("--out") + 1])
        out_path.write_bytes(audio)
        Path(str(out_path) + ".json").write_text(
            json.dumps({"style": "soft", "tags": ["calm"]}),
            encoding="utf8",
        )
        return _ok_process()

    runner = RecordingRunner(behavior)
    design_cmd = json.dumps(
        ["voice-design-cli", "--desc", "{description}", "--out", "{out_path}"]
    )
    monkeypatch.setenv("TELA_VOICE_DESIGN_CMD", design_cmd)
    designer = CommandVoiceDesigner(
        load_command_config(Settings(data_root=tmp_path), "voice_design"),
        runner=runner,
    )
    design = designer.design(
        VoiceDesignRequest(name="Calm", description="calm storyteller", language="en")
    )
    assert design.audio == audio
    assert design.metadata["style"] == "soft" and design.metadata["tags"] == ["calm"]
    assert design.metadata["adapter_mode"] == "command"
    assert runner.calls[0]["argv"][:3] == [
        "voice-design-cli",
        "--desc",
        "calm storyteller",
    ]

    clone_cmd = json.dumps(
        [
            "voice-clone-cli",
            "--ref",
            "{ref_audio_path}",
            "--voice",
            "{voice_id}",
            "--ref-text",
            "{ref_text}",
            "--out",
            "{out_path}",
        ]
    )
    monkeypatch.setenv("TELA_VOICE_CLONE_CMD", clone_cmd)
    cloner = CommandVoiceCloner(
        load_command_config(Settings(data_root=tmp_path), "voice_clone"),
        runner=runner,
    )
    clone = cloner.clone(
        VoiceCloneRequest(
            voice_id="voice_1",
            ref_audio_path="library/voices/ref.wav",
            description="clone",
            ref_text="reference transcript words",
        )
    )
    assert clone.audio == audio and clone.metadata["cloned"] is True
    assert runner.calls[1]["argv"][2] == str(ref_path.resolve())
    assert runner.calls[1]["argv"][4] == "voice_1"
    assert runner.calls[1]["argv"][5:7] == ["--ref-text", "reference transcript words"]
    with pytest.raises(AdapterError) as missing_ref:
        cloner.clone(VoiceCloneRequest(voice_id="voice_1", ref_audio_path=None))
    assert missing_ref.value.code == "reference_audio_required"
    with pytest.raises(AdapterError) as missing_file:
        cloner.clone(
            VoiceCloneRequest(voice_id="voice_1", ref_audio_path="library/voices/none.wav")
        )
    assert missing_file.value.code == "reference_audio_missing"


def test_command_failures_timeout_cancel_and_validation(monkeypatch, tmp_path):
    command = json.dumps(["cli", "--out", "{out_path}"])
    _command_env(monkeypatch, command)
    config = load_command_config(Settings(data_root=tmp_path), "music")

    # Non-zero exit -> structured error with stderr tail.
    runner = RecordingRunner(
        lambda call: ProcessResult(
            args=(), returncode=2, stdout="", stderr="exploded badly", duration=0.01
        )
    )
    with pytest.raises(AdapterError) as failed:
        CommandMusicProvider(config, runner=runner).generate(
            MusicRequest(kind="music", prompt="x")
        )
    assert failed.value.code == "adapter_command_failed"
    assert "exploded badly" in failed.value.detail

    # Success exit but no output file -> AdapterBadOutput.
    with pytest.raises(AdapterBadOutput) as missing:
        CommandMusicProvider(config, runner=RecordingRunner(lambda call: _ok_process())).generate(
            MusicRequest(kind="music", prompt="x")
        )
    assert "did not create" in missing.value.detail

    def empty_output(call):
        Path(call["env"]["TELA_ADAPTER_OUT_PATH"]).write_bytes(b"")
        return _ok_process()

    with pytest.raises(AdapterBadOutput):
        CommandMusicProvider(config, runner=RecordingRunner(empty_output)).generate(
            MusicRequest(kind="music", prompt="x")
        )

    def junk_output(call):
        Path(call["env"]["TELA_ADAPTER_OUT_PATH"]).write_bytes(b"not audio at all")
        return _ok_process()

    with pytest.raises(AdapterBadOutput):
        CommandMusicProvider(config, runner=RecordingRunner(junk_output)).generate(
            MusicRequest(kind="music", prompt="x")
        )

    # Timeout from runner flag and exception; cancel flag/token.
    with pytest.raises(AdapterTimeout):
        CommandMusicProvider(
            config,
            runner=RecordingRunner(
                lambda call: ProcessResult(
                    args=(), returncode=None, stdout="", stderr="", duration=1.0, timed_out=True
                )
            ),
        ).generate(MusicRequest(kind="music", prompt="x"))
    with pytest.raises(AdapterTimeout):
        CommandMusicProvider(
            config, runner=RecordingRunner(lambda call: (_ for _ in ()).throw(TimeoutError()))
        ).generate(MusicRequest(kind="music", prompt="x"))
    with pytest.raises(AdapterCancelled):
        CommandMusicProvider(
            config,
            runner=RecordingRunner(
                lambda call: ProcessResult(
                    args=(), returncode=None, stdout="", stderr="", duration=0.1, cancelled=True
                )
            ),
        ).generate(MusicRequest(kind="music", prompt="x"))

    class CancelledToken:
        cancelled = True

    called: list[int] = []
    with pytest.raises(AdapterCancelled):
        CommandMusicProvider(
            config,
            runner=RecordingRunner(lambda call: called.append(1)),
            cancel=CancelledToken(),
        ).generate(MusicRequest(kind="music", prompt="x"))
    assert called == []

    with pytest.raises(AdapterNotConfigured) as missing_exe:
        CommandMusicProvider(
            config,
            runner=RecordingRunner(lambda call: (_ for _ in ()).throw(FileNotFoundError())),
        ).generate(MusicRequest(kind="music", prompt="x"))
    assert missing_exe.value.code == "adapter_not_configured"

    def missing_duration(call):
        Path(call["env"]["TELA_ADAPTER_OUT_PATH"]).write_bytes(b"ID3" + b"\x00" * 32)
        return _ok_process()

    with pytest.raises(AdapterBadOutput) as duration_exc:
        CommandMusicProvider(config, runner=RecordingRunner(missing_duration)).generate(
            MusicRequest(kind="music", prompt="x")
        )
    assert "duration" in duration_exc.value.detail


def test_command_missing_config_template_and_path_traversal(monkeypatch, tmp_path):
    settings = Settings(data_root=tmp_path)
    monkeypatch.delenv("TELA_MUSIC_CMD", raising=False)
    unconfigured = CommandMusicProvider(load_command_config(settings, "music"))
    with pytest.raises(AdapterNotConfigured) as excinfo:
        unconfigured.generate(MusicRequest(kind="music", prompt="x"))
    assert excinfo.value.code == "adapter_not_configured"

    _command_env(monkeypatch, json.dumps(["cli", "--prompt", "{prompt}"]))
    no_out = CommandMusicProvider(
        load_command_config(settings, "music"),
        runner=RecordingRunner(lambda call: _ok_process()),
    )
    with pytest.raises(AdapterNotConfigured) as no_out_exc:
        no_out.generate(MusicRequest(kind="music", prompt="x"))
    assert "out_path" in no_out_exc.value.detail

    _command_env(monkeypatch, json.dumps(["cli", "--x", "{unknown_placeholder}", "--out", "{out_path}"]))
    unknown = CommandMusicProvider(
        load_command_config(settings, "music"),
        runner=RecordingRunner(lambda call: _ok_process()),
    )
    with pytest.raises(AdapterNotConfigured) as unknown_exc:
        unknown.generate(MusicRequest(kind="music", prompt="x"))
    assert "unknown_placeholder" in unknown_exc.value.detail

    _command_env(monkeypatch, json.dumps(["cli", "--out", "{out_path}"]))
    for key, value in (
        ("TELA_MUSIC_CMD_WORKDIR", "../escape"),
        ("TELA_MUSIC_OUT_EXT", "../bad"),
    ):
        monkeypatch.setenv(key, value)
        with pytest.raises(AdapterError) as path_exc:
            CommandMusicProvider(
                load_command_config(settings, "music"),
                runner=RecordingRunner(lambda call: _ok_process()),
            ).generate(MusicRequest(kind="music", prompt="x"))
        assert path_exc.value.code in ("invalid_path", "adapter_not_configured")
        monkeypatch.delenv(key, raising=False)


def test_command_no_shell_injection_literal_argv(monkeypatch, tmp_path):
    malicious = '"; rm -rf / # $(touch pwned)'
    command = json.dumps(["cli", "--prompt", "{prompt}", "--out", "{out_path}"])
    _command_env(monkeypatch, command)

    def behavior(call):
        Path(call["env"]["TELA_ADAPTER_OUT_PATH"]).write_bytes(wav_bytes(1.0))
        return _ok_process()

    runner = RecordingRunner(behavior)
    CommandMusicProvider(
        load_command_config(Settings(data_root=tmp_path), "music"), runner=runner
    ).generate(MusicRequest(kind="music", prompt=malicious))
    assert runner.calls[0]["argv"][:3] == ["cli", "--prompt", malicious]
    assert not (tmp_path / "pwned").exists()


def test_audio_factory_modes_mix_and_defaults(monkeypatch, tmp_path):
    for name in (
        "TELA_AUDIO_ADAPTER_MODE",
        "TELA_MUSIC_ADAPTER_MODE",
        "TELA_SFX_ADAPTER_MODE",
        "TELA_TTS_ADAPTER_MODE",
        "TELA_VOICE_DESIGN_ADAPTER_MODE",
        "TELA_VOICE_CLONE_ADAPTER_MODE",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(data_root=tmp_path)
    assert resolve_audio_modes(settings) == {
        "music": "mock",
        "sfx": "mock",
        "tts": "mock",
        "voice_design": "mock",
        "voice_clone": "mock",
    }
    default = build_audio_adapters(settings)
    assert isinstance(default.music, type(AudioAdapters().music))
    assert default.sfx is None

    monkeypatch.setenv("TELA_AUDIO_ADAPTER_MODE", "http")
    monkeypatch.setenv("TELA_TTS_ADAPTER_MODE", "command")
    monkeypatch.setenv("TELA_MUSIC_API_URL", "http://127.0.0.1:9999/music")
    monkeypatch.setenv("TELA_SFX_API_URL", "http://127.0.0.1:9999/sfx")
    monkeypatch.setenv("TELA_VOICE_DESIGN_API_URL", "http://127.0.0.1:9999/design")
    monkeypatch.setenv("TELA_VOICE_CLONE_API_URL", "http://127.0.0.1:9999/clone")
    monkeypatch.setenv("TELA_TTS_CMD", json.dumps(["tts-cli", "--out", "{out_path}"]))
    modes = resolve_audio_modes(settings)
    assert modes["music"] == "http" and modes["tts"] == "command"
    adapters = build_audio_adapters(settings, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert isinstance(adapters.music, HttpMusicProvider)
    assert isinstance(adapters.sfx, HttpMusicProvider)
    assert isinstance(adapters.tts, CommandTTSProvider)
    assert isinstance(adapters.voice_designer, HttpVoiceDesigner)
    assert isinstance(adapters.voice_cloner, HttpVoiceCloner)

    # Explicit Settings values win over env.
    explicit = Settings(
        data_root=tmp_path,
        audio_adapter_mode="mock",
        tts_adapter_mode="mock",
    )
    assert resolve_audio_modes(explicit)["tts"] == "mock"
    monkeypatch.setenv("TELA_AUDIO_ADAPTER_MODE", "bogus")
    with pytest.raises(ValueError):
        resolve_audio_modes(settings)


def test_create_app_initializes_adapters_from_env_and_lazy_default(tmp_path, monkeypatch):
    import sys

    from app.main import create_app
    from app.training import CommandTrainerAdapter as TrainingCommandTrainer
    from app.training import FakeTrainer

    monkeypatch.delenv("TELA_AUDIO_ADAPTER_MODE", raising=False)
    monkeypatch.delenv("TELA_TRAINING_ADAPTER", raising=False)
    default_app = create_app(Settings(data_root=tmp_path / "default"))
    assert isinstance(default_app.state.audio_adapters.music, type(AudioAdapters().music))
    assert isinstance(default_app.state.training_adapters.trainer, FakeTrainer)

    monkeypatch.setenv("TELA_AUDIO_ADAPTER_MODE", "command")
    monkeypatch.setenv("TELA_MUSIC_CMD", json.dumps(["cli", "--out", "{out_path}"]))
    monkeypatch.setenv("TELA_TRAINING_ADAPTER", "command")
    monkeypatch.setenv("TELA_TRAINER_CMD", json.dumps(["trainer.py"]))
    configured = create_app(Settings(data_root=tmp_path / "configured"))
    assert isinstance(configured.state.audio_adapters.music, CommandMusicProvider)
    assert isinstance(configured.state.training_adapters.trainer, TrainingCommandTrainer)

    # run_process stdin_data extension used by command adapters/trainers.
    result = run_process(
        [sys.executable, "-c", "import sys; print(sys.stdin.read().strip())"],
        stdin_data='{"hello":"世界"}',
        env={"PYTHONIOENCODING": "utf8"},
        inherit_env=True,
        timeout=10,
    )
    assert result.ok
    assert result.stdout.strip() == '{"hello":"世界"}'
