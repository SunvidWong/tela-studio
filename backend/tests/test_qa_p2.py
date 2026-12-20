"""Remaining review P2 / N4-N9 regression tests (timeouts, manifest SRT, empty subtitle, cut count, ASR duplicates, UTF-8, streams, duration, relative paths, containers, VLM strict mode)."""

from __future__ import annotations

import json
import shutil
import sys

import pytest
from test_qa_support import (
    clean_spec_dict,
    make_video,
    real_ffmpeg,
    run_ffmpeg,
    write_json,
    write_srt,
)

from app.qa import config, ffmpeg
from app.qa import technical as technical_mod
from app.qa import vlm as vlm_mod
from app.qa.asr import align_dialogue
from app.qa.cli import build_parser, main
from app.qa.cuts import CutDetectionResult
from app.qa.models import DialogueLine, ExpectedSpec, QAError, QAStatus, Thresholds
from app.qa.pipeline import run_qa
from app.qa.spec import load_spec
from app.qa.technical import TechnicalMeasurements, _evaluate_container


def _by_id(run):
    return {check.id: check for check in run.checks}


def _fake_media(
    *,
    duration: float | None = 1.0,
    fps: float = 24.0,
    nb_frames: int = 24,
    video_duration: float | None = None,
    with_audio: bool = False,
) -> ffmpeg.MediaInfo:
    return ffmpeg.MediaInfo(
        path="fake.mp4",
        ok=True,
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
        container_names=("mov", "mp4", "m4a", "3gp", "3g2", "mj2"),
        duration_sec=duration,
        video=ffmpeg.MediaStreamInfo(
            index=0,
            codec_type="video",
            codec_name="h264",
            width=320,
            height=180,
            fps=fps,
            duration_sec=video_duration,
            nb_frames=nb_frames,
        ),
        audio=(
            ffmpeg.MediaStreamInfo(
                index=1,
                codec_type="audio",
                codec_name="aac",
                sample_rate=48000,
                channels=1,
            )
            if with_audio
            else None
        ),
    )


class FakeTooling(ffmpeg.Tooling):
    def __init__(self, handler, *, timeout_sec: float = 7.0):
        self.ffmpeg = "fake-ffmpeg"
        self.ffprobe = "fake-ffprobe"
        self.timeout_sec = timeout_sec
        self._filters_cache = {}
        self._handler = handler
        self.timeouts: list[float | None] = []

    def run(self, argv, *, timeout=None):
        self.timeouts.append(timeout)
        return self._handler(list(argv), timeout)


def _result(argv, *, ok=False, stdout="", stderr="", stdout_bytes=b"", timed_out=False, returncode=1):
    return ffmpeg.ToolResult(
        ok=ok,
        command=tuple(argv),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        stdout_bytes=stdout_bytes,
        timed_out=timed_out,
        error="command timed out after 5s" if timed_out else (None if ok else f"exit code {returncode}"),
    )


@pytest.fixture(scope="module")
def silent_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_p2_silent")
    return make_video(tmp / "silent.mp4", source="testsrc2", duration=2.0, freq=None, loudnorm=False)


@pytest.fixture(scope="module")
def clean_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_p2_clean")
    return make_video(tmp / "clean.mp4", source="testsrc2", duration=2.0, freq=440, loudnorm=True)


@pytest.fixture(scope="module")
def two_audio_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_p2_two_audio")
    output = tmp / "two_audio.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-filter_complex",
            "[2:a]pan=stereo|c0=c0|c1=c0[a2]",
            "-map",
            "0:v",
            "-map",
            "1:a",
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
# N4 timeouts
# ---------------------------------------------------------------------------


