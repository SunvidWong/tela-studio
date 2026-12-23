"""Layer 1 technical acceptance tests for app.qa (fake helpers + real lavfi media)."""

from __future__ import annotations

import sys

import pytest
from test_qa_support import (
    clean_spec_dict,
    make_black_silence_video,
    make_video,
    real_ffmpeg,
)

from app.qa import ffmpeg
from app.qa.models import ExpectedSpec, QAError, QAStatus, Thresholds, TimeRange, format_timecode
from app.qa.pipeline import run_qa
from app.qa.technical import (
    _analyze_frame_timing,
    _apply_allowed_ranges,
    _codec_matches,
    _container_matches,
    _merge_allowed_ranges,
)


def _by_id(run):
    return {check.id: check for check in run.checks}


def test_timecode_and_codec_helpers():
    assert format_timecode(0) == "00:00:00.000"
    assert format_timecode(3661.234) == "01:01:01.234"
    assert format_timecode(None) is None
    assert _codec_matches("h264", "h264")
    assert _codec_matches("hevc", "h265")
    assert not _codec_matches("hevc", "h264")
    assert _codec_matches("pcm_s16le", "pcm_s16le")
    media = ffmpeg.MediaInfo(
        path="x.mp4",
        ok=True,
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
        container_names=("mov", "mp4", "m4a", "3gp", "3g2", "mj2"),
    )
    assert _container_matches("mp4", media)
    assert _container_matches(".mp4", media)
    assert not _container_matches("matroska", media)


def test_frame_timing_analysis_unit():
    thresholds = Thresholds()
    regular = [index / 24.0 for index in range(24)]
    assert _analyze_frame_timing(regular, 24.0, thresholds) == []
    irregular = [0.0, 1 / 24, 2 / 24, 6 / 24, 6 / 24]
    anomalies = _analyze_frame_timing(irregular, 24.0, thresholds)
    kinds = {item["type"] for item in anomalies}
    assert "gap" in kinds
    assert "duplicate_or_non_increasing" in kinds
    assert anomalies[0]["time_sec"] >= 0


@pytest.fixture(scope="module")
def clean_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_clean")
    return make_video(tmp / "clean.mp4", source="testsrc2", duration=2.0, freq=440, loudnorm=True)


@pytest.fixture(scope="module")
def quiet_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_quiet")
    return make_video(tmp / "quiet.mp4", source="testsrc2", duration=2.0, freq=440, loudnorm=False)


@pytest.fixture(scope="module")
def black_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_black")
    return make_black_silence_video(tmp)


@real_ffmpeg
def test_clean_video_passes_all_technical_checks(clean_video):
    spec = ExpectedSpec.model_validate(clean_spec_dict())
    run = run_qa(str(clean_video), spec, thumbnail_count=0, run_asr=False)
    assert run.status == "pass"
    assert run.score == 100
    checks = _by_id(run)
    for check_id in (
        "container",
        "video_stream",
        "resolution",
        "fps",
        "frame_count",
        "frame_timing",
        "black_frames",
        "freeze_frames",
        "audio_stream",
        "silence",
        "loudness_lufs",
        "true_peak",
    ):
        assert check_id in checks
        assert checks[check_id].status is QAStatus.PASS, f"{check_id}: {checks[check_id].message}"
    assert run.measurements.frame_count == 48
    assert run.measurements.timing_anomalies == []
    assert run.measurements.loudness is not None
    assert run.measurements.loudness["integrated_lufs"] == pytest.approx(-14.0, abs=0.8)
    assert run.measurements.loudness["true_peak_db"] <= -1.0
    duration_check = checks["duration"] if "duration" in checks else None
    assert duration_check is None or duration_check.status is QAStatus.PASS


@real_ffmpeg
def test_technical_mismatches_fail_with_expected_and_actual(quiet_video):
    spec_payload = clean_spec_dict(
        duration_sec=3.0,
        video={
            "container": "mkv",
            "codec": "hevc",
            "width": 640,
            "height": 360,
            "fps": 30,
            "frame_count": 100,
            "has_audio": True,
            "audio_codec": "opus",
            "audio_sample_rate": 44100,
            "audio_channels": 2,
        },
        thresholds={
            "loudness_target_lufs": -14.0,
            "loudness_tolerance_lu": 0.5,
            "true_peak_max_db": -30.0,
        },
    )
    run = run_qa(str(quiet_video), ExpectedSpec.model_validate(spec_payload), thumbnail_count=0, run_asr=False)
    assert run.status == "fail"
    checks = _by_id(run)
    assert checks["container"].status is QAStatus.FAIL
    assert checks["video_stream"].status is QAStatus.FAIL
    assert checks["resolution"].status is QAStatus.FAIL
    assert checks["fps"].status is QAStatus.FAIL
    assert checks["frame_count"].status is QAStatus.FAIL
    assert checks["audio_stream"].status is QAStatus.FAIL
    assert checks["loudness_lufs"].status is QAStatus.FAIL
    assert checks["true_peak"].status is QAStatus.FAIL
    assert checks["duration"].status is QAStatus.FAIL
    assert checks["duration"].expected == {"duration_sec": 3.0} or checks["duration"].expected == 3.0
    assert checks["duration"].hard_fail is True
    assert "delta" in checks["frame_count"].actual
    assert checks["frame_count"].actual["delta"] == -52
    assert checks["loudness_lufs"].actual["integrated_lufs"] < -20.0
    assert checks["container"].timecode is None


