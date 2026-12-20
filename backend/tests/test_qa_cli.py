"""CLI tests for app.qa (exit codes, JSON stdout, manifests, error handling)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from test_qa_support import (
    BACKEND_DIR,
    clean_spec_dict,
    make_black_silence_video,
    make_video,
    real_ffmpeg,
    write_json,
)

from app.qa.cli import main


@pytest.fixture(scope="module")
def clean_video(tmp_path_factory):
    return make_video(
        tmp_path_factory.mktemp("qa_cli_clean") / "clean.mp4", source="testsrc2", duration=2.0, loudnorm=True
    )


@pytest.fixture(scope="module")
def black_video(tmp_path_factory):
    return make_black_silence_video(tmp_path_factory.mktemp("qa_cli_black"))


@real_ffmpeg
def test_cli_json_success_writes_reports(clean_video, tmp_path, capsys):
    spec_path = write_json(tmp_path / "spec.json", clean_spec_dict())
    out_dir = tmp_path / "reports"
    rc = main(
        [
            str(clean_video),
            "--expected",
            str(spec_path),
            "--json",
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["status"] == "pass"
    assert report["score"] == 100
    assert report["expected"]["source_format"] == "generic"
    assert report["artifacts"]["json"] == str((out_dir / "qa_report.json").resolve())
    assert (out_dir / "qa_report.json").is_file()
    assert (out_dir / "qa_report.html").is_file()
    on_disk = json.loads((out_dir / "qa_report.json").read_text(encoding="utf8"))
    assert on_disk["status"] == "pass"
    assert "Tela Studio Video QA Report" in (out_dir / "qa_report.html").read_text(encoding="utf8")


@real_ffmpeg
def test_cli_text_output_and_failure_exit_code(clean_video, tmp_path, capsys):
    bad_spec = clean_spec_dict(duration_sec=5.0, video={"width": 640, "height": 360, "fps": 24})
    spec_path = write_json(tmp_path / "bad.json", bad_spec)
    out_dir = tmp_path / "fail_out"
    rc = main(
        [
            str(clean_video),
            "--expected",
            str(spec_path),
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "Status: FAIL" in captured.out
    assert "[FAIL]" in captured.out
    assert "HTML report" in captured.out
    report = json.loads((out_dir / "qa_report.json").read_text(encoding="utf8"))
    assert report["status"] == "fail"
    assert report["failure_count"] >= 2


@real_ffmpeg
def test_cli_fail_on_warn_and_threshold_overrides(clean_video, black_video, tmp_path, capsys):
    warn_spec = clean_spec_dict(
        name="black-warn",
        duration_sec=2.0,
        thresholds={
            "loudness_target_lufs": -22.5,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
            "hard_fail_black": False,
        },
    )
    spec_path = write_json(tmp_path / "warn.json", warn_spec)
    out_dir = tmp_path / "warn_out"
    rc = main(
        [
            str(black_video),
            "--expected",
            str(spec_path),
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
            "--json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert report["status"] == "warn"
    assert report["warning_count"] >= 1
    rc_strict = main(
        [
            str(black_video),
            "--expected",
            str(spec_path),
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
            "--json",
            "--fail-on-warn",
        ]
    )
    json.loads(capsys.readouterr().out)
    assert rc_strict == 1

    duration_spec = write_json(
        tmp_path / "duration.json",
        clean_spec_dict(duration_sec=2.2, video={"width": 320, "height": 180, "fps": 24, "frame_count": 48, "has_audio": True}),
    )
    rc_default = main(
        [
            str(clean_video),
            "--expected",
            str(duration_spec),
            "--out-dir",
            str(tmp_path / "dur_default"),
            "--thumbnails",
            "0",
            "--skip-asr",
            "--json",
        ]
    )
    default_report = json.loads(capsys.readouterr().out)
    assert rc_default == 1
    assert any(check["id"] == "duration" and check["status"] == "fail" for check in default_report["checks"])
    rc_override = main(
        [
            str(clean_video),
            "--expected",
            str(duration_spec),
            "--duration-tolerance",
            "0.3",
            "--out-dir",
            str(tmp_path / "dur_override"),
            "--thumbnails",
            "0",
            "--skip-asr",
            "--json",
        ]
    )
    override_report = json.loads(capsys.readouterr().out)
    assert rc_override == 0
    assert override_report["status"] == "pass"
    assert override_report["thresholds"]["duration_tolerance_sec"] == 0.3


@real_ffmpeg
def test_cli_delivery_manifest_supplies_video_path(clean_video, tmp_path, capsys):
    manifest = {
        "delivery_id": "dlv_test",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 2.0,
            "expected_frames": 48,
            "has_audio": True,
            "burned_in": False,
        },
        "deliverables": {"full_subs": {"path": str(clean_video)}},
        "cut": {"id": "cut1"},
    }
    manifest_path = write_json(tmp_path / "manifest.json", manifest)
    out_dir = tmp_path / "manifest_out"
    rc = main(
        [
            "--expected",
            str(manifest_path),
            "--json",
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert report["expected"]["source_format"] == "tela_delivery_manifest"
    assert report["video"]["path"] == str(clean_video.resolve())
    assert report["status"] == "pass"


@real_ffmpeg
def test_cli_vlm_review_without_key_returns_success(clean_video, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("TELA_QA_VLM_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    spec_path = write_json(tmp_path / "spec.json", clean_spec_dict())
    rc = main(
        [
            str(clean_video),
            "--expected",
            str(spec_path),
            "--vlm-review",
            "--json",
            "--out-dir",
            str(tmp_path / "vlm_out"),
            "--thumbnails",
            "0",
            "--skip-asr",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert report["vlm"]["requested"] is True
    assert report["vlm"]["status"] == "skipped"
    assert "API key" in report["vlm"]["reason"]


def test_cli_usage_and_input_errors(tmp_path, capsys):
    rc = main([])
    captured = capsys.readouterr()
    assert rc == 2
    assert "video path is required" in captured.err

    rc = main(["--expected", str(tmp_path / "missing_spec.json")])
    captured = capsys.readouterr()
    assert rc == 2
    assert "not found" in captured.err

    bad_spec = write_json(tmp_path / "bad_version.json", {"schema_version": 99})
    rc = main(["--expected", str(bad_spec)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "validation" in captured.err

    dummy = tmp_path / "dummy.mp4"
    dummy.write_bytes(b"not a real video")
    rc = main([str(dummy), "--ffprobe", "/nonexistent/ffprobe-qa-test", "--out-dir", str(tmp_path / "x")])
    captured = capsys.readouterr()
    assert rc == 2
    assert "ffprobe not found" in captured.err

    rc = main([str(dummy), "--loudness-tolerance", "-1"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "invalid threshold override" in captured.err


@real_ffmpeg
def test_cli_python_module_entrypoint_subprocess(clean_video, tmp_path):
    spec_path = write_json(tmp_path / "spec.json", clean_spec_dict())
    out_dir = tmp_path / "subproc_out"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(BACKEND_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.qa",
            str(clean_video),
            "--expected",
            str(spec_path),
            "--json",
            "--out-dir",
            str(out_dir),
            "--thumbnails",
            "0",
            "--skip-asr",
        ],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report["status"] == "pass"
    assert report["tool"]["name"] == "tela-video-qa"
    assert (out_dir / "qa_report.html").is_file()
