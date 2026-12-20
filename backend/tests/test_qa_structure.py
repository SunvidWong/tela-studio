"""Layer 2 edit-structure reconciliation tests (cuts, subtitles, audio, sync, ASR)."""

from __future__ import annotations

import pytest
from test_qa_support import (
    cut_spec_dict,
    make_av_onset_video,
    make_cut_sequence,
    make_embedded_subtitle_video,
    real_ffmpeg,
    write_srt,
)

from app.qa import cuts as cuts_mod
from app.qa.asr import align_dialogue, resolve_transcriber
from app.qa.ffmpeg import Tooling
from app.qa.models import DialogueLine, ExpectedSpec, QAStatus, Thresholds
from app.qa.pipeline import run_qa
from app.qa.subtitles import parse_ass_text, parse_srt_text


def _by_id(run):
    return {check.id: check for check in run.checks}


@pytest.fixture(scope="module")
def cut_video(tmp_path_factory):
    return make_cut_sequence(tmp_path_factory.mktemp("qa_cuts"))


@pytest.fixture(scope="module")
def av_video(tmp_path_factory):
    return make_av_onset_video(tmp_path_factory.mktemp("qa_av"))


@real_ffmpeg
def test_scene_cut_reconciliation_pass(cut_video):
    spec = ExpectedSpec.model_validate(cut_spec_dict())
    run = run_qa(str(cut_video), spec, thumbnail_count=0, run_asr=False)
    checks = _by_id(run)
    assert checks["scene_cuts"].status is QAStatus.PASS
    assert checks["scene_cuts"].hard_fail is False
    assert checks["transitions"].status is QAStatus.PASS
    assert run.events["cuts"]["detector"] in ("scdet", "scenedetect", "framediff")
    detected = run.detected_cuts
    assert len(detected) == 2
    assert detected[0]["time_sec"] == pytest.approx(2.0, abs=0.08)
    assert detected[1]["time_sec"] == pytest.approx(4.0, abs=0.08)
    rows = run.events["cuts"]["rows"]
    assert [row["status"] for row in rows] == ["pass", "pass"]
    assert all(row["offset_frames"] is not None for row in rows)
    assert run.status == "pass"


@real_ffmpeg
def test_scene_cut_missing_and_extra_fail(cut_video):
    missing_payload = cut_spec_dict()
    missing_payload["shots"] = [
        {"id": "s1", "start_sec": 0.0, "end_sec": 2.5, "transition": "cut"},
        {"id": "s2", "start_sec": 2.5, "end_sec": 4.0, "transition": "cut"},
        {"id": "s3", "start_sec": 4.0, "end_sec": 6.0, "transition": "cut"},
    ]
    run = run_qa(str(cut_video), ExpectedSpec.model_validate(missing_payload), thumbnail_count=0, run_asr=False)
    checks = _by_id(run)
    assert checks["scene_cuts"].status is QAStatus.FAIL
    assert checks["scene_cuts"].hard_fail is True
    assert checks["scene_cuts"].details["missing"] == 1
    assert checks["scene_cuts"].details["extra"] == 1
    failed_rows = [row for row in run.events["cuts"]["rows"] if row["status"] == "fail"]
    assert any(row["expected_sec"] == pytest.approx(2.5) for row in failed_rows)
    assert any(row["id"].startswith("extra_cut_") for row in failed_rows)
    assert run.status == "fail"

    extra_payload = cut_spec_dict()
    extra_payload["shots"] = [
        {"id": "s1", "start_sec": 0.0, "end_sec": 3.0, "transition": "cut"},
        {"id": "s2", "start_sec": 3.0, "end_sec": 6.0, "transition": "cut"},
    ]
    run_extra = run_qa(
        str(cut_video), ExpectedSpec.model_validate(extra_payload), thumbnail_count=0, run_asr=False
    )
    checks_extra = _by_id(run_extra)
    assert checks_extra["scene_cuts"].status is QAStatus.FAIL
    assert checks_extra["scene_cuts"].details["extra"] == 2
    assert any(row["id"].startswith("extra_cut_") for row in run_extra.events["cuts"]["rows"])


