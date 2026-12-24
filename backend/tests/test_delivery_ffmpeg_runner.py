"""Unit tests for the safe ffmpeg/ffprobe runner (discovery, sandbox, argv)."""

from __future__ import annotations

import os
import stat
import sys
import threading
from pathlib import Path

import pytest
from test_delivery_support import make_clip, make_wav, require_ffmpeg

from app.delivery.ffmpeg_runner import (
    FfmpegRunner,
    PathPolicyError,
    PathSandbox,
    _parse_encoder_names,
    _parse_filter_names,
    runner_from_settings,
)


def test_discovery_falls_back_to_path_and_reports_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("TELA_FFMPEG", raising=False)
    monkeypatch.delenv("TELA_FFPROBE", raising=False)
    runner = FfmpegRunner(tmp_path, env={})
    if runner.available:
        # PATH discovery works on this machine.
        assert Path(runner.ffmpeg_path).name.lower().startswith("ffmpeg")
        assert runner.ffprobe_path
    else:
        assert "PATH:ffmpeg" in runner.ffmpeg_searched
        diag = runner.diagnostics()
        assert diag["available"] is False
        caps = runner.capabilities()
        assert caps["available"] is False and caps["has_ass"] is False
        result = runner.run(["ffmpeg", "-version"]) if False else None
        assert result is None

    # Nothing on PATH and no env var -> structured unavailable, never a crash.
    # On Windows the documented legacy tools directory (D:\TelaStudio\tools\ffmpeg\bin)
    # exists on the workbench host; point it at a missing path for determinism.
    monkeypatch.setattr("app.delivery.ffmpeg_runner.shutil.which", lambda _name: None)
    monkeypatch.setattr("app.delivery.ffmpeg_runner.WINDOWS_LEGACY_TOOLS", str(tmp_path / "no-legacy-ffmpeg"))
    missing = FfmpegRunner(tmp_path, env={})
    assert missing.available is False
    assert missing.diagnostics()["available"] is False
    assert missing.capabilities()["filters_known"] is False
    with pytest.raises(Exception) as excinfo:
        missing.run(["ffmpeg", "-version"])
    assert "ffmpeg" in str(excinfo.value).lower()


def test_env_var_wins_and_missing_env_falls_through(tmp_path, monkeypatch):
    ffmpeg, ffprobe = require_ffmpeg(tmp_path)
    runner = FfmpegRunner(
        tmp_path, env={"TELA_FFMPEG": ffmpeg, "TELA_FFPROBE": ffprobe}
    )
    assert runner.ffmpeg_path == ffmpeg
    assert runner.ffprobe_path == ffprobe
    assert runner.ffmpeg_searched[0] == "env:TELA_FFMPEG"

    broken = FfmpegRunner(
        tmp_path,
        env={"TELA_FFMPEG": str(tmp_path / "nope-ffmpeg"), "TELA_FFPROBE": "/nope"},
    )
    # Falls through to PATH/tools discovery instead of failing open.
    if broken.available:
        assert broken.ffmpeg_path != str(tmp_path / "nope-ffmpeg")
    assert "env:TELA_FFMPEG" in broken.ffmpeg_searched


def test_tools_dir_under_data_root_is_discovered(tmp_path):
    ffmpeg, _ = require_ffmpeg(tmp_path)
    bin_dir = tmp_path / "tools" / "ffmpeg" / "bin"
    bin_dir.mkdir(parents=True)
    link = bin_dir / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    try:
        link.symlink_to(ffmpeg)
    except OSError:
        pytest.skip("symlinks not permitted on this filesystem")
    runner = FfmpegRunner(tmp_path, env={})
    assert runner.ffmpeg_path == str(link.resolve()) or runner.ffmpeg_path == str(link)


def test_runner_from_settings_uses_data_root_and_runs_inside(tmp_path, monkeypatch):
    ffmpeg, _ = require_ffmpeg(tmp_path)

    class Settings:
        data_root = tmp_path

    monkeypatch.setenv("TELA_FFMPEG", ffmpeg)
    runner = runner_from_settings(Settings())
    assert runner.available is True
    env = runner.environment()
    # Core C:-guard env injection keeps temp/cache inside data_root.
    assert Path(env["TMP"]).is_relative_to(tmp_path.resolve())
    assert Path(env["HF_HOME"]).is_relative_to(tmp_path.resolve())
    assert Path(env["TELA_OUTPUT_DIR"]).is_relative_to(tmp_path.resolve())


