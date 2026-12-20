"""P1 review regression tests for PR #51 (cut frames, subtitles, baseline, partial failures)."""

from __future__ import annotations

import json
import shutil
import sys

import pytest
from test_qa_support import (
    cut_spec_dict,
    make_cut_sequence,
    make_embedded_subtitle_video,
    real_ffmpeg,
    run_ffmpeg,
    write_json,
    write_srt,
)

from app.qa import cuts as cuts_mod
from app.qa import ffmpeg
from app.qa import structure as structure_mod
from app.qa import technical as technical_mod
from app.qa.cuts import CutDetectionResult
from app.qa.models import ExpectedSpec, QAStatus, Thresholds
from app.qa.pipeline import run_qa
from app.qa.spec import load_spec
from app.qa.structure import _reconcile_audio_sync, _reconcile_cuts


def _by_id(run):
    return {check.id: check for check in run.checks}


def _media(fps: float = 24.0, duration: float = 10.0, *, with_audio: bool = False) -> ffmpeg.MediaInfo:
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
            nb_frames=round(duration * fps),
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


def _spec_cut_at(expected_sec: float, fps: float) -> ExpectedSpec:
    return ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": expected_sec + 2.0,
            "video": {"fps": fps},
            "shots": [
                {"id": "s1", "start_sec": 0.0, "end_sec": expected_sec, "transition": "cut"},
                {"id": "s2", "start_sec": expected_sec, "end_sec": expected_sec + 2.0, "transition": "cut"},
            ],
        }
    )


FIGURES = [24.0, 25.0, 30000.0 / 1001.0]


@pytest.mark.parametrize("fps", FIGURES)
@pytest.mark.parametrize("frame_offset", [-2, -1, 1, 2])
def test_cut_frame_tolerance_exact_one_frame_passes_two_fails(fps, frame_offset, monkeypatch):
    base_frame = 96
    expected_sec = base_frame / fps
    detected_frame = base_frame + frame_offset
    detected_sec = round(detected_frame / fps, 6)
    rounded_frame = round(detected_sec * fps)
    assert rounded_frame == detected_frame
    detection = CutDetectionResult(
        cuts=[{"time_sec": detected_sec, "frame": rounded_frame, "score": 20.0, "source": "fake"}],
        detector="fake",
    )
    monkeypatch.setattr(structure_mod, "detect_cuts", lambda *args, **kwargs: detection)
    checks, events, _detected = _reconcile_cuts(
        _spec_cut_at(expected_sec, fps),
        Thresholds(),
        tooling=None,
        media=_media(fps=fps),
        video_path="fake.mp4",
        cut_detector_mode="auto",
    )
    checks_by_id = {check.id: check for check in checks}
    row = events["rows"][0]
    assert row["tolerance_mode"] == "frames"
    if abs(frame_offset) == 1:
        assert checks_by_id["scene_cuts"].status is QAStatus.PASS, row
        assert row["status"] == "pass"
        assert row["offset_frames"] == frame_offset
        assert row["tolerance_frames"] == 1.0
    else:
        assert checks_by_id["scene_cuts"].status is QAStatus.FAIL
        assert checks_by_id["scene_cuts"].hard_fail is True
        assert row["status"] == "fail"
        assert checks_by_id["scene_cuts"].details["missing"] == 1
        assert checks_by_id["scene_cuts"].details["extra"] == 1


