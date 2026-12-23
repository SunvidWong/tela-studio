"""Post-render audio loudness mastering tests (lavfi fixtures, no external media)."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from test_generation_support import env as generation_env  # noqa: F401
from test_qa_support import FFMPEG_BIN, FFPROBE_BIN, real_ffmpeg, run_ffmpeg

import app.audio.mastering as mastering
from app.audio.mastering import (
    DEFAULT_UPWARD_COMPRESSION_POINTS,
    AudioMasteringResult,
    AudioMasteringSettings,
    LoudnessMetrics,
    MasteringError,
    build_ebur128_measure_command,
    build_loudnorm_apply_command,
    build_loudnorm_measure_command,
    master_media_loudness,
    parse_compand_points,
    parse_ebur128_summary,
    parse_loudnorm_json,
    parse_loudnorm_normalization_type,
    probe_media,
)
from app.engine.base import CapabilityReport, FreeResult, HealthReport, RenderResult, Tri
from app.qa import ffmpeg as qa_ffmpeg

QA_TOOLING = qa_ffmpeg.Tooling(ffmpeg=FFMPEG_BIN, ffprobe=FFPROBE_BIN) if FFMPEG_BIN and FFPROBE_BIN else None


def _make_clip(
    path: Path,
    *,
    duration: float = 3.0,
    audio_filter: str | None = "volume=-13dB,pan=stereo|c0=c0|c1=c0",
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


def _make_gapped_clip(
    path: Path,
    *,
    duration: float = 6.0,
    gap_start: float = 3.0,
    gap_end: float = 4.5,
    bed_db: float = -40.0,
    sample_rate: int = 32000,
) -> Path:
    """A clip whose inter-sentence gap keeps a bed just under the QA gate.

    Reproduces the EP003 s3 pattern from
    ``evals/daily-english-pipe/EP003-S03-SILENCE.md``: the bed never stops, it
    just sits 2-5 dB below ``silencedetect=noise=-40dB``, so QA reports
    ``L1/silence`` even though audio is present.
    """
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=160x90:rate=24:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate={sample_rate}:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=120:sample_rate={sample_rate}:duration={duration}",
            "-filter_complex",
            (
                "[1:a]volume=-13dB,"
                f"volume=enable='between(t,{gap_start},{gap_end})':volume=0[spoken];"
                f"[2:a]volume={bed_db}dB[bed];"
                "[spoken][bed]amix=inputs=2:duration=first:normalize=0,"
                "pan=stereo|c0=c0|c1=c0[aout]"
            ),
            "-map",
            "0:v",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            str(sample_rate),
            "-ac",
            "2",
            "-t",
            f"{duration:.3f}",
            str(path),
        ]
    )
    return path


def _silent_segments(path: Path, *, noise_db: float = -40.0, min_duration_sec: float = 0.5) -> list[dict]:
    """Silence segments exactly as QA L1 measures them (same ffmpeg call)."""
    assert QA_TOOLING is not None
    segments, error = qa_ffmpeg.detect_silence(
        QA_TOOLING,
        str(path),
        noise_db=noise_db,
        min_duration_sec=min_duration_sec,
    )
    assert error is None, error
    return segments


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
    assert settings.max_gain_db == 30.0
    assert settings.total_timeout_sec == 300.0
    assert settings.max_attempts == 3
    assert settings.target_lock_lu == 0.5
    assert settings.dynamic_fallback is True


def test_settings_from_env_and_validation(monkeypatch):
    monkeypatch.setenv("TELA_AUDIO_MASTERING", "off")
    monkeypatch.setenv("TELA_AUDIO_TARGET_LUFS", "-20")
    monkeypatch.setenv("TELA_AUDIO_TRUE_PEAK_DB", "-2")
    monkeypatch.setenv("TELA_AUDIO_TRUE_PEAK_MARGIN_DB", "0.25")
    monkeypatch.setenv("TELA_AUDIO_SILENCE_SKIP_LUFS", "-65")
    monkeypatch.setenv("TELA_AUDIO_MAX_GAIN_DB", "20")
    monkeypatch.setenv("TELA_AUDIO_MIN_DURATION_SEC", "0.75")
    monkeypatch.setenv("TELA_AUDIO_MASTER_TOTAL_TIMEOUT_SEC", "45")
    monkeypatch.setenv("TELA_AUDIO_TARGET_LOCK_LU", "0.75")
    monkeypatch.setenv("TELA_AUDIO_DYNAMIC_FALLBACK", "off")
    custom = AudioMasteringSettings.from_env(data_root="/tmp/data")
    assert custom.enabled is False
    assert custom.target_lufs == -20.0 and custom.true_peak_db == -2.0
    assert custom.effective_true_peak_db == -2.25
    assert custom.near_silence_lufs == -65.0 and custom.min_duration_sec == 0.75
    assert custom.max_gain_db == 20.0 and custom.total_timeout_sec == 45.0
    assert custom.target_lock_lu == 0.75
    assert custom.dynamic_fallback is False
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
    with pytest.raises(MasteringError):
        AudioMasteringSettings(max_gain_db=-1.0)
    with pytest.raises(MasteringError):
        AudioMasteringSettings(total_timeout_sec=0.0)
    with pytest.raises(MasteringError):
        AudioMasteringSettings(target_lock_lu=-0.1)
    with pytest.raises(MasteringError):
        AudioMasteringSettings(dynamic_fallback="yes")  # type: ignore[arg-type]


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
    assert parse_loudnorm_normalization_type("Normalization Type:   Dynamic\n") == "dynamic"
    assert parse_loudnorm_normalization_type("Normalization Type: Linear\n") == "linear"
    assert parse_loudnorm_normalization_type("no type") is None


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
    assert "-f mp4" in applied and "-movflags +faststart+use_metadata_tags" in applied
    assert "-metadata major_brand=" in applied
    assert apply_argv[-1] == str(dst)

    verify = " ".join(build_ebur128_measure_command(dst, ffmpeg="ffmpeg"))
    assert "ebur128=peak=true" in verify and "-map 0:a:0" in verify

    dynamic_argv = build_loudnorm_apply_command(
        src,
        dst,
        settings,
        None,
        sample_rate=32000,
        duration_sec=10.125,
        has_video=True,
        ffmpeg="ffmpeg",
        linear=False,
    )
    dynamic = " ".join(dynamic_argv)
    assert "loudnorm=I=-16:TP=-1.5:LRA=11:linear=false:print_format=summary" in dynamic
    assert "measured_" not in dynamic and "offset=" not in dynamic
    assert "linear=true" not in dynamic

    # Dynamic mode must ignore measured_* even if a caller passes them.
    dynamic_with_measured = " ".join(
        build_loudnorm_apply_command(
            src, dst, settings, metrics, ffmpeg="ffmpeg", linear=False
        )
    )
    assert "linear=false" in dynamic_with_measured
    assert "measured_I=" not in dynamic_with_measured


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
    assert result.before.method == "ebur128"
    assert result.before.integrated_lufs < -30.0
    assert result.after is not None and result.after.integrated_lufs is not None
    assert result.normalization_type in ("linear", "dynamic")
    assert result.after.normalization_type == result.normalization_type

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


@real_ffmpeg
def test_p1_loudnorm_in_range_but_ebur128_out_is_not_skipped(tmp_path, monkeypatch):
    """Regression P1-1: skip decision must use ebur128 (same as QA)."""
    clip = _make_clip(tmp_path / "quiet32k.mp4", duration=2.0, sample_rate=32000)
    before_bytes = clip.read_bytes()

    # Simulate the measured discrepancy: pass-1 loudnorm says -15.2 (inside
    # -16 ±1), but ebur128 (QA+L1 dialect) says -14.7 (outside).  The old code
    # skipped this as already_compliant.
    monkeypatch.setattr(
        mastering,
        "parse_loudnorm_json",
        lambda _output: LoudnessMetrics(
            integrated_lufs=-15.2,
            true_peak_db=-1.5,
            loudness_range_lu=5.0,
            threshold_lufs=-25.2,
            target_offset_lu=0.4,
            normalization_type="dynamic",
            method="loudnorm",
        ),
    )

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            metrics = LoudnessMetrics(
                integrated_lufs=-16.0,
                true_peak_db=-1.5,
                loudness_range_lu=6.0,
                method="ebur128",
            )
        else:
            metrics = LoudnessMetrics(
                integrated_lufs=-14.7,
                true_peak_db=-1.5,
                loudness_range_lu=6.0,
                method="ebur128",
            )
        return metrics, None, [ffmpeg_bin, "-af", "ebur128=peak=true", "-f", "null", "-"]

    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    assert result.reason is None
    assert result.before is not None and result.before.method == "ebur128"
    assert result.before.integrated_lufs == pytest.approx(-14.7)
    assert result.loudnorm_input is not None
    assert result.loudnorm_input.integrated_lufs == pytest.approx(-15.2)
    assert result.after is not None and result.after.integrated_lufs == pytest.approx(-16.0)
    assert result.attempts == 1
    assert clip.read_bytes() != before_bytes
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_p1_gain_limit_skips_quiet_noise_but_processes_normal_clip(tmp_path):
    """Regression P1-2: ~-55 LUFS noise must not be amplified by ~39 dB."""
    noise = tmp_path / "quiet_noise.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=3",
            "-f",
            "lavfi",
            "-i",
            "anoisesrc=color=pink:sample_rate=32000:duration=3:amplitude=0.0075",
            "-af",
            "pan=stereo|c0=c0|c1=c0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "32000",
            "-ac",
            "2",
            "-t",
            "3",
            str(noise),
        ]
    )
    before = noise.read_bytes()
    result = master_media_loudness(
        noise,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "skipped", result.to_dict()
    assert result.reason == "gain_limit_exceeded"
    assert result.before is not None
    assert -60.0 < result.before.integrated_lufs < -50.0
    assert result.required_gain_db is not None and result.required_gain_db > 30.0
    assert "max_gain_db" in (result.error or "")
    assert noise.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))

    # A ~-32 LUFS clip still needs ~16 dB and stays well under the limit.
    normal = _make_clip(tmp_path / "normal.mp4", duration=2.0, sample_rate=32000)
    normal_result = master_media_loudness(
        normal,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert normal_result.status == "normalized", normal_result.to_dict()
    assert normal_result.required_gain_db is not None
    assert normal_result.required_gain_db < 30.0

    # Configurable ceiling: a tighter limit makes the normal clip skip.
    limited = _make_clip(tmp_path / "limited.mp4", duration=2.0, sample_rate=32000)
    limited_before = limited.read_bytes()
    limited_result = master_media_loudness(
        limited,
        settings=AudioMasteringSettings(max_gain_db=5.0, data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert limited_result.status == "skipped"
    assert limited_result.reason == "gain_limit_exceeded"
    assert limited.read_bytes() == limited_before


@real_ffmpeg
def test_missing_ffmpeg_and_measure_failure_are_errors_and_keep_original(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()

    with monkeypatch.context() as patch:
        patch.setattr(mastering, "resolve_binary", lambda *args, **kwargs: None)
        missing = master_media_loudness(
            clip,
            settings=AudioMasteringSettings(data_root=str(tmp_path)),
            allowed_roots=[tmp_path],
        )
    assert missing.status == "error"
    assert missing.reason == "ffmpeg_unavailable"
    assert clip.read_bytes() == before

    real_run = mastering._run

    def fake_run(argv, *, timeout, env, cwd=None):
        if any("ebur128=peak=true" in str(part) for part in argv):
            return mastering._ProcResult(
                False, None, "", "", f"timed out after {timeout}s"
            )
        return real_run(argv, timeout=timeout, env=env, cwd=cwd)

    monkeypatch.setattr(mastering, "_run", fake_run)
    timed_out = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert timed_out.status == "error"
    assert timed_out.reason == "measure_failed"
    assert "timed out" in (timed_out.error or "")
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_total_timeout_returns_error_and_keeps_original(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()
    ticks = iter([0.0, 1000.0, 1000.0, 1000.0])
    monkeypatch.setattr(mastering.time, "monotonic", lambda: next(ticks, 1000.0))
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(
            total_timeout_sec=10.0,
            data_root=str(tmp_path),
        ),
        allowed_roots=[tmp_path],
    )
    assert result.status == "error"
    assert result.reason == "mastering_timeout"
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_apply_failure_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()
    real_run = mastering._run

    def failing_apply(argv, *, timeout, env, cwd=None):
        if "-y" in argv and "-af" in argv and any(
            str(part).startswith("loudnorm=I=") for part in argv
        ):
            return mastering._ProcResult(
                False, 1, "", "simulated ffmpeg apply failure", "exited 1"
            )
        return real_run(argv, timeout=timeout, env=env, cwd=cwd)

    monkeypatch.setattr(mastering, "_run", failing_apply)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "error"
    assert result.reason == "ffmpeg_failed"
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_verification_failure_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()
    monkeypatch.setattr(
        mastering,
        "_verify_output",
        lambda before, after, settings: "simulated duration change",
    )
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "error"
    assert result.reason == "verification_failed"
    assert "simulated duration change" in (result.error or "")
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_retry_branch_adjusts_target_and_succeeds(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    real_ebur = mastering._measure_ebur128
    temp_calls = {"count": 0}

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            temp_calls["count"] += 1
            if temp_calls["count"] == 1:
                metrics = LoudnessMetrics(
                    integrated_lufs=-18.0,
                    true_peak_db=-1.5,
                    loudness_range_lu=5.0,
                    method="ebur128",
                )
            else:
                metrics = LoudnessMetrics(
                    integrated_lufs=-16.0,
                    true_peak_db=-1.5,
                    loudness_range_lu=5.0,
                    method="ebur128",
                )
            return metrics, None, [ffmpeg_bin, "ebur128", str(path)]
        return real_ebur(
            ffmpeg_bin,
            path,
            settings=settings,
            env=env,
            timeout_sec=timeout_sec,
        )

    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    assert result.attempts == 2
    assert temp_calls["count"] == 2
    assert result.after is not None and result.after.integrated_lufs == pytest.approx(-16.0)
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_linear_undershoot_triggers_closed_loop_correction_pass(tmp_path, monkeypatch):
    """Issue #58: a linear pass at -16.7 (inside ±1, 0.7 low) is re-run closed-loop."""
    clip = _make_clip(
        tmp_path / "linear.mp4",
        duration=2.0,
        audio_filter="pan=stereo|c0=c0|c1=c0",
    )
    real_ebur = mastering._measure_ebur128
    temp_calls = {"count": 0}

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            temp_calls["count"] += 1
            lufs = -16.7 if temp_calls["count"] == 1 else -16.0
            return (
                LoudnessMetrics(
                    integrated_lufs=lufs,
                    true_peak_db=-1.6,
                    loudness_range_lu=5.0,
                    method="ebur128",
                ),
                None,
                [ffmpeg_bin, "ebur128", str(path)],
            )
        return real_ebur(
            ffmpeg_bin,
            path,
            settings=settings,
            env=env,
            timeout_sec=timeout_sec,
        )

    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    assert result.attempts == 2
    assert result.normalization_type == "linear"
    assert result.normalization_requested == "linear"
    assert result.final_lufs == pytest.approx(-16.0)
    assert result.final_true_peak_db == pytest.approx(-1.6)
    assert result.target_delta_lu == pytest.approx(0.0)
    assert result.target_locked is True
    history = [dict(entry) for entry in result.attempt_history]
    assert [entry["attempt"] for entry in history] == [1, 2]
    assert history[0]["requested_normalization_type"] == "linear"
    assert history[0]["integrated_lufs"] == pytest.approx(-16.7)
    assert history[0]["delta_lu"] == pytest.approx(0.7)
    assert history[0]["within_tolerance"] is True
    assert history[0]["target_locked"] is False
    assert history[0]["accepted"] is False
    assert history[1]["requested_normalization_type"] == "linear"
    assert history[1]["target_lufs"] == pytest.approx(-15.3)
    assert history[1]["accepted"] is True
    apply_commands = [
        " ".join(command)
        for command in result.commands
        if "-af" in command and any("loudnorm=I=" in part for part in command)
    ]
    assert any("loudnorm=I=-15.3" in command for command in apply_commands)
    assert any("linear=true" in command for command in apply_commands)
    payload = result.to_dict()
    assert payload["attempt_history"][1]["target_lufs"] == pytest.approx(-15.3)
    assert payload["final_lufs"] == pytest.approx(-16.0)
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_exhausted_linear_correction_falls_back_to_dynamic(tmp_path, monkeypatch):
    """Default max_attempts=3: linear, corrected linear, then dynamic fallback."""
    clip = _make_clip(
        tmp_path / "linear.mp4",
        duration=2.0,
        audio_filter="pan=stereo|c0=c0|c1=c0",
    )
    real_ebur = mastering._measure_ebur128
    temp_calls = {"count": 0}

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            temp_calls["count"] += 1
            lufs = -16.5 if temp_calls["count"] >= 3 else -16.8
            return (
                LoudnessMetrics(
                    integrated_lufs=lufs,
                    true_peak_db=-1.6,
                    loudness_range_lu=5.0,
                    method="ebur128",
                ),
                None,
                [ffmpeg_bin, "ebur128", str(path)],
            )
        return real_ebur(
            ffmpeg_bin,
            path,
            settings=settings,
            env=env,
            timeout_sec=timeout_sec,
        )

    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    assert result.attempts == 3
    assert result.normalization_requested == "dynamic"
    assert result.normalization_type in ("linear", "dynamic")
    history = [dict(entry) for entry in result.attempt_history]
    assert [entry["requested_normalization_type"] for entry in history] == [
        "linear",
        "linear",
        "dynamic",
    ]
    assert history[1]["target_lufs"] == pytest.approx(-15.2)
    # dynamic fallback restarts from the project target instead of the
    # accumulated linear correction (-14.4 would overshoot with dynamic).
    assert history[2]["target_lufs"] == pytest.approx(-16.0)
    assert history[2]["accepted"] is True
    dynamic_commands = [
        command
        for command in result.commands
        if "-af" in command and any("linear=false" in part for part in command)
    ]
    assert len(dynamic_commands) == 1
    joined = " ".join(dynamic_commands[0])
    assert "measured_I=" not in joined and "linear=false" in joined
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_ffmpeg_dynamic_fallback_still_corrects_target_on_next_pass(
    tmp_path, monkeypatch
):
    """M2: once ffmpeg already runs dynamic, keep closed-loop target correction."""
    clip = _make_clip(
        tmp_path / "dynamic_ramp.mp4",
        duration=2.0,
        audio_filter="pan=stereo|c0=c0|c1=c0",
    )
    real_ebur = mastering._measure_ebur128
    readings = iter([-18.0, -16.0, -16.0])

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            lufs = next(readings, -16.0)
            return (
                LoudnessMetrics(
                    integrated_lufs=lufs,
                    true_peak_db=-1.6,
                    loudness_range_lu=5.0,
                    method="ebur128",
                ),
                None,
                [ffmpeg_bin, "ebur128", str(path)],
            )
        return real_ebur(
            ffmpeg_bin,
            path,
            settings=settings,
            env=env,
            timeout_sec=timeout_sec,
        )

    # Simulate the real host case: ffmpeg was asked for linear but chose dynamic.
    monkeypatch.setattr(
        mastering,
        "parse_loudnorm_normalization_type",
        lambda _output: "dynamic",
    )
    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    assert result.attempts == 2
    assert result.normalization_requested == "dynamic"
    assert result.normalization_type == "dynamic"
    assert result.final_lufs == pytest.approx(-16.0)
    history = [dict(entry) for entry in result.attempt_history]
    assert [entry["requested_normalization_type"] for entry in history] == [
        "linear",
        "dynamic",
    ]
    assert [entry["normalization_type"] for entry in history] == ["dynamic", "dynamic"]
    assert history[0]["integrated_lufs"] == pytest.approx(-18.0)
    assert history[0]["delta_lu"] == pytest.approx(2.0)
    assert history[1]["target_lufs"] == pytest.approx(-14.0)
    assert history[1]["integrated_lufs"] == pytest.approx(-16.0)
    assert history[1]["accepted"] is True
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_candidate_first_compliant_pass_is_adopted_when_retries_fail(
    tmp_path, monkeypatch
):
    """M1: first pass is compliant (-17.0) but not locked; later passes overshoot."""
    clip = _make_clip(
        tmp_path / "candidate.mp4",
        duration=2.0,
        audio_filter="pan=stereo|c0=c0|c1=c0",
    )
    before = clip.read_bytes()
    real_ebur = mastering._measure_ebur128
    readings = iter([-17.0, -14.9, -14.5])

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            lufs = next(readings, -14.5)
            return (
                LoudnessMetrics(
                    integrated_lufs=lufs,
                    true_peak_db=-1.6,
                    loudness_range_lu=5.0,
                    method="ebur128",
                ),
                None,
                [ffmpeg_bin, "ebur128", str(path)],
            )
        return real_ebur(
            ffmpeg_bin,
            path,
            settings=settings,
            env=env,
            timeout_sec=timeout_sec,
        )

    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    assert result.attempts == 3
    assert result.accepted_attempt == 1
    assert result.candidate_fallback is True
    assert result.after is not None
    assert result.after.integrated_lufs == pytest.approx(-17.0)
    assert result.final_lufs == pytest.approx(-17.0)
    assert result.final_true_peak_db == pytest.approx(-1.6)
    assert result.target_delta_lu == pytest.approx(1.0)
    assert result.target_locked is False
    history = [dict(entry) for entry in result.attempt_history]
    assert [entry["attempt"] for entry in history] == [1, 2, 3]
    assert [entry["integrated_lufs"] for entry in history] == pytest.approx(
        [-17.0, -14.9, -14.5]
    )
    assert history[0]["accepted"] is True
    assert history[0]["adopted_after_retries"] is True
    assert history[1]["accepted"] is False and history[2]["accepted"] is False
    assert history[2]["target_lufs"] == pytest.approx(-16.0)
    assert clip.read_bytes() != before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_candidate_first_pass_adopted_when_second_attempt_times_out(
    tmp_path, monkeypatch
):
    """M1: timeout on the corrective attempt must keep the first compliant result."""
    clip = _make_clip(
        tmp_path / "candidate_timeout.mp4",
        duration=2.0,
        audio_filter="pan=stereo|c0=c0|c1=c0",
    )
    before = clip.read_bytes()
    real_ebur = mastering._measure_ebur128
    real_run = mastering._run
    apply_calls = {"count": 0}

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            return (
                LoudnessMetrics(
                    integrated_lufs=-16.8,
                    true_peak_db=-1.6,
                    loudness_range_lu=5.0,
                    method="ebur128",
                ),
                None,
                [ffmpeg_bin, "ebur128", str(path)],
            )
        return real_ebur(
            ffmpeg_bin,
            path,
            settings=settings,
            env=env,
            timeout_sec=timeout_sec,
        )

    def timeout_second_apply(argv, *, timeout, env, cwd=None):
        if "-y" in argv and "-af" in argv and any(
            "loudnorm=I=" in str(part) for part in argv
        ):
            apply_calls["count"] += 1
            if apply_calls["count"] >= 2:
                return mastering._ProcResult(
                    False, None, "", "", f"timed out after {timeout}s"
                )
        return real_run(argv, timeout=timeout, env=env, cwd=cwd)

    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    monkeypatch.setattr(mastering, "_run", timeout_second_apply)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    assert result.attempts == 2
    assert result.accepted_attempt == 1
    assert result.candidate_fallback is True
    assert result.after is not None
    assert result.after.integrated_lufs == pytest.approx(-16.8)
    assert result.final_lufs == pytest.approx(-16.8)
    history = [dict(entry) for entry in result.attempt_history]
    assert len(history) == 1
    assert history[0]["accepted"] is True
    assert history[0]["adopted_after_retries"] is True
    assert apply_calls["count"] == 2
    assert clip.read_bytes() != before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_target_not_met_after_retries_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()
    real_ebur = mastering._measure_ebur128

    def fake_ebur(ffmpeg_bin, path, *, settings, env, timeout_sec=None):
        if ".master-" in path.name:
            return (
                LoudnessMetrics(
                    integrated_lufs=-18.0,
                    true_peak_db=-1.5,
                    loudness_range_lu=5.0,
                    method="ebur128",
                ),
                None,
                [ffmpeg_bin, "ebur128", str(path)],
            )
        return real_ebur(
            ffmpeg_bin,
            path,
            settings=settings,
            env=env,
            timeout_sec=timeout_sec,
        )

    monkeypatch.setattr(mastering, "_measure_ebur128", fake_ebur)
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path), max_attempts=2),
        allowed_roots=[tmp_path],
    )
    assert result.status == "error"
    assert result.reason == "loudness_target_not_met"
    assert result.attempts == 2
    assert result.after is not None
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