def test_path_sandbox_blocks_traversal_unc_and_symlink_escape(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_text("outside", encoding="utf8")
    sandbox = PathSandbox([root])

    inside = sandbox.check(root / "a" / "b.mp4")
    assert inside == (root / "a" / "b.mp4").resolve()

    for bad in (
        "../outside.mp4",
        "a/../../outside.mp4",
        str(outside),
        "\\\\server\\share\\clip.mp4",
        "//server/share/clip.mp4",
        "/etc/passwd",
        "C:\\Data\\x\\clip.mp4",
        "",
    ):
        with pytest.raises(PathPolicyError) as excinfo:
            sandbox.check(bad, label="input")
        assert excinfo.value.reason

    link = root / "escape.mp4"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks not permitted on this filesystem")
    with pytest.raises(PathPolicyError):
        sandbox.check(link, label="input")
    with pytest.raises(PathPolicyError):
        sandbox.check(root / "missing.mp4", label="input", must_exist=True)


def test_run_rejects_escaping_output_and_input(tmp_path):
    ffmpeg, _ = require_ffmpeg(tmp_path)
    runner = FfmpegRunner(tmp_path, ffmpeg=ffmpeg)
    with pytest.raises(PathPolicyError):
        runner.run(["ffmpeg", "-y", "-i", str(tmp_path / "nope.mp4"), "/tmp/x.mp4"])
    with pytest.raises(PathPolicyError):
        runner.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=0.1",
                str(tmp_path / "out" / ".." / "escape.mp4"),
            ]
        )


def test_run_is_list_argv_and_handles_special_characters(tmp_path):
    ffmpeg, _ = require_ffmpeg(tmp_path)
    runner = FfmpegRunner(tmp_path, ffmpeg=ffmpeg)
    weird = tmp_path / "clip $(touch pwned); name.mp4"
    command = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=64x48:rate=12:duration=0.5",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(weird),
    ]
    result = runner.run(command)
    assert result.ok, result.error
    assert weird.is_file()
    assert result.command[0] == ffmpeg
    assert not (Path.cwd() / "pwned").exists()
    probed = runner.probe(weird)
    assert probed.ok and probed.has_video and probed.frame_count == 6


def test_probe_reports_media_facts_and_missing_file(tmp_path):
    ffmpeg, ffprobe = require_ffmpeg(tmp_path)
    runner = FfmpegRunner(tmp_path, ffmpeg=ffmpeg, ffprobe=ffprobe)
    nice = tmp_path / "clip.mp4"
    result = runner.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=64x48:rate=24:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(nice),
        ]
    )
    assert result.ok, result.error
    probe = runner.probe(nice)
    assert probe.ok
    assert probe.has_video and probe.has_audio
    assert probe.video["width"] == 64 and probe.video["height"] == 48
    assert probe.frame_count == 24
    assert probe.duration_sec == pytest.approx(1.0, abs=0.2)
    assert probe.format_name and "mp4" in probe.format_name

    garbage = tmp_path / "garbage.mp4"
    garbage.write_text("not a real video", encoding="utf8")
    broken = runner.probe(garbage)
    assert broken.ok is False and broken.error

    missing = runner.probe(tmp_path / "nothing.mp4")
    assert missing.ok is False and missing.error


def test_timeout_and_cancel_kill_child_process(tmp_path, monkeypatch):
    monkeypatch.delenv("TELA_FFMPEG", raising=False)
    runner = FfmpegRunner(tmp_path, env={})
    sleeper = [
        sys.executable,
        "-c",
        "import time; time.sleep(30)",
    ]
    timed = runner._run_raw(sleeper, timeout=1)
    assert timed.ok is False and timed.timed_out is True
    assert "timed out" in (timed.error or "")

    event = threading.Event()
    event.set()
    cancelled = runner._run_raw(sleeper, timeout=30, cancel_event=event)
    assert cancelled.ok is False and cancelled.cancelled is True
    assert "cancelled" in (cancelled.error or "")


