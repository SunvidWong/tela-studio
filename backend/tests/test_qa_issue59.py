"""Regression tests for issue #59 (soft-cut false missing) and UTF-8 BOM inputs."""

from __future__ import annotations

import json

import pytest
from test_qa_support import make_video, real_ffmpeg, run_ffmpeg

from app.qa import cuts as cuts_mod
from app.qa import ffmpeg
from app.qa import structure as structure_mod
from app.qa.baseline import load_baseline
from app.qa.cli import _apply_threshold_overrides, build_parser, main
from app.qa.cuts import CutDetectionResult
from app.qa.models import ExpectedSpec, QAError, QAStatus, Thresholds
from app.qa.pipeline import run_qa
from app.qa.spec import load_spec
from app.qa.structure import _reconcile_cuts


def _by_id(run):
    return {check.id: check for check in run.checks}


def _cut_spec(*, duration: float = 4.0, cut_sec: float = 2.0, **overrides):
    payload = {
        "schema_version": 1,
        "duration_sec": duration,
        "video": {
            "container": "mp4",
            "codec": "h264",
            "width": 320,
            "height": 180,
            "fps": 24,
            "frame_count": round(duration * 24),
            "has_audio": False,
        },
        "shots": [
            {"id": "s1", "start_sec": 0.0, "end_sec": cut_sec, "transition": "cut"},
            {"id": "s2", "start_sec": cut_sec, "end_sec": duration, "transition": "cut"},
        ],
    }
    payload.update(overrides)
    return ExpectedSpec.model_validate(payload)


def _media(fps: float = 24.0, duration: float = 4.0) -> ffmpeg.MediaInfo:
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
        audio=None,
    )


@pytest.fixture(scope="module")
def soft_cut_video(tmp_path_factory):
    """Flat cartoon-style 2x2 s video whose cut is real but scdet scores 7.77 (<10).

    Scene A/B are static flat shapes with a modest background/box tone change:
    scdet reports ~7.77 on the cut, while the frame-to-frame SSIM drop is ~0.15.
    This mirrors the real issue #59 case (score 9.419, SSIM 0.994 -> 0.764).
    """

    tmp = tmp_path_factory.mktemp("qa_issue59_soft")
    scene_a = (
        "color=c=0x808080:size=320x180:rate=24:duration=2,"
        "drawbox=x=40:y=30:w=100:h=80:color=0xc04040:t=fill,"
        "drawbox=x=200:y=60:w=80:h=90:color=0x4060c0:t=fill"
    )
    scene_b = (
        "color=c=0x969696:size=320x180:rate=24:duration=2,"
        "drawbox=x=40:y=30:w=100:h=80:color=0xd08050:t=fill,"
        "drawbox=x=200:y=60:w=80:h=90:color=0x507080:t=fill"
    )
    output = tmp / "soft_cut.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            scene_a,
            "-f",
            "lavfi",
            "-i",
            scene_b,
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0,format=yuv420p[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(output),
        ]
    )
    return output


@pytest.fixture(scope="module")
def continuous_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_issue59_continuous")
    return make_video(tmp / "continuous.mp4", source="testsrc2", duration=4.0, freq=None, loudnorm=False)


@pytest.fixture(scope="module")
def fast_pan_video(tmp_path_factory):
    """4 s continuous fast horizontal pan (no cut) with many framediff candidates."""

    tmp = tmp_path_factory.mktemp("qa_issue59_fastpan")
    output = tmp / "fast_pan.mp4"
    run_ffmpeg(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1600x360:rate=24:duration=4,crop=320:180:x='n*12':y=90",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(output),
        ]
    )
    return output


@pytest.fixture(scope="module")
def silent_clean_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_issue59_clean")
    return make_video(tmp / "clean_silent.mp4", source="testsrc2", duration=2.0, freq=None, loudnorm=False)


