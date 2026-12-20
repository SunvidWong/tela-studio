"""Round-4 review follow-ups S1-S3 (issue #53)."""

from __future__ import annotations

import json
from difflib import SequenceMatcher

import pytest
from test_qa_support import make_video, real_ffmpeg, write_json, write_srt

import app.qa.asr as asr_module
from app.qa import config
from app.qa.asr import align_dialogue, reconcile_asr
from app.qa.cli import main
from app.qa.models import DialogueLine, ExpectedSpec, QAError, QAStatus, Thresholds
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


# ---------------------------------------------------------------------------
# P2-1: extra leading ASR segment + missing trailing line must not shift all
# ---------------------------------------------------------------------------


def test_asr_extra_leading_segment_and_missing_trailing_line_keep_in_tolerance():
    lines = [
        DialogueLine(id=str(i), start_sec=start, end_sec=start + 0.6, text=text)
        for i, (start, text) in enumerate(
            [
                (10.0, "one two three four five six seven eight"),
                (20.0, "one two three four five six seven nine"),
                (30.0, "one two three four five six seven ten"),
            ]
        )
    ]
    # ASR has an extra leading segment at 2 s and misses the final line at 30 s.
    segments = [
        {"start_sec": 2.0, "end_sec": 2.6, "text": "one two three four five six seven eight"},
        {"start_sec": 10.0, "end_sec": 10.6, "text": "one two three four five six seven nine"},
        {"start_sec": 20.0, "end_sec": 20.6, "text": "one two three four five six seven ten"},
    ]
    rows = align_dialogue(lines, segments, Thresholds())
    assert rows[0]["status"] == "pass" and rows[0]["actual_start_sec"] == 10.0
    assert rows[0]["offset_sec"] == 0.0
    assert rows[1]["status"] == "pass" and rows[1]["actual_start_sec"] == 20.0
    assert rows[1]["offset_sec"] == 0.0
    assert rows[2]["status"] == "warn"


# ---------------------------------------------------------------------------
# P2-2: near-simultaneous overlapping dialogue with reversed ASR order
# ---------------------------------------------------------------------------


class _StaticTranscriber:
    def __init__(self, segments):
        self.segments = segments

    def transcribe(self, path):
        return list(self.segments)


def test_asr_overlapping_dialogue_with_reversed_order_still_matches():
    lines = [
        DialogueLine(id="a", start_sec=1.0, end_sec=1.5, text="alpha one two"),
        DialogueLine(id="b", start_sec=1.1, end_sec=1.6, text="bravo three four"),
    ]
    segments = [
        {"start_sec": 1.0, "end_sec": 1.5, "text": "bravo three four"},
        {"start_sec": 1.1, "end_sec": 1.6, "text": "alpha one two"},
    ]
    rows = align_dialogue(lines, segments, Thresholds())
    assert [row["status"] for row in rows] == ["pass", "pass"]
    assert [row["actual_start_sec"] for row in rows] == [1.1, 1.0]
    assert [row["offset_sec"] for row in rows] == [0.1, -0.1]

    spec = ExpectedSpec.model_validate(
        {
            "schema_version": 1,
            "dialogue": [
                {"id": "a", "start_sec": 1.0, "end_sec": 1.5, "text": "alpha one two"},
                {"id": "b", "start_sec": 1.1, "end_sec": 1.6, "text": "bravo three four"},
            ],
        }
    )
    checks, _events = reconcile_asr(
        spec,
        Thresholds(hard_fail_asr=True),
        video_path="video.mp4",
        transcriber=_StaticTranscriber(segments),
    )
    assert checks[0].status is QAStatus.PASS


# ---------------------------------------------------------------------------
# P2-5: export timeline huge integers and YAML huge-integer ValueError
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["total_frames", "offset_frames", "effective_frames"])
def test_export_timeline_huge_frame_integers_are_qa_error_and_cli_exit2(
    field, tmp_path, capsys
):
    huge = 10**400
    timeline = {
        "fps": 24.0,
        "total_frames": 48,
        "total_duration_sec": 2.0,
        "clips": [
            {"name": "r1", "offset_frames": 0, "effective_frames": 48},
        ],
    }
    if field == "total_frames":
        timeline["total_frames"] = huge
    else:
        timeline["clips"][0][field] = huge
    path = tmp_path / f"huge_export_{field}.json"
    path.write_text(json.dumps(timeline), encoding="utf8")

    with pytest.raises(QAError, match="maximum sane frame count") as excinfo:
        load_spec(path)
    assert field in str(excinfo.value)
    rc = main(["--expected", str(path)])
    captured = capsys.readouterr()
    assert rc == config.EXIT_ERROR == 2
    assert field in captured.err
    assert "maximum sane frame count" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out


def test_yaml_huge_integer_is_qa_error_not_raw_value_error(tmp_path, capsys):
    body = "schema_version: 1\nduration_sec: " + "9" * 5000 + "\n"
    yaml_path = tmp_path / "huge.yaml"
    yaml_path.write_text(body, encoding="utf8")
    with pytest.raises(QAError, match="invalid YAML"):
        load_spec(yaml_path)
    rc = main(["--expected", str(yaml_path)])
    captured = capsys.readouterr()
    assert rc == config.EXIT_ERROR == 2
    assert "invalid YAML" in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out

    fallback = tmp_path / "huge.txt"
    fallback.write_text(body, encoding="utf8")
    with pytest.raises(QAError, match="neither valid JSON nor YAML"):
        load_spec(fallback)


