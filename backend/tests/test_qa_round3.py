"""Third-round review regression tests R1-R7."""

from __future__ import annotations

import json
import math
import shutil

import pytest
from test_qa_support import (
    make_video,
    real_ffmpeg,
    run_ffmpeg,
    write_json,
    write_srt,
)

from app.qa import ffmpeg
from app.qa.asr import align_dialogue
from app.qa.cli import main
from app.qa.models import DialogueLine, ExpectedSpec, QAError, QAStatus, Thresholds
from app.qa.pipeline import run_qa
from app.qa.spec import load_spec


def _by_id(run):
    return {check.id: check for check in run.checks}


@pytest.fixture(scope="module")
def silent_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_r3_silent")
    return make_video(tmp / "silent.mp4", source="testsrc2", duration=2.0, freq=None, loudnorm=False)


@pytest.fixture(scope="module")
def clean_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_r3_clean")
    return make_video(tmp / "clean.mp4", source="testsrc2", duration=2.0, freq=440, loudnorm=True)


@pytest.fixture(scope="module")
def raw_h264_video(silent_video, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_r3_raw")
    output = tmp / "raw.h264"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(silent_video),
            "-an",
            "-c:v",
            "copy",
            str(output),
        ]
    )
    return output


@pytest.fixture(scope="module")
def dual_stream_video(tmp_path_factory):
    """First video = black->white with cut at 1 s; second video (default) = animated testsrc2.
    First audio = silent mono; second audio (default) = loud stereo tone."""

    tmp = tmp_path_factory.mktemp("qa_r3_dual")
    output = tmp / "dual.mkv"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:size=320x180:rate=24:duration=1",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:size=320x180:rate=24:duration=1",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=2",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v1];[4:a]pan=stereo|c0=c0|c1=c0[a2]",
            "-map",
            "[v1]",
            "-map",
            "2:a",
            "-map",
            "3:v",
            "-map",
            "[a2]",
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
            "-disposition:v:0",
            "0",
            "-disposition:v:1",
            "default",
            "-disposition:a:0",
            "0",
            "-disposition:a:1",
            "default",
            "-t",
            "2",
            str(output),
        ]
    )
    return output


def _silent_spec(**overrides):
    payload = {
        "schema_version": 1,
        "duration_sec": 2.0,
        "video": {
            "container": "mp4",
            "codec": "h264",
            "width": 320,
            "height": 180,
            "fps": 24,
            "frame_count": 48,
            "has_audio": False,
        },
    }
    payload.update(overrides)
    return ExpectedSpec.model_validate(payload)


# ---------------------------------------------------------------------------
# R1: manifest SRT passed to --subtitles is same-source, not PASS
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_manifest_srt_passed_as_observed_sidecar_is_same_source_warn(silent_video, tmp_path):
    pkg = tmp_path / "pkg"
    (pkg / "media").mkdir(parents=True)
    shutil.copyfile(silent_video, pkg / "media" / "full.mp4")
    srt = write_srt(pkg / "EP01.srt", [(0.5, 1.5, "Hello world")])
    manifest = {
        "delivery_id": "dlv_r1",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 2.0,
            "expected_frames": 48,
            "has_audio": False,
            "burned_in": False,
        },
        "deliverables": {
            "full_subs": {"path": str(pkg / "media" / "full.mp4"), "relative": "media/full.mp4"},
            "srt": {"path": str(srt), "relative": "EP01.srt"},
        },
        "cut": {"id": "cut1"},
    }
    loaded = load_spec(write_json(pkg / "delivery_manifest.json", manifest))
    assert loaded.spec.subtitles == []
    assert loaded.spec.subtitles_file == str(srt.resolve())
    run = run_qa(
        str(silent_video),
        loaded.spec,
        thumbnail_count=0,
        run_asr=False,
        subtitle_path=str(srt),
    )
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.WARN
    assert check.hard_fail is False
    assert "same path" in check.message
    assert run.events["subtitles"]["expected_source"] == "file"
    assert run.events["subtitles"]["comparison_performed"] is False
    assert run.events["subtitles"]["presence_only"] is True
    assert len(run.events["subtitles"]["expected"]) == 1
    assert run.status == "warn"


