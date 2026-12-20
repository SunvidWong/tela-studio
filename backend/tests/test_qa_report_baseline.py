"""Layer 3/4 report, baseline and VLM-hook tests for app.qa."""

from __future__ import annotations

import json

import pytest
from test_qa_support import (
    cut_spec_dict,
    make_cut_sequence,
    make_video,
    real_ffmpeg,
)

from app.qa import config, ffmpeg
from app.qa.models import ExpectedSpec, QAError, QAStatus
from app.qa.pipeline import run_qa
from app.qa.report import build_report_dict, render_html_report, render_text_summary, write_reports


def _by_id(run):
    return {check.id: check for check in run.checks}


@pytest.fixture(scope="module")
def cut_video(tmp_path_factory):
    return make_cut_sequence(tmp_path_factory.mktemp("qa_report_cuts"))


@pytest.fixture(scope="module")
def short_video(tmp_path_factory):
    return make_video(
        tmp_path_factory.mktemp("qa_report_short") / "short.mp4",
        source="testsrc2",
        duration=2.0,
        loudnorm=False,
    )


@real_ffmpeg
def test_report_json_html_and_text_self_contained(cut_video, tmp_path):
    spec = ExpectedSpec.model_validate(cut_spec_dict())
    run = run_qa(str(cut_video), spec, thumbnail_count=2, run_asr=False)
    assert run.status == "pass"
    report = build_report_dict(run)
    assert report["schema_version"] == 1
    assert report["tool"]["name"] == config.TOOL_NAME
    assert report["status"] == "pass"
    assert report["score"] == 100
    assert report["failure_count"] == 0
    assert report["warning_count"] == 0
    assert report["issues"] == []
    assert [item["timecode"] for item in report["thumbnails"]] == [
        item["timecode"] for item in run.thumbnails
    ]
    assert "data_uri" not in json.dumps(report["thumbnails"])
    assert report["layers"]["L1"]["checks"]
    assert report["layers"]["L2"]["checks"]
    assert report["layers"]["L2"]["events"]["cuts"]["detector"]
    assert report["baseline"]["compared"] is False
    assert report["vlm"]["requested"] is False
    # Strict JSON compatibility (no NaN/Infinity).
    json.dumps(report, allow_nan=False)

    text = render_text_summary(report)
    assert "Status: PASS" in text
    assert "Score: 100" in text
    assert "L1" in text
    assert "scene_cuts" in text

    out_dir = tmp_path / "report_out"
    artifacts = write_reports(report, out_dir=out_dir, thumbnails=run.thumbnails)
    json_path = out_dir / "qa_report.json"
    html_path = out_dir / "qa_report.html"
    assert json_path.is_file() and html_path.is_file()
    assert artifacts["json"] == str(json_path.resolve())
    assert artifacts["html"] == str(html_path.resolve())
    written = json.loads(json_path.read_text(encoding="utf8"))
    assert written["artifacts"]["html"] == str(html_path.resolve())
    assert written["status"] == "pass"

    html = html_path.read_text(encoding="utf8")
    assert "<!doctype html>" in html
    assert "Tela Studio Video QA Report" in html
    assert "self-contained" in html.lower()
    assert "scene_cuts" in html
    assert "Thumbnail wall" in html
    assert html.count("data:image/jpeg;base64,") == 2
    assert "http://" not in html
    assert "https://" not in html
    assert render_html_report(report, thumbnails=run.thumbnails) == html


@real_ffmpeg
def test_report_lists_issues_on_failure(cut_video, tmp_path):
    payload = cut_spec_dict(duration_sec=9.0)
    payload["shots"][0]["end_sec"] = 2.5
    payload["shots"][1]["start_sec"] = 2.5
    run = run_qa(str(cut_video), ExpectedSpec.model_validate(payload), thumbnail_count=0, run_asr=False)
    assert run.status == "fail"
    report = build_report_dict(run)
    assert report["issues"]
    assert all(issue["severity"] in ("fail", "warn") for issue in report["issues"])
    assert any(issue["check_id"] == "duration" for issue in report["issues"])
    assert any(issue["check_id"] == "scene_cuts" for issue in report["issues"])
    out_dir = tmp_path / "fail_report"
    write_reports(report, out_dir=out_dir, thumbnails=[])
    html = (out_dir / "qa_report.html").read_text(encoding="utf8")
    assert "Issues" in html
    assert "FAIL" in html
    text = render_text_summary(report)
    assert "Issues (" in text
    assert "FAIL" in text