def test_detection_commands_use_tooling_timeout_and_override():
    def handler(argv, _timeout):
        if "-filters" in argv:
            return _result(
                argv,
                ok=True,
                returncode=0,
                stdout=" blackdetect freezedetect silencedetect scdet ebur128 loudnorm libvmaf psnr\n",
            )
        if "-select_streams" in argv:
            return _result(argv, timed_out=True, returncode=None, stdout="0.0\n0.041667\n")
        return _result(argv, timed_out=True, returncode=None, stderr="partial output\n")

    tooling = FakeTooling(handler, timeout_sec=7.0)
    ffmpeg.detect_black(tooling, "v.mp4", min_duration_sec=0.5, pixel_threshold=0.1)
    ffmpeg.detect_freeze(tooling, "v.mp4", min_duration_sec=0.5, noise=0.003)
    ffmpeg.detect_cuts_scdet(tooling, "v.mp4", threshold=10.0)
    ffmpeg.detect_silence(tooling, "v.mp4", noise_db=-40.0, min_duration_sec=0.5, duration_sec=2.0)
    ffmpeg.measure_loudness(tooling, "v.mp4")
    ffmpeg.frame_times(tooling, "v.mp4")
    ffmpeg.segment_similarity_metrics(
        tooling,
        "cur.mp4",
        "ref.mp4",
        [{"index": 0, "start_sec": 0.0, "end_sec": 1.0}],
    )
    ffmpeg.detect_black(tooling, "v.mp4", min_duration_sec=0.5, pixel_threshold=0.1, timeout=3.5)
    assert tooling.timeouts
    assert 7.0 in tooling.timeouts
    assert 3.5 in tooling.timeouts
    # VMAF/PSNR keep a 180 s floor unless an explicit timeout is passed.
    assert 180.0 in tooling.timeouts
    assert all(value in (7.0, 3.5, 180.0) for value in tooling.timeouts)


def test_cli_timeout_option_parsing_validation_and_wiring(clean_video, tmp_path, monkeypatch, capsys):
    parser = build_parser()
    parsed = parser.parse_args(["v.mp4", "--timeout", "42"])
    assert parsed.timeout == 42.0

    rc_bad = main(["v.mp4", "--timeout", "0"])
    captured = capsys.readouterr()
    assert rc_bad == 2
    assert "--timeout" in captured.err

    created: dict = {}
    original = ffmpeg.Tooling

    class RecordingTooling(original):
        def __init__(self, *args, **kwargs):
            created["timeout_sec"] = kwargs.get("timeout_sec")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("app.qa.cli.Tooling", RecordingTooling)
    spec_path = write_json(tmp_path / "spec.json", clean_spec_dict())
    rc = main(
        [
            str(clean_video),
            "--expected",
            str(spec_path),
            "--timeout",
            "42",
            "--out-dir",
            str(tmp_path / "timeout_out"),
            "--thumbnails",
            "0",
            "--skip-asr",
            "--json",
        ]
    )
    json.loads(capsys.readouterr().out)
    assert rc == 0
    assert created["timeout_sec"] == 42.0


def test_probe_commands_receive_selected_stream_indexes():
    seen: list[list[str]] = []

    def handler(argv, _timeout):
        seen.append(list(argv))
        if "-filters" in argv:
            return _result(
                argv,
                ok=True,
                returncode=0,
                stdout=" blackdetect freezedetect silencedetect scdet ebur128 loudnorm libvmaf psnr\n",
            )
        return _result(argv, timed_out=True, returncode=None)

    tooling = FakeTooling(handler, timeout_sec=7.0)
    ffmpeg.frame_times(tooling, "v.mp4", stream_index=7)
    ffmpeg.detect_black(
        tooling, "v.mp4", min_duration_sec=0.5, pixel_threshold=0.1, video_stream_index=2
    )
    ffmpeg.measure_loudness(tooling, "v.mp4", audio_stream_index=3)
    ffmpeg.detect_silence(
        tooling,
        "v.mp4",
        noise_db=-40.0,
        min_duration_sec=0.5,
        duration_sec=2.0,
        audio_stream_index=4,
    )
    assert any(
        "-select_streams" in argv
        and argv[argv.index("-select_streams") + 1] == "7"
        for argv in seen
    )
    assert any("-map" in argv and "0:2" in argv for argv in seen)
    assert any("-map" in argv and "0:3" in argv for argv in seen)
    assert any("-map" in argv and "0:4" in argv for argv in seen)


# ---------------------------------------------------------------------------
# N5 manifest SRT missing / corrupt
# ---------------------------------------------------------------------------