@real_ffmpeg
def test_preserves_custom_metadata_without_duplicated_brand(tmp_path):
    clip = tmp_path / "metadata.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=32000:duration=2",
            "-af",
            "volume=-12dB,pan=stereo|c0=c0|c1=c0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "32000",
            "-t",
            "2",
            "-metadata",
            "prompt=keepme",
            "-metadata",
            "comment=hello",
            "-movflags",
            "+faststart+use_metadata_tags",
            str(clip),
        ]
    )
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    proc = subprocess.run(
        [
            FFPROBE_BIN,
            "-v",
            "error",
            "-show_entries",
            "format_tags",
            "-of",
            "json",
            str(clip),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    tags = json.loads(proc.stdout)["format"]["tags"]
    assert tags.get("prompt") == "keepme"
    assert tags.get("comment") == "hello"
    assert tags.get("major_brand") == "isom"
    assert ";" not in tags.get("major_brand", "")
    _assert_meets_target(clip)


@real_ffmpeg
def test_master_preserves_5_1_channels_and_sample_rate(tmp_path):
    clip = tmp_path / "surround.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=3",
            "-af",
            "volume=-15dB",
            "-ac",
            "6",
            "-channel_layout",
            "5.1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-t",
            "3",
            str(clip),
        ]
    )
    before = probe_media(clip)
    assert before.channels == 6 and before.sample_rate == 48000
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    after = probe_media(clip)
    assert after.channels == 6 and after.sample_rate == 48000
    assert after.duration_sec == pytest.approx(before.duration_sec, abs=0.05)
    assert after.frame_count == before.frame_count
    _assert_meets_target(clip)


