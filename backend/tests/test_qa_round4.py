"""Round-4 review follow-ups S1-S3 (issue #53)."""

from __future__ import annotations

import json

import pytest
from test_qa_support import make_video, real_ffmpeg, write_json, write_srt

from app.qa import config
from app.qa.asr import align_dialogue
from app.qa.cli import main
from app.qa.models import DialogueLine, QAError, Thresholds
from app.qa.pipeline import run_qa
from app.qa.report import build_report_dict
from app.qa.spec import load_spec


@pytest.fixture(scope="module")
def silent_video(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("qa_r4_silent")
    return make_video(tmp / "silent.mp4", source="testsrc2", duration=2.0, freq=None, loudnorm=False)


# ---------------------------------------------------------------------------
# S1: shifted transcript with similar neighbouring lines stays monotonic
# ---------------------------------------------------------------------------


def test_asr_shifted_transcript_with_similar_lines_prefers_monotonic_order():
    lines = [
        DialogueLine(id="a", start_sec=3.0, end_sec=3.6, text="The quick brown fox jumps over"),
        DialogueLine(id="b", start_sec=7.0, end_sec=7.6, text="The quick brown fox jumps over the"),
    ]
    # Whole transcript shifted 2.5 s earlier (> half the 4 s sentence gap), and
    # both lines are similar enough to qualify for either segment.  Neighbour
    # times put segment 2 closer to line a (1.5 s vs 2.5 s), which the old
    # nearest-unused matching picked, crossing the alignment.
    segments = [
        {"start_sec": 4.5, "end_sec": 5.1, "text": "The quick brown fox jumps over the"},
        {"start_sec": 0.5, "end_sec": 1.1, "text": "The quick brown fox jumps over"},
    ]
    rows = align_dialogue(lines, segments, Thresholds())
    assert [row["id"] for row in rows] == ["a", "b"]
    assert [row["actual_start_sec"] for row in rows] == [0.5, 4.5]
    assert [row["actual_text"] for row in rows] == [
        "The quick brown fox jumps over",
        "The quick brown fox jumps over the",
    ]
    assert [row["offset_sec"] for row in rows] == [-2.5, -2.5]
    assert [row["status"] for row in rows] == ["warn", "warn"]

    # Segment input order must not matter (time-sorted matching).
    reversed_rows = align_dialogue(lines, list(reversed(segments)), Thresholds())
    assert [row["actual_start_sec"] for row in reversed_rows] == [0.5, 4.5]
    assert [row["offset_sec"] for row in reversed_rows] == [-2.5, -2.5]

    # With a wider offset tolerance the same monotonic pairing passes.
    tolerant = Thresholds(dialogue_offset_tolerance_sec=3.0)
    tolerant_rows = align_dialogue(lines, segments, tolerant)
    assert [row["status"] for row in tolerant_rows] == ["pass", "pass"]


# ---------------------------------------------------------------------------
# S2: manifest-mode JSON report counts file-backed expected subtitles
# ---------------------------------------------------------------------------


@real_ffmpeg
def test_manifest_report_expected_subtitle_count_is_not_zero(silent_video, tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    srt = write_srt(
        pkg / "EP01.srt",
        [(0.2, 0.8, "Hello world"), (1.0, 1.8, "Second line")],
    )
    manifest = {
        "delivery_id": "dlv_s2",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 2.0,
            "expected_frames": 48,
            "has_audio": False,
            "burned_in": False,
        },
        "deliverables": {
            "full_subs": {"path": str(silent_video)},
            "srt": {"relative": "EP01.srt"},
        },
        "cut": {"id": "cut1"},
    }
    manifest_path = write_json(pkg / "delivery_manifest.json", manifest)
    loaded = load_spec(manifest_path)
    assert loaded.spec.subtitles == []
    assert loaded.spec.subtitles_file == str(srt.resolve())

    run = run_qa(
        str(silent_video),
        loaded.spec,
        spec_info={
            "source_path": loaded.source_path,
            "source_format": loaded.source_format,
            "notes": loaded.notes,
        },
        thumbnail_count=0,
        run_asr=False,
        enable_thumbnails=False,
    )
    assert len(run.events["subtitles"]["expected"]) == 2
    report = build_report_dict(run, artifacts={"json": None, "html": None})
    assert report["expected"]["source_format"] == "tela_delivery_manifest"
    assert report["expected"]["subtitles"] == 2
    assert report["expected"]["subtitles_file"] == str(srt.resolve())


# ---------------------------------------------------------------------------
# S3: absurd manifest expected_frames is a clear QAError / CLI exit 2
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["expected_frames", "frame_count"])
def test_manifest_huge_frame_count_is_qa_error_and_cli_exit2(field, tmp_path, capsys):
    huge = 10**400
    manifest = {
        "delivery_id": "dlv_huge",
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
    manifest["video"][field] = huge
    manifest_path = tmp_path / f"huge_{field}.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf8")

    with pytest.raises(QAError, match="maximum sane frame count") as excinfo:
        load_spec(manifest_path)
    assert field in str(excinfo.value)
    rc = main(["--expected", str(manifest_path)])
    captured = capsys.readouterr()
    assert rc == config.EXIT_ERROR == 2
    assert "error:" in captured.err
    assert field in captured.err
    assert "maximum sane frame count" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


def test_manifest_frame_count_boundary_accepts_sane_value(tmp_path):
    manifest = {
        "delivery_id": "dlv_bound",
        "episode_id": "EP01",
        "video": {
            "expected_duration_sec": 3600.0,
            "expected_frames": config.MAX_SANE_FRAME_COUNT,
            "has_audio": False,
            "burned_in": False,
        },
        "deliverables": {"full_subs": {"path": str(tmp_path / "video.mp4")}},
        "cut": {"id": "cut1"},
    }
    loaded = load_spec(write_json(tmp_path / "manifest.json", manifest))
    assert loaded.spec.video.frame_count == config.MAX_SANE_FRAME_COUNT

    with pytest.raises(QAError, match="maximum sane frame count"):
        manifest["video"]["expected_frames"] = config.MAX_SANE_FRAME_COUNT + 1
        load_spec(write_json(tmp_path / "manifest_over.json", manifest))


def test_generic_spec_huge_frame_count_is_rejected_with_qa_error(tmp_path):
    spec_path = write_json(
        tmp_path / "generic.json",
        {"schema_version": 1, "video": {"frame_count": 10**400}},
    )
    with pytest.raises(QAError, match="frame_count"):
        load_spec(spec_path)