@real_ffmpeg
def test_baseline_save_compare_and_detect_regression(cut_video, short_video, tmp_path):
    spec = ExpectedSpec.model_validate(cut_spec_dict())
    baseline_path = tmp_path / "baseline.json"
    saved_run = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        save_baseline_path=str(baseline_path),
    )
    assert saved_run.baseline["saved"] == str(baseline_path.resolve())
    assert baseline_path.is_file()
    baseline_doc = json.loads(baseline_path.read_text(encoding="utf8"))
    assert baseline_doc["schema_version"] == config.BASELINE_SCHEMA_VERSION
    assert baseline_doc["video"]["path"] == str(cut_video.resolve())
    assert baseline_doc["metrics"]["cut_count"] == 2
    assert baseline_doc["metrics"]["frame_count"] == 144
    assert baseline_doc["metrics"]["duration_sec"] == pytest.approx(6.021, abs=0.05)
    assert baseline_doc["metrics"]["integrated_lufs"] == pytest.approx(-14.0, abs=0.8)
    assert len(baseline_doc["segments"]) == 3

    same = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
    )
    checks = _by_id(same)
    for check_id in (
        "baseline_duration",
        "baseline_frame_count",
        "baseline_cut_count",
        "baseline_loudness",
        "baseline_true_peak",
        "baseline_segments",
    ):
        assert check_id in checks
        assert checks[check_id].status in (QAStatus.PASS, QAStatus.SKIP), checks[check_id].message
    assert same.baseline["compared"] is True
    assert same.baseline["regressions"] == []
    assert len(same.baseline["segment_metrics"]) == 3
    if ffmpeg.supports_filter(ffmpeg.Tooling(), "libvmaf"):
        assert all(row["current_vmaf"] is not None for row in same.baseline["segment_metrics"])
        assert checks["baseline_segments"].status is QAStatus.PASS
    assert same.status == "pass"

    regressed = run_qa(
        str(short_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
    )
    regressed_checks = _by_id(regressed)
    assert regressed.status == "fail"
    assert regressed_checks["baseline_duration"].status is QAStatus.FAIL
    assert regressed_checks["baseline_frame_count"].status is QAStatus.FAIL
    assert regressed_checks["baseline_cut_count"].status is QAStatus.FAIL
    assert regressed_checks["baseline_loudness"].status is QAStatus.FAIL
    metrics = {item["metric"] for item in regressed.baseline["regressions"]}
    assert {"duration_sec", "frame_count", "cut_count", "integrated_lufs"} <= metrics
    report = build_report_dict(regressed)
    assert report["baseline"]["compared"] is True
    assert report["baseline"]["regressions"]
    out_dir = tmp_path / "baseline_report"
    write_reports(report, out_dir=out_dir, thumbnails=[])
    html = (out_dir / "qa_report.html").read_text(encoding="utf8")
    assert "Degradations / regressions" in html
    assert "baseline_duration" in html


@real_ffmpeg
def test_baseline_segment_metrics_with_explicit_reference(cut_video, tmp_path):
    if not (ffmpeg.supports_filter(ffmpeg.Tooling(), "libvmaf") or ffmpeg.supports_filter(ffmpeg.Tooling(), "psnr")):
        pytest.skip("ffmpeg lacks libvmaf and psnr")
    spec = ExpectedSpec.model_validate(cut_spec_dict())
    baseline_path = tmp_path / "with_ref.json"
    saved = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        reference_path=str(cut_video),
        save_baseline_path=str(baseline_path),
    )
    assert saved.baseline["saved"]
    doc = json.loads(baseline_path.read_text(encoding="utf8"))
    assert doc["reference"]["path"] == str(cut_video.resolve())
    assert len(doc["segment_metrics"]) == 3
    assert any(row.get("vmaf") is not None for row in doc["segment_metrics"]) or any(
        row.get("psnr_infinite") for row in doc["segment_metrics"]
    )
    compared = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        baseline_path=str(baseline_path),
    )
    assert compared.baseline["reference_kind"] == "baseline_reference"
    assert _by_id(compared)["baseline_segments"].status is QAStatus.PASS