def _manifest_package(tmp_path, video, *, srt_relative=None, srt_path=None, burned_in=False):
    pkg = tmp_path / "package"
    (pkg / "media").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(video, pkg / "media" / "EP01_full_subs.mp4")
    deliverables = {
        "full_subs": {
            "path": str(tmp_path / "old_machine" / "EP01_full_subs.mp4"),
            "relative": "media/EP01_full_subs.mp4",
        }
    }
    if srt_relative is not None or srt_path is not None:
        deliverables["srt"] = {
            "path": str(srt_path) if srt_path else str(tmp_path / "old_machine" / "EP01.srt"),
            "relative": srt_relative or "EP01.srt",
        }
    manifest = {
        "delivery_id": "dlv_pkg",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 2.0,
            "expected_frames": 48,
            "has_audio": False,
            "burned_in": burned_in,
        },
        "deliverables": deliverables,
        "cut": {"id": "cut1"},
    }
    manifest_path = write_json(pkg / "delivery_manifest.json", manifest)
    return pkg, manifest_path


@real_ffmpeg
def test_manifest_missing_or_corrupt_srt_is_not_skipped(silent_video, tmp_path):
    _pkg, manifest_path = _manifest_package(tmp_path / "missing", silent_video, srt_relative="missing.srt")
    loaded_missing = load_spec(manifest_path)
    assert any("declared sidecar SRT missing" in note for note in loaded_missing.notes)
    run_missing = run_qa(str(silent_video), loaded_missing.spec, thumbnail_count=0, run_asr=False)
    check_missing = _by_id(run_missing)["subtitle_timing"]
    assert check_missing.status is QAStatus.FAIL
    assert check_missing.hard_fail is True
    assert "expected subtitle source unavailable" in check_missing.message
    assert "not found" in check_missing.message
    assert run_missing.events["subtitles"]["expected_source"] == "file"

    pkg_bad, manifest_bad_path = _manifest_package(tmp_path / "corrupt", silent_video, srt_relative="bad.srt")
    (pkg_bad / "bad.srt").write_text("this is not a valid srt file", encoding="utf8")
    loaded_bad = load_spec(manifest_bad_path)
    assert any("could not parse sidecar subtitles" in note for note in loaded_bad.notes)
    run_bad = run_qa(str(silent_video), loaded_bad.spec, thumbnail_count=0, run_asr=False)
    check_bad = _by_id(run_bad)["subtitle_timing"]
    assert check_bad.status is QAStatus.FAIL
    assert check_bad.hard_fail is True
    assert "could not parse" in check_bad.message

    _pkg_burned, manifest_burned = _manifest_package(
        tmp_path / "burned", silent_video, srt_relative="missing.srt", burned_in=True
    )
    loaded_burned = load_spec(manifest_burned)
    run_burned = run_qa(str(silent_video), loaded_burned.spec, thumbnail_count=0, run_asr=False)
    check_burned = _by_id(run_burned)["subtitle_timing"]
    assert check_burned.status is QAStatus.WARN
    assert check_burned.hard_fail is False
    assert "burned-in" in check_burned.message
    assert "not found" in check_burned.message