def test_run_all_stops_at_first_failure(tmp_path):
    ffmpeg, _ = require_ffmpeg(tmp_path)
    runner = FfmpegRunner(tmp_path, ffmpeg=ffmpeg)
    ok_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=32x32:rate=8:duration=0.25",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(tmp_path / "ok.mp4"),
    ]
    # Second command reads a non-existent input inside data_root -> fails.
    bad_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(tmp_path / "missing-input.mp4"),
        "-c",
        "copy",
        str(tmp_path / "out.mp4"),
    ]
    with pytest.raises(PathPolicyError):
        runner.run(bad_cmd)  # input must exist -> policy error before spawning
    third = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=32x32:rate=8:duration=0.25",
        "-an",
        str(tmp_path / "broken.mp4"),
    ]
    third.insert(1, "-loglevel")
    third.insert(2, "error")
    # Force a real failure: non-existent encoder.
    failing = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=32x32:rate=8:duration=0.25",
        "-c:v",
        "definitely_not_an_encoder",
        "-an",
        str(tmp_path / "never.mp4"),
    ]
    batch = runner.run_all([ok_cmd, failing, third])
    assert batch["ok"] is False
    assert batch["executed"] == 2 and batch["total"] == 3
    assert batch["results"][0]["ok"] is True
    assert batch["results"][1]["ok"] is False
    assert "command 1 failed" in batch["error"]
    assert (tmp_path / "ok.mp4").is_file()
    assert not (tmp_path / "broken.mp4").exists()


def test_capabilities_detect_filters_and_encoders(tmp_path):
    ffmpeg, ffprobe = require_ffmpeg(tmp_path)
    runner = FfmpegRunner(tmp_path, ffmpeg=ffmpeg, ffprobe=ffprobe)
    caps = runner.capabilities()
    assert caps["available"] is True
    assert caps["filters_known"] is True
    assert caps["has_loudnorm"] is True
    assert caps["has_sidechaincompress"] is True
    assert caps["has_libx264"] is True
    assert caps["has_aac"] is True
    assert caps["has_pcm_s16le"] is True
    # `has_ass` depends on the ffmpeg build (libass); only assert the type.
    assert isinstance(caps["has_ass"], bool)
    assert runner.supports_filter("loudnorm") is True
    assert runner.supports_filter("ass") == caps["has_ass"]


def test_filter_and_encoder_parsers():
    filters = _parse_filter_names(
        " T.. = Timeline support\n"
        " TSC ass               V->V       Render ASS subtitles.\n"
        " ..C loudnorm          A->A       EBU R128 loudness normalization\n"
        " N->A not_a_filter\n"
    )
    assert filters == {"ass", "loudnorm"}
    encoders = _parse_encoder_names(
        "Encoders:\n"
        " V....D libx264              H.264 / AVC\n"
        " A....D aac                  AAC\n"
        " A..... pcm_s16le            PCM signed 16-bit\n"
    )
    assert {"libx264", "aac", "pcm_s16le"} <= encoders


def test_end_to_end_generated_media_probe_and_wav(tmp_path):
    ffmpeg, ffprobe = require_ffmpeg(tmp_path)
    runner = FfmpegRunner(tmp_path, ffmpeg=ffmpeg, ffprobe=ffprobe)

    from types import SimpleNamespace

    client = SimpleNamespace(tmp_path=tmp_path)
    clip = make_clip(client, "clips/c1.mp4", seconds=1.0, fps=24)
    wav = make_wav(client, "audio/a1.wav", seconds=1.0)
    clip_probe = runner.probe(clip)
    assert clip_probe.ok and clip_probe.frame_count == 24
    wav_probe = runner.probe(wav)
    assert wav_probe.ok and wav_probe.has_audio and not wav_probe.has_video
    assert wav_probe.duration_sec == pytest.approx(1.0, abs=0.1)
    assert stat.S_ISREG(Path(clip).stat().st_mode)