@real_ffmpeg
@pytest.mark.parametrize("detector", ["scdet", "framediff"])
def test_soft_cut_near_threshold_is_confirmed_and_passes(soft_cut_video, detector):
    spec = _cut_spec()
    run = run_qa(str(soft_cut_video), spec, thumbnail_count=0, run_asr=False, cut_detector=detector)
    scene = _by_id(run)["scene_cuts"]
    assert scene.status is QAStatus.PASS, scene.message
    assert scene.hard_fail is False
    assert scene.details["missing"] == 0
    assert scene.details["extra"] == 0
    assert scene.details["near_threshold_matched"] == 1
    # Near-threshold candidates rescue an expected cut but are not counted as
    # primary detected cuts (no extra, no cut_count inflation).
    assert run.detected_cuts == []
    near = run.events["cuts"]["near_threshold"]
    assert len(near) == 1
    cut = near[0]
    assert cut["frame"] == 48
    assert cut["near_threshold"] is True
    assert cut["confidence"] == "confirmed"
    assert cut["confirmation"]["ssim_drop"] >= Thresholds().cut_confirm_ssim_drop
    assert cut["confirmation"]["frame_diff"] >= Thresholds().cut_confirm_frame_diff
    assert cut["confirmation"]["frame_pair"] == [47, 48]
    assert (
        cut["confirmation"]["ssim_drop"]
        >= Thresholds().cut_confirm_local_ratio * cut["confirmation"]["background_ssim_drop"]
    )
    row = run.events["cuts"]["rows"][0]
    assert row["status"] == "pass"
    assert row["detected_near_threshold"] is True
    assert row["matched_via"] == "near_threshold_confirmed"
    assert row["offset_frames"] == 0


@real_ffmpeg
def test_soft_cut_with_primary_only_threshold_would_still_miss(soft_cut_video):
    # Disable the lower-threshold second pass: the score (~7.8) is below 10 and
    # the old pipeline reproduced the issue #59 false "missing cut".
    spec = _cut_spec(thresholds={"scdet_threshold": 10.0, "scdet_low_threshold": 10.0})
    run = run_qa(str(soft_cut_video), spec, thumbnail_count=0, run_asr=False, cut_detector="scdet")
    scene = _by_id(run)["scene_cuts"]
    assert scene.status is QAStatus.FAIL
    assert scene.hard_fail is True
    assert scene.details["missing"] == 1
    assert run.detected_cuts == []


@real_ffmpeg
@pytest.mark.parametrize("detector", ["scdet", "framediff"])
def test_continuous_video_without_cut_still_fails(continuous_video, detector):
    run = run_qa(
        str(continuous_video),
        _cut_spec(),
        thumbnail_count=0,
        run_asr=False,
        cut_detector=detector,
    )
    scene = _by_id(run)["scene_cuts"]
    assert scene.status is QAStatus.FAIL
    assert scene.hard_fail is True
    assert scene.details["missing"] == 1
    assert run.detected_cuts == []
    assert run.events["cuts"]["near_threshold"] == []
    assert run.status == "fail"


@real_ffmpeg
@pytest.mark.parametrize("detector", ["scdet", "framediff"])
def test_fast_motion_without_cut_expected_row_is_not_pass(fast_pan_video, detector):
    run = run_qa(
        str(fast_pan_video),
        _cut_spec(duration=4.0, cut_sec=2.0),
        thumbnail_count=0,
        run_asr=False,
        cut_detector=detector,
    )
    scene = _by_id(run)["scene_cuts"]
    row = run.events["cuts"]["rows"][0]
    assert row["status"] != "pass"
    assert scene.status is not QAStatus.PASS
    assert scene.hard_fail is (scene.status is QAStatus.FAIL)
    if detector == "framediff":
        # This fixture genuinely produces many near-threshold candidates; the
        # local-contrast check must reject confirmation for ordinary motion.
        near = run.events["cuts"]["near_threshold"]
        assert len(near) > 0
        assert all(cut.get("confidence") != "confirmed" for cut in near)
        assert run.detected_cuts == []