# ---------------------------------------------------------------------------
# N6 empty expected / forced subtitle files
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_empty_expected_and_forced_empty_subtitle_sources_fail(silent_video, tmp_path):
    empty = tmp_path / "empty.srt"
    empty.write_text("", encoding="utf8")
    good = write_srt(tmp_path / "good.srt", [(0.5, 1.5, "Hello")])

    empty_expected = _silent_spec(
        subtitles_file=str(empty),
        observed_subtitles_file=str(good),
        subtitles_mode="sidecar",
    )
    run = run_qa(str(silent_video), empty_expected, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.FAIL
    assert check.hard_fail is True
    assert "expected subtitle file is empty" in check.message
    assert run.events["subtitles"]["expected_source"] == "file"

    forced_empty = _silent_spec(observed_subtitles_file=str(empty), subtitles_mode="sidecar")
    run_forced = run_qa(str(silent_video), forced_empty, thumbnail_count=0, run_asr=False)
    check_forced = _by_id(run_forced)["subtitle_timing"]
    assert check_forced.status is QAStatus.FAIL
    assert check_forced.hard_fail is True
    assert "sidecar subtitle source is empty" in check_forced.message
    assert run_forced.events["subtitles"]["source"] == "sidecar"


# ---------------------------------------------------------------------------
# N7 cut detection failure -> cut_count None
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_cut_detection_failure_records_cut_count_none(clean_video, tmp_path, monkeypatch):
    spec = ExpectedSpec.model_validate(
        clean_spec_dict(
            shots=[{"id": "s1", "start_sec": 0.0, "end_sec": 2.0, "transition": "cut"}]
        )
    )
    failure = CutDetectionResult(
        detector="scdet",
        error="failed: scdet failed: command timed out after 120s (discarded 1 partial result(s))",
        error_kind="failed",
    )
    monkeypatch.setattr("app.qa.structure.detect_cuts", lambda *args, **kwargs: failure)
    baseline_path = tmp_path / "cut_none_baseline.json"
    run_saved = run_qa(
        str(clean_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        save_baseline_path=str(baseline_path),
    )
    assert _by_id(run_saved)["scene_cuts"].status is QAStatus.FAIL
    saved = json.loads(baseline_path.read_text(encoding="utf8"))
    assert saved["metrics"]["cut_count"] is None
    assert run_saved.summary["hard_failure_count"] >= 1

    compared = run_qa(
        str(clean_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
    )
    checks = _by_id(compared)
    assert checks["baseline_cut_count"].status is QAStatus.SKIP
    assert compared.baseline["metrics"]["current"]["cut_count"] is None
    assert compared.baseline["metrics"]["baseline"]["cut_count"] is None


# ---------------------------------------------------------------------------
# N8 duplicate ASR dialogue lines
# ---------------------------------------------------------------------------


def test_asr_duplicate_lines_match_nearest_unused_segments():
    lines = [
        DialogueLine(id="a", start_sec=1.0, end_sec=1.5, text="Hello"),
        DialogueLine(id="b", start_sec=5.0, end_sec=5.5, text="Hello"),
    ]
    segments = [
        {"start_sec": 5.0, "end_sec": 5.5, "text": "Hello"},
        {"start_sec": 1.0, "end_sec": 1.5, "text": "Hello"},
    ]
    rows = align_dialogue(lines, segments, Thresholds())
    assert [row["status"] for row in rows] == ["pass", "pass"]
    assert rows[0]["actual_start_sec"] == 1.0
    assert rows[0]["offset_sec"] == 0.0
    assert rows[1]["actual_start_sec"] == 5.0
    assert rows[1]["offset_sec"] == 0.0

    three_lines = [*lines, DialogueLine(id="c", start_sec=9.0, end_sec=9.5, text="Hello")]
    rows_extra = align_dialogue(three_lines, segments, Thresholds())
    assert rows_extra[2]["status"] == "warn"
    assert "no unused transcription segment" in rows_extra[2]["message"]


# ---------------------------------------------------------------------------
# N9 non-UTF-8 spec
# ---------------------------------------------------------------------------


def test_non_utf8_spec_raises_qa_error_and_cli_exit2(tmp_path, capsys):
    bad_spec = tmp_path / "bad_encoding.json"
    bad_spec.write_bytes(b"\xff\xfe{\"schema_version\": 1}")
    with pytest.raises(QAError, match="cannot read expected spec"):
        load_spec(bad_spec)
    rc = main(["--expected", str(bad_spec)])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err.startswith("error:")
    assert "cannot read expected spec" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


# ---------------------------------------------------------------------------
# P2 fixed media streams
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_multi_audio_uses_probe_selected_first_stream(two_audio_video):
    tooling = ffmpeg.Tooling()
    media = ffmpeg.probe_media(tooling, str(two_audio_video))
    assert media.audio is not None
    assert media.audio.index == 1
    assert media.audio.channels == 1
    loudness, error = ffmpeg.measure_loudness(
        tooling, str(two_audio_video), audio_stream_index=media.audio.index
    )
    assert error is None
    assert loudness is not None
    assert loudness["integrated_lufs"] is not None
    assert loudness["integrated_lufs"] <= -60.0
    silences, error = ffmpeg.detect_silence(
        tooling,
        str(two_audio_video),
        noise_db=-40.0,
        min_duration_sec=0.5,
        duration_sec=2.0,
        audio_stream_index=media.audio.index,
    )
    assert error is None
    assert sum(segment["duration_sec"] for segment in silences) >= 1.8
    jpeg = ffmpeg.extract_jpeg(
        tooling, str(two_audio_video), 0.5, stream_index=media.video.index
    )
    assert jpeg

    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 2.0,
            "video": {
                "width": 320,
                "height": 180,
                "fps": 24,
                "frame_count": 48,
                "has_audio": True,
                "audio_channels": 1,
                "audio_sample_rate": 48000,
            },
            "thresholds": {
                "loudness_target_lufs": -70.0,
                "loudness_tolerance_lu": 3.0,
                "true_peak_max_db": -1.0,
            },
        }
    )
    run = run_qa(
        str(two_audio_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        enable_thumbnails=False,
    )
    checks = _by_id(run)
    assert checks["audio_stream"].status is QAStatus.PASS
    assert checks["loudness_lufs"].status is QAStatus.PASS
    assert checks["loudness_lufs"].actual["integrated_lufs"] <= -60.0
    assert checks["silence"].status is QAStatus.WARN


# ---------------------------------------------------------------------------
# P2 invalid duration / fallback / no decodable frames
# ---------------------------------------------------------------------------


def test_measurements_duration_fallbacks_zero_single_frame_nonzero_pts():
    media = _fake_media(duration=0.0, fps=24.0)
    regular = TechnicalMeasurements(
        media=media, frame_times=[index / 24.0 for index in range(24)]
    )
    assert regular.duration_sec == pytest.approx(1.0)
    nonzero_start = TechnicalMeasurements(
        media=media, frame_times=[5.0 + index / 24.0 for index in range(24)]
    )
    assert nonzero_start.duration_sec == pytest.approx(1.0)
    single_frame = TechnicalMeasurements(media=media, frame_times=[10.0])
    assert single_frame.duration_sec == pytest.approx(1.0 / 24.0)
    no_data = TechnicalMeasurements(media=_fake_media(duration=0.0), frame_times=[])
    assert no_data.duration_sec is None


def test_probe_media_ignores_zero_duration_and_uses_positive_stream_duration(tmp_path):
    def handler(argv, _timeout):
        payload = {
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 320,
                    "height": 180,
                    "avg_frame_rate": "24/1",
                    "duration": "0.000000",
                    "nb_frames": "48",
                },
                {
                    "index": 1,
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "sample_rate": "48000",
                    "channels": 1,
                    "duration": "1.500000",
                },
            ],
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "0.000000"},
        }
        return _result(argv, ok=True, returncode=0, stdout=json.dumps(payload))

    media = ffmpeg.probe_media(FakeTooling(handler), str(tmp_path / "fake.mp4"))
    assert media.ok is True
    assert media.duration_sec == pytest.approx(1.5)
    assert media.video is not None and media.video.duration_sec is None


