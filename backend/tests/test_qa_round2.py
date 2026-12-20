"""Round-2 review regression tests (N1 baseline None metrics/empty baseline, N2 self reference, N3 frame query failure)."""

from __future__ import annotations

import json
import shutil
import sys

import pytest
from test_qa_support import (
    clean_spec_dict,
    cut_spec_dict,
    make_cut_sequence,
    make_video,
    real_ffmpeg,
    write_json,
)

from app.qa import ffmpeg
from app.qa import technical as technical_mod
from app.qa.baseline import load_baseline
from app.qa.cli import main
from app.qa.models import ExpectedSpec, QAError, QAStatus, Thresholds
from app.qa.pipeline import run_qa
from app.qa.report import build_report_dict


def _by_id(run):
    return {check.id: check for check in run.checks}


def _fake_media(*, duration: float = 1.0, fps: float = 24.0, nb_frames: int = 24) -> ffmpeg.MediaInfo:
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
            nb_frames=nb_frames,
        ),
    )


def _silent_spec() -> dict:
    return {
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


@pytest.fixture(scope="module")
def silent_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_r2_silent")
    return make_video(tmp / "silent.mp4", source="testsrc2", duration=2.0, freq=None, loudnorm=False)


@pytest.fixture(scope="module")
def clean_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_r2_clean")
    return make_video(tmp / "clean.mp4", source="testsrc2", duration=2.0, freq=440, loudnorm=True)


@pytest.fixture(scope="module")
def cut_video(tmp_path_factory):
    return make_cut_sequence(tmp_path_factory.mktemp("qa_r2_cuts"))


@pytest.fixture(scope="module")
def variant_video(tmp_path_factory):
    return make_cut_sequence(
        tmp_path_factory.mktemp("qa_r2_variant"),
        sources=("testsrc", "mandelbrot", "testsrc2"),
        frequencies=(880.0, 660.0, 440.0),
        name="variant.mp4",
    )


@real_ffmpeg
def test_no_audio_baseline_compare_does_not_crash(silent_video, tmp_path, capsys):
    spec = ExpectedSpec.model_validate(_silent_spec())
    baseline_path = tmp_path / "silent_baseline.json"
    run_qa(
        str(silent_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        save_baseline_path=str(baseline_path),
    )
    compared = run_qa(
        str(silent_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
    )
    checks = _by_id(compared)
    assert checks["baseline_loudness"].status is QAStatus.SKIP
    assert checks["baseline_true_peak"].status is QAStatus.SKIP
    assert checks["baseline_duration"].status is QAStatus.PASS
    assert checks["baseline_frame_count"].status is QAStatus.PASS
    assert checks["baseline_cut_count"].status is QAStatus.PASS
    assert checks["baseline_reference"].status is QAStatus.PASS
    assert compared.status == "pass"
    report = build_report_dict(compared)
    json.dumps(report, allow_nan=False)

    spec_path = write_json(tmp_path / "silent_spec.json", _silent_spec())
    out_dir = tmp_path / "silent_cli_out"
    rc = main(
        [
            str(silent_video),
            "--expected",
            str(spec_path),
            "--baseline",
            str(baseline_path),
            "--json",
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    cli_report = json.loads(captured.out)
    assert cli_report["status"] == "pass"
    cli_checks = {check["id"]: check for check in cli_report["checks"]}
    assert cli_checks["baseline_loudness"]["status"] == "skip"
    assert cli_checks["baseline_true_peak"]["status"] == "skip"
    assert (out_dir / "qa_report.json").is_file()
    assert (out_dir / "qa_report.html").is_file()


@real_ffmpeg
def test_loudness_failure_with_baseline_reports_hard_fail_not_crash(clean_video, tmp_path, capsys, monkeypatch):
    spec_path = write_json(tmp_path / "clean_spec.json", clean_spec_dict())
    spec = ExpectedSpec.model_validate(clean_spec_dict())
    baseline_path = tmp_path / "clean_baseline.json"
    run_qa(
        str(clean_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        save_baseline_path=str(baseline_path),
    )
    monkeypatch.setattr(
        ffmpeg,
        "measure_loudness",
        lambda *args, **kwargs: (
            None,
            "failed: ebur128 failed: command timed out after 120s (discarded 1 partial result(s))",
        ),
    )
    out_dir = tmp_path / "loudness_fail_out"
    rc = main(
        [
            str(clean_video),
            "--expected",
            str(spec_path),
            "--baseline",
            str(baseline_path),
            "--json",
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1, captured.err
    report = json.loads(captured.out)
    checks = {check["id"]: check for check in report["checks"]}
    assert checks["loudness_lufs"]["status"] == "fail"
    assert checks["loudness_lufs"]["hard_fail"] is True
    assert checks["true_peak"]["status"] == "fail"
    assert checks["true_peak"]["hard_fail"] is True
    assert checks["baseline_loudness"]["status"] == "skip"
    assert checks["baseline_true_peak"]["status"] == "skip"
    assert (out_dir / "qa_report.json").is_file()


def test_empty_or_malformed_baseline_is_rejected(tmp_path):
    empty = write_json(tmp_path / "empty.json", {"schema_version": 1, "metrics": {}})
    with pytest.raises(QAError, match="no comparable metrics"):
        load_baseline(empty)

    bad_type = write_json(
        tmp_path / "bad_type.json",
        {"schema_version": 1, "metrics": {"duration_sec": "5.0"}},
    )
    with pytest.raises(QAError, match="must be a finite number"):
        load_baseline(bad_type)

    bad_int = write_json(
        tmp_path / "bad_int.json",
        {"schema_version": 1, "metrics": {"duration_sec": 5.0, "frame_count": 96.5}},
    )
    with pytest.raises(QAError, match="must be an integer"):
        load_baseline(bad_int)

    bad_segments = write_json(
        tmp_path / "bad_segments.json",
        {"schema_version": 1, "metrics": {"duration_sec": 5.0}, "segments": "broken"},
    )
    with pytest.raises(QAError, match="must be a list of objects"):
        load_baseline(bad_segments)


@real_ffmpeg
def test_empty_baseline_cli_returns_input_error(clean_video, tmp_path, capsys):
    spec_path = write_json(tmp_path / "clean_spec.json", clean_spec_dict())
    empty = write_json(tmp_path / "empty.json", {"schema_version": 1, "metrics": {}})
    rc = main(
        [
            str(clean_video),
            "--expected",
            str(spec_path),
            "--baseline",
            str(empty),
            "--out-dir",
            str(tmp_path / "empty_out"),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert "invalid baseline" in captured.err or "no comparable metrics" in captured.err


@real_ffmpeg
def test_explicit_reference_same_as_current_video_is_rejected(cut_video, variant_video, tmp_path):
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
    shutil.copyfile(variant_video, render)

    same_path = run_qa(
        str(render),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
        reference_path=str(render),
    )
    checks = _by_id(same_path)
    assert checks["baseline_reference"].status is QAStatus.FAIL
    assert checks["baseline_reference"].hard_fail is True
    assert "refusing baseline comparison" in checks["baseline_reference"].message
    assert checks["baseline_segments"].status is QAStatus.SKIP
    assert same_path.baseline["reference_integrity"]["status"] == "self_reference"
    assert any(item["metric"] == "reference_integrity" for item in same_path.baseline["regressions"])
    assert same_path.status == "fail"

    copy_of_current = tmp_path / "copy_of_current.mp4"
    shutil.copyfile(variant_video, copy_of_current)
    same_content = run_qa(
        str(render),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
        reference_path=str(copy_of_current),
    )
    checks_content = _by_id(same_content)
    assert checks_content["baseline_reference"].status is QAStatus.FAIL
    assert checks_content["baseline_reference"].hard_fail is True
    assert "refusing baseline comparison" in checks_content["baseline_reference"].message
    assert checks_content["baseline_segments"].status is QAStatus.SKIP
    assert same_content.baseline["reference_integrity"]["status"] == "self_reference"
    assert same_content.status == "fail"


class FakeTooling(ffmpeg.Tooling):
    def __init__(self, handler):
        self.ffmpeg = "fake-ffmpeg"
        self.ffprobe = "fake-ffprobe"
        self.timeout_sec = 5.0
        self._filters_cache = {}
        self._handler = handler

    def run(self, argv, *, timeout=None):
        return self._handler(list(argv), timeout)


@pytest.mark.parametrize(
    ("timed_out", "returncode", "error_text"),
    [(True, None, "timed out"), (False, 1, "exit code 1")],
)
def test_frame_times_partial_query_failure_returns_structured_error(timed_out, returncode, error_text):
    def handler(argv, _timeout):
        return ffmpeg.ToolResult(
            ok=False,
            command=tuple(argv),
            returncode=returncode,
            stdout="0.0\n0.041667\n0.083333\n",
            timed_out=timed_out,
            error="command timed out after 5s" if timed_out else "exit code 1",
        )

    times, error = ffmpeg.frame_times(FakeTooling(handler), "v.mp4")
    assert times == []
    assert ffmpeg.error_kind(error) == "failed"
    assert "partial" in error
    assert error_text in error


def test_technical_frame_query_failure_is_hard_fail_not_declared_count(monkeypatch):
    monkeypatch.setattr(
        ffmpeg,
        "frame_times",
        lambda *args, **kwargs: (
            [],
            "failed: ffprobe frame query failed: command timed out after 120s (discarded 12 partial result(s))",
        ),
    )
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
        media=_fake_media(duration=1.0, fps=24.0, nb_frames=24),
        video_path="fake.mp4",
    )
    by_id = {check.id: check for check in checks}
    frame_count = by_id["frame_count"]
    assert frame_count.status is QAStatus.FAIL
    assert frame_count.hard_fail is True
    assert frame_count.actual["frame_count"] is None
    assert frame_count.actual["declared_nb_frames"] == 24
    assert frame_count.actual["error_kind"] == "failed"
    assert "declared nb_frames" in frame_count.message
    assert frame_count.details["error_kind"] == "failed"
    frame_timing = by_id["frame_timing"]
    assert frame_timing.status is QAStatus.FAIL
    assert frame_timing.hard_fail is True
    assert "frame timing measurement failed" in frame_timing.message
    assert frame_timing.details["error_kind"] == "failed"
    assert measurements.frame_count is None
    assert measurements.errors["frame_times"].startswith("failed:")
    hard_failures = sum(1 for check in checks if check.status is QAStatus.FAIL and check.hard_fail)
    assert hard_failures >= 2