# ---------------------------------------------------------------------------
# P2-6: normalization once + quick_ratio prefilter avoids full ratios
# ---------------------------------------------------------------------------


def test_asr_alignment_normalizes_once_and_prefilters_dissimilar_pairs(monkeypatch):
    calls = {"normalize": 0, "matcher": 0, "quick": 0, "ratio": 0}
    original_normalize = asr_module.normalize_text

    def counting_normalize(text):
        calls["normalize"] += 1
        return original_normalize(text)

    class CountingMatcher(SequenceMatcher):
        def __init__(self, *args, **kwargs):
            calls["matcher"] += 1
            super().__init__(*args, **kwargs)

        def quick_ratio(self):
            calls["quick"] += 1
            return super().quick_ratio()

        def ratio(self):
            calls["ratio"] += 1
            return super().ratio()

    monkeypatch.setattr(asr_module, "normalize_text", counting_normalize)
    monkeypatch.setattr(asr_module, "SequenceMatcher", CountingMatcher)
    n = 30
    lines = [
        DialogueLine(
            start_sec=i * 2.0,
            end_sec=i * 2.0 + 1.0,
            text=f"alpha beta gamma delta {i}",
        )
        for i in range(n)
    ]
    segments = [
        {
            "start_sec": i * 2.0,
            "end_sec": i * 2.0 + 1.0,
            "text": f"zeta omega sigma tau {i}",
        }
        for i in range(n)
    ]
    rows = align_dialogue(
        lines, segments, Thresholds(dialogue_similarity_threshold=0.8)
    )
    assert calls["normalize"] == len(lines) + len(segments)
    # The cheap bag upper bound prefilter skips nearly all SequenceMatcher
    # constructions (and therefore all full ratios) for dissimilar pairs.
    assert calls["matcher"] < n * n // 10
    assert calls["ratio"] < n * n // 10
    assert calls["quick"] <= calls["matcher"]
    assert all(row["status"] == "warn" for row in rows)


# ---------------------------------------------------------------------------
# R2-1: end-time offset must not shift the whole transcript
# ---------------------------------------------------------------------------


def test_asr_long_end_offsets_do_not_shift_monotonic_start_alignment():
    lines = [
        DialogueLine(id=str(i), start_sec=start, end_sec=start + 0.6, text=text)
        for i, (start, text) in enumerate(
            [
                (10.0, "one two three four five six seven eight"),
                (20.0, "one two three four five six seven nine"),
                (30.0, "one two three four five six seven ten"),
            ]
        )
    ]
    # Extra leading segment at 2 s, missing final line, and every ASR segment
    # ends 1 s late (start times are still correct for the in-tolerance pair).
    segments = [
        {"start_sec": 2.0, "end_sec": 3.6, "text": "one two three four five six seven eight"},
        {"start_sec": 10.0, "end_sec": 11.6, "text": "one two three four five six seven nine"},
        {"start_sec": 20.0, "end_sec": 21.6, "text": "one two three four five six seven ten"},
    ]
    rows = align_dialogue(lines, segments, Thresholds())
    assert rows[0]["actual_start_sec"] == 10.0
    assert rows[1]["actual_start_sec"] == 20.0
    assert rows[0]["offset_sec"] == 0.0 and rows[1]["offset_sec"] == 0.0
    # End offsets are reported as WARN, but the lines are aligned correctly.
    assert rows[0]["status"] == "warn" and rows[1]["status"] == "warn"
    assert "end offset" in rows[0]["message"] and "end offset" in rows[1]["message"]
    assert rows[2]["status"] == "warn"


# ---------------------------------------------------------------------------
# R2-2: export timeline fps as a numeric string stays accepted
# ---------------------------------------------------------------------------


def test_export_timeline_accepts_numeric_string_fps(tmp_path):
    # The string fps is the only fps source (no total_frames/duration fallback),
    # so this fails with "missing a usable fps value" if strings are rejected.
    payload = {
        "timeline": {
            "fps": "24",
            "clips": [
                {"name": "r1", "offset_frames": 0, "effective_frames": 48},
                {"name": "r2", "offset_frames": 48, "effective_frames": 48},
                {"name": "r3", "offset_frames": 96, "effective_frames": 48},
            ],
        }
    }
    loaded = load_spec(write_json(tmp_path / "string_fps.json", payload))
    assert loaded.source_format == "tela_export"
    assert loaded.spec.video.fps == 24.0
    assert loaded.spec.video.frame_count is None
    assert [(shot.id, shot.start_sec, shot.end_sec) for shot in loaded.spec.shots] == [
        ("r1", 0.0, 2.0),
        ("r2", 2.0, 4.0),
        ("r3", 4.0, 6.0),
    ]

    payload["timeline"]["fps"] = "24.0"
    loaded_decimal = load_spec(write_json(tmp_path / "decimal_string_fps.json", payload))
    assert loaded_decimal.spec.video.fps == 24.0