def test_primary_cut_with_adjacent_near_peak_is_not_an_extra_cut(monkeypatch):
    fps = 24.0
    primary_frame = 56
    near_frame = 55
    detection = CutDetectionResult(
        cuts=[
            {
                "time_sec": primary_frame / fps,
                "frame": primary_frame,
                "score": 11.292,
                "source": "ffmpeg_scdet",
            }
        ],
        near_threshold=[
            {
                "time_sec": near_frame / fps,
                "frame": near_frame,
                "score": 9.053,
                "source": "ffmpeg_scdet",
                "confidence": "confirmed",
                "near_threshold": True,
                "confirmation": {"ssim_drop": 0.267, "frame_diff": 0.107},
            }
        ],
        detector="scdet",
    )
    monkeypatch.setattr(structure_mod, "detect_cuts", lambda *args, **kwargs: detection)
    checks, events, detected = _reconcile_cuts(
        _cut_spec(duration=4.0, cut_sec=2.25),
        Thresholds(cut_tolerance_frames=4.0),
        tooling=None,
        media=_media(),
        video_path="fake.mp4",
        cut_detector_mode="scdet",
    )
    scene = {check.id: check for check in checks}["scene_cuts"]
    assert scene.status is QAStatus.PASS, scene.message
    assert scene.details["missing"] == 0
    assert scene.details["extra"] == 0
    assert len(events["rows"]) == 1
    assert events["rows"][0]["status"] == "pass"
    assert events["rows"][0]["detected_frame"] == primary_frame
    assert [cut["frame"] for cut in detected] == [primary_frame]
    assert len(events["near_threshold"]) == 1


def test_confirmed_near_candidate_rescues_missing_cut_without_cut_count(monkeypatch):
    fps = 24.0
    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "duration_sec": 8.0,
            "video": {"fps": fps},
            "cuts": [
                {"id": "cut_1", "time_sec": 54 / fps},
                {"id": "cut_2", "time_sec": 120 / fps},
            ],
        }
    )
    detection = CutDetectionResult(
        cuts=[
            {
                "time_sec": 120 / fps,
                "frame": 120,
                "score": 12.343,
                "source": "ffmpeg_scdet",
            }
        ],
        near_threshold=[
            {
                "time_sec": 54 / fps,
                "frame": 54,
                "score": 9.419,
                "source": "ffmpeg_scdet",
                "confidence": "confirmed",
                "near_threshold": True,
                "confirmation": {"ssim_drop": 0.25, "frame_diff": 0.111},
            }
        ],
        detector="scdet",
    )
    monkeypatch.setattr(structure_mod, "detect_cuts", lambda *args, **kwargs: detection)
    checks, events, detected = _reconcile_cuts(
        spec,
        Thresholds(cut_tolerance_frames=4.0),
        tooling=None,
        media=_media(duration=8.0),
        video_path="fake.mp4",
        cut_detector_mode="scdet",
    )
    scene = {check.id: check for check in checks}["scene_cuts"]
    assert scene.status is QAStatus.PASS, scene.message
    assert scene.details["missing"] == 0
    assert scene.details["extra"] == 0
    assert scene.details["near_threshold_matched"] == 1
    assert [row["status"] for row in events["rows"]] == ["pass", "pass"]
    assert events["rows"][0]["matched_via"] == "near_threshold_confirmed"
    # Only the primary cut is part of detected_cuts (cut_count = 1, not 2).
    assert [cut["frame"] for cut in detected] == [120]


def test_scdet_confirmation_command_failure_is_an_error(monkeypatch):
    monkeypatch.setattr(
        ffmpeg,
        "detect_cuts_scdet",
        lambda *args, **kwargs: (
            [{"time_sec": 2.0, "score": 7.0, "source": "ffmpeg_scdet"}],
            None,
        ),
    )
    monkeypatch.setattr(
        ffmpeg,
        "extract_gray_frames",
        lambda *args, **kwargs: ([], "failed: frame confirmation failed: exit code 1"),
    )
    detector = cuts_mod.FfmpegScdetDetector()
    cuts, error = detector.detect(None, "v.mp4", 24.0, Thresholds())
    assert cuts == []
    assert error is not None and error.startswith("failed:")
    assert ffmpeg.error_kind(error) == "failed"


def test_unconfirmed_near_threshold_hit_is_warn_not_missing_fail(monkeypatch):
    detection = CutDetectionResult(
        cuts=[],
        near_threshold=[
            {
                "time_sec": 2.0,
                "frame": 48,
                "score": 7.5,
                "source": "ffmpeg_scdet",
                "confidence": "unconfirmed",
                "near_threshold": True,
                "near_threshold_unconfirmed": True,
                "confirmation": {"ssim_drop": 0.001, "frame_diff": 0.004},
            }
        ],
        detector="scdet",
    )
    monkeypatch.setattr(structure_mod, "detect_cuts", lambda *args, **kwargs: detection)
    checks, events, _detected = _reconcile_cuts(
        _cut_spec(),
        Thresholds(),
        tooling=None,
        media=_media(),
        video_path="fake.mp4",
        cut_detector_mode="scdet",
    )
    scene = {check.id: check for check in checks}["scene_cuts"]
    assert scene.status is QAStatus.WARN
    assert scene.hard_fail is False
    assert scene.details["missing"] == 0
    assert scene.details["near_threshold"] == 1
    row = events["rows"][0]
    assert row["status"] == "warn"
    assert "near-threshold" in row["message"]
    assert events["near_threshold"][0]["score"] == 7.5