@real_ffmpeg
@pytest.mark.parametrize(
    ("video_duration", "audio_duration", "expected_frames"),
    [(3.0, 2.0, 72), (2.0, 3.0, 48)],
)
def test_master_preserves_unequal_audio_video_durations(
    tmp_path, video_duration, audio_duration, expected_frames
):
    clip = tmp_path / f"unequal_{video_duration}_{audio_duration}.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=160x90:rate=24:duration={video_duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=32000:duration={audio_duration}",
            "-af",
            "volume=-15dB,pan=stereo|c0=c0|c1=c0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "32000",
            "-ac",
            "2",
            str(clip),
        ]
    )
    before = probe_media(clip)
    assert before.frame_count == expected_frames
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
    )
    assert result.status == "normalized", result.to_dict()
    after = probe_media(clip)
    assert after.frame_count == expected_frames
    assert after.duration_sec == pytest.approx(before.duration_sec, abs=0.05)
    _assert_meets_target(clip)


@real_ffmpeg
def test_cancel_requested_skips_without_touching_file(tmp_path):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(data_root=str(tmp_path)),
        allowed_roots=[tmp_path],
        cancel_requested=lambda: True,
    )
    assert result.status == "skipped"
    assert result.reason == "cancelled"
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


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
        "TELA_AUDIO_MAX_GAIN_DB",
        "TELA_AUDIO_MIN_DURATION_SEC",
        "TELA_AUDIO_MASTER_TIMEOUT_SEC",
        "TELA_AUDIO_MASTER_TOTAL_TIMEOUT_SEC",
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
    assert mastering["final_lufs"] == pytest.approx(mastering["after"]["integrated_lufs"])
    assert mastering["final_true_peak_db"] == pytest.approx(
        mastering["after"]["true_peak_db"]
    )
    assert mastering["normalization_requested"] in ("linear", "dynamic")
    assert mastering["attempt_history"] and mastering["attempt_history"][-1]["accepted"] is True
    stored = env.runtime.store.get(job_id)
    assert stored.result["audio_mastering"]["status"] == "normalized"
    assert stored.result["audio_mastering"]["attempt_history"]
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
        "TELA_AUDIO_MAX_GAIN_DB",
        "TELA_AUDIO_MIN_DURATION_SEC",
        "TELA_AUDIO_MASTER_TOTAL_TIMEOUT_SEC",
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