@real_ffmpeg
def test_baseline_missing_file_raises(cut_video, tmp_path):
    with pytest.raises(QAError, match="baseline file not found"):
        run_qa(
            str(cut_video),
            ExpectedSpec.model_validate(cut_spec_dict()),
            thumbnail_count=0,
            run_asr=False,
            baseline_path=str(tmp_path / "does_not_exist.json"),
        )


@real_ffmpeg
def test_vlm_review_skips_without_api_key(cut_video, monkeypatch):
    monkeypatch.delenv("TELA_QA_VLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    run = run_qa(
        str(cut_video),
        ExpectedSpec.model_validate(cut_spec_dict()),
        thumbnail_count=0,
        run_asr=False,
        vlm_review=True,
    )
    assert run.vlm["requested"] is True
    assert run.vlm["status"] == "skipped"
    assert "API key" in (run.vlm["reason"] or "")
    check = _by_id(run)["vlm_review"]
    assert check.status is QAStatus.SKIP
    assert check.hard_fail is False
    assert "API key" in check.message
    report = build_report_dict(run)
    html = render_html_report(report, thumbnails=[])
    assert "no API key" in html
    assert run.status == "pass"


class FakeVlmReviewer:
    def __init__(self, score: float = 4.0, fail: bool = False):
        self.score = score
        self.fail = fail
        self.calls = 0

    def review(self, video_path, segments, tooling):
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider exploded")
        return {
            "requested": True,
            "status": "ok",
            "model": "fake-vlm",
            "segments": [
                {
                    "index": segment["index"],
                    "start_sec": segment["start_sec"],
                    "end_sec": segment["end_sec"],
                    "scores": {item_id: self.score for item_id, _desc in config.VLM_RUBRIC},
                    "notes": "looks fine",
                }
                for segment in segments
            ],
        }


@real_ffmpeg
def test_vlm_fake_reviewer_scores_in_report(cut_video, tmp_path):
    spec = ExpectedSpec.model_validate(cut_spec_dict())
    reviewer = FakeVlmReviewer(score=4.0)
    run = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        vlm_review=True,
        vlm_reviewer=reviewer,
    )
    assert reviewer.calls == 1
    assert run.vlm["status"] == "ok"
    assert run.vlm["model"] == "fake-vlm"
    assert run.vlm["summary"]["mean_score"] == pytest.approx(4.0)
    assert len(run.vlm["segments"]) == 3
    check = _by_id(run)["vlm_review"]
    assert check.status is QAStatus.PASS
    assert check.hard_fail is False
    report = build_report_dict(run)
    assert report["vlm"]["requested"] is True
    assert report["vlm"]["segments"][0]["score"] == pytest.approx(4.0)
    out_dir = tmp_path / "vlm_report"
    write_reports(report, out_dir=out_dir, thumbnails=[])
    html = (out_dir / "qa_report.html").read_text(encoding="utf8")
    assert "fake-vlm" in html
    assert "visual_quality" in html
    assert "looks fine" in html

    low = FakeVlmReviewer(score=2.0)
    run_low = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        vlm_review=True,
        vlm_reviewer=low,
    )
    low_check = _by_id(run_low)["vlm_review"]
    assert low_check.status is QAStatus.WARN
    assert low_check.hard_fail is False
    assert "below" in low_check.message
    assert run_low.status == "warn"

    failing = FakeVlmReviewer(fail=True)
    run_error = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        vlm_review=True,
        vlm_reviewer=failing,
    )
    error_check = _by_id(run_error)["vlm_review"]
    assert error_check.status is QAStatus.WARN
    assert "VLM review failed" in error_check.message
    assert run_error.vlm["status"] == "error"
    assert run_error.status == "warn"