def test_cut_confirmation_thresholds_are_configurable_via_spec_and_cli():
    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "thresholds": {
                "scdet_threshold": 12.0,
                "scdet_low_threshold": 6.0,
                "cut_confirm_ssim_drop": 0.05,
                "cut_confirm_frame_diff": 0.07,
                "cut_confirm_local_ratio": 4.0,
                "frame_diff_threshold": 0.25,
                "frame_diff_low_threshold": 0.03,
            },
        }
    )
    assert spec.thresholds.scdet_low_threshold == 6.0
    assert spec.thresholds.cut_confirm_ssim_drop == 0.05
    assert spec.thresholds.cut_confirm_frame_diff == 0.07
    assert spec.thresholds.cut_confirm_local_ratio == 4.0
    args = build_parser().parse_args(
        [
            "v.mp4",
            "--scdet-threshold",
            "14",
            "--scdet-low-threshold",
            "7",
            "--cut-confirm-ssim-drop",
            "0.06",
            "--cut-confirm-frame-diff",
            "0.08",
            "--cut-confirm-local-ratio",
            "5",
            "--frame-diff-threshold",
            "0.3",
            "--frame-diff-low-threshold",
            "0.04",
        ]
    )
    thresholds = _apply_threshold_overrides(ExpectedSpec(), args)
    assert thresholds.scdet_threshold == 14.0
    assert thresholds.scdet_low_threshold == 7.0
    assert thresholds.cut_confirm_ssim_drop == 0.06
    assert thresholds.cut_confirm_frame_diff == 0.08
    assert thresholds.cut_confirm_local_ratio == 5.0
    assert thresholds.frame_diff_threshold == 0.3
    assert thresholds.frame_diff_low_threshold == 0.04


@real_ffmpeg
def test_bom_expected_spec_loads_and_cli_exits_zero(silent_clean_video, tmp_path):
    payload = {
        "schema_version": 1,
        "name": "bom-spec",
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
    bom_spec = tmp_path / "expected_bom.json"
    bom_spec.write_text(json.dumps(payload), encoding="utf-8-sig")
    assert bom_spec.read_bytes().startswith(b"\xef\xbb\xbf")
    loaded = load_spec(bom_spec)
    assert loaded.spec.name == "bom-spec"
    rc = main(
        [
            str(silent_clean_video),
            "--expected",
            str(bom_spec),
            "--out-dir",
            str(tmp_path / "bom_out"),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    assert rc == 0


def test_bom_baseline_loads_and_rejects_malformed_json(tmp_path):
    baseline = tmp_path / "baseline_bom.json"
    baseline.write_text(
        json.dumps({"schema_version": 1, "metrics": {"duration_sec": 2.0, "frame_count": 48}}),
        encoding="utf-8-sig",
    )
    assert baseline.read_bytes().startswith(b"\xef\xbb\xbf")
    data = load_baseline(baseline)
    assert data["metrics"]["duration_sec"] == 2.0

    bad_spec = tmp_path / "bad_bom.json"
    bad_spec.write_bytes(b"\xef\xbb\xbf{\"schema_version\": 1,")
    with pytest.raises(QAError, match="invalid JSON in expected spec"):
        load_spec(bad_spec)


def test_malformed_bom_spec_cli_exit_two(tmp_path, capsys):
    bad_spec = tmp_path / "bad_bom.json"
    bad_spec.write_bytes(b"\xef\xbb\xbf{\"schema_version\": 1,")
    rc = main(["--expected", str(bad_spec)])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err.startswith("error:")
    assert "invalid JSON in expected spec" in captured.err
    assert "Traceback" not in captured.err


def test_read_bom_json_baseline_unusable_still_errors(tmp_path):
    bad = tmp_path / "bad_baseline.json"
    bad.write_bytes(b"\xef\xbb\xbf{\"metrics\": {\"duration_sec\": 1.0}, ")
    with pytest.raises(QAError, match="cannot read baseline file"):
        load_baseline(bad)
