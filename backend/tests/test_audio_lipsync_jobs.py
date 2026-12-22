"""Lip-sync job pipeline tests (fake adapter, command adapter, QA)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_audio_api_support import (
    BASE,
    auth,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    headers,
    set_adapters,
)

from app.audio_api import AudioAdapters, FakeLipSyncProvider
from app.audio_api.errors import (
    AdapterBadOutput,
    AdapterError,
    AdapterNotConfigured,
    AdapterOutputTooLarge,
    AdapterTimeout,
)
from app.audio_api.lipsync_backends import (
    CommandLipSyncProvider,
    LipSyncCommandConfig,
    LipSyncRequest,
    build_lipsync_adapter,
    load_lipsync_command_config,
    resolve_lipsync_mode,
)
from app.audio_api.lipsync_qa import run_lipsync_qa
from app.core.config import Settings

MP4_BYTES = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 256


def _make_inputs(root: Path):
    renders = root / "renders"
    renders.mkdir(parents=True, exist_ok=True)
    video = renders / "ollie.mp4"
    video.write_bytes(MP4_BYTES)
    audio = root / "audio" / "line.wav"
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32)
    return video, audio


def _config(root: Path, command: str | None) -> LipSyncCommandConfig:
    return LipSyncCommandConfig(
        provider_id="command-wav2lip",
        model="wav2lip-gan",
        model_snapshot="wav2lip_gan.pth",
        command_raw=command,
        timeout=30.0,
        max_bytes=10_000_000,
        data_root=root,
        workdir="temp/lipsync-adapters",
        out_ext=".mp4",
        ffprobe=None,
    )


def test_lipsync_default_still_structured_501_and_status(ctx):
    response = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"video_path": "renders/ollie.mp4"},
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 501
    payload = response.json()
    assert payload["code"] == "lipsync_planned"
    assert payload["details"]["reason"] == "lipsync_backend_unavailable"
    status = ctx.client.get(BASE + "/audio/lipsync/status", headers=auth(ctx, "reader"))
    assert status.status_code == 200, status.text
    assert status.json()["mode"] == "unavailable"
    assert status.json()["configured"] is False


def test_lipsync_fake_job_lifecycle_asset_qa_events_and_idempotency(ctx):
    _make_inputs(ctx.tmp_path)
    fake = FakeLipSyncProvider(duration_sec=12.25)
    set_adapters(ctx, AudioAdapters(lipsync=fake))
    response = ctx.client.post(
        BASE + "/audio/lipsync",
        json={
            "episode_id": "ep1",
            "video_path": "renders/ollie.mp4",
            "audio_path": "audio/line.wav",
            "backend": "wav2lip",
            "options": {"pads": [0, 10, 0, 0]},
        },
        headers=headers(ctx, "producer", "lipsync-fake-1"),
    )
    assert response.status_code == 202, response.text
    queued = response.json()
    assert queued["status"] == "queued"
    job_id = queued["id"]
    assert queued["episode_id"] == "ep1" and queued["series_id"] == "s1"
    assert fake.calls == 1

    # TestClient runs background tasks before returning; the job has finished.
    finished = ctx.client.get(
        BASE + f"/audio/lipsync/jobs/{job_id}", headers=auth(ctx, "reader")
    )
    assert finished.status_code == 200, finished.text
    job = finished.json()
    assert job["status"] == "succeeded"
    assert job["provider"] == "fake-lipsync"
    assert job["model"] == "wav2lip-fake"
    assert job["qa"]["placeholder"] is True
    assert job["qa"]["status"] == "unknown"
    assert job["qa"]["simulated"] is True
    assert job["qa"]["method"] == "structural"
    assert job["result"]["placeholder"] is True
    assert job["result"]["video_path"].startswith("projects/s1/episodes/ep1/audio/")
    video_path = ctx.tmp_path / job["result"]["video_path"]
    assert (video_path.is_file() and video_path.read_bytes() == fake.video) or video_path.stat().st_size > 0
    sidecar = Path(job["result"]["sidecar_path"])
    assert sidecar.is_file()
    sidecar_payload = json.loads(sidecar.read_text(encoding="utf8"))
    assert sidecar_payload["schema"] == "tela.audio.lipsync.v1"
    assert sidecar_payload["qa"]["placeholder"] is True
    assert sidecar_payload["output"]["duration_sec"] == pytest.approx(12.25)
    assert sidecar_payload["license_status"] == "unverified"
    assert sidecar_payload["request"]["resolved"]["video_path"] == "renders/ollie.mp4"

    asset = job["asset"]
    assert asset["type"] == "lipsync"
    assert asset["license_status"] == "unverified"
    assert asset["deliverable"] is False
    assert "license_unverified" in asset["delivery_reasons"]
    assert asset["metadata"]["job_id"] == job_id
    assert asset["metadata"]["video_sha256"] == job["result"]["video_sha256"]
    assert asset["metadata"]["qa"]["placeholder"] is True

    types = event_types(ctx)
    for kind in ("lipsync.queued", "lipsync.started", "lipsync.done"):
        assert kind in types
    assert types.index("lipsync.queued") < types.index("lipsync.started") < types.index("lipsync.done")

    status = ctx.client.get(BASE + "/audio/lipsync/status", headers=auth(ctx, "reader"))
    assert status.json()["configured"] is True
    assert status.json()["provider"] == "fake-lipsync"

    # Idempotent replay returns the same job and does not rerun the adapter.
    replay = ctx.client.post(
        BASE + "/audio/lipsync",
        json={
            "episode_id": "ep1",
            "video_path": "renders/ollie.mp4",
            "audio_path": "audio/line.wav",
            "backend": "wav2lip",
            "options": {"pads": [0, 10, 0, 0]},
        },
        headers=headers(ctx, "producer", "lipsync-fake-1"),
    )
    assert replay.status_code == 202
    assert replay.json()["id"] == job_id
    assert fake.calls == 1


def test_lipsync_fake_job_failure_and_validation(ctx):
    _make_inputs(ctx.tmp_path)
    failing = FakeLipSyncProvider(error=AdapterBadOutput(detail="not a face"))
    set_adapters(ctx, AudioAdapters(lipsync=failing))
    response = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"episode_id": "ep1", "video_path": "renders/ollie.mp4"},
        headers=headers(ctx, "producer", "lipsync-fail-1"),
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    job = ctx.client.get(
        BASE + f"/audio/lipsync/jobs/{job_id}", headers=auth(ctx, "reader")
    ).json()
    assert job["status"] == "failed"
    assert job["error"].startswith("adapter_invalid_output: not a face")
    assert job["asset"] is None
    assert "lipsync.failed" in event_types(ctx)
    assert "lipsync.done" not in event_types(ctx)

    # Missing video / invalid path / unknown backend / scopes.
    set_adapters(ctx, AudioAdapters(lipsync=FakeLipSyncProvider()))
    for payload, status_code in (
        ({"episode_id": "ep1"}, 422),
        ({"episode_id": "ep1", "video_path": "../outside.mp4"}, 422),
        ({"episode_id": "ep1", "video_path": "renders/missing.mp4"}, 404),
        ({"episode_id": "ep1", "video_path": "renders/ollie.mp4", "backend": "bogus"}, 422),
    ):
        bad = ctx.client.post(
            BASE + "/audio/lipsync",
            json=payload,
            headers=auth(ctx, "producer"),
        )
        assert bad.status_code == status_code, (payload, bad.text)
    assert ctx.client.post(
        BASE + "/audio/lipsync",
        json={"episode_id": "ep1", "video_path": "renders/ollie.mp4"},
        headers=auth(ctx, "reader"),
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/audio/lipsync",
        json={"episode_id": "ep1", "video_path": "renders/ollie.mp4"},
    ).status_code == 401
    assert ctx.client.get(
        BASE + "/audio/lipsync/jobs/missing", headers=auth(ctx, "reader")
    ).status_code == 404


def test_command_lipsync_adapter_runs_and_validates(tmp_path):
    video, audio = _make_inputs(tmp_path)
    seen: list[dict] = []

    def runner(argv, **kwargs):
        seen.append({"argv": argv, **kwargs})
        out_path = Path(argv[4])
        out_path.write_bytes(MP4_BYTES)
        (Path(str(out_path) + ".json")).write_text(
            json.dumps(
                {
                    "duration_sec": 12.25,
                    "model": "wav2lip-gan",
                    "model_snapshot": "wav2lip_gan.pth",
                    "backend": "wav2lip",
                    "frames": 294,
                    "fps": 24,
                    "width": 512,
                    "height": 512,
                    "lip_sync_metrics": {
                        "face_detected_ratio": 1.0,
                        "mouth_changed_frames": 294,
                    },
                }
            ),
            encoding="utf8",
        )
        return SimpleNamespace(returncode=0, stdout="ok", stderr="", timed_out=False, cancelled=False)

    provider = CommandLipSyncProvider(
            _config(
                tmp_path,
                json.dumps(
                    [
                        "python",
                        "wav2lip_lipsync.py",
                        "{video_path}",
                        "{audio_path}",
                        "{out_path}",
                    ]
                ),
            ),
        runner=runner,
    )
    result = provider.apply(
        LipSyncRequest(
            video_path=str(video),
            audio_path=str(audio),
            episode_id="ep1",
            backend="wav2lip",
            options={"pads": [0, 10, 0, 0]},
        )
    )
    assert result.provider == "command-wav2lip"
    assert result.model == "wav2lip-gan"
    assert result.model_snapshot == "wav2lip_gan.pth"
    assert result.duration_sec == pytest.approx(12.25)
    assert result.video == MP4_BYTES
    assert result.metadata["placeholder"] is False
    assert result.metadata["real"] is True
    assert result.metadata["adapter_mode"] == "command"
    assert result.metadata["frames"] == 294
    assert result.metadata["lip_sync_metrics"]["mouth_changed_frames"] == 294
    assert seen and seen[0]["argv"][2] == str(video) and seen[0]["argv"][3] == str(audio)
    assert seen[0]["env"]["TELA_ADAPTER_CAPABILITY"] == "lipsync"
    run_dir = Path(seen[0]["cwd"])
    assert run_dir.is_relative_to(tmp_path)
    assert (run_dir / "request.json").is_file()
    assert (run_dir / "stdout.log").read_text(encoding="utf8") == "ok"

    # Missing command / missing placeholder / failures.
    with pytest.raises(AdapterNotConfigured):
        CommandLipSyncProvider(_config(tmp_path, None), runner=runner).apply(
            LipSyncRequest(str(video), str(audio))
        )
    with pytest.raises(AdapterNotConfigured):
        CommandLipSyncProvider(_config(tmp_path, '["python","x","{out_dir}"]'), runner=runner).apply(
            LipSyncRequest(str(video), str(audio))
        )
    with pytest.raises(AdapterError) as exc_info:
        CommandLipSyncProvider(
            _config(tmp_path, '["python","x","{out_path}"]'),
            runner=lambda argv, **kw: SimpleNamespace(returncode=2, stdout="", stderr="boom", timed_out=False, cancelled=False),
        ).apply(LipSyncRequest(str(video), str(audio)))
    assert exc_info.value.code == "adapter_command_failed"
    with pytest.raises(AdapterTimeout):
        CommandLipSyncProvider(
            _config(tmp_path, '["python","x","{out_path}"]'),
            runner=lambda argv, **kw: (_ for _ in ()).throw(TimeoutError()),
        ).apply(LipSyncRequest(str(video), str(audio)))
    with pytest.raises(AdapterBadOutput):
        CommandLipSyncProvider(
            _config(tmp_path, '["python","x","{out_path}"]'),
            runner=lambda argv, **kw: SimpleNamespace(returncode=0, stdout="", stderr="", timed_out=False, cancelled=False),
        ).apply(LipSyncRequest(str(video), str(audio)))
    with pytest.raises(AdapterBadOutput):
        def bad_bytes(argv, **kw):
            Path(argv[2]).write_bytes(b"not a video")
            return SimpleNamespace(returncode=0, stdout="", stderr="", timed_out=False, cancelled=False)

        CommandLipSyncProvider(
            _config(tmp_path, '["python","x","{out_path}"]'), runner=bad_bytes
        ).apply(LipSyncRequest(str(video), str(audio)))
    with pytest.raises(AdapterOutputTooLarge):
        def huge(argv, **kw):
            Path(argv[2]).write_bytes(MP4_BYTES + b"\x00" * 100)
            return SimpleNamespace(returncode=0, stdout="", stderr="", timed_out=False, cancelled=False)

        config = _config(tmp_path, '["python","x","{out_path}"]')
        small = LipSyncCommandConfig(**{**config.__dict__, "max_bytes": 10})
        CommandLipSyncProvider(small, runner=huge).apply(LipSyncRequest(str(video), str(audio)))


def test_lipsync_factory_modes(monkeypatch, tmp_path):
    for name in (
        "TELA_LIPSYNC_ADAPTER_MODE",
        "TELA_LIPSYNC_CMD",
        "TELA_LIPSYNC_PROVIDER",
        "TELA_LIPSYNC_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(data_root=tmp_path)
    assert resolve_lipsync_mode(settings) == "unavailable"
    assert build_lipsync_adapter(settings) is None
    monkeypatch.setenv("TELA_LIPSYNC_ADAPTER_MODE", "mock")
    fake = build_lipsync_adapter(Settings(data_root=tmp_path))
    assert isinstance(fake, FakeLipSyncProvider)
    monkeypatch.setenv("TELA_LIPSYNC_ADAPTER_MODE", "command")
    provider = build_lipsync_adapter(Settings(data_root=tmp_path))
    assert isinstance(provider, CommandLipSyncProvider)
    monkeypatch.setenv("TELA_LIPSYNC_CMD", '["python","script.py","--out","{out_path}"]')
    config = load_lipsync_command_config(Settings(data_root=tmp_path))
    assert config.command_raw == '["python","script.py","--out","{out_path}"]'
    monkeypatch.setenv("TELA_LIPSYNC_ADAPTER_MODE", "bogus")
    with pytest.raises(ValueError):
        resolve_lipsync_mode(Settings(data_root=tmp_path))


def test_lipsync_qa_structural_report_and_placeholder(tmp_path):
    placeholder = run_lipsync_qa(
        str(tmp_path / "out.mp4"),
        result_metadata={"placeholder": True},
    )
    assert placeholder["status"] == "unknown"
    assert placeholder["placeholder"] is True and placeholder["verified"] is False

    def probe(path):
        if path.endswith("out.mp4"):
            return {
                "ok": True,
                "format": {"duration_sec": 12.25},
                "video": {"width": 512, "height": 512, "nb_frames": 294, "codec_name": "h264"},
                "audio": {"codec_name": "aac", "duration_sec": 12.25},
                "has_video": True,
                "has_audio": True,
            }
        if path.endswith("src.mp4"):
            return {
                "ok": True,
                "format": {"duration_sec": 12.25},
                "video": {"width": 512, "height": 512, "nb_frames": 294, "codec_name": "h264"},
                "audio": None,
                "has_video": True,
                "has_audio": False,
            }
        return {
            "ok": True,
            "format": {"duration_sec": 12.25},
            "video": None,
            "audio": None,
            "has_video": False,
            "has_audio": True,
        }

    passed = run_lipsync_qa(
        str(tmp_path / "out.mp4"),
        source_video_path=str(tmp_path / "src.mp4"),
        audio_path=str(tmp_path / "audio.wav"),
        result_metadata={
            "lip_sync_metrics": {
                "face_detected_ratio": 1.0,
                "mouth_changed_frames": 294,
                "mouth_region_mean_abs_diff": 12.3,
            }
        },
        probe=probe,
    )
    assert passed["status"] == "pass"
    assert passed["passed"] is True and passed["verified"] is True
    names = {check["name"]: check["status"] for check in passed["checks"]}
    assert names["duration_matches_source"] == "pass"
    assert names["resolution_matches_source"] == "pass"
    assert names["frames_match_source"] == "pass"
    assert names["audio_stream"] == "pass"
    assert names["audio_duration_matches_video"] == "pass"
    assert names["lip_sync_structural"] == "pass"
    assert passed["syncnet"]["available"] is False

    def bad_probe(path):
        if path.endswith("out.mp4"):
            return {
                "ok": True,
                "format": {"duration_sec": 8.0},
                "video": {"width": 640, "height": 480, "nb_frames": 100, "codec_name": "h264"},
                "audio": None,
                "has_video": True,
                "has_audio": False,
            }
        return {
            "ok": True,
            "format": {"duration_sec": 12.25},
            "video": {"width": 512, "height": 512, "nb_frames": 294, "codec_name": "h264"},
            "audio": None,
            "has_video": True,
            "has_audio": False,
        }

    failed = run_lipsync_qa(
        str(tmp_path / "out.mp4"),
        source_video_path=str(tmp_path / "src.mp4"),
        result_metadata={
            "lip_sync_metrics": {"face_detected_ratio": 0.2, "mouth_changed_frames": 0}
        },
        probe=bad_probe,
    )
    assert failed["status"] == "fail"
    assert failed["passed"] is False and failed["verified"] is False
    codes = {issue["code"] for issue in failed["issues"]}
    assert "duration_mismatch" in codes
    assert "resolution_mismatch" in codes
    assert "frame_count_mismatch" in codes
    assert "audio_stream_missing" in codes
    assert "weak_lip_motion" in codes

    unreadable = run_lipsync_qa(
        str(tmp_path / "missing.mp4"),
        result_metadata={},
        probe=lambda path: {"ok": False, "error": "ffprobe_failed"},
    )
    assert unreadable["status"] == "fail"
    assert unreadable["checks"][0]["name"] == "output_readable"
