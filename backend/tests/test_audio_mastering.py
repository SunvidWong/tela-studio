"""Post-render audio loudness mastering tests (lavfi fixtures, no external media)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_generation_support import env as generation_env  # noqa: F401
from test_qa_support import FFMPEG_BIN, FFPROBE_BIN, real_ffmpeg, run_ffmpeg

from app.audio.mastering import (
    AudioMasteringResult,
    AudioMasteringSettings,
    LoudnessMetrics,
    MasteringError,
    build_ebur128_measure_command,
    build_loudnorm_apply_command,
    build_loudnorm_measure_command,
    master_media_loudness,
    parse_ebur128_summary,
    parse_loudnorm_json,
    probe_media,
)
from app.engine.base import CapabilityReport, FreeResult, HealthReport, RenderResult, Tri
from app.qa import ffmpeg as qa_ffmpeg

QA_TOOLING = qa_ffmpeg.Tooling(ffmpeg=FFMPEG_BIN, ffprobe=FFPROBE_BIN) if FFMPEG_BIN and FFPROBE_BIN else None


def _make_clip(
    path: Path,
    *,
    duration: float = 3.0,
    audio_filter: str | None = "volume=-20dB,pan=stereo|c0=c0|c1=c0",
    audio_source: str | None = None,
    sample_rate: int = 32000,
    channels: int = 2,
    has_video: bool = True,
) -> Path:
    args = ["-hide_banner", "-loglevel", "error", "-y"]
    if has_video:
        args += ["-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=24:duration={duration}"]
    if audio_source is not None:
        args += ["-f", "lavfi", "-i", audio_source]
    else:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={sample_rate}:duration={duration}"]
        if audio_filter:
            args += ["-af", audio_filter]
    if has_video:
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio_source is not None or audio_filter is not None:
        args += ["-c:a", "aac", "-ar", str(sample_rate), "-ac", str(channels)]
    args += ["-t", f"{duration:.3f}", str(path)]
    run_ffmpeg(args)
    return path


def _video_md5(path: Path) -> str:
    proc = subprocess.run(
        [
            FFMPEG_BIN,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-f",
            "md5",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _qa_loudness(path: Path) -> dict:
    assert QA_TOOLING is not None
    data, error = qa_ffmpeg.measure_loudness(QA_TOOLING, str(path))
    assert error is None and data is not None
    assert data["integrated_lufs"] is not None and data["true_peak_db"] is not None
    return data


def _assert_meets_target(path: Path, target: float = -16.0, tolerance: float = 1.0, true_peak_max: float = -1.0):
    data = _qa_loudness(path)
    assert abs(data["integrated_lufs"] - target) <= tolerance, data
    assert data["true_peak_db"] <= true_peak_max, data
    return data


# ---------------------------------------------------------------------------
# Pure unit tests
# ---------------------------------------------------------------------------


def test_default_settings_match_project_target():
    settings = AudioMasteringSettings()
    assert settings.enabled is True
    assert settings.target_lufs == -16.0
    assert settings.true_peak_db == -1.0
    assert settings.tolerance_lu == 1.0
    assert settings.effective_true_peak_db == -1.5
    assert settings.near_silence_lufs == -60.0


def test_settings_from_env_and_validation(monkeypatch):
    monkeypatch.setenv("TELA_AUDIO_MASTERING", "off")
    monkeypatch.setenv("TELA_AUDIO_TARGET_LUFS", "-20")
    monkeypatch.setenv("TELA_AUDIO_TRUE_PEAK_DB", "-2")
    monkeypatch.setenv("TELA_AUDIO_TRUE_PEAK_MARGIN_DB", "0.25")
    monkeypatch.setenv("TELA_AUDIO_SILENCE_SKIP_LUFS", "-65")
    monkeypatch.setenv("TELA_AUDIO_MIN_DURATION_SEC", "0.75")
    custom = AudioMasteringSettings.from_env(data_root="/tmp/data")
    assert custom.enabled is False
    assert custom.target_lufs == -20.0 and custom.true_peak_db == -2.0
    assert custom.effective_true_peak_db == -2.25
    assert custom.near_silence_lufs == -65.0 and custom.min_duration_sec == 0.75
    assert custom.data_root == "/tmp/data"

    # Invalid env values fall back to the project defaults.
    monkeypatch.setenv("TELA_AUDIO_TARGET_LUFS", "loud")
    monkeypatch.setenv("TELA_AUDIO_TRUE_PEAK_DB", "2")
    fallback = AudioMasteringSettings.from_env()
    assert fallback.target_lufs == -16.0 and fallback.true_peak_db == -1.0

    with pytest.raises(MasteringError):
        AudioMasteringSettings(target_lufs=-1.0)
    with pytest.raises(MasteringError):
        AudioMasteringSettings(near_silence_lufs=-10.0)
    with pytest.raises(MasteringError):
        AudioMasteringSettings(tolerance_lu=-1.0)


def test_parse_loudnorm_json_and_ebur128_summary():
    loudnorm_output = """
    [Parsed_loudnorm_0 @ 0x1]
    {
        "input_i" : "-32.70",
        "input_tp" : "-13.21",
        "input_lra" : "10.90",
        "input_thresh" : "-42.70",
        "output_i" : "-16.39",
        "target_offset" : "0.39",
        "normalization_type" : "dynamic"
    }
    """
    metrics = parse_loudnorm_json(loudnorm_output)
    assert metrics is not None
    assert metrics.integrated_lufs == pytest.approx(-32.7)
    assert metrics.true_peak_db == pytest.approx(-13.21)
    assert metrics.loudness_range_lu == pytest.approx(10.9)
    assert metrics.threshold_lufs == pytest.approx(-42.7)
    assert metrics.target_offset_lu == pytest.approx(0.39)
    assert metrics.normalization_type == "dynamic"

    # -inf must not leak into measured_* parameters.
    silent = parse_loudnorm_json('{"input_i":"-inf","input_tp":"-87.19","input_lra":"0.0","input_thresh":"-70","target_offset":"inf"}')
    assert silent is not None
    assert silent.integrated_lufs is None
    assert silent.true_peak_db == pytest.approx(-87.19)
    assert silent.target_offset_lu is None
    assert parse_loudnorm_json("no json here") is None

    ebu_output = """
      Integrated loudness:
        I:         -16.5 LUFS
        Threshold: -26.5 LUFS

      Loudness range:
        LRA:         6.0 LU
        Threshold: -36.9 LUFS

      True peak:
        Peak:       -1.5 dBFS
    """
    ebu = parse_ebur128_summary(ebu_output)
    assert ebu is not None
    assert ebu.integrated_lufs == pytest.approx(-16.5)
    assert ebu.loudness_range_lu == pytest.approx(6.0)
    assert ebu.true_peak_db == pytest.approx(-1.5)
    assert parse_ebur128_summary("nothing") is None


def test_build_commands_are_two_pass_stream_copy(tmp_path):
    settings = AudioMasteringSettings(data_root=str(tmp_path))
    metrics = LoudnessMetrics(
        integrated_lufs=-31.8,
        true_peak_db=-13.2,
        loudness_range_lu=10.8,
        threshold_lufs=-41.8,
        target_offset_lu=0.4,
    )
    src = tmp_path / "in.mp4"
    dst = tmp_path / "out.mp4"
    measure = build_loudnorm_measure_command(src, settings, ffmpeg="ffmpeg")
    joined = " ".join(measure)
    assert "-map 0:a:0" in joined and "-vn" in joined
    assert "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json" in joined
    assert "-f null -" in joined

    apply_argv = build_loudnorm_apply_command(
        src,
        dst,
        settings,
        metrics,
        sample_rate=32000,
        duration_sec=10.125,
        has_video=True,
        ffmpeg="ffmpeg",
    )
    applied = " ".join(apply_argv)
    assert "-map 0:v:0" in applied and "-map 0:a:0" in applied
    assert "-c:v copy" in applied
    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in applied
    assert "measured_I=-31.8" in applied
    assert "measured_TP=-13.2" in applied
    assert "measured_LRA=10.8" in applied
    assert "measured_thresh=-41.8" in applied
    assert "offset=0.4" in applied
    assert "linear=true" in applied
    assert "-ar 32000" in applied
    assert "-t 10.125000" in applied
    assert "-f mp4" in applied and "-movflags +faststart" in applied
    assert apply_argv[-1] == str(dst)

    verify = " ".join(build_ebur128_measure_command(dst, ffmpeg="ffmpeg"))
    assert "ebur128=peak=true" in verify and "-map 0:a:0" in verify


# ---------------------------------------------------------------------------
# Real ffmpeg lavfi tests
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_master_quiet_clip_hits_target_and_preserves_timeline(tmp_path):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=3.0)
    before_probe = probe_media(clip)
    assert before_probe.ok and before_probe.has_audio and before_probe.has_video
    before_md5 = _video_md5(clip)
    before_bytes_len = clip.stat().st_size

    settings = AudioMasteringSettings(data_root=str(tmp_path))
    result = master_media_loudness(clip, settings=settings, allowed_roots=[tmp_path])
    assert isinstance(result, AudioMasteringResult)
    assert result.status == "normalized", result.to_dict()
    assert result.attempts == 1
    assert result.before is not None and result.before.integrated_lufs is not None
    assert result.before.integrated_lufs < -30.0
    assert result.after is not None and result.after.integrated_lufs is not None

    measured = _assert_meets_target(clip)
    assert result.after.integrated_lufs == pytest.approx(measured["integrated_lufs"], abs=0.1)
    after_probe = probe_media(clip)
    assert after_probe.ok and after_probe.has_audio and after_probe.has_video
    assert after_probe.duration_sec == pytest.approx(before_probe.duration_sec, abs=0.05)
    assert after_probe.frame_count == before_probe.frame_count
    assert after_probe.sample_rate == 32000 and after_probe.channels == 2
    assert after_probe.video_codec == before_probe.video_codec
    assert after_probe.audio_codec == "aac"
    # Video stream is copied bit-for-bit (no re-encode / no A/V timing change).
    assert _video_md5(clip) == before_md5
    assert clip.stat().st_size != before_bytes_len
    # No temporary mastering artifacts left behind.
    assert not list(tmp_path.glob(".*master*"))
    payload = result.to_dict()
    assert json.dumps(payload)  # sidecar-safe serialisable


@real_ffmpeg
def test_master_loud_clip_limits_true_peak(tmp_path):
    clip = _make_clip(
        tmp_path / "loud.mp4",
        duration=3.0,
        audio_filter="volume='if(lt(mod(t,1),0.05),6,0.01)':eval=frame,pan=stereo|c0=c0|c1=c0",
        sample_rate=48000,
    )
    before = probe_media(clip)
    assert before.ok
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    _assert_meets_target(clip)
    after = probe_media(clip)
    assert after.duration_sec == pytest.approx(before.duration_sec, abs=0.05)
    assert after.frame_count == before.frame_count


@real_ffmpeg
def test_master_custom_target_is_configurable(tmp_path):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=3.0)
    settings = AudioMasteringSettings(
        data_root=str(tmp_path),
        target_lufs=-20.0,
        true_peak_db=-2.0,
        tolerance_lu=1.0,
    )
    result = master_media_loudness(clip, settings=settings, allowed_roots=[tmp_path])
    assert result.status == "normalized", result.to_dict()
    _assert_meets_target(clip, target=-20.0, tolerance=1.0, true_peak_max=-2.0)


@real_ffmpeg
def test_master_mono_preserves_sample_rate_and_channels(tmp_path):
    clip = _make_clip(tmp_path / "mono.mp4", duration=2.0, sample_rate=32000, channels=1)
    before = probe_media(clip)
    assert before.channels == 1 and before.sample_rate == 32000
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    after = probe_media(clip)
    assert after.channels == 1 and after.sample_rate == 32000
    _assert_meets_target(clip)


@real_ffmpeg
def test_near_silence_is_not_boosted(tmp_path):
    clip = _make_clip(
        tmp_path / "silence.mp4",
        duration=2.0,
        audio_source="anullsrc=r=32000:cl=stereo:d=2.0",
        sample_rate=32000,
        channels=2,
    )
    before = clip.read_bytes()
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "skipped"
    assert result.reason == "near_silence", result.to_dict()
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_short_clip_is_skipped(tmp_path):
    clip = _make_clip(tmp_path / "short.mp4", duration=0.3)
    before = clip.read_bytes()
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "skipped" and result.reason == "too_short"
    assert clip.read_bytes() == before


@real_ffmpeg
def test_video_without_audio_is_skipped(tmp_path):
    # Build a video-only clip explicitly (no audio stream at all).
    video_only = tmp_path / "silent_video.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=2.0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-t",
            "2.0",
            str(video_only),
        ]
    )
    before = video_only.read_bytes()
    result = master_media_loudness(
        video_only,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "skipped" and result.reason == "no_audio", result.to_dict()
    assert video_only.read_bytes() == before


@real_ffmpeg
def test_non_media_and_disabled_and_outside_root(tmp_path):
    bogus = tmp_path / "fake.mp4"
    bogus.write_bytes(b"not a real mp4")
    result = master_media_loudness(
        bogus,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "skipped" and result.reason == "invalid_media"
    assert bogus.read_bytes() == b"not a real mp4"

    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()
    disabled = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(enabled=False, data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert disabled.status == "skipped" and disabled.reason == "disabled"
    assert clip.read_bytes() == before

    other_root = tmp_path / "other"
    other_root.mkdir()
    outside = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[other_root],
    )
    assert outside.status == "skipped" and outside.reason == "path_outside_allowed_roots"
    assert clip.read_bytes() == before


@real_ffmpeg
def test_already_compliant_clip_is_left_untouched(tmp_path):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    first = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert first.status == "normalized"
    normalized_bytes = clip.read_bytes()
    second = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert second.status == "skipped" and second.reason == "already_compliant"
    assert clip.read_bytes() == normalized_bytes


# ---------------------------------------------------------------------------
# Generation API integration: completion barrier masters before sidecar/success
# ---------------------------------------------------------------------------


class QuietVideoEngine:
    """Test engine that copies a quiet lavfi clip to the render output path."""

    name = "quiet-engine"

    def __init__(self, fixture: Path) -> None:
        self.fixture = fixture
        self.calls = 0

    def probe(self) -> CapabilityReport:
        return CapabilityReport(engine=self.name, version="quiet-1.0", verified=True, sync_render=Tri.YES)

    def health(self) -> HealthReport:
        return HealthReport(ok=True, status="ok")

    def free(self) -> FreeResult:
        return FreeResult(ok=True, freed_mb=0)

    def render(self, spec, *, cancel=None, on_progress=None):
        self.calls += 1
        out_dir = Path(spec.output_dir or ".")
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{spec.output_name or 'render'}.mp4"
        shutil.copyfile(self.fixture, out)
        if on_progress:
            on_progress(1.0, "completed")
        return RenderResult(
            success=True,
            output_path=str(out),
            frames=spec.frames,
            duration=spec.duration,
            audio_present=True,
            elapsed=0.01,
            metadata={"version": "quiet-1.0"},
        )


@real_ffmpeg
def test_generation_render_masters_audio_before_success_and_sidecar(generation_env, monkeypatch, tmp_path):
    env = generation_env
    for name in (
        "TELA_AUDIO_MASTERING",
        "TELA_AUDIO_TARGET_LUFS",
        "TELA_AUDIO_TRUE_PEAK_DB",
        "TELA_AUDIO_LRA",
        "TELA_AUDIO_TOLERANCE_LU",
        "TELA_AUDIO_TRUE_PEAK_MARGIN_DB",
        "TELA_AUDIO_SILENCE_SKIP_LUFS",
        "TELA_AUDIO_MIN_DURATION_SEC",
        "TELA_AUDIO_MASTER_TIMEOUT_SEC",
    ):
        monkeypatch.delenv(name, raising=False)
    fixture = _make_clip(tmp_path / "engine_quiet.mp4", duration=2.0)
    engine = QuietVideoEngine(fixture)
    env.runtime.register_engine("quiet", engine, type="custom")
    env.fast_scheduler()

    submitted = env.post(
        "writer",
        "/renders",
        key="quiet-master-1",
        json={
            "type": "video",
            "engine": "quiet",
            "prompt": "quiet audio test",
            "frames": 48,
            "fps": 24,
            "seed": 7,
            "audio": "generate",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    job_id = submitted.json()["job_id"]
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    assert engine.calls == 1

    sidecar = env.render_sidecar(render_id)
    output = Path(sidecar["output"])
    assert output.is_file()
    gen_render = env.db_rows("SELECT * FROM gen_render WHERE id=?", (render_id,))[0]
    core_render = env.db_rows("SELECT * FROM render WHERE id=?", (render_id,))[0]
    assert gen_render["status"] == "succeeded" and gen_render["output_path"] == str(output)
    assert core_render["status"] == "succeeded" and core_render["path"] == str(output)
    mastering = sidecar["audio_mastering"]
    assert mastering["status"] == "normalized", mastering
    assert mastering["before"]["integrated_lufs"] < -30.0
    assert mastering["after"]["true_peak_db"] <= -1.0
    stored = env.runtime.store.get(job_id)
    assert stored.result["audio_mastering"]["status"] == "normalized"
    measured = _assert_meets_target(output)
    assert measured["true_peak_db"] <= -1.0
    # Original quiet engine fixture is untouched.
    assert _qa_loudness(fixture)["integrated_lufs"] < -30.0


@real_ffmpeg
def test_generation_render_audio_none_skips_mastering(generation_env, monkeypatch, tmp_path):
    env = generation_env
    for name in (
        "TELA_AUDIO_MASTERING",
        "TELA_AUDIO_TARGET_LUFS",
        "TELA_AUDIO_TRUE_PEAK_DB",
        "TELA_AUDIO_MIN_DURATION_SEC",
    ):
        monkeypatch.delenv(name, raising=False)
    fixture = _make_clip(tmp_path / "engine_quiet.mp4", duration=2.0)
    engine = QuietVideoEngine(fixture)
    env.runtime.register_engine("quiet", engine, type="custom")
    env.fast_scheduler()
    submitted = env.post(
        "writer",
        "/renders",
        key="quiet-master-none",
        json={
            "type": "video",
            "engine": "quiet",
            "prompt": "silent audio test",
            "frames": 48,
            "fps": 24,
            "audio": "none",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    sidecar = env.render_sidecar(render_id)
    assert sidecar["audio_mastering"] == {"status": "skipped", "reason": "audio_disabled"}
    output = Path(sidecar["output"])
    assert _qa_loudness(output)["integrated_lufs"] < -30.0