@real_ffmpeg
def test_soft_transition_reported_as_manual_warning(cut_video):
    payload = cut_spec_dict()
    payload["shots"][0]["transition"] = "dissolve"
    run = run_qa(str(cut_video), ExpectedSpec.model_validate(payload), thumbnail_count=0, run_asr=False)
    checks = _by_id(run)
    assert checks["scene_cuts"].status is QAStatus.PASS
    assert checks["transitions"].status is QAStatus.WARN
    assert checks["transitions"].hard_fail is False
    soft_rows = [row for row in run.events["cuts"]["rows"] if row["transition"] == "dissolve"]
    assert len(soft_rows) == 1
    assert soft_rows[0]["status"] == "warn"
    assert "manual review" in soft_rows[0]["message"]
    assert run.status == "warn"


@real_ffmpeg
def test_framediff_detector_fallback_and_unknown_mode(cut_video):
    spec = ExpectedSpec.model_validate(
        cut_spec_dict(thresholds={"cut_tolerance_frames": 1.5, "loudness_target_lufs": -14.0, "loudness_tolerance_lu": 1.5})
    )
    run = run_qa(
        str(cut_video),
        spec,
        thumbnail_count=0,
        run_asr=False,
        cut_detector="framediff",
    )
    assert run.events["cuts"]["detector"] == "framediff"
    assert len(run.detected_cuts) == 2
    assert _by_id(run)["scene_cuts"].status is QAStatus.PASS
    error_result = cuts_mod.detect_cuts(
        Tooling(),
        str(cut_video),
        24.0,
        Thresholds(),
        mode="nope",
    )
    assert error_result.error and "unknown cut detector" in error_result.error


@real_ffmpeg
def test_expected_cuts_explicit_override_shots(cut_video):
    payload = cut_spec_dict()
    payload["cuts"] = [
        {"id": "mid", "time_sec": 2.0, "transition": "cut"},
        {"id": "late", "time_sec": 4.0, "transition": "cut"},
    ]
    payload["shots"] = []
    run = run_qa(str(cut_video), ExpectedSpec.model_validate(payload), thumbnail_count=0, run_asr=False)
    assert _by_id(run)["scene_cuts"].status is QAStatus.PASS
    assert [row["id"] for row in run.events["cuts"]["rows"]] == ["mid", "late"]


@real_ffmpeg
def test_subtitle_sidecar_matches_and_mismatches(cut_video, tmp_path):
    payload = cut_spec_dict()
    payload["subtitles"] = [
        {"id": "sub1", "start_sec": 0.5, "end_sec": 1.5, "text": "Hello world"},
        {"id": "sub2", "start_sec": 2.5, "end_sec": 3.5, "text": "Second line"},
    ]
    spec = ExpectedSpec.model_validate(payload)
    good_srt = write_srt(
        tmp_path / "good.srt",
        [(0.5, 1.5, "Hello world"), (2.5, 3.5, "Second line")],
    )
    run = run_qa(str(cut_video), spec, thumbnail_count=0, run_asr=False, subtitle_path=str(good_srt))
    checks = _by_id(run)
    assert checks["subtitle_timing"].status is QAStatus.PASS
    rows = run.events["subtitles"]["rows"]
    assert len(rows) == 2
    assert all(row["status"] == "pass" for row in rows)
    assert rows[0]["text_similarity"] == 1.0
    assert run.events["subtitles"]["source"] == "sidecar"

    bad_srt = write_srt(tmp_path / "bad.srt", [(0.8, 1.5, "Completely different text")])
    run_bad = run_qa(str(cut_video), spec, thumbnail_count=0, run_asr=False, subtitle_path=str(bad_srt))
    checks_bad = _by_id(run_bad)
    assert checks_bad["subtitle_timing"].status is QAStatus.FAIL
    assert checks_bad["subtitle_timing"].hard_fail is True
    bad_rows = run_bad.events["subtitles"]["rows"]
    assert sum(1 for row in bad_rows if row["status"] == "fail") >= 2
    assert any("missing" in row["message"] for row in bad_rows)


@real_ffmpeg
def test_subtitle_no_source_is_warn_manual_and_embedded_works(cut_video, tmp_path):
    payload = cut_spec_dict()
    payload["subtitles"] = [{"id": "sub1", "start_sec": 0.5, "end_sec": 1.5, "text": "Hello world"}]
    spec = ExpectedSpec.model_validate(payload)
    run = run_qa(str(cut_video), spec, thumbnail_count=0, run_asr=False)
    checks = _by_id(run)
    assert checks["subtitle_timing"].status is QAStatus.WARN
    assert checks["subtitle_timing"].hard_fail is False
    assert "manual review" in checks["subtitle_timing"].message

    srt = write_srt(tmp_path / "embedded.srt", [(0.5, 1.5, "Hello world")])
    embedded = make_embedded_subtitle_video(tmp_path, srt, duration=3.0)
    run_embedded = run_qa(str(embedded), spec, thumbnail_count=0, run_asr=False)
    checks_embedded = _by_id(run_embedded)
    assert checks_embedded["subtitle_timing"].status is QAStatus.PASS
    assert run_embedded.events["subtitles"]["source"] == "embedded"
    assert run_embedded.events["subtitles"]["rows"][0]["status"] == "pass"