# ---------------------------------------------------------------------------
# R2: declared manifest SRT with no resolvable path is not SKIP
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_manifest_declared_srt_without_usable_path_fails_or_warns(silent_video, tmp_path):
    def build(tmp_name: str, srt_entry, *, burned_in: bool = False):
        pkg = tmp_path / tmp_name
        (pkg / "media").mkdir(parents=True)
        shutil.copyfile(silent_video, pkg / "media" / "full.mp4")
        manifest = {
            "delivery_id": f"dlv_{tmp_name}",
            "episode_id": "EP01",
            "video": {
                "expected_duration_sec": 2.0,
                "expected_frames": 48,
                "has_audio": False,
                "burned_in": burned_in,
            },
            "deliverables": {
                "full_subs": {"path": str(pkg / "media" / "full.mp4"), "relative": "media/full.mp4"},
                "srt": srt_entry,
            },
            "cut": {"id": "cut1"},
        }
        return load_spec(write_json(pkg / "delivery_manifest.json", manifest))

    escaped = build("escaped", {"relative": "../escape.srt"})
    assert escaped.spec.subtitles_file is None
    assert escaped.spec.subtitles_file_error
    assert any("declares deliverables.srt" in note for note in escaped.notes)
    run_escaped = run_qa(str(silent_video), escaped.spec, thumbnail_count=0, run_asr=False)
    check_escaped = _by_id(run_escaped)["subtitle_timing"]
    assert check_escaped.status is QAStatus.FAIL
    assert check_escaped.hard_fail is True
    assert "declares deliverables.srt" in check_escaped.message
    assert run_escaped.status == "fail"

    empty_entry = build("empty_entry", {})
    assert empty_entry.spec.subtitles_file is None
    assert empty_entry.spec.subtitles_file_error
    run_empty = run_qa(str(silent_video), empty_entry.spec, thumbnail_count=0, run_asr=False)
    check_empty = _by_id(run_empty)["subtitle_timing"]
    assert check_empty.status is QAStatus.FAIL
    assert check_empty.hard_fail is True
    assert "no usable path" in check_empty.message

    burned = build("burned", {}, burned_in=True)
    run_burned = run_qa(str(silent_video), burned.spec, thumbnail_count=0, run_asr=False)
    check_burned = _by_id(run_burned)["subtitle_timing"]
    assert check_burned.status is QAStatus.WARN
    assert check_burned.hard_fail is False
    assert "burned-in" in check_burned.message
    assert "declares deliverables.srt" in check_burned.message


# ---------------------------------------------------------------------------
# R3: duplicate dialogue with slightly different transcription still aligns
# ---------------------------------------------------------------------------


def test_asr_duplicate_lines_slightly_different_text_use_nearest_time():
    lines = [
        DialogueLine(id="a", start_sec=1.0, end_sec=1.5, text="Hello there"),
        DialogueLine(id="b", start_sec=5.0, end_sec=5.5, text="Hello there"),
    ]
    segments = [
        {"start_sec": 1.0, "end_sec": 1.5, "text": "Hello their"},
        {"start_sec": 5.0, "end_sec": 5.5, "text": "Hello there"},
    ]
    rows = align_dialogue(lines, segments, Thresholds())
    assert [row["status"] for row in rows] == ["pass", "pass"]
    assert rows[0]["actual_start_sec"] == 1.0
    assert rows[0]["offset_sec"] == 0.0
    assert rows[1]["actual_start_sec"] == 5.0
    assert rows[1]["offset_sec"] == 0.0

    reversed_segments = list(reversed(segments))
    reversed_rows = align_dialogue(lines, reversed_segments, Thresholds())
    assert [row["actual_start_sec"] for row in reversed_rows] == [1.0, 5.0]
    assert [row["offset_sec"] for row in reversed_rows] == [0.0, 0.0]