def test_technical_zero_duration_falls_back_to_frames_and_single_frame_nonzero_pts(monkeypatch):
    frames = [5.0 + index / 24.0 for index in range(24)]
    monkeypatch.setattr(ffmpeg, "frame_times", lambda *args, **kwargs: (frames, None))
    monkeypatch.setattr(ffmpeg, "detect_black", lambda *args, **kwargs: ([], None))
    monkeypatch.setattr(ffmpeg, "detect_freeze", lambda *args, **kwargs: ([], None))
    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 1.0,
            "video": {
                "width": 320,
                "height": 180,
                "fps": 24,
                "frame_count": 24,
                "has_audio": False,
            },
        }
    )
    checks, measurements = technical_mod.run_technical(
        spec,
        Thresholds(),
        tooling=ffmpeg.Tooling(ffmpeg=sys.executable, ffprobe=sys.executable),
        media=_fake_media(duration=0.0, fps=24.0, nb_frames=24),
        video_path="fake.mp4",
    )
    by_id = {check.id: check for check in checks}
    assert measurements.duration_sec == pytest.approx(1.0)
    assert by_id["duration"].status is QAStatus.PASS
    assert by_id["duration"].actual["duration_sec"] == pytest.approx(1.0)
    assert by_id["frame_count"].status is QAStatus.PASS
    assert by_id["frame_timing"].status is QAStatus.PASS

    monkeypatch.setattr(ffmpeg, "frame_times", lambda *args, **kwargs: ([10.0], None))
    single_spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 1.0 / 24.0,
            "video": {
                "width": 320,
                "height": 180,
                "fps": 24,
                "frame_count": 1,
                "has_audio": False,
            },
        }
    )
    checks_single, measurements_single = technical_mod.run_technical(
        single_spec,
        Thresholds(),
        tooling=ffmpeg.Tooling(ffmpeg=sys.executable, ffprobe=sys.executable),
        media=_fake_media(duration=0.0, fps=24.0, nb_frames=1),
        video_path="fake.mp4",
    )
    by_id_single = {check.id: check for check in checks_single}
    assert measurements_single.duration_sec == pytest.approx(1.0 / 24.0)
    assert by_id_single["duration"].status is QAStatus.PASS
    assert by_id_single["duration"].actual["duration_sec"] == pytest.approx(1.0 / 24.0, abs=1e-6)
    assert by_id_single["frame_count"].status is QAStatus.PASS
    assert by_id_single["frame_timing"].status is QAStatus.SKIP


