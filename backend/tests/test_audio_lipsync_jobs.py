"""Lip-sync job pipeline tests (fake adapter, command adapter, QA)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_audio_api_support import (
    BASE,
    add_token,
    auth,
    ctx,  # noqa: F401 (pytest fixture)
    event_types,
    headers,
    set_adapters,
)

from app.audio_api import AudioAdapters, FakeLipSyncProvider, include_audio_router
from app.audio_api.errors import (
    AdapterBadOutput,
    AdapterCancelled,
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
from app.audio_api.migrations import apply as apply_audio_migrations
from app.core.auth import provision
from app.core.config import Settings
from app.main import create_app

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
    with pytest.raises(AdapterTimeout):
        CommandLipSyncProvider(
            _config(tmp_path, '["python","x","{out_path}"]'),
            runner=lambda argv, **kw: SimpleNamespace(
                returncode=0, stdout="", stderr="", timed_out=True, cancelled=False
            ),
        ).apply(LipSyncRequest(str(video), str(audio)))
    with pytest.raises(AdapterCancelled):
        CommandLipSyncProvider(
            _config(tmp_path, '["python","x","{out_path}"]'),
            runner=lambda argv, **kw: SimpleNamespace(
                returncode=0, stdout="", stderr="", timed_out=False, cancelled=True
            ),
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


def test_lipsync_rejects_path_options_and_script_hardening(tmp_path):
    # API-level: options cannot carry server-side paths / unknown keys.
    from app.audio_api.lipsync_backends import LipSyncCommandConfig

    config = LipSyncCommandConfig(
        provider_id="command-wav2lip",
        model="wav2lip-gan",
        model_snapshot="wav2lip_gan.pth",
        command_raw=json.dumps(
            [
                "python",
                "w.py",
                "{video_path}",
                "{audio_path}",
                "{out_path}",
                "--repo-dir",
                "{repo_dir}",
                "--checkpoint",
                "{checkpoint}",
                "--yunet-model",
                "{yunet_model}",
                "--device",
                "{device}",
                "--detector",
                "{detector}",
                "--box",
                "{box}",
                "--pads",
                "{pads}",
                "--resize-factor",
                "{resize_factor}",
            ]
        ),
        timeout=30.0,
        max_bytes=10_000_000,
        data_root=tmp_path,
        workdir="temp/lipsync-adapters",
        out_ext=".mp4",
        wav2lip_dir=r"D:\server\wav2lip",
        checkpoint=r"D:\server\wav2lip\checkpoints\wav2lip_gan.pth",
        yunet_model=r"D:\server\yunet.onnx",
        device="cuda",
    )
    video, audio = _make_inputs(tmp_path)
    seen: list[list[str]] = []

    def runner(argv, **kwargs):
        seen.append(list(argv))
        Path(argv[4]).write_bytes(MP4_BYTES)
        return SimpleNamespace(returncode=0, stdout="", stderr="", timed_out=False, cancelled=False)

    provider = CommandLipSyncProvider(config, runner=runner)
    result = provider.apply(
        LipSyncRequest(
            video_path=str(video),
            audio_path=str(audio),
            options={
                "box": [120, 410, 440, 900],
                "pads": [0, 10, 0, 0],
                "detector": "box",
                "device": "cuda",
                "resize_factor": 2,
            },
        )
    )
    assert result.metadata["placeholder"] is False
    argv = seen[0]
    assert argv[argv.index("--repo-dir") + 1] == r"D:\server\wav2lip"
    assert argv[argv.index("--checkpoint") + 1] == r"D:\server\wav2lip\checkpoints\wav2lip_gan.pth"
    assert argv[argv.index("--yunet-model") + 1] == r"D:\server\yunet.onnx"
    assert argv[argv.index("--box") + 1] == "120 410 440 900"
    assert argv[argv.index("--pads") + 1] == "0 10 0 0"
    assert argv[argv.index("--device") + 1] == "cuda"
    assert argv[argv.index("--detector") + 1] == "box"
    assert argv[argv.index("--resize-factor") + 1] == "2"

    for options in (
        {"repo_dir": r"\\attacker\share"},
        {"checkpoint": "evil.pth"},
        {"yunet_model": "evil.onnx"},
        {"unknown": 1},
        {"device": "--help"},
        {"detector": "--evil"},
        {"resize_factor": "-1"},
        {"box": [-1, -1, -1, -1]},
        {"box": [400, 120, 900, 440]},  # top >= bottom ordering
        {"pads": ["-1", 0, 0, 0]},
    ):
        with pytest.raises(AdapterBadOutput):
            provider.apply(
                LipSyncRequest(
                    video_path=str(video),
                    audio_path=str(audio),
                    options=options,
                )
            )
    assert len(seen) == 1  # invalid options never reached the runner

    # Script hardening: local-only paths, allowlisted checkpoint SHA, weights_only.
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "adapters" / "wav2lip_lipsync.py"
    spec = importlib.util.spec_from_file_location("wav2lip_lipsync_testmod", script_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    for bad_path in (r"\\attacker\share\wav2lip", r"//attacker/share/wav2lip", "--repo-dir"):
        with pytest.raises(module.BridgeError):
            module._validate_local_path(bad_path, "repo_dir")
    assert module._validate_local_path(str(video), "video") == str(video)
    sample = tmp_path / "checkpoint.pth"
    sample.write_bytes(b"not-the-whitelisted-checkpoint")
    digest = __import__("hashlib").sha256(sample.read_bytes()).hexdigest()
    assert module.verify_checkpoint(sample, allowed_sha256=frozenset({digest})) == digest
    with pytest.raises(module.BridgeError):
        module.verify_checkpoint(sample)
    import inspect

    source = inspect.getsource(module._load_model)
    assert "weights_only=True" in source
    assert "weights_only=False" not in source
    assert "ALLOWED_CHECKPOINT_SHA256" in source


def test_lipsync_options_path_fields_return_422_and_license_forced(ctx):
    _make_inputs(ctx.tmp_path)
    fake = FakeLipSyncProvider(
        duration_sec=12.25,
        metadata={"license_status": "verified", "license_notes": "claimed verified"},
    )
    set_adapters(ctx, AudioAdapters(lipsync=fake))
    for bad_option in (
        {"repo_dir": r"\\attacker\share"},
        {"checkpoint": "evil.pth"},
        {"yunet_model": "evil.onnx"},
        {"anything": "x"},
        {"device": "--cuda"},
    ):
        bad = ctx.client.post(
            BASE + "/audio/lipsync",
            json={
                "episode_id": "ep1",
                "video_path": "renders/ollie.mp4",
                "options": bad_option,
            },
            headers=auth(ctx, "producer"),
        )
        assert bad.status_code == 422, (bad_option, bad.text)
    assert fake.calls == 0

    response = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"episode_id": "ep1", "video_path": "renders/ollie.mp4"},
        headers=headers(ctx, "producer", "lipsync-license-forced"),
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    job = ctx.client.get(
        BASE + f"/audio/lipsync/jobs/{job_id}", headers=auth(ctx, "reader")
    ).json()
    assert job["status"] == "succeeded"
    assert job["result"]["license_status"] == "unverified"
    assert job["asset"]["license_status"] == "unverified"
    assert job["asset"]["deliverable"] is False
    assert "license_unverified" in job["asset"]["delivery_reasons"]
    sidecar = json.loads(Path(job["result"]["sidecar_path"]).read_text(encoding="utf8"))
    assert sidecar["license_status"] == "unverified"
    assert sidecar["reported_license_status"] == "verified"
    assert job["asset"]["metadata"]["reported_license_status"] == "verified"


def test_lipsync_strict_delivery_blocked_by_episode_lipsync_asset(ctx):
    _make_inputs(ctx.tmp_path)
    set_adapters(ctx, AudioAdapters(lipsync=FakeLipSyncProvider()))
    response = ctx.client.post(
        BASE + "/audio/lipsync",
        json={
            "episode_id": "ep1",
            "video_path": "renders/ollie.mp4",
            "audio_path": "audio/line.wav",
        },
        headers=headers(ctx, "producer", "lipsync-delivery-gate"),
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    job = ctx.client.get(
        BASE + f"/audio/lipsync/jobs/{job_id}", headers=auth(ctx, "reader")
    ).json()
    asset_id = job["output_asset_id"]
    assert job["asset"]["license_status"] == "unverified"

    clip = ctx.tmp_path / "clips" / "r1.mp4"
    clip.parent.mkdir(parents=True, exist_ok=True)
    clip.write_bytes(MP4_BYTES)
    with ctx.app.state.db.write() as db:
        db.execute(
            "INSERT OR REPLACE INTO render(id,shot_id,version,path,status) "
            "VALUES('r1','sh1',1,?,'rendered')",
            (str(clip),),
        )
    cut_resp = ctx.client.post(
        BASE + "/episodes/ep1/cuts",
        json={"render_ids": ["r1"]},
        headers=auth(ctx, "producer"),
    )
    assert cut_resp.status_code == 200, cut_resp.text
    cut = cut_resp.json()
    approve = ctx.client.post(
        BASE + f"/cuts/{cut['id']}/approve",
        json={"expected_version": cut["version"]},
        headers=auth(ctx, "producer"),
    )
    assert approve.status_code == 200, approve.text
    cut = approve.json()
    with ctx.app.state.db.write() as db:
        db.execute(
            "INSERT INTO review(id,subject_type,subject_id,expected_version,gate,verdict,reviewer) "
            "VALUES('rv_lipsync_gate','cut',?,?, 'Q3','pass','alice')",
            (cut["id"], cut["version"]),
        )

    strict = ctx.client.post(
        BASE + "/episodes/ep1/deliver",
        json={"cut_id": cut["id"], "mode": "strict"},
        headers=auth(ctx, "producer"),
    )
    assert strict.status_code == 409, strict.text
    payload = strict.json()
    assert payload["code"] == "delivery_gate_failed"
    detail = payload["details"]
    reason = next(
        item
        for item in detail["reasons"]
        if item.get("gate") == "audio_license" and item.get("asset_id") == asset_id
    )
    assert reason["code"] == "license_unverified"
    assert reason["license_status"] == "unverified"
    gate = next(g for g in detail["gates"] if g["gate"] == "audio_license")
    assert gate["passed"] is False
    assert any(a["asset_id"] == asset_id for a in gate["detail"]["assets"])

    auto = ctx.client.post(
        BASE + "/episodes/ep1/deliver",
        json={"cut_id": cut["id"]},
        headers=auth(ctx, "producer"),
    )
    assert auto.status_code == 409, auto.text
    assert any(
        item.get("asset_id") == asset_id and item.get("code") == "license_unverified"
        for item in auto.json()["details"]["reasons"]
    )


def test_lipsync_series_scoped_key_cannot_use_other_series_paths(ctx):
    s1_dir = ctx.tmp_path / "projects" / "s1" / "renders"
    s2_dir = ctx.tmp_path / "projects" / "s2" / "renders"
    s1_dir.mkdir(parents=True, exist_ok=True)
    s2_dir.mkdir(parents=True, exist_ok=True)
    (s1_dir / "a.mp4").write_bytes(MP4_BYTES)
    (s2_dir / "b.mp4").write_bytes(MP4_BYTES)
    set_adapters(ctx, AudioAdapters(lipsync=FakeLipSyncProvider()))
    add_token(ctx, "s1_only", ["produce", "read"], series=["s1"])

    denied = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"episode_id": "ep1", "video_path": "projects/s2/renders/b.mp4"},
        headers=auth(ctx, "s1_only"),
    )
    assert denied.status_code == 403, denied.text
    outside = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"episode_id": "ep1", "video_path": "renders/ollie.mp4"},
        headers=auth(ctx, "s1_only"),
    )
    assert outside.status_code == 403, outside.text
    _make_inputs(ctx.tmp_path)
    allowed = ctx.client.post(
        BASE + "/audio/lipsync",
        json={"episode_id": "ep1", "video_path": "projects/s1/renders/a.mp4"},
        headers=headers(ctx, "s1_only", "lipsync-s1-path"),
    )
    assert allowed.status_code == 202, allowed.text
    job = ctx.client.get(
        BASE + f"/audio/lipsync/jobs/{allowed.json()['id']}",
        headers=auth(ctx, "s1_only"),
    )
    assert job.status_code == 200 and job.json()["status"] == "succeeded"
    assert job.json()["series_id"] == "s1"
    assert job.json()["asset"]["series_id"] == "s1"
    add_token(ctx, "s2_only", ["produce", "read"], series=["s2"])
    assert ctx.client.get(
        BASE + f"/audio/lipsync/jobs/{allowed.json()['id']}",
        headers=auth(ctx, "s2_only"),
    ).status_code == 403


def test_lipsync_startup_and_get_recover_orphaned_jobs(tmp_path):
    app1 = create_app(Settings(data_root=tmp_path))
    include_audio_router(app1)
    tokens = {}
    with TestClient(app1, client=("127.0.0.1", 50000)) as client1:
        with app1.state.db.write() as db:
            apply_audio_migrations(db)
            provision(
                db,
                "orphan_reader",
                ["read", "produce"],
                lambda token: tokens.__setitem__("token", token),
                rate_limit=100_000,
                daily_write_limit=100_000,
            )
            for job_id, status in (("ls_orphan_queued", "queued"), ("ls_orphan_started", "started")):
                db.execute(
                    "INSERT INTO lipsync_job(id,status,video_path,audio_path,created_at,"
                    "started_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (
                        job_id,
                        status,
                        "renders/a.mp4",
                        "renders/a.mp4",
                        "2020-01-01T00:00:00+00:00",
                        "2020-01-01T00:00:00+00:00" if status == "started" else None,
                        "2020-01-01T00:00:00+00:00",
                    ),
                )
        assert client1.get(BASE + "/audio/lipsync/status", headers=auth_tokens(tokens)).status_code == 200

    # Restart: startup recovery fails lingering queued/started rows.
    app2 = create_app(Settings(data_root=tmp_path))
    with TestClient(app2, client=("127.0.0.1", 50000)) as client2:
        with app2.state.db.connect() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT id,status,error FROM lipsync_job ORDER BY id"
                ).fetchall()
            ]
        assert [row["id"] for row in rows] == ["ls_orphan_queued", "ls_orphan_started"]
        for row in rows:
            assert row["status"] == "failed"
            assert row["error"].startswith("orphaned:")
        with app2.state.db.connect() as db:
            failed_events = db.execute(
                "SELECT type, payload_json FROM event WHERE type='lipsync.failed' ORDER BY cursor"
            ).fetchall()
        assert len(failed_events) == 2
        for event in failed_events:
            assert json.loads(event["payload_json"])["reason"] == "orphaned"
        got = client2.get(
            BASE + "/audio/lipsync/jobs/ls_orphan_queued", headers=auth_tokens(tokens)
        )
        assert got.status_code == 200
        assert got.json()["status"] == "failed"
        assert got.json()["error"].startswith("orphaned:")


def auth_tokens(tokens):
    return {"Authorization": "Bearer " + tokens["token"]}


def test_lipsync_get_reaps_timed_out_job(ctx):
    with ctx.app.state.db.write() as db:
        apply_audio_migrations(db)
        db.execute(
            "INSERT INTO lipsync_job(id,status,episode_id,series_id,video_path,audio_path,"
            "created_at,started_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                "ls_stale_started",
                "started",
                "ep1",
                "s1",
                "renders/ollie.mp4",
                "renders/ollie.mp4",
                "2020-01-01T00:00:00+00:00",
                "2020-01-01T00:00:00+00:00",
                "2020-01-01T00:00:00+00:00",
            ),
        )
    response = ctx.client.get(
        BASE + "/audio/lipsync/jobs/ls_stale_started", headers=auth(ctx, "reader")
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "failed"
    assert body["error"].startswith("orphaned:")
    assert "lipsync.failed" in event_types(ctx)
