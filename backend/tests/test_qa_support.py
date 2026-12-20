"""Shared fixtures/helpers for the video QA test suite (lavfi-only, no external media)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
FFMPEG_BIN = shutil.which("ffmpeg")
FFPROBE_BIN = shutil.which("ffprobe")
real_ffmpeg = pytest.mark.skipif(
    not (FFMPEG_BIN and FFPROBE_BIN),
    reason="ffmpeg/ffprobe not available; real-media QA fixtures are skipped (unit tests still run)",
)


def run_ffmpeg(args: list[str]) -> None:
    if not FFMPEG_BIN:
        pytest.skip("ffmpeg not available")
    completed = subprocess.run([FFMPEG_BIN, *args], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise AssertionError(f"ffmpeg failed ({completed.returncode}): {completed.stderr[-1500:]}")


def lavfi_video_source(source: str, *, duration: float, rate: int = 24, size: str = "320x180") -> str:
    if source == "color_black":
        return f"color=c=black:size={size}:rate={rate}:duration={duration}"
    if source == "mandelbrot":
        return f"mandelbrot=size={size}:rate={rate}"
    return f"{source}=size={size}:rate={rate}:duration={duration}"


def make_video(
    path: Path,
    *,
    source: str = "testsrc2",
    duration: float = 2.0,
    rate: int = 24,
    size: str = "320x180",
    freq: float | None = 440.0,
    loudnorm: bool = True,
) -> Path:
    """Synthesize a small MP4 with ffmpeg lavfi (testsrc2/sine) as a self-contained fixture."""

    args = [
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        lavfi_video_source(source, duration=duration, rate=rate, size=size),
    ]
    if freq is not None:
        args += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
        ]
        if loudnorm:
            args += ["-af", "loudnorm=I=-14:TP=-1.5:LRA=7"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if freq is not None:
        args += ["-c:a", "aac", "-ar", "48000", "-shortest"]
    args += ["-t", f"{duration:.3f}", str(path)]
    run_ffmpeg(args)
    return path


def make_cut_sequence(
    tmp_path: Path,
    *,
    sources: tuple[str, str, str] = ("testsrc2", "mandelbrot", "testsrc"),
    frequencies: tuple[float, float, float] = (440.0, 660.0, 880.0),
    name: str = "cut_sequence.mp4",
) -> Path:
    """Three 2 s animated clips concatenated with hard cuts at ~2 s and ~4 s."""

    tmp_path.mkdir(parents=True, exist_ok=True)
    clips = [
        make_video(tmp_path / f"{name}_clip1.mp4", source=sources[0], duration=2.0, freq=frequencies[0]),
        make_video(tmp_path / f"{name}_clip2.mp4", source=sources[1], duration=2.0, freq=frequencies[1]),
        make_video(tmp_path / f"{name}_clip3.mp4", source=sources[2], duration=2.0, freq=frequencies[2]),
    ]
    concat_list = tmp_path / f"{name}.concat.txt"
    concat_list.write_text("".join(f"file '{clip.as_posix()}'\n" for clip in clips), encoding="utf8")
    output = tmp_path / name
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c",
            "copy",
            str(output),
        ]
    )
    return output


def make_black_silence_video(tmp_path: Path) -> Path:
    """2 s video: 1 s testsrc2 + tone, then 1 s black + silence."""

    output = tmp_path / "black_silence.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=1",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:size=320x180:rate=24:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=1",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v];[2:a][3:a]concat=n=2:v=0:a=1[a]",
            "-map",
            "[v]",
            "-map",
            "[a]",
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
            "-shortest",
            "-t",
            "2",
            str(output),
        ]
    )
    return output


def make_av_onset_video(tmp_path: Path) -> Path:
    """3 s video with audio silence (0-1 s), tone (1-2 s), silence (2-3 s)."""

    output = tmp_path / "av_onset.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=3",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1",
            "-filter_complex",
            (
                "[1:a]atrim=0:1,asetpts=PTS-STARTPTS[a0];"
                "[2:a]volume=0.5,asetpts=PTS-STARTPTS[a1];"
                "[1:a]atrim=0:1,asetpts=PTS-STARTPTS[a2];"
                "[a0][a1][a2]concat=n=3:v=0:a=1[a]"
            ),
            "-map",
            "0:v",
            "-map",
            "[a]",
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
            "-shortest",
            "-t",
            "3",
            str(output),
        ]
    )
    return output


def srt_timestamp(seconds: float) -> str:
    total_ms = round(max(0.0, seconds) * 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def write_srt(path: Path, cues: list[tuple[float, float, str]]) -> Path:
    blocks = []
    for index, (start, end, text) in enumerate(cues, start=1):
        blocks.append(f"{index}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{text}\n")
    path.write_text("\n".join(blocks), encoding="utf8")
    return path


def make_embedded_subtitle_video(tmp_path: Path, srt_path: Path, *, duration: float = 3.0) -> Path:
    output = tmp_path / "embedded_subs.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=320x180:rate=24:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=48000:duration={duration}",
            "-i",
            str(srt_path),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:s",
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
            "-c:s",
            "mov_text",
            "-shortest",
            str(output),
        ]
    )
    return output


def write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")
    return path


def clean_spec_dict(**overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "schema_version": 1,
        "name": "clean-2s",
        "duration_sec": 2.0,
        "video": {
            "container": "mp4",
            "codec": "h264",
            "width": 320,
            "height": 180,
            "fps": 24,
            "frame_count": 48,
            "has_audio": True,
            "audio_codec": "aac",
            "audio_sample_rate": 48000,
            "audio_channels": 1,
        },
        "thresholds": {
            "loudness_target_lufs": -14.0,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
        },
    }
    spec.update(overrides)
    return spec


def cut_spec_dict(**overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "schema_version": 1,
        "name": "cuts-6s",
        "duration_sec": 6.0,
        "video": {
            "container": "mp4",
            "codec": "h264",
            "width": 320,
            "height": 180,
            "fps": 24,
            "frame_count": 144,
            "has_audio": True,
            "audio_codec": "aac",
        },
        "thresholds": {
            "loudness_target_lufs": -14.0,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
        },
        "shots": [
            {"id": "s1", "start_sec": 0.0, "end_sec": 2.0, "transition": "cut"},
            {"id": "s2", "start_sec": 2.0, "end_sec": 4.0, "transition": "cut"},
            {"id": "s3", "start_sec": 4.0, "end_sec": 6.0, "transition": "cut"},
        ],
    }
    spec.update(overrides)
    return spec
