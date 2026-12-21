"""API-level flows with real (HTTP/command) audio adapters and mocked transport."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import httpx
from test_audio_api_support import (
    BASE,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    headers,
    set_adapters,
)

from app.audio_api import (
    AudioAdapters,
    CommandMusicProvider,
    CommandVoiceDesigner,
    HttpMusicProvider,
    HttpTTSProvider,
    HttpVoiceCloner,
    HttpVoiceDesigner,
    load_command_config,
    load_http_config,
)
from app.audio_api.audio_probe import encode_wav_header


def wav_bytes(duration: float = 1.0, *, sample_rate: int = 8000) -> bytes:
    data_size = int(sample_rate * 2 * duration)
    return encode_wav_header(sample_rate=sample_rate, data_size=data_size) + b"\x00" * data_size


def _provider(ctx, monkeypatch, capability, handler, env=None, cls=None):
    prefix = {
        "music": "MUSIC",
        "sfx": "SFX",
        "tts": "TTS",
        "voice_design": "VOICE_DESIGN",
        "voice_clone": "VOICE_CLONE",
    }[capability]
    monkeypatch.setenv(f"TELA_{prefix}_API_URL", f"http://127.0.0.1:9999/{capability}")
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    config = load_http_config(ctx.app.state.settings, capability)
    provider_cls = cls or {
        "music": HttpMusicProvider,
        "sfx": HttpMusicProvider,
        "tts": HttpTTSProvider,
        "voice_design": HttpVoiceDesigner,
        "voice_clone": HttpVoiceCloner,
    }[capability]
    return provider_cls(config, transport=httpx.MockTransport(handler))


def test_http_music_and_sfx_api_write_real_files_and_keep_license_unverified(
    ctx, monkeypatch
):
    music_audio = wav_bytes(3.0)
    sfx_audio = wav_bytes(0.5)
    secret = "sk-music-secret"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer " + secret
        if str(request.url).endswith("/sfx"):
            return httpx.Response(
                200, content=sfx_audio, headers={"content-type": "audio/wav"}
            )
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(music_audio).decode("ascii"),
                "duration_sec": 3.0,
                "request_id": "music-http-1",
                "usage": {"seconds": 3, "calls": 1},
                "cost_microcredits": 15000,
            },
        )

    monkeypatch.setenv("TELA_FLOW_KEY", secret)
    music_provider = _provider(
        ctx,
        monkeypatch,
        "music",
        handler,
        {"TELA_MUSIC_API_KEY_SECRET": "TELA_FLOW_KEY"},
    )
    sfx_provider = _provider(
        ctx,
        monkeypatch,
        "sfx",
        handler,
        {"TELA_SFX_API_KEY_SECRET": "TELA_FLOW_KEY"},
    )
    set_adapters(ctx, AudioAdapters(music=music_provider, sfx=sfx_provider))

    response = ctx.client.post(
        BASE + "/audio/music:generate",
        json={
            "prompt": "bright ukulele theme",
            "style": "upbeat",
            "duration": 3.0,
            "episode_id": "ep1",
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 201, response.text
    assert secret not in response.text
    data = response.json()
    assert data["status"] == "succeeded"
    assert data["provider"] == "http-ace-step"
    assert data["model"] == "ace-step-1.5"
    assert data["request_id"] == "music-http-1"
    assert data["license_status"] == "unverified" and data["deliverable"] is False
    asset = data["asset"]
    asset_path = Path(asset["path"])
    assert asset_path.is_file() and asset_path.is_relative_to(ctx.tmp_path)
    assert asset_path.suffix == ".wav"
    assert asset_path.read_bytes() == music_audio
    assert asset["sha256"] == hashlib.sha256(music_audio).hexdigest()
    assert asset["duration_sec"] == 3.0
    assert asset["metadata"]["placeholder"] is False
    assert asset["metadata"]["adapter_mode"] == "http"
    assert asset["metadata"]["adapter_metadata"]["real"] is True
    assert asset["metadata"]["adapter_metadata"]["audio_format"] == "wav"
    assert asset["deliverable"] is False
    assert asset["delivery_reasons"] == ["license_unverified"]

    with ctx.app.state.db.connect() as db:
        call = db.execute(
            "SELECT * FROM provider_call WHERE task='music.generate'"
        ).fetchone()
        assert call["provider"] == "http-ace-step"
        assert call["cost"] == 0.015
        usage = json.loads(call["usage_json"])
        assert usage["seconds"] == 3 and usage["cost_microcredits"] == 15000

    sfx_response = ctx.client.post(
        BASE + "/audio/sfx:generate",
        json={"prompt": "soft whoosh", "duration": 0.5, "episode_id": "ep1"},
        headers=headers(ctx, "producer", "sfx-flow"),
    )
    assert sfx_response.status_code == 201, sfx_response.text
    sfx_data = sfx_response.json()
    assert sfx_data["status"] == "succeeded"
    assert sfx_data["provider"] == "http-ace-step-sfx"
    sfx_asset = sfx_data["asset"]
    sfx_path = Path(sfx_asset["path"])
    assert sfx_path.is_file() and sfx_path.suffix == ".wav"
    assert sfx_path.read_bytes() == sfx_audio
    assert sfx_asset["duration_sec"] == 0.5
    assert sfx_asset["metadata"]["adapter_mode"] == "http"
    assert sfx_asset["license_status"] == "unverified"


def test_http_tts_dubbing_uses_real_durations_and_writes_line_stems(ctx, monkeypatch):
    audio_by_text = {
        "Hello Ollie.": wav_bytes(2.5),
        "Longer line.": wav_bytes(6.5),
    }
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        text = body["input"]
        duration = 2.5 if text == "Hello Ollie." else 6.5
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(audio_by_text[text]).decode("ascii"),
                "duration_sec": duration,
                "words": [{"word": text.split()[0], "start": 0.0, "end": duration}],
                "request_id": f"tts-{len(calls)}",
                "usage": {"seconds": 3, "calls": 1},
            },
        )

    provider = _provider(ctx, monkeypatch, "tts", handler)
    set_adapters(ctx, AudioAdapters(tts=provider))
    voice = create_voice(ctx)
    body = {
        "episode_id": "ep1",
        "script_version": 1,
        "target_language": "en",
        "voice_map": {"ollie": voice["id"]},
        "lines": [
            {"start_frame": 0, "end_frame": 147, "text": "Hello Ollie.", "speaker": "ollie"},
            {"start_frame": 147, "end_frame": 294, "text": "Longer line.", "speaker": "ollie"},
        ],
    }
    response = ctx.client.post(
        BASE + "/dubbing/jobs", json=body, headers=headers(ctx, "producer", "dub-real")
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "succeeded"
    assert [len(calls), calls[0]["voice"], calls[0]["language"]] == [
        2,
        voice["id"],
        "en",
    ]
    results = job["results"]
    assert [item["status"] for item in results] == ["ok", "ok_stretch"]
    assert results[0]["final_duration_sec"] == 2.5
    assert results[1]["used_stretch"] is True
    assert results[1]["final_duration_sec"] <= results[1]["window_sec"] + 1e-9
    assert results[0]["never_exceeds_clip"] is True
    assert results[1]["never_exceeds_clip"] is True
    assert all(item["hard_limit_sec"] == 12.25 for item in results)
    assert results[0]["tts"]["adapter_mode"] == "http"
    assert results[0]["tts"]["words"][0]["word"] == "Hello"
    line_audio = results[0]["audio"]
    line_path = Path(line_audio["path"])
    assert line_path.is_file() and line_path.is_relative_to(ctx.tmp_path / "projects")
    assert line_path.suffix == ".wav"
    assert line_path.read_bytes() == audio_by_text["Hello Ollie."]
    assert line_audio["sha256"] == hashlib.sha256(audio_by_text["Hello Ollie."]).hexdigest()
    assert results[1]["audio"]["path"].endswith(".wav")
    assert Path(results[1]["audio"]["path"]).is_file()

    stems = job["stems"]
    assert stems[0]["status"] == "ready" and Path(stems[0]["path"]).is_file()
    assert stems[1]["status"] == "ready" and Path(stems[1]["path"]).is_file()
    assert stems[0]["sha256"] == line_audio["sha256"]
    assert stems[-1]["name"] == "dialogue" and stems[-1]["status"] == "planned"
    output = job["output"]
    assert output["license_status"] == "unverified"
    assert output["metadata"]["placeholder"] is False
    assert output["metadata"]["adapter_mode"] == "http"
    sidecar = json.loads(Path(output["path"]).read_text(encoding="utf8"))
    assert sidecar["placeholder"] is False
    assert sidecar["adapter_mode"] == "http"
    assert sidecar["lines"][0]["audio"]["path"] == str(line_path)
    assert sidecar["stems"][0]["status"] == "ready"
    with ctx.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT provider, model, usage_json FROM provider_call "
            "WHERE task='tts.synthesize' ORDER BY rowid"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0]["provider"] == "http-qwen3-tts"
        assert json.loads(rows[0]["usage_json"])["seconds"] == 3


def test_http_voice_design_api_stores_audio_under_data_root(ctx, monkeypatch):
    audio = wav_bytes(0.5)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["description"] == "warm friendly storyteller"
        return httpx.Response(
            200,
            json={
                "style": "warm",
                "language": "en",
                "tags": ["friendly"],
                "audio_base64": base64.b64encode(audio).decode("ascii"),
                "request_id": "design-http-1",
            },
        )

    designer = _provider(ctx, monkeypatch, "voice_design", handler)
    set_adapters(ctx, AudioAdapters(voice_designer=designer))
    response = ctx.client.post(
        BASE + "/voices:design",
        json={
            "name": "Warm Narrator",
            "description": "warm friendly storyteller",
            "language": "en",
            "role": "narrator",
            "style": "warm",
        },
        headers=auth(ctx, "voicer"),
    )
    assert response.status_code == 201, response.text
    data = response.json()
    voice = data["voice"]
    assert voice["status"] == "designed"
    assert voice["provider"] == "http-qwen3-tts-design"
    assert data["design"]["fake"] is False
    assert data["design"]["adapter_mode"] == "http"
    design_path = Path(voice["ref_audio_path"])
    assert design_path.is_file() and design_path.is_relative_to(ctx.tmp_path)
    assert design_path.name.endswith("_design.wav")
    assert design_path.read_bytes() == audio
    assert data["design"]["audio_sha256"] == hashlib.sha256(audio).hexdigest()
    with ctx.app.state.db.connect() as db:
        call = db.execute(
            "SELECT * FROM provider_call WHERE task='voice.design'"
        ).fetchone()
        assert call["provider"] == "http-qwen3-tts-design"


def test_http_voice_clone_respects_consent_and_approval_gates(ctx, monkeypatch):
    audio = wav_bytes(0.4)
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(audio).decode("ascii"),
                "cloned": True,
                "request_id": "clone-http-1",
            },
        )

    ref_path = ctx.tmp_path / "library" / "voices" / "clone_ref.wav"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    ref_path.write_bytes(wav_bytes(0.8))
    cloner = _provider(ctx, monkeypatch, "voice_clone", handler)
    set_adapters(ctx, AudioAdapters(voice_cloner=cloner))
    draft = create_voice(ctx, consent_hash=None, consent_scope=[], expires_at=None)
    missing_consent = ctx.client.post(
        BASE + f"/voices/{draft['id']}/clone", headers=auth(ctx, "voicer")
    )
    assert missing_consent.status_code == 422
    assert missing_consent.json()["code"] == "voice_consent_missing"
    assert calls == []

    voice = create_voice(ctx)
    clone_request = ctx.client.post(
        BASE + f"/voices/{voice['id']}/clone",
        json={
            "ref_audio_path": "library/voices/clone_ref.wav",
            "description": "cloned reference",
            "style": "energetic",
            "ref_text": "reference transcript words",
        },
        headers=headers(ctx, "voicer", "clone-http"),
    )
    assert clone_request.status_code == 202, clone_request.text
    assert clone_request.json()["approval"]["payload"]["patch"]["ref_text"] == (
        "reference transcript words"
    )
    approval_id = clone_request.json()["approval_id"]
    assert calls == []  # approval gate: adapter not invoked yet

    approved = ctx.client.post(
        BASE + f"/approvals/{approval_id}/approve",
        json={"reason": "consent verified"},
        headers=auth(ctx, "admin"),
    )
    assert approved.status_code == 200, approved.text
    result = approved.json()
    cloned = result["voice"]
    assert cloned["clone_status"] == "cloned"
    assert cloned["provider"] == "http-qwen3-tts-clone"
    assert cloned["ref_audio_path"] == "library/voices/clone_ref.wav"
    assert cloned["consent_valid"]["clone"]["valid"] is True
    assert cloned["metadata"]["clone"]["cloned"] is True
    assert cloned["metadata"]["clone"]["adapter_mode"] == "http"
    assert cloned["metadata"]["clone"]["ref_text"] == "reference transcript words"
    clone_audio = Path(cloned["metadata"]["clone"]["audio_path"])
    assert clone_audio.is_file() and clone_audio.is_relative_to(ctx.tmp_path)
    assert clone_audio.name.endswith("_clone.wav")
    assert clone_audio.read_bytes() == audio
    assert (
        cloned["metadata"]["clone"]["audio_sha256"]
        == hashlib.sha256(audio).hexdigest()
    )
    assert len(calls) == 1
    assert calls[0]["ref_audio_path"] == "library/voices/clone_ref.wav"
    assert calls[0]["ref_text"] == "reference transcript words"


def test_unconfigured_command_and_egress_errors_are_structured_503_403(ctx, monkeypatch):
    monkeypatch.delenv("TELA_MUSIC_CMD", raising=False)
    monkeypatch.delenv("TELA_VOICE_DESIGN_CMD", raising=False)
    music = CommandMusicProvider(load_command_config(ctx.app.state.settings, "music"))
    designer = CommandVoiceDesigner(
        load_command_config(ctx.app.state.settings, "voice_design")
    )
    set_adapters(ctx, AudioAdapters(music=music, voice_designer=designer))
    response = ctx.client.post(
        BASE + "/audio/music:generate",
        json={"prompt": "x", "duration": 1.0, "episode_id": "ep1"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 503
    assert response.json()["code"] == "adapter_not_configured"
    assert response.json()["details"]["adapter"] == "command-ace-step"
    design = ctx.client.post(
        BASE + "/voices:design",
        json={"name": "X", "description": "some voice", "language": "en"},
        headers=auth(ctx, "voicer"),
    )
    assert design.status_code == 503
    assert design.json()["code"] == "adapter_not_configured"
    with ctx.app.state.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audio_generation").fetchone()[0] == 0

    monkeypatch.setenv("TELA_MUSIC_API_URL", "https://api.example.com/music")
    blocked = HttpMusicProvider(
        load_http_config(ctx.app.state.settings, "music"),
        transport=httpx.MockTransport(lambda r: httpx.Response(200)),
    )
    set_adapters(ctx, AudioAdapters(music=blocked))
    response = ctx.client.post(
        BASE + "/audio/music:generate",
        json={"prompt": "x", "duration": 1.0, "episode_id": "ep1"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 403
    assert response.json()["code"] == "adapter_egress_blocked"


def test_command_music_api_end_to_end_with_injected_runner(ctx, monkeypatch):
    audio = wav_bytes(1.5)
    runner_calls: list[dict] = []

    def runner(argv, *, stdin_data=None, env=None, cwd=None, timeout=None, cancel=None):
        runner_calls.append({"argv": list(argv), "env": dict(env or {})})
        Path(env["TELA_ADAPTER_OUT_PATH"]).write_bytes(audio)
        from app.jobs.subprocess_runner import ProcessResult

        return ProcessResult(args=(), returncode=0, stdout="ok", stderr="", duration=0.01)

    monkeypatch.setenv(
        "TELA_MUSIC_CMD",
        json.dumps(["ace-step-local", "--prompt", "{prompt}", "--out", "{out_path}"]),
    )
    provider = CommandMusicProvider(
        load_command_config(ctx.app.state.settings, "music"), runner=runner
    )
    set_adapters(ctx, AudioAdapters(music=provider))
    response = ctx.client.post(
        BASE + "/audio/music:generate",
        json={"prompt": "command tune", "duration": 1.5, "episode_id": "ep1"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "succeeded"
    assert data["provider"] == "command-ace-step"
    asset = data["asset"]
    assert asset["metadata"]["adapter_mode"] == "command"
    assert asset["metadata"]["placeholder"] is False
    assert Path(asset["path"]).suffix == ".wav"
    assert Path(asset["path"]).read_bytes() == audio
    assert asset["duration_sec"] == 1.5
    assert asset["license_status"] == "unverified"
    assert runner_calls[0]["argv"][0] == "ace-step-local"
    assert runner_calls[0]["argv"][2] == "command tune"