@real_ffmpeg
def test_black_freeze_and_silence_detection(black_video):
    spec_payload = clean_spec_dict(
        name="black-silence",
        video={
            "container": "mp4",
            "codec": "h264",
            "width": 320,
            "height": 180,
            "fps": 24,
            "frame_count": 48,
            "has_audio": True,
            "audio_codec": "aac",
        },
        thresholds={
            "loudness_target_lufs": -22.5,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
            "hard_fail_black": True,
            "hard_fail_freeze": False,
            "hard_fail_silence": False,
        },
    )
    run = run_qa(str(black_video), ExpectedSpec.model_validate(spec_payload), thumbnail_count=0, run_asr=False)
    checks = _by_id(run)
    assert checks["black_frames"].status is QAStatus.FAIL
    assert checks["black_frames"].hard_fail is True
    assert checks["black_frames"].start_sec == pytest.approx(1.0, abs=0.1)
    assert checks["black_frames"].end_sec == pytest.approx(1.96, abs=0.15)
    assert checks["black_frames"].timecode is not None
    assert checks["freeze_frames"].status is QAStatus.WARN
    assert checks["freeze_frames"].hard_fail is False
    assert checks["silence"].status is QAStatus.WARN
    assert checks["silence"].hard_fail is False
    assert checks["silence"].start_sec == pytest.approx(1.0, abs=0.15)
    assert run.status == "fail"
    assert run.events["subtitles"]["rows"] == []


@real_ffmpeg
def test_black_can_be_downgraded_to_warning(black_video):
    spec_payload = clean_spec_dict(
        name="black-warn",
        thresholds={
            "loudness_target_lufs": -22.5,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
            "hard_fail_black": False,
        },
    )
    run = run_qa(str(black_video), ExpectedSpec.model_validate(spec_payload), thumbnail_count=0, run_asr=False)
    checks = _by_id(run)
    assert checks["black_frames"].status is QAStatus.WARN
    assert checks["black_frames"].hard_fail is False
    assert run.status == "warn"
    assert run.summary["warning_count"] >= 1
    assert run.summary["hard_failure_count"] == 0


def test_missing_ffprobe_raises_structured_error(tmp_path):
    video = tmp_path / "dummy.mp4"
    video.write_bytes(b"not really a video")
    tooling = ffmpeg.Tooling(ffprobe="/nonexistent/ffprobe-for-qa-test", ffmpeg="/nonexistent/ffmpeg")
    with pytest.raises(QAError, match="ffprobe not found"):
        run_qa(str(video), ExpectedSpec(), tooling=tooling, thumbnail_count=0, run_asr=False)


def test_missing_video_raises_structured_error(tmp_path):
    with pytest.raises(QAError, match="video file not found"):
        run_qa(str(tmp_path / "missing.mp4"))


def test_missing_ffmpeg_raises_structured_error(tmp_path):
    video = tmp_path / "dummy.mp4"
    video.write_bytes(b"not really a video")
    tooling = ffmpeg.Tooling(ffmpeg="/nonexistent/ffmpeg-for-qa-test", ffprobe=sys.executable)
    with pytest.raises(QAError, match="ffmpeg not found"):
        run_qa(str(video), ExpectedSpec(), tooling=tooling, thumbnail_count=0, run_asr=False)


# ---------------------------------------------------------------------------
# spec.allowed_silence_ranges / allowed_black_ranges
# ---------------------------------------------------------------------------


def _segment(start: float, end: float) -> dict:
    return {"start_sec": start, "end_sec": end, "duration_sec": round(end - start, 6)}


def _ranges(*pairs: tuple[float, float]):
    return [TimeRange(start_sec=start, end_sec=end) for start, end in pairs]


def test_allowed_ranges_without_declaration_change_nothing():
    segments = [_segment(1.0, 2.0), _segment(3.0, 3.8)]
    result = _apply_allowed_ranges(segments, [], min_duration_sec=0.5)
    assert result.segments == segments
    assert (result.skipped, result.trimmed) == (0, 0)
    assert result.note() == ""
    assert result.as_actual() == {"allowed_skipped": 0, "allowed_trimmed": 0}


def test_allowed_ranges_merge_overlapping_and_adjacent_windows():
    assert _merge_allowed_ranges(_ranges((1.0, 2.0), (1.5, 3.0), (5.0, 6.0))) == [(1.0, 3.0), (5.0, 6.0)]
    # Back-to-back windows become one so a silence spanning both is exempt.
    assert _merge_allowed_ranges(_ranges((2.0, 3.0), (3.0, 4.0))) == [(2.0, 4.0)]
    assert _merge_allowed_ranges(_ranges((1.0, 2.0))) == [(1.0, 2.0)]