def test_cut_explicit_seconds_tolerance_uses_time_not_frames(monkeypatch):
    fps = 24.0
    expected_sec = 1.0
    detected_sec = round(25 / fps, 6)  # 1.041667, one frame later, scdet rounded text
    detection = CutDetectionResult(
        cuts=[{"time_sec": detected_sec, "frame": 25, "score": 20.0, "source": "fake"}],
        detector="fake",
    )
    monkeypatch.setattr(structure_mod, "detect_cuts", lambda *args, **kwargs: detection)
    spec = _spec_cut_at(expected_sec, fps)
    checks, events, _detected = _reconcile_cuts(
        spec,
        Thresholds(cut_tolerance_sec=0.05, cut_tolerance_frames=1.0),
        tooling=None,
        media=_media(fps=fps),
        video_path="fake.mp4",
        cut_detector_mode="auto",
    )
    assert {check.id: check for check in checks}["scene_cuts"].status is QAStatus.PASS
    assert events["rows"][0]["tolerance_mode"] == "seconds"
    assert events["rows"][0]["tolerance_sec"] == 0.05

    tight_spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 3.0,
            "video": {"fps": fps},
            "cuts": [{"id": "tight", "time_sec": expected_sec, "transition": "cut", "tolerance_sec": 0.04}],
        }
    )
    checks_tight, events_tight, _detected = _reconcile_cuts(
        tight_spec,
        Thresholds(cut_tolerance_frames=1.0),
        tooling=None,
        media=_media(fps=fps),
        video_path="fake.mp4",
        cut_detector_mode="auto",
    )
    assert {check.id: check for check in checks_tight}["scene_cuts"].status is QAStatus.FAIL
    assert events_tight["rows"][0]["tolerance_mode"] == "seconds"
    assert events_tight["rows"][0]["status"] == "fail"


@pytest.fixture(scope="module")
def red_white_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_redwhite")
    output = tmp / "redwhite.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:size=320x180:rate=24:duration=1",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:size=320x180:rate=24:duration=1",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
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
        "shots": [
            {"id": "red", "start_sec": 0.0, "end_sec": 1.0, "transition": "cut"},
            {"id": "white", "start_sec": 1.0, "end_sec": 2.0, "transition": "cut"},
        ],
    }
    payload.update(overrides)
    return ExpectedSpec.model_validate(payload)


@real_ffmpeg
def test_scdet_one_frame_boundary_passes_real_ffmpeg(red_white_video):
    tooling = ffmpeg.Tooling()
    if not ffmpeg.supports_filter(tooling, "scdet"):
        pytest.skip("ffmpeg scdet filter unavailable")
    spec = _silent_spec()
    run = run_qa(str(red_white_video), spec, thumbnail_count=0, run_asr=False, cut_detector="scdet")
    checks = _by_id(run)
    assert checks["scene_cuts"].status is QAStatus.PASS, checks["scene_cuts"].message
    assert checks["scene_cuts"].hard_fail is False
    row = run.events["cuts"]["rows"][0]
    assert row["status"] == "pass"
    assert row["tolerance_mode"] == "frames"
    assert row["detected_frame"] is not None
    assert abs(row["detected_frame"] - 24) <= 1


# ---------------------------------------------------------------------------
# P1.2 forced subtitle sources
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def embedded_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_robust_embedded")
    srt = write_srt(tmp / "embedded.srt", [(0.5, 1.5, "Hello world")])
    return make_embedded_subtitle_video(tmp, srt, duration=3.0)


def _embedded_video_spec(**overrides):
    payload = {
        "schema_version": 1,
        "duration_sec": 3.0,
        "video": {
            "width": 320,
            "height": 180,
            "fps": 24,
            "frame_count": 72,
            "has_audio": True,
        },
        "thresholds": {
            "loudness_target_lufs": -21.6,
            "loudness_tolerance_lu": 2.5,
            "true_peak_max_db": -1.0,
        },
    }
    payload.update(overrides)
    return ExpectedSpec.model_validate(payload)