@real_ffmpeg
def test_audio_events_and_coarse_av_sync(av_video):
    spec_payload = {
        "schema_version": 1,
        "name": "av-sync",
        "duration_sec": 3.0,
        "video": {"width": 320, "height": 180, "fps": 24, "frame_count": 72, "has_audio": True},
        "thresholds": {
            "loudness_target_lufs": -28.9,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
        },
        "audio_events": [
            {"id": "vo", "kind": "dialogue", "start_sec": 1.0, "end_sec": 2.0, "text": "Hello world"},
            {"id": "bed", "kind": "music", "start_sec": 1.0, "end_sec": 2.0},
        ],
    }
    run = run_qa(str(av_video), ExpectedSpec.model_validate(spec_payload), thumbnail_count=0, run_asr=False)
    checks = _by_id(run)
    assert checks["audio_events"].status is QAStatus.PASS
    rows = run.events["audio_events"]["rows"]
    assert len(rows) == 2
    assert all(row["status"] == "pass" for row in rows)
    assert all(row["start_boundary_verified"] for row in rows)
    assert all(row["end_boundary_verified"] for row in rows)
    assert rows[0]["start_offset_sec"] == pytest.approx(0.0, abs=0.05)
    assert checks["audio_sync"].status is QAStatus.PASS
    sync_row = run.events["audio_sync"]["rows"][0]
    assert sync_row["onset_sec"] == pytest.approx(1.0, abs=0.05)
    assert abs(sync_row["offset_sec"]) <= 0.1

    shifted_payload = dict(spec_payload)
    shifted_payload["audio_events"] = [
        {"id": "vo", "kind": "dialogue", "start_sec": 1.3, "end_sec": 2.0, "text": "Hello world"},
        {"id": "bed", "kind": "music", "start_sec": 1.3, "end_sec": 2.0},
    ]
    shifted = run_qa(
        str(av_video), ExpectedSpec.model_validate(shifted_payload), thumbnail_count=0, run_asr=False
    )
    checks_shifted = _by_id(shifted)
    assert checks_shifted["audio_sync"].status is QAStatus.FAIL
    assert checks_shifted["audio_sync"].hard_fail is True
    assert shifted.events["audio_sync"]["rows"][0]["offset_sec"] < -0.2
    assert checks_shifted["audio_events"].status is QAStatus.FAIL
    assert shifted.events["audio_events"]["rows"][0]["start_offset_sec"] < -0.2


class FakeTranscriber:
    def __init__(self, segments, model_name="fake-whisper"):
        self.segments = segments
        self.model_name = model_name
        self.calls: list[str] = []

    def transcribe(self, path):
        self.calls.append(path)
        return list(self.segments)