def test_allowed_ranges_skip_fully_contained_segments():
    result = _apply_allowed_ranges(
        [_segment(11.1, 12.25), _segment(4.6, 7.1)],
        _ranges((11.0, 12.3)),
        min_duration_sec=0.5,
    )
    assert [seg["start_sec"] for seg in result.segments] == [4.6]
    assert (result.skipped, result.trimmed) == (1, 0)
    assert result.note() == " (1 allowed skipped)"


def test_allowed_ranges_trim_partial_overlap_and_requalify_the_remainder():
    """A tail silence reaching past the declared window keeps only the excess."""
    # 11.1-12.25 vs allowed 11.0-11.6: 0.65 s remains, still over the 0.5 s floor.
    trimmed = _apply_allowed_ranges([_segment(11.1, 12.25)], _ranges((11.0, 11.6)), min_duration_sec=0.5)
    assert len(trimmed.segments) == 1
    assert trimmed.segments[0]["start_sec"] == pytest.approx(11.6)
    assert trimmed.segments[0]["end_sec"] == pytest.approx(12.25)
    assert trimmed.segments[0]["duration_sec"] == pytest.approx(0.65)
    assert (trimmed.skipped, trimmed.trimmed) == (0, 1)
    assert trimmed.note() == " (1 allowed trimmed)"

    # 11.1-12.25 vs allowed 11.0-12.0: only 0.25 s remains -> under the floor.
    absorbed = _apply_allowed_ranges([_segment(11.1, 12.25)], _ranges((11.0, 12.0)), min_duration_sec=0.5)
    assert absorbed.segments == []
    assert (absorbed.skipped, absorbed.trimmed) == (1, 0)

    # Without a floor the leftover is reported as-is.
    no_floor = _apply_allowed_ranges([_segment(11.1, 12.25)], _ranges((11.0, 12.0)))
    assert len(no_floor.segments) == 1
    assert no_floor.segments[0]["duration_sec"] == pytest.approx(0.25)


def test_allowed_ranges_split_a_segment_around_an_interior_window():
    result = _apply_allowed_ranges([_segment(3.0, 8.0)], _ranges((4.0, 5.0)), min_duration_sec=0.5)
    assert [(seg["start_sec"], seg["end_sec"]) for seg in result.segments] == [(3.0, 4.0), (5.0, 8.0)]
    assert (result.skipped, result.trimmed) == (0, 1)
    assert result.note() == " (1 allowed trimmed)"


@real_ffmpeg
def test_allowed_silence_range_exempts_the_declared_window(black_video):
    """The official escape hatch: declared silence windows do not warn."""
    thresholds = {
        "loudness_target_lufs": -22.5,
        "loudness_tolerance_lu": 1.5,
        "true_peak_max_db": -1.0,
        "hard_fail_black": False,
        "hard_fail_silence": False,
    }

    warned = run_qa(
        str(black_video),
        ExpectedSpec.model_validate(clean_spec_dict(name="silence-warn", thresholds=thresholds)),
        thumbnail_count=0,
        run_asr=False,
    )
    assert _by_id(warned)["silence"].status is QAStatus.WARN

    spec_payload = clean_spec_dict(name="silence-allowed", thresholds=thresholds)
    spec_payload["allowed_silence_ranges"] = [{"start_sec": 0.9, "end_sec": 2.1}]
    allowed = run_qa(
        str(black_video),
        ExpectedSpec.model_validate(spec_payload),
        thumbnail_count=0,
        run_asr=False,
    )
    silence = _by_id(allowed)["silence"]
    assert silence.status is QAStatus.PASS
    assert silence.actual["allowed_skipped"] == 1
    assert silence.actual["segments"] == []
    assert "allowed skipped" in (silence.message or "")
    assert allowed.measurements.silence_segments == []
    # Other checks are untouched by the exemption.
    assert _by_id(allowed)["black_frames"].status is QAStatus.WARN


@real_ffmpeg
def test_allowed_silence_range_only_absorbs_its_own_window(black_video):
    """A window that covers part of the silence leaves the excess reported."""
    spec_payload = clean_spec_dict(
        name="silence-partial",
        thresholds={
            "loudness_target_lufs": -22.5,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
            "hard_fail_black": False,
            "hard_fail_silence": False,
        },
    )
    spec_payload["allowed_silence_ranges"] = [{"start_sec": 0.9, "end_sec": 1.3}]
    run = run_qa(
        str(black_video),
        ExpectedSpec.model_validate(spec_payload),
        thumbnail_count=0,
        run_asr=False,
    )
    silence = _by_id(run)["silence"]
    assert silence.status is QAStatus.WARN
    assert silence.actual["allowed_trimmed"] == 1
    assert len(silence.actual["segments"]) == 1
    assert silence.actual["segments"][0]["start_sec"] == pytest.approx(1.3, abs=0.05)
    assert "allowed trimmed" in (silence.message or "")