@real_ffmpeg
def test_generation_render_gain_limit_logs_warning_and_keeps_audio(
    generation_env, monkeypatch, tmp_path, caplog
):
    env = generation_env
    for name in (
        "TELA_AUDIO_MASTERING",
        "TELA_AUDIO_TARGET_LUFS",
        "TELA_AUDIO_TRUE_PEAK_DB",
        "TELA_AUDIO_MAX_GAIN_DB",
        "TELA_AUDIO_MIN_DURATION_SEC",
    ):
        monkeypatch.delenv(name, raising=False)
    fixture = tmp_path / "engine_noise.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "anoisesrc=color=pink:sample_rate=32000:duration=2:amplitude=0.0075",
            "-af",
            "pan=stereo|c0=c0|c1=c0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "32000",
            "-ac",
            "2",
            "-t",
            "2",
            str(fixture),
        ]
    )
    engine = QuietVideoEngine(fixture)
    env.runtime.register_engine("noise", engine, type="custom")
    env.fast_scheduler()
    submitted = env.post(
        "writer",
        "/renders",
        key="quiet-noise-limit",
        json={
            "type": "video",
            "engine": "noise",
            "prompt": "noise floor test",
            "frames": 48,
            "fps": 24,
            "audio": "generate",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    with caplog.at_level("WARNING"):
        outcome = env.run_job()
    assert outcome is not None and outcome.state == "succeeded"
    sidecar = env.render_sidecar(render_id)
    mastering = sidecar["audio_mastering"]
    assert mastering["status"] == "skipped"
    assert mastering["reason"] == "gain_limit_exceeded"
    assert any(
        "audio loudness mastering skipped" in record.getMessage()
        for record in caplog.records
    )
    output = Path(sidecar["output"])
    assert _qa_loudness(output)["integrated_lufs"] < -50.0


# ---------------------------------------------------------------------------
# Follow-up N1/N3 (issue #55): abort paths roll back sidecar / kill ffmpeg
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_cancel_terminates_running_ffmpeg_child_promptly(tmp_path, monkeypatch):
    clip = _make_clip(tmp_path / "quiet.mp4", duration=2.0)
    before = clip.read_bytes()
    cancelled = threading.Event()

    def long_measure_command(path, *, ffmpeg="ffmpeg", audio_stream="0:a:0"):
        # A real, long-running ffmpeg child (realtime 10 s lavfi input).
        return [
            FFMPEG_BIN,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-re",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=10",
            "-f",
            "null",
            "-",
        ]

    monkeypatch.setattr(mastering, "build_ebur128_measure_command", long_measure_command)

    def trigger_cancel():
        time.sleep(0.2)
        cancelled.set()

    threading.Thread(target=trigger_cancel, daemon=True).start()
    started = time.monotonic()
    result = master_media_loudness(
        clip,
        settings=AudioMasteringSettings(
            data_root=str(tmp_path),
            timeout_sec=30.0,
            total_timeout_sec=60.0,
        ),
        allowed_roots=[tmp_path],
        cancel_requested=cancelled.is_set,
    )
    elapsed = time.monotonic() - started
    assert result.status == "skipped"
    assert result.reason == "cancelled"
    assert result.error == "cancelled during input analysis"
    # Old behaviour waited for the whole ffmpeg step (10 s here, up to 120 s
    # by default); the child must now be terminated within the poll window.
    assert elapsed < 3.0, elapsed
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob(".*master*"))


def test_scheduler_timeout_during_mastering_leaves_no_succeeded_sidecar(
    generation_env, monkeypatch
):
    env = generation_env
    env.fast_scheduler()
    env.runtime.scheduler.config = replace(
        env.runtime.scheduler.config,
        job_timeout=0.05,
        heartbeat_interval=0.02,
        poll_interval=0.005,
        cancel_grace=1.0,
    )
    entered = threading.Event()

    def slow_mastering(render, job, result, *, cancel_token=None):
        entered.set()
        # Simulate mastering still running when the scheduler job timeout hits;
        # the child would be cancelled by N3 and returns a non-applied result.
        time.sleep(0.2)
        return {"status": "skipped", "reason": "cancelled", "error": "cancelled during mastering"}

    monkeypatch.setattr(env.service, "_master_render_audio", slow_mastering)
    submitted = env.post(
        "writer",
        "/renders",
        key="master-timeout-sidecar",
        json={
            "type": "video",
            "prompt": "mastering timeout sidecar test",
            "seed": 3,
            "frames": 24,
            "fps": 24,
            "audio": "generate",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    job_id = submitted.json()["job_id"]
    outcome = env.run_job()
    assert entered.is_set()
    assert outcome is not None and outcome.state == "timeout"
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    assert not sidecar_path.exists()
    assert env.db_rows("SELECT status FROM gen_render WHERE id=?", (render_id,))[0][
        "status"
    ] != "succeeded"
    assert env.db_rows("SELECT status FROM job WHERE id=?", (job_id,))[0]["status"] != "succeeded"


def test_late_barrier_after_cancel_grace_does_not_write_succeeded_sidecar(
    generation_env, monkeypatch
):
    """P2-3: barrier still running past cancel_grace must see the run token."""
    env = generation_env
    env.fast_scheduler()
    env.runtime.scheduler.config = replace(
        env.runtime.scheduler.config,
        job_timeout=0.05,
        heartbeat_interval=0.02,
        poll_interval=0.005,
        cancel_grace=0.05,
    )
    entered = threading.Event()
    cancel_checked = threading.Event()

    def slow_mastering(render, job, result, *, cancel_token=None):
        entered.set()
        time.sleep(0.3)
        return {"status": "skipped", "reason": "cancelled"}

    monkeypatch.setattr(env.service, "_master_render_audio", slow_mastering)
    original_write = env.service._write_sidecar
    writes = {"n": 0}

    def spy_write(path, doc):
        writes["n"] += 1
        return original_write(path, doc)

    monkeypatch.setattr(env.service, "_write_sidecar", spy_write)
    original_cancel_pending = env.service._cancel_pending

    def spy_cancel_pending(job, cancel=None):
        cancel_checked.set()
        return original_cancel_pending(job, cancel)

    monkeypatch.setattr(env.service, "_cancel_pending", spy_cancel_pending)
    submitted = env.post(
        "writer",
        "/renders",
        key="late-barrier-sidecar",
        json={
            "type": "video",
            "prompt": "late barrier sidecar test",
            "seed": 4,
            "frames": 24,
            "fps": 24,
            "audio": "generate",
        },
    )
    assert submitted.status_code == 202, submitted.text
    render_id = submitted.json()["render_id"]
    job_id = submitted.json()["job_id"]
    outcome = env.run_job()
    assert entered.is_set()
    assert outcome is not None and outcome.state == "timeout"
    assert cancel_checked.wait(2)
    time.sleep(0.05)
    assert writes["n"] == 0
    sidecar_path = env.runtime.output_dir / f"{render_id}.sidecar.json"
    assert not sidecar_path.exists()
    assert env.db_rows("SELECT status FROM job WHERE id=?", (job_id,))[0]["status"] == "failed"


# ---------------------------------------------------------------------------
# Upward compression (anti-silence pre-stage, default off)
# ---------------------------------------------------------------------------


def test_upward_compression_is_off_by_default_and_configurable(monkeypatch):
    default = AudioMasteringSettings()
    assert default.upward_compression is False
    assert default.upward_compression_filter is None
    assert default.upward_compression_info() is None
    # Default behaviour is byte-identical to the pre-change filter chain.
    assert default.audio_filter_chain(print_format="json") == default.loudnorm_filter(print_format="json")

    enabled = AudioMasteringSettings(upward_compression=True)
    assert enabled.upward_compression_points == DEFAULT_UPWARD_COMPRESSION_POINTS
    assert enabled.upward_compression_filter == (
        "compand=attacks=0.01:decays=0.2:"
        "points=-90/-74|-55/-40|-40/-32|-20/-18|0/0:soft-knee=6"
    )
    info = enabled.upward_compression_info()
    assert info == {
        "enabled": True,
        "filter": enabled.upward_compression_filter,
        "points": DEFAULT_UPWARD_COMPRESSION_POINTS,
        "attack_sec": 0.01,
        "decay_sec": 0.2,
        "soft_knee_db": 6.0,
    }

    monkeypatch.setenv("TELA_AUDIO_UPWARD_COMPRESSION", "1")
    monkeypatch.setenv("TELA_AUDIO_UPWARD_COMPRESSION_POINTS", "-80/-60|-40/-30|0/0")
    monkeypatch.setenv("TELA_AUDIO_UPWARD_COMPRESSION_ATTACK_SEC", "0.02")
    monkeypatch.setenv("TELA_AUDIO_UPWARD_COMPRESSION_DECAY_SEC", "0.3")
    monkeypatch.setenv("TELA_AUDIO_UPWARD_COMPRESSION_SOFT_KNEE_DB", "4")
    from_env = AudioMasteringSettings.from_env()
    assert from_env.upward_compression is True
    assert from_env.upward_compression_points == "-80/-60|-40/-30|0/0"
    assert from_env.upward_compression_attack_sec == 0.02
    assert from_env.upward_compression_decay_sec == 0.3
    assert from_env.upward_compression_soft_knee_db == 4.0

    # An unusable curve falls back to the validated default instead of
    # silently injecting it into the filter graph.
    monkeypatch.setenv("TELA_AUDIO_UPWARD_COMPRESSION_POINTS", "-90/-74,volume=20dB")
    assert AudioMasteringSettings.from_env().upward_compression_points == DEFAULT_UPWARD_COMPRESSION_POINTS

    # Conflicting loudness env values still keep the requested pre-stage.
    monkeypatch.setenv("TELA_AUDIO_TARGET_LUFS", "-20")
    monkeypatch.setenv("TELA_AUDIO_SILENCE_SKIP_LUFS", "-20")
    degraded = AudioMasteringSettings.from_env()
    assert degraded.target_lufs == -16.0  # conflicting pair -> project defaults
    assert degraded.upward_compression is True
    assert degraded.upward_compression_points == DEFAULT_UPWARD_COMPRESSION_POINTS


def test_compand_points_reject_filter_graph_injection():
    assert parse_compand_points("-90/-74|-55/-40|0/0") == (
        (-90.0, -74.0),
        (-55.0, -40.0),
        (0.0, 0.0),
    )
    for bad in (
        "",
        "   ",
        "-90/-74",  # single point
        "a/b",
        "-90/-74,volume=20dB",  # filter separator
        "-90/-74:soft-knee=0",  # option separator
        "-90/-74|0/0;rm -rf /",
        "0/0|-90/-74",  # input levels not increasing
        "-90/-74|-90/-40|0/0",  # duplicate input level
        "-130/-74|0/0",  # outside [-120, 0]
        "-90/-74|10/10",  # positive dB
        None,
        5,
    ):
        with pytest.raises(MasteringError):
            parse_compand_points(bad)

    with pytest.raises(MasteringError):
        AudioMasteringSettings(upward_compression_points="-90/-74,volume=20dB")
    with pytest.raises(MasteringError):
        AudioMasteringSettings(upward_compression="yes")  # type: ignore[arg-type]
    with pytest.raises(MasteringError):
        AudioMasteringSettings(upward_compression_attack_sec=-0.1)
    with pytest.raises(MasteringError):
        AudioMasteringSettings(upward_compression_decay_sec=6.0)
    with pytest.raises(MasteringError):
        AudioMasteringSettings(upward_compression_soft_knee_db=31.0)


def test_upward_compression_runs_before_loudnorm_in_both_passes(tmp_path):
    settings = AudioMasteringSettings(upward_compression=True, data_root=str(tmp_path))
    metrics = LoudnessMetrics(
        integrated_lufs=-24.6,
        true_peak_db=-9.1,
        loudness_range_lu=6.6,
        threshold_lufs=-34.9,
        target_offset_lu=0.3,
    )
    src = tmp_path / "in.mp4"
    dst = tmp_path / "out.mp4"

    measure = " ".join(build_loudnorm_measure_command(src, settings, ffmpeg="ffmpeg"))
    # Pass 1 must analyse the companded signal, otherwise the measured_* values
    # handed to the linear pass describe a different signal than loudnorm sees.
    assert "compand=attacks=0.01:decays=0.2:points=-90/-74" in measure
    assert measure.index("compand=") < measure.index("loudnorm=")

    applied = " ".join(
        build_loudnorm_apply_command(
            src, dst, settings, metrics, sample_rate=32000, duration_sec=12.25, ffmpeg="ffmpeg"
        )
    )
    assert "compand=attacks=0.01:decays=0.2:points=-90/-74|-55/-40|-40/-32|-20/-18|0/0:soft-knee=6,loudnorm=I=-16" in applied
    assert "measured_I=-24.6" in applied and "linear=true" in applied
    # The true-peak ceiling still comes from the existing loudnorm target.
    assert "TP=-1.5" in applied

    # Verification keeps measuring the finished file, never the pre-stage.
    verify = " ".join(build_ebur128_measure_command(dst, ffmpeg="ffmpeg"))
    assert "compand" not in verify


@real_ffmpeg
def test_upward_compression_clears_sub_threshold_silence_and_keeps_loudness(tmp_path):
    """EP003 s3 case: a bed 2-5 dB under the gate becomes 0 silent segments."""
    source = _make_gapped_clip(tmp_path / "source.mp4")
    assert len(_silent_segments(source)) == 1

    baseline = tmp_path / "baseline.mp4"
    shutil.copyfile(source, baseline)
    plain = master_media_loudness(baseline, settings=AudioMasteringSettings())
    assert plain.status == "normalized", plain
    assert plain.upward_compression is None
    assert plain.to_dict().get("upward_compression") is None
    # Linear loudness normalisation does not change the dynamic relationship,
    # so the WARN survives: this is the 5.2 "root cause is not mastering" check.
    assert len(_silent_segments(baseline)) == 1
    _assert_meets_target(baseline)

    lifted = tmp_path / "lifted.mp4"
    shutil.copyfile(source, lifted)
    before_md5 = _video_md5(source)
    outcome = master_media_loudness(
        lifted, settings=AudioMasteringSettings(upward_compression=True)
    )
    assert outcome.status == "normalized", outcome
    assert outcome.upward_compression is not None
    assert outcome.to_dict()["upward_compression"]["points"] == DEFAULT_UPWARD_COMPRESSION_POINTS
    assert _silent_segments(lifted) == []
    # Loudness/true-peak acceptance and the video stream are untouched.
    _assert_meets_target(lifted)
    assert _video_md5(lifted) == before_md5
    assert outcome.frames_after == outcome.frames_before


@real_ffmpeg
def test_upward_compression_does_not_regress_an_already_green_clip(tmp_path):
    """Regression guard from 5.2: clips that already pass stay passing."""
    source = _make_gapped_clip(tmp_path / "green-source.mp4", bed_db=-30.0)

    baseline = tmp_path / "green-baseline.mp4"
    shutil.copyfile(source, baseline)
    assert master_media_loudness(baseline, settings=AudioMasteringSettings()).status == "normalized"
    assert _silent_segments(baseline) == []

    lifted = tmp_path / "green-lifted.mp4"
    shutil.copyfile(source, lifted)
    outcome = master_media_loudness(
        lifted, settings=AudioMasteringSettings(upward_compression=True)
    )
    assert outcome.status == "normalized", outcome
    assert _silent_segments(lifted) == []
    _assert_meets_target(lifted)


@real_ffmpeg
def test_upward_compression_still_processes_an_already_compliant_clip(tmp_path):
    """``already_compliant`` is a loudness verdict; the pre-stage must still run."""
    plain = AudioMasteringSettings(data_root=str(tmp_path))
    clip = _make_clip(tmp_path / "compliant.mp4", duration=2.0)
    assert master_media_loudness(clip, settings=plain, allowed_roots=[tmp_path]).status == "normalized"
    mastered_bytes = clip.read_bytes()
    assert master_media_loudness(clip, settings=plain, allowed_roots=[tmp_path]).reason == "already_compliant"
    assert clip.read_bytes() == mastered_bytes

    outcome = master_media_loudness(
        clip,
        settings=replace(plain, upward_compression=True),
        allowed_roots=[tmp_path],
    )
    assert outcome.reason != "already_compliant"
    assert outcome.status == "normalized", outcome
    assert clip.read_bytes() != mastered_bytes
    _assert_meets_target(clip)


@real_ffmpeg
def test_upward_compression_never_boosts_a_near_silent_clip(tmp_path):
    """Near-silence stays skipped: the pre-stage must not lift pure noise floor."""
    clip = _make_clip(
        tmp_path / "silent.mp4",
        duration=2.0,
        audio_source="anullsrc=sample_rate=32000:channel_layout=stereo",
    )
    digest_before = clip.read_bytes()
    outcome = master_media_loudness(
        clip, settings=AudioMasteringSettings(upward_compression=True)
    )
    assert outcome.status == "skipped" and outcome.reason == "near_silence"
    assert clip.read_bytes() == digest_before