def test_technical_no_decodable_frames_and_invalid_duration_fail(monkeypatch):
    monkeypatch.setattr(ffmpeg, "frame_times", lambda *args, **kwargs: ([], None))
    monkeypatch.setattr(ffmpeg, "count_video_frames", lambda *args, **kwargs: (0, None))
    monkeypatch.setattr(ffmpeg, "detect_black", lambda *args, **kwargs: ([], None))
    monkeypatch.setattr(ffmpeg, "detect_freeze", lambda *args, **kwargs: ([], None))
    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "video": {"width": 320, "height": 180, "fps": 24, "has_audio": False},
        }
    )
    checks, measurements = technical_mod.run_technical(
        spec,
        Thresholds(),
        tooling=ffmpeg.Tooling(ffmpeg=sys.executable, ffprobe=sys.executable),
        media=_fake_media(duration=0.0, fps=24.0, nb_frames=24),
        video_path="fake.mp4",
    )
    by_id = {check.id: check for check in checks}
    assert measurements.duration_sec is None
    assert measurements.frame_count is None
    assert by_id["duration"].status is QAStatus.FAIL
    assert by_id["duration"].hard_fail is True
    assert "invalid or unavailable media duration" in by_id["duration"].message
    assert by_id["frame_count"].status is QAStatus.FAIL
    assert by_id["frame_count"].hard_fail is True
    assert "no decodable video frames" in by_id["frame_count"].message
    assert by_id["frame_timing"].status is QAStatus.FAIL
    assert by_id["frame_timing"].hard_fail is True


# ---------------------------------------------------------------------------
# P2 delivery package relative paths
# ---------------------------------------------------------------------------


def test_delivery_manifest_prefers_relative_paths_when_bundle_moved(tmp_path):
    old_dir = tmp_path / "old_machine"
    old_dir.mkdir()
    old_video = old_dir / "EP01_full_subs.mp4"
    old_video.write_bytes(b"old-video")
    old_srt = old_dir / "EP01.srt"
    old_srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nOld stale subtitle\n", encoding="utf8")

    new_pkg = tmp_path / "moved_package"
    (new_pkg / "media").mkdir(parents=True)
    new_video = new_pkg / "media" / "EP01_full_subs.mp4"
    new_video.write_bytes(b"new-video")
    new_srt = new_pkg / "EP01.srt"
    new_srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nNew bundle subtitle\n", encoding="utf8")
    manifest = {
        "delivery_id": "dlv_moved",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 2.0,
            "expected_frames": 48,
            "has_audio": False,
            "burned_in": False,
        },
        "deliverables": {
            "full_subs": {"path": str(old_video), "relative": "media/EP01_full_subs.mp4"},
            "srt": {"path": str(old_srt), "relative": "EP01.srt"},
        },
        "cut": {"id": "cut1"},
    }
    manifest_path = write_json(new_pkg / "delivery_manifest.json", manifest)
    loaded = load_spec(manifest_path)
    assert loaded.suggested_video_path == str(new_video.resolve())
    assert loaded.spec.subtitles_file == str(new_srt.resolve())
    assert loaded.spec.subtitles == []
    assert "New bundle subtitle" in new_srt.read_text(encoding="utf8")

    unsafe = dict(manifest)
    unsafe["deliverables"] = {
        "full_subs": {"path": str(old_video), "relative": "../outside.mp4"},
        "srt": {"path": str(old_srt), "relative": "../outside.srt"},
    }
    unsafe_path = write_json(new_pkg / "unsafe_manifest.json", unsafe)
    loaded_unsafe = load_spec(unsafe_path)
    assert loaded_unsafe.suggested_video_path == str(old_video)
    assert any("rejected relative path escaping delivery package" in note for note in loaded_unsafe.notes)