# ---------------------------------------------------------------------------
# R4: dual video + dual audio stream mapping across all checks
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_dual_stream_mapping_covers_black_freeze_cuts_audio_events_and_sync(dual_stream_video):
    tooling = ffmpeg.Tooling()
    media = ffmpeg.probe_media(tooling, str(dual_stream_video))
    assert media.video is not None and media.video.index == 0
    assert media.video.width == 320 and media.video.height == 180
    assert media.audio is not None and media.audio.index == 1
    assert media.audio.channels == 1
    streams = [stream.codec_type for stream in (media.video, media.audio)]
    assert streams == ["video", "audio"]

    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 2.0,
            "video": {
                "codec": "h264",
                "width": 320,
                "height": 180,
                "fps": 24,
                "frame_count": 48,
                "has_audio": True,
                "audio_codec": "aac",
                "audio_channels": 1,
                "audio_sample_rate": 48000,
            },
            "thresholds": {
                "loudness_target_lufs": -70.0,
                "loudness_tolerance_lu": 3.0,
                "true_peak_max_db": -1.0,
                "hard_fail_black": False,
                "hard_fail_freeze": False,
                "hard_fail_silence": False,
            },
            "shots": [
                {"id": "black", "start_sec": 0.0, "end_sec": 1.0, "transition": "cut"},
                {"id": "white", "start_sec": 1.0, "end_sec": 2.0, "transition": "cut"},
            ],
            "audio_events": [{"id": "bed", "kind": "music", "start_sec": 0.0, "end_sec": 2.0}],
            "dialogue": [{"id": "vo", "start_sec": 0.0, "end_sec": 1.0, "text": "Hello"}],
        }
    )
    run = run_qa(
        str(dual_stream_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        enable_thumbnails=False,
    )
    checks = _by_id(run)
    assert checks["audio_stream"].status is QAStatus.PASS
    assert checks["loudness_lufs"].status is QAStatus.PASS
    assert checks["loudness_lufs"].actual["integrated_lufs"] <= -60.0

    assert checks["black_frames"].status is QAStatus.WARN
    assert checks["black_frames"].start_sec is not None
    assert checks["black_frames"].start_sec == pytest.approx(0.0, abs=0.1)
    assert checks["freeze_frames"].status is QAStatus.WARN
    assert checks["silence"].status is QAStatus.WARN
    assert checks["silence"].start_sec == pytest.approx(0.0, abs=0.1)

    assert checks["scene_cuts"].status is QAStatus.PASS, checks["scene_cuts"].message
    cut_rows = [row for row in run.events["cuts"]["rows"] if row["status"] == "pass"]
    assert len(cut_rows) == 1
    assert cut_rows[0]["detected_sec"] == pytest.approx(1.0, abs=0.08)

    audio_event_check = checks["audio_events"]
    assert audio_event_check.status is QAStatus.FAIL
    assert audio_event_check.hard_fail is True
    assert "silent" in run.events["audio_events"]["rows"][0]["message"]

    sync_check = checks["audio_sync"]
    assert sync_check.status is QAStatus.FAIL
    assert sync_check.hard_fail is True
    assert run.events["audio_sync"]["rows"][0]["status"] == "fail"


# ---------------------------------------------------------------------------
# R5: timeout validation and metric timeout floor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e12", "-1", "0"])
def test_cli_timeout_rejects_non_finite_or_out_of_range(value, capsys):
    rc = main(["v.mp4", f"--timeout={value}"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "--timeout" in captured.err
    assert "finite number between" in captured.err


class FakeTooling(ffmpeg.Tooling):
    def __init__(self, timeout_sec: float):
        self.ffmpeg = "fake-ffmpeg"
        self.ffprobe = "fake-ffprobe"
        self.timeout_sec = timeout_sec
        self._filters_cache = {}
        self.calls: list[tuple[list[str], float | None]] = []

    def run(self, argv, *, timeout=None):
        self.calls.append((list(argv), timeout))
        if "-filters" in argv:
            return ffmpeg.ToolResult(
                ok=True,
                command=tuple(argv),
                returncode=0,
                stdout=" libvmaf psnr\n",
            )
        return ffmpeg.ToolResult(
            ok=False,
            command=tuple(argv),
            returncode=None,
            timed_out=True,
            error="command timed out after 5s",
        )


def _metric_timeouts(tooling: FakeTooling) -> list[float | None]:
    return [
        timeout
        for argv, timeout in tooling.calls
        if "-lavfi" in argv
    ]


def test_metric_timeout_keeps_180_second_floor():
    tooling_default = FakeTooling(120.0)
    ffmpeg.segment_similarity_metrics(
        tooling_default,
        "cur.mp4",
        "ref.mp4",
        [{"index": 0, "start_sec": 0.0, "end_sec": 1.0}],
    )
    timeouts = _metric_timeouts(tooling_default)
    assert timeouts
    assert all(timeout == 180.0 for timeout in timeouts)

    tooling_higher = FakeTooling(300.0)
    ffmpeg.segment_similarity_metrics(
        tooling_higher,
        "cur.mp4",
        "ref.mp4",
        [{"index": 0, "start_sec": 0.0, "end_sec": 1.0}],
    )
    assert all(timeout == 300.0 for timeout in _metric_timeouts(tooling_higher))

    tooling_explicit = FakeTooling(300.0)
    ffmpeg.segment_similarity_metrics(
        tooling_explicit,
        "cur.mp4",
        "ref.mp4",
        [{"index": 0, "start_sec": 0.0, "end_sec": 1.0}],
        timeout=200.0,
    )
    assert all(timeout == 200.0 for timeout in _metric_timeouts(tooling_explicit))


# ---------------------------------------------------------------------------
# R6: timestamp-less raw stream is not misreported as no decodable frames
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_raw_h264_without_timestamps_counts_frames_and_warns_timing(raw_h264_video):
    tooling = ffmpeg.Tooling(timeout_sec=60.0)
    count, error = ffmpeg.count_video_frames(tooling, str(raw_h264_video), stream_index=0)
    assert error is None
    assert count == 48

    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "video": {
                "codec": "h264",
                "width": 320,
                "height": 180,
                "frame_count": 48,
                "has_audio": False,
            },
        }
    )
    run = run_qa(
        str(raw_h264_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        enable_thumbnails=False,
    )
    checks = _by_id(run)
    frame_count_check = checks["frame_count"]
    assert frame_count_check.status is QAStatus.PASS
    assert frame_count_check.actual["frame_count"] == 48
    assert frame_count_check.actual["source"] == "decoded_no_timestamps"
    assert "no decodable video frames" not in frame_count_check.message
    frame_timing_check = checks["frame_timing"]
    assert frame_timing_check.status is QAStatus.WARN
    assert frame_timing_check.hard_fail is False
    assert "without PTS" in frame_timing_check.message
    assert "no decodable video frames" not in frame_timing_check.message
    duration_check = checks["duration"]
    assert duration_check.status is QAStatus.FAIL
    assert "invalid or unavailable media duration" in duration_check.message
    assert "no decodable video frames" not in duration_check.message
    assert run.measurements.frame_count == 48
    assert run.measurements.frame_times == []


# ---------------------------------------------------------------------------
# R7: manifest Infinity numeric fields are input errors, not tracebacks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["expected_frames", "expected_duration_sec"])
def test_manifest_non_finite_numbers_cli_exit2_without_traceback(field, tmp_path, capsys):
    manifest = {
        "delivery_id": "dlv_inf",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 2.0,
            "expected_frames": 48,
            "has_audio": False,
            "burned_in": False,
        },
        "deliverables": {"full_subs": {"path": str(tmp_path / "video.mp4")}},
        "cut": {"id": "cut1"},
    }
    manifest["video"][field] = math.inf
    manifest_path = tmp_path / f"inf_{field}.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf8")
    with pytest.raises(QAError, match="must be a finite number"):
        load_spec(manifest_path)
    rc = main(["--expected", str(manifest_path)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "must be a finite number" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out