@real_ffmpeg
def test_forced_embedded_source_ignores_sidecar(embedded_video, tmp_path):
    wrong_sidecar = write_srt(tmp_path / "wrong.srt", [(0.5, 1.5, "Wrong sidecar")])
    spec = _embedded_video_spec(
        subtitles=[{"id": "s1", "start_sec": 0.5, "end_sec": 1.5, "text": "Hello world"}],
        subtitles_mode="embedded",
    )
    run = run_qa(
        str(embedded_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        subtitle_path=str(wrong_sidecar),
    )
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.PASS, check.message
    assert run.events["subtitles"]["source"] == "embedded"
    assert run.events["subtitles"]["rows"][0]["status"] == "pass"
    assert any("ignored" in note for note in run.events["subtitles"]["notes"])


@real_ffmpeg
def test_forced_embedded_without_stream_does_not_use_sidecar(red_white_video, tmp_path):
    good_sidecar = write_srt(tmp_path / "sidecar.srt", [(0.5, 1.5, "Hello world")])
    spec = _silent_spec(
        subtitles=[{"id": "s1", "start_sec": 0.5, "end_sec": 1.5, "text": "Hello world"}],
        subtitles_mode="embedded",
    )
    run = run_qa(
        str(red_white_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        subtitle_path=str(good_sidecar),
    )
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.FAIL
    assert check.hard_fail is True
    assert "no embedded subtitle stream" in check.message
    assert run.events["subtitles"]["source"] == "none"


@real_ffmpeg
def test_forced_sidecar_source_does_not_fall_back_to_embedded(embedded_video, tmp_path):
    spec = _embedded_video_spec(
        subtitles=[{"id": "s1", "start_sec": 0.5, "end_sec": 1.5, "text": "Hello world"}],
        subtitles_mode="sidecar",
    )
    missing = run_qa(str(embedded_video), spec, thumbnail_count=0, run_asr=False)
    missing_check = _by_id(missing)["subtitle_timing"]
    assert missing_check.status is QAStatus.FAIL
    assert missing_check.hard_fail is True
    assert "sidecar" in missing_check.message
    assert missing.events["subtitles"]["source"] == "none"

    good_sidecar = write_srt(tmp_path / "good.srt", [(0.5, 1.5, "Hello world")])
    present = run_qa(
        str(embedded_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        subtitle_path=str(good_sidecar),
    )
    present_check = _by_id(present)["subtitle_timing"]
    assert present_check.status is QAStatus.PASS
    assert present.events["subtitles"]["source"] == "sidecar"
    assert present.events["subtitles"]["comparison_performed"] is True


@real_ffmpeg
def test_sidecar_only_and_expected_file_reconciliation(embedded_video, tmp_path):
    sidecar = write_srt(tmp_path / "observed.srt", [(0.5, 1.5, "Hello world")])
    only_source_spec = _embedded_video_spec(
        observed_subtitles_file=str(sidecar), subtitles_mode="sidecar"
    )
    run_presence = run_qa(str(embedded_video), only_source_spec, thumbnail_count=0, run_asr=False)
    presence_check = _by_id(run_presence)["subtitle_timing"]
    assert presence_check.status is QAStatus.PASS
    assert run_presence.events["subtitles"]["presence_only"] is True
    assert run_presence.events["subtitles"]["comparison_performed"] is False
    assert run_presence.events["subtitles"]["source"] == "sidecar"
    assert len(run_presence.events["subtitles"]["actual"]) == 1
    assert "no expected subtitles" in presence_check.message

    expected_file = write_srt(tmp_path / "expected.srt", [(0.5, 1.5, "Hello world")])
    both_files_spec = _embedded_video_spec(
        subtitles_file=str(expected_file),
        observed_subtitles_file=str(sidecar),
        subtitles_mode="sidecar",
    )
    run_compare = run_qa(str(embedded_video), both_files_spec, thumbnail_count=0, run_asr=False)
    compare_check = _by_id(run_compare)["subtitle_timing"]
    assert compare_check.status is QAStatus.PASS
    assert run_compare.events["subtitles"]["expected_source"] == "file"
    assert run_compare.events["subtitles"]["comparison_performed"] is True
    assert run_compare.events["subtitles"]["rows"][0]["status"] == "pass"


@real_ffmpeg
def test_missing_forced_subtitle_sources_and_modes(red_white_video, tmp_path):
    missing_sidecar = tmp_path / "missing_sidecar.srt"
    missing_expected = tmp_path / "missing_expected.srt"

    sidecar_missing = _silent_spec(
        subtitles=[{"start_sec": 0.5, "end_sec": 1.5, "text": "Hello"}],
        observed_subtitles_file=str(missing_sidecar),
        subtitles_mode="sidecar",
    )
    run = run_qa(str(red_white_video), sidecar_missing, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.FAIL
    assert check.hard_fail is True
    assert "not found" in check.message

    embedded_missing = _silent_spec(
        subtitles=[{"start_sec": 0.5, "end_sec": 1.5, "text": "Hello"}],
        subtitles_mode="embedded",
    )
    run = run_qa(str(red_white_video), embedded_missing, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.FAIL
    assert check.hard_fail is True
    assert "no embedded subtitle stream" in check.message

    burned = _silent_spec(subtitles_file=str(missing_expected), subtitles_mode="burned_in")
    run = run_qa(str(red_white_video), burned, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.WARN
    assert check.hard_fail is False
    assert "burned-in" in check.message
    assert "expected subtitle file not found" in check.message

    none_mode = _silent_spec(
        subtitles=[{"start_sec": 0.5, "end_sec": 1.5, "text": "Hello"}],
        subtitles_mode="none",
    )
    run = run_qa(str(red_white_video), none_mode, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.SKIP
    assert "none" in check.message

    sidecar_no_file = _silent_spec(subtitles_mode="sidecar")
    run = run_qa(str(red_white_video), sidecar_no_file, thumbnail_count=0, run_asr=False)
    assert _by_id(run)["subtitle_timing"].status is QAStatus.FAIL

    embedded_no_file = _silent_spec(subtitles_mode="embedded")
    run = run_qa(str(red_white_video), embedded_no_file, thumbnail_count=0, run_asr=False)
    assert _by_id(run)["subtitle_timing"].status is QAStatus.FAIL

    expected_file_missing = _silent_spec(
        subtitles_file=str(missing_expected), subtitles_mode="auto"
    )
    run = run_qa(str(red_white_video), expected_file_missing, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.FAIL
    assert check.hard_fail is True
    assert "expected subtitle source unavailable" in check.message


@real_ffmpeg
def test_same_expected_and_observed_file_is_not_self_compared(red_white_video, tmp_path):
    srt = write_srt(tmp_path / "same.srt", [(0.5, 1.5, "Hello world")])
    spec = _silent_spec(
        subtitles_file=str(srt),
        observed_subtitles_file=str(srt),
        subtitles_mode="sidecar",
    )
    run = run_qa(str(red_white_video), spec, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.WARN
    assert check.hard_fail is False
    assert "same path" in check.message
    assert run.events["subtitles"]["comparison_performed"] is False
    assert run.events["subtitles"]["presence_only"] is True


@real_ffmpeg
def test_delivery_manifest_srt_is_expected_only_not_actual(red_white_video, tmp_path):
    srt = write_srt(tmp_path / "manifest.srt", [(0.5, 1.5, "Hello world")])
    manifest = {
        "delivery_id": "dlv_same_source",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 2.0,
            "expected_frames": 48,
            "has_audio": False,
            "burned_in": True,
        },
        "deliverables": {
            "full_subs": {"path": str(red_white_video)},
            "srt": {"path": str(srt)},
        },
        "cut": {"id": "cut1"},
    }
    manifest_path = write_json(tmp_path / "manifest.json", manifest)
    loaded = load_spec(manifest_path)
    assert loaded.spec.subtitles_file == str(srt)
    assert loaded.spec.observed_subtitles_file is None
    assert loaded.spec.subtitles == []
    run = run_qa(str(red_white_video), loaded.spec, thumbnail_count=0, run_asr=False)
    check = _by_id(run)["subtitle_timing"]
    assert check.status is QAStatus.WARN
    assert check.hard_fail is False
    assert run.events["subtitles"]["source"] == "none"
    assert run.events["subtitles"]["expected_source"] == "file"
    assert len(run.events["subtitles"]["expected"]) == 1
    assert run.events["subtitles"]["comparison_performed"] is False


# ---------------------------------------------------------------------------
# P1.3 baseline reference integrity
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def cut_video(tmp_path_factory):
    return make_cut_sequence(tmp_path_factory.mktemp("qa_robust_cuts"))


@pytest.fixture(scope="module")
def variant_video(tmp_path_factory):
    return make_cut_sequence(
        tmp_path_factory.mktemp("qa_robust_variant"),
        sources=("testsrc", "mandelbrot", "testsrc2"),
        frequencies=(880.0, 660.0, 440.0),
        name="variant.mp4",
    )


@real_ffmpeg
def test_baseline_same_path_overwrite_is_invalid_not_self_compare(cut_video, variant_video, tmp_path):
    spec = ExpectedSpec.model_validate(cut_spec_dict())
    render = tmp_path / "render.mp4"
    shutil.copyfile(cut_video, render)
    baseline_path = tmp_path / "baseline.json"
    run_qa(
        str(render),
        spec,
        thumbnail_count=0,
        run_asr=False,
        save_baseline_path=str(baseline_path),
    )
    saved = json.loads(baseline_path.read_text(encoding="utf8"))
    old_sha = saved["video"]["sha256"]
    assert old_sha and len(old_sha) == 64

    # CI re-renders in place: same path now contains different pictures.
    shutil.copyfile(variant_video, render)
    compared = run_qa(
        str(render),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
    )
    checks = _by_id(compared)
    for check_id in (
        "baseline_duration",
        "baseline_frame_count",
        "baseline_cut_count",
        "baseline_loudness",
    ):
        assert checks[check_id].status is QAStatus.PASS, checks[check_id].message
    reference_check = checks["baseline_reference"]
    assert reference_check.status is QAStatus.FAIL
    assert reference_check.hard_fail is True
    assert "content changed" in reference_check.message
    assert checks["baseline_segments"].status is QAStatus.SKIP
    assert "skipped" in checks["baseline_segments"].message
    assert compared.baseline["reference_integrity"]["status"] == "invalid"
    assert any(item["metric"] == "reference_integrity" for item in compared.baseline["regressions"])
    assert compared.status == "fail"


@real_ffmpeg
def test_baseline_explicit_reference_checksum_saved_and_verified(cut_video, variant_video, tmp_path):
    spec = ExpectedSpec.model_validate(cut_spec_dict())
    master = tmp_path / "master.mp4"
    shutil.copyfile(cut_video, master)
    baseline_path = tmp_path / "baseline_ref.json"
    run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        reference_path=str(master),
        save_baseline_path=str(baseline_path),
    )
    doc = json.loads(baseline_path.read_text(encoding="utf8"))
    assert doc["reference"]["path"] == str(master.resolve())
    assert len(doc["reference"]["sha256"]) == 64

    same = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
        reference_path=str(master),
    )
    same_checks = _by_id(same)
    assert same_checks["baseline_reference"].status is QAStatus.PASS
    assert same_checks["baseline_segments"].status in (QAStatus.PASS, QAStatus.SKIP)
    assert same_checks["baseline_segments"].status is not QAStatus.FAIL

    shutil.copyfile(variant_video, master)
    tampered = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
        reference_path=str(master),
    )
    tampered_checks = _by_id(tampered)
    assert tampered_checks["baseline_reference"].status is QAStatus.FAIL
    assert tampered_checks["baseline_reference"].hard_fail is True
    assert "content changed" in tampered_checks["baseline_reference"].message
    assert tampered_checks["baseline_segments"].status is QAStatus.SKIP
    assert tampered.baseline["reference_integrity"]["status"] == "invalid"
    assert tampered.status == "fail"


# ---------------------------------------------------------------------------
# P1.4 process failures must not accept partial results
# ---------------------------------------------------------------------------


def _result(
    argv: list[str],
    *,
    ok: bool = False,
    stdout: str = "",
    stderr: str = "",
    stdout_bytes: bytes = b"",
    timed_out: bool = False,
    returncode: int | None = 1,
) -> ffmpeg.ToolResult:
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


class FakeRunTooling(ffmpeg.Tooling):
    def __init__(self, handler):
        self.ffmpeg = "fake-ffmpeg"
        self.ffprobe = "fake-ffprobe"
        self.timeout_sec = 5.0
        self._filters_cache = {}
        self._handler = handler

    def run(self, argv: list[str], *, timeout: float | None = None) -> ffmpeg.ToolResult:
        return self._handler(list(argv), timeout)


def test_ffmpeg_detectors_discard_partial_results_on_failure():
    def handler(argv, _timeout):
        joined = " ".join(argv)
        if "-filters" in argv:
            return _result(
                argv,
                ok=True,
                returncode=0,
                stdout=" blackdetect freezedetect silencedetect scdet ebur128 loudnorm libvmaf psnr\n",
            )
        if "blackdetect" in joined:
            return _result(
                argv,
                timed_out=True,
                returncode=None,
                stderr="[Parsed_blackdetect_0] black_start:1 black_end:2 black_duration:1\n",
            )
        if "freezedetect" in joined:
            return _result(
                argv,
                stderr="[Parsed_freezedetect_0] lavfi.freezedetect.freeze_start: 1\n"
                "[Parsed_freezedetect_0] lavfi.freezedetect.freeze_end: 2\n",
            )
        if "scdet" in joined:
            return _result(
                argv,
                timed_out=True,
                returncode=None,
                stderr="[Parsed_scdet_0] lavfi.scd.score: 25.0, lavfi.scd.time: 1.000000\n",
            )
        if "silencedetect" in joined:
            return _result(
                argv,
                stderr="[Parsed_silencedetect_0] silence_start: 0.5\n"
                "[Parsed_silencedetect_0] silence_end: 1.5\n",
            )
        if "ebur128" in joined:
            return _result(
                argv,
                timed_out=True,
                returncode=None,
                stderr="Summary:\n  Integrated loudness:\n    I: -14.0 LUFS\n"
                "  Loudness range:\n    LRA: 1.0 LU\n  True peak:\n    Peak: -1.0 dBFS\n",
            )
        if "loudnorm" in joined:
            return _result(
                argv,
                stderr='{"input_i":"-14.0","input_tp":"-1.0","input_lra":"1.0"}\n',
            )
        if "libvmaf" in joined:
            return _result(argv, timed_out=True, returncode=None, stderr="VMAF score: 99.5\n")
        if "psnr" in joined:
            return _result(
                argv,
                timed_out=True,
                returncode=None,
                stderr="PSNR y:40 u:40 v:40 average:40.0 min:40 max:40\n",
            )
        return _result(argv, stderr="unexpected command")

    tooling = FakeRunTooling(handler)
    segments, error = ffmpeg.detect_black(tooling, "v.mp4", min_duration_sec=0.5, pixel_threshold=0.1)
    assert segments == []
    assert ffmpeg.error_kind(error) == "failed"
    assert "partial" in error

    segments, error = ffmpeg.detect_freeze(tooling, "v.mp4", min_duration_sec=0.5, noise=0.003)
    assert segments == []
    assert ffmpeg.error_kind(error) == "failed"
    assert "partial" in error

    segments, error = ffmpeg.detect_silence(
        tooling, "v.mp4", noise_db=-40.0, min_duration_sec=0.5, duration_sec=2.0
    )
    assert segments == []
    assert ffmpeg.error_kind(error) == "failed"
    assert "partial" in error

    cuts, error = ffmpeg.detect_cuts_scdet(tooling, "v.mp4", threshold=10.0)
    assert cuts == []
    assert ffmpeg.error_kind(error) == "failed"
    assert "partial" in error

    loudness, error = ffmpeg.measure_loudness(tooling, "v.mp4")
    assert loudness is None
    assert ffmpeg.error_kind(error) == "failed"
    assert "partial" in error

    metrics = ffmpeg.segment_similarity_metrics(
        tooling,
        "current.mp4",
        "reference.mp4",
        [{"index": 0, "start_sec": 0.0, "end_sec": 1.0}],
        width=320,
        height=180,
    )
    assert len(metrics) == 1
    assert metrics[0]["vmaf"] is None
    assert ffmpeg.error_kind(metrics[0]["vmaf_error"]) == "failed"
    assert "partial" in metrics[0]["vmaf_error"]
    assert metrics[0]["psnr_db"] is None
    assert metrics[0]["psnr_infinite"] is False
    assert ffmpeg.error_kind(metrics[0]["psnr_error"]) == "failed"
    assert "partial" in metrics[0]["psnr_error"]


def test_missing_optional_filter_is_classified_unavailable():
    def handler(argv, _timeout):
        if "-filters" in argv:
            return _result(argv, ok=True, returncode=0, stdout=" blackdetect silencedetect\n")
        return _result(argv, stderr="No such filter: 'freezedetect'")

    tooling = FakeRunTooling(handler)
    segments, error = ffmpeg.detect_freeze(tooling, "v.mp4", min_duration_sec=0.5, noise=0.003)
    assert segments == []
    assert ffmpeg.error_kind(error) == "unavailable"
    assert "filter unavailable" in error


class StubDetector:
    def __init__(self, name, available, result):
        self.name = name
        self._available = available
        self._result = result

    def available(self, tooling):
        return self._available, None if self._available else "not installed"

    def detect(self, tooling, path, fps, thresholds, *, video_stream_index=None):
        return self._result


def test_cut_detection_fallback_discards_partial_and_reports_failed(monkeypatch):
    first = StubDetector("scenedetect", True, ([{"time_sec": 9.0, "frame": 216}], "failed: partial crash"))
    second = StubDetector("scdet", True, ([], "failed: scdet timed out"))
    third = StubDetector("framediff", True, ([{"time_sec": 1.0, "frame": 24}], None))
    monkeypatch.setattr(
        cuts_mod,
        "_DETECTORS",
        {"scenedetect": first, "scdet": second, "framediff": third},
    )
    monkeypatch.setattr(cuts_mod, "_AUTO_ORDER", ("scenedetect", "scdet", "framediff"))
    result = cuts_mod.detect_cuts(None, "v.mp4", 24.0, Thresholds(), mode="auto")
    assert result.detector == "framediff"
    assert result.error is None
    assert result.cuts == [{"time_sec": 1.0, "frame": 24}]
    assert any("failed" in attempt for attempt in result.attempts)

    explicit = cuts_mod.detect_cuts(None, "v.mp4", 24.0, Thresholds(), mode="scdet")
    assert explicit.error_kind == "failed"
    assert explicit.cuts == []
    assert "timed out" in explicit.error

    always_fail_first = StubDetector("scenedetect", True, ([{"time_sec": 1.0}], "failed: crash"))
    always_fail_second = StubDetector("scdet", False, ([], None))
    always_fail_third = StubDetector("framediff", True, ([], "failed: timeout"))
    monkeypatch.setattr(
        cuts_mod,
        "_DETECTORS",
        {"scenedetect": always_fail_first, "scdet": always_fail_second, "framediff": always_fail_third},
    )
    failed = cuts_mod.detect_cuts(None, "v.mp4", 24.0, Thresholds(), mode="auto")
    assert failed.error_kind == "failed"
    assert failed.cuts == []
    assert "cut detection failed" in failed.error

    all_missing = StubDetector("scenedetect", False, ([], None))
    monkeypatch.setattr(
        cuts_mod,
        "_DETECTORS",
        {"scenedetect": all_missing, "scdet": all_missing, "framediff": all_missing},
    )
    unavailable = cuts_mod.detect_cuts(None, "v.mp4", 24.0, Thresholds(), mode="auto")
    assert unavailable.error_kind == "unavailable"
    assert unavailable.cuts == []
    assert "no cut detector available" in unavailable.error


def test_structure_cut_detection_failure_is_hard_fail_when_expected(monkeypatch):
    detection = CutDetectionResult(
        detector="scdet",
        error="failed: scdet failed: command timed out (discarded 1 partial result(s))",
        error_kind="failed",
    )
    monkeypatch.setattr(structure_mod, "detect_cuts", lambda *args, **kwargs: detection)
    spec = _spec_cut_at(1.0, 24.0)
    checks, events, _detected = _reconcile_cuts(
        spec, Thresholds(), tooling=None, media=_media(), video_path="fake.mp4", cut_detector_mode="auto"
    )
    scene = {check.id: check for check in checks}["scene_cuts"]
    assert scene.status is QAStatus.FAIL
    assert scene.hard_fail is True
    assert "cut detection failed" in scene.message
    assert events["error_kind"] == "failed"

    no_expectation = ExpectedSpec.model_validate({"schema_version": 1, "duration_sec": 5.0})
    checks_none, _events, _detected = _reconcile_cuts(
        no_expectation,
        Thresholds(),
        tooling=None,
        media=_media(),
        video_path="fake.mp4",
        cut_detector_mode="auto",
    )
    scene_none = {check.id: check for check in checks_none}["scene_cuts"]
    assert scene_none.status is QAStatus.WARN
    assert scene_none.hard_fail is False


def test_technical_filter_failures_are_hard_failures(monkeypatch):
    frames = [index / 24.0 for index in range(24)]
    monkeypatch.setattr(ffmpeg, "frame_times", lambda *args, **kwargs: (frames, None))
    monkeypatch.setattr(
        ffmpeg,
        "detect_black",
        lambda *args, **kwargs: ([], "failed: blackdetect failed: exit code 1 (discarded 1 partial result(s))"),
    )
    monkeypatch.setattr(
        ffmpeg,
        "detect_freeze",
        lambda *args, **kwargs: ([], "unavailable: ffmpeg freezedetect filter unavailable"),
    )
    monkeypatch.setattr(
        ffmpeg,
        "detect_silence",
        lambda *args, **kwargs: ([], "failed: silencedetect failed: command timed out (discarded 1 partial result(s))"),
    )
    monkeypatch.setattr(
        ffmpeg,
        "measure_loudness",
        lambda *args, **kwargs: (None, "failed: ebur128 failed: command timed out (discarded 1 partial result(s))"),
    )
    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 1.0,
            "video": {"width": 320, "height": 180, "fps": 24, "frame_count": 24, "has_audio": True},
            "thresholds": {"loudness_target_lufs": -14.0, "loudness_tolerance_lu": 1.0, "true_peak_max_db": -1.0},
        }
    )
    checks, _measurements = technical_mod.run_technical(
        spec,
        spec.thresholds,
        tooling=ffmpeg.Tooling(ffmpeg=sys.executable, ffprobe=sys.executable),
        media=_media(duration=1.0, with_audio=True),
        video_path="fake.mp4",
    )
    by_id = {check.id: check for check in checks}
    assert by_id["black_frames"].status is QAStatus.FAIL
    assert by_id["black_frames"].hard_fail is True
    assert "blackdetect failed" in by_id["black_frames"].message
    assert by_id["freeze_frames"].status is QAStatus.WARN
    assert by_id["freeze_frames"].hard_fail is False
    assert "freezedetect unavailable" in by_id["freeze_frames"].message
    assert by_id["silence"].status is QAStatus.FAIL
    assert by_id["silence"].hard_fail is True
    assert by_id["loudness_lufs"].status is QAStatus.FAIL
    assert by_id["loudness_lufs"].hard_fail is True
    assert by_id["true_peak"].status is QAStatus.FAIL
    assert by_id["true_peak"].hard_fail is True


def test_audio_sync_failed_edge_detection_is_hard_fail(monkeypatch):
    monkeypatch.setattr(
        ffmpeg,
        "detect_silence",
        lambda *args, **kwargs: ([], "failed: silencedetect failed: command timed out (discarded 1 partial result(s))"),
    )
    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 3.0,
            "dialogue": [{"id": "vo", "start_sec": 1.0, "end_sec": 2.0, "text": "Hello"}],
        }
    )
    checks, events = _reconcile_audio_sync(
        spec,
        Thresholds(),
        tooling=ffmpeg.Tooling(ffmpeg=sys.executable, ffprobe=sys.executable),
        media=_media(duration=3.0, with_audio=True),
        video_path="fake.mp4",
        duration=3.0,
    )
    check = {item.id: item for item in checks}["audio_sync"]
    assert check.status is QAStatus.FAIL
    assert check.hard_fail is True
    assert events["rows"][0]["status"] == "fail"
    assert "onset detection failed" in events["rows"][0]["message"]