# ---------------------------------------------------------------------------
# P2 container family vs exact format
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_container_mov_is_not_accepted_as_mp4(clean_video, tmp_path):
    mov_path = tmp_path / "quicktime.mov"
    run_ffmpeg(
        ["-hide_banner", "-loglevel", "error", "-y", "-i", str(clean_video), "-c", "copy", str(mov_path)]
    )
    tooling = ffmpeg.Tooling()
    mp4_media = ffmpeg.probe_media(tooling, str(clean_video))
    mov_media = ffmpeg.probe_media(tooling, str(mov_path))
    assert mp4_media.major_brand == "isom"
    assert (mov_media.major_brand or "").strip() == "qt"
    assert _evaluate_container("mp4", mp4_media)["status"] is QAStatus.PASS
    assert _evaluate_container("mp4", mp4_media)["match_level"] == "exact"
    mov_as_mp4 = _evaluate_container("mp4", mov_media)
    assert mov_as_mp4["status"] is QAStatus.FAIL
    assert "QuickTime MOV" in mov_as_mp4["message"]
    assert _evaluate_container("mov", mov_media)["status"] is QAStatus.PASS


def test_container_matroska_webm_classification_and_family_only_fallback():
    webm_media = ffmpeg.MediaInfo(
        path="a.webm",
        ok=True,
        format_name="matroska,webm",
        container_names=("matroska", "webm"),
        ebml_doc_type="webm",
    )
    assert _evaluate_container("webm", webm_media)["status"] is QAStatus.PASS
    mkv_as_webm = _evaluate_container("mkv", webm_media)
    assert mkv_as_webm["status"] is QAStatus.FAIL
    assert "EBML DocType webm" in mkv_as_webm["message"]

    mkv_media = ffmpeg.MediaInfo(
        path="a.mkv",
        ok=True,
        format_name="matroska,webm",
        container_names=("matroska", "webm"),
        ebml_doc_type="matroska",
    )
    assert _evaluate_container("mkv", mkv_media)["status"] is QAStatus.PASS
    assert _evaluate_container("webm", mkv_media)["status"] is QAStatus.FAIL

    unknown_doc = ffmpeg.MediaInfo(
        path="a.mkv",
        ok=True,
        format_name="matroska,webm",
        container_names=("matroska", "webm"),
    )
    family_only = _evaluate_container("webm", unknown_doc)
    assert family_only["status"] is QAStatus.WARN
    assert family_only["match_level"] == "family_only"
    assert "family only" in family_only["message"]


# ---------------------------------------------------------------------------
# P2 VLM shadow WARN vs --fail-on-warn
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_vlm_shadow_warn_affects_exit_only_with_fail_on_warn(clean_video, tmp_path, monkeypatch, capsys):
    class LowScoreVlmReviewer:
        def review(self, video_path, segments, tooling):
            return {
                "requested": True,
                "status": "ok",
                "model": "fake-low-vlm",
                "segments": [
                    {
                        "index": segment["index"],
                        "start_sec": segment["start_sec"],
                        "end_sec": segment["end_sec"],
                        "scores": {item_id: 2.0 for item_id, _desc in config.VLM_RUBRIC},
                        "notes": "low score",
                    }
                    for segment in segments
                ],
            }

    monkeypatch.setattr(vlm_mod, "OpenAICompatibleVlmReviewer", lambda *args, **kwargs: LowScoreVlmReviewer())
    spec_path = write_json(tmp_path / "clean_spec.json", clean_spec_dict())
    base_args = [
        str(clean_video),
        "--expected",
        str(spec_path),
        "--vlm-review",
        "--json",
        "--out-dir",
        str(tmp_path / "vlm_default"),
        "--thumbnails",
        "0",
        "--skip-asr",
    ]
    rc_default = main(base_args)
    report_default = json.loads(capsys.readouterr().out)
    checks_default = {check["id"]: check for check in report_default["checks"]}
    assert rc_default == 0
    assert report_default["status"] == "warn"
    assert checks_default["vlm_review"]["status"] == "warn"
    assert checks_default["vlm_review"]["hard_fail"] is False

    rc_strict = main([*base_args, "--fail-on-warn"])
    report_strict = json.loads(capsys.readouterr().out)
    assert rc_strict == 1
    strict_checks = {check["id"]: check for check in report_strict["checks"]}
    assert strict_checks["vlm_review"]["status"] == "warn"
    assert strict_checks["vlm_review"]["hard_fail"] is False
    assert report_strict["status"] == "warn"