@real_ffmpeg
def test_asr_alignment_pass_and_mismatch(av_video):
    payload = {
        "schema_version": 1,
        "duration_sec": 3.0,
        "video": {"width": 320, "height": 180, "fps": 24, "frame_count": 72, "has_audio": True},
        "thresholds": {
            "loudness_target_lufs": -28.9,
            "loudness_tolerance_lu": 1.5,
            "true_peak_max_db": -1.0,
            "hard_fail_asr": False,
        },
        "dialogue": [{"id": "line1", "start_sec": 1.0, "end_sec": 2.0, "text": "Hello world"}],
    }
    transcriber = FakeTranscriber([{"start_sec": 1.02, "end_sec": 1.98, "text": "hello world!"}])
    run = run_qa(
        str(av_video),
        ExpectedSpec.model_validate(payload),
        thumbnail_count=0,
        run_asr=True,
        transcriber=transcriber,
    )
    assert transcriber.calls == [str(av_video.resolve())]
    checks = _by_id(run)
    assert checks["asr_alignment"].status is QAStatus.PASS
    row = run.events["asr"]["rows"][0]
    assert row["similarity"] == 1.0
    assert row["wer"] == 0.0
    assert row["offset_sec"] == pytest.approx(0.02, abs=1e-3)
    assert run.events["asr"]["status"] == "ok"
    assert run.events["asr"]["summary"]["flagged"] == 0

    wrong = FakeTranscriber([{"start_sec": 2.5, "end_sec": 2.9, "text": "completely unrelated sentence"}])
    run_wrong = run_qa(
        str(av_video),
        ExpectedSpec.model_validate(payload),
        thumbnail_count=0,
        run_asr=True,
        transcriber=wrong,
    )
    checks_wrong = _by_id(run_wrong)
    assert checks_wrong["asr_alignment"].status is QAStatus.WARN
    assert checks_wrong["asr_alignment"].hard_fail is False
    assert run_wrong.events["asr"]["rows"][0]["status"] == "warn"

    payload_hard = dict(payload)
    payload_hard["thresholds"] = {**payload["thresholds"], "hard_fail_asr": True}
    empty = FakeTranscriber([])
    run_hard = run_qa(
        str(av_video),
        ExpectedSpec.model_validate(payload_hard),
        thumbnail_count=0,
        run_asr=True,
        transcriber=empty,
    )
    assert _by_id(run_hard)["asr_alignment"].status is QAStatus.FAIL
    assert _by_id(run_hard)["asr_alignment"].hard_fail is True


@real_ffmpeg
def test_asr_skip_paths(av_video, monkeypatch):
    payload = {
        "schema_version": 1,
        "duration_sec": 3.0,
        "thresholds": {"loudness_target_lufs": -28.9, "loudness_tolerance_lu": 1.5},
        "dialogue": [{"start_sec": 1.0, "end_sec": 2.0, "text": "Hello world"}],
    }
    spec = ExpectedSpec.model_validate(payload)
    disabled = run_qa(str(av_video), spec, thumbnail_count=0, run_asr=False)
    assert _by_id(disabled)["asr_alignment"].status is QAStatus.SKIP
    assert disabled.events["asr"]["reason"] == "disabled by --skip-asr"

    monkeypatch.setattr("app.qa.asr.importlib.util.find_spec", lambda name: None)
    transcriber, reason = resolve_transcriber(None)
    assert transcriber is None
    assert reason and "faster-whisper not installed" in reason

    no_dialogue = ExpectedSpec.model_validate({"duration_sec": 3.0})
    run_empty = run_qa(str(av_video), no_dialogue, thumbnail_count=0, run_asr=True)
    assert _by_id(run_empty)["asr_alignment"].status is QAStatus.SKIP
    assert run_empty.events["asr"]["reason"] == "no dialogue text in spec"


def test_align_dialogue_unit_missing_and_thresholds():
    lines = [
        DialogueLine(id="a", start_sec=0.0, end_sec=1.0, text="Hello there"),
        DialogueLine(id="b", start_sec=1.0, end_sec=2.0, text="Missing line"),
    ]
    thresholds = Thresholds(dialogue_similarity_threshold=0.7, dialogue_offset_tolerance_sec=0.5)
    rows = align_dialogue(
        lines,
        [{"start_sec": 0.1, "end_sec": 1.2, "text": "hello there"}],
        thresholds,
    )
    assert rows[0]["status"] == "pass"
    assert rows[0]["offset_sec"] == pytest.approx(0.1)
    assert rows[1]["status"] == "warn"
    assert "no confident match" in rows[1]["message"]


def test_subtitle_parsers_srt_and_ass():
    srt = (
        "1\n00:00:00,500 --> 00:00:01,500\n<i>Hello</i> world\n\n"
        "2\n00:00:02,000 --> 00:00:03,250\nLine two\n"
    )
    cues = parse_srt_text(srt)
    assert len(cues) == 2
    assert cues[0]["start_sec"] == pytest.approx(0.5)
    assert cues[0]["text"] == "Hello world"
    assert cues[1]["end_sec"] == pytest.approx(3.25)
    ass = (
        "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
        "Dialogue: 0,0:00:01.50,0:00:03.00,Default,,0,0,0,,{\\i1}Hi\\Nthere\n"
    )
    ass_cues = parse_ass_text(ass)
    assert len(ass_cues) == 1
    assert ass_cues[0]["start_sec"] == pytest.approx(1.5)
    assert "Hi" in ass_cues[0]["text"]
    with pytest.raises(ValueError):
        parse_srt_text("not a subtitle file")
