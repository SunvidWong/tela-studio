"""Tests for Review Center Q0/Q1/Q1a helpers and review records."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from app.audio.qa import (
    AudioMeasurements,
    FfmpegAudioProbe,
    ProbeErrorInfo,
    SilenceSegment,
)
from app.core.errors import Error
from app.reviews import migrations, repository
from app.reviews.models import ReviewGate, ReviewMode, ReviewStatus, ReviewVerdict
from app.reviews.q0 import run_q0_gate, validate_prompt_structure
from app.reviews.q1 import (
    VideoMeasurements,
    VideoProbeError,
    check_video_q1,
    run_q1_check,
)
from app.reviews.q1a import evaluate_q1a, run_q1a_check

GOOD_PROMPT = (
    "integrated_multimodal_description:\n"
    "3dsrx, Ollie hops across the sunny beach and spots a shell.\n"
    "overall_soundscape: gentle ocean waves and seagulls.\n"
    "non_diegetic_music: playful ukulele melody.\n"
    "timeline: beats 0-4s, 4-8s, 8-12.25s."
)


def _ensure(client):
    migrations.ensure_schema(client.app.state.db)


def _db_write(client, sql, params=()):
    with client.app.state.db.write() as db:
        return db.execute(sql, params)


def seed_prompt(client, prompt_id="p", **overrides):
    values = {
        "shot_id": "s",
        "type": "video",
        "status": "submitted",
        "prompt": GOOD_PROMPT,
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": "nonce-abc",
        "signature": "sig-xyz",
        "author_agent": "writer-bot",
        "model": "qwen3-vl:8b",
        "provider": "ollama",
        "request_id": "req-1",
        "expected_version": 1,
    }
    values.update(overrides)
    _ensure(client)
    with client.app.state.db.write() as db:
        exists = db.execute(
            "SELECT 1 FROM prompt_task WHERE id=?", (prompt_id,)
        ).fetchone()
        if exists:
            assignments = ", ".join(f"{key}=?" for key in values)
            db.execute(
                f"UPDATE prompt_task SET {assignments} WHERE id=?",
                (*values.values(), prompt_id),
            )
        else:
            columns = ", ".join(["id", *values.keys()])
            placeholders = ", ".join("?" for _ in range(len(values) + 1))
            db.execute(
                f"INSERT INTO prompt_task({columns}) VALUES({placeholders})",
                (prompt_id, *values.values()),
            )
    return prompt_id


def seed_render(client, render_id="r1", *, shot_id="s", prompt_id="p", version=1, path="clip.mp4"):
    _ensure(client)
    with client.app.state.db.write() as db:
        db.execute(
            "INSERT OR IGNORE INTO render(id,shot_id,prompt_id,version,path,status) VALUES(?,?,?,?,?,?)",
            (render_id, shot_id, prompt_id, version, path, "done"),
        )
    return render_id


def fetch(client, review_id):
    with client.app.state.db.connect() as db:
        row = repository.fetch_review_row(db, review_id)
        assert row is not None
        return repository.row_to_record(row)


# ---------------------------------------------------------------------------
# Q0 prompt gate
# ---------------------------------------------------------------------------


def test_q0_pass_and_record(client):
    seed_prompt(client)
    report = run_q0_gate(client.app.state.db, "p")
    assert report.gate is ReviewGate.Q0
    assert report.passed is True
    assert report.verdict is ReviewVerdict.PASS
    assert report.blocked is False
    assert report.review_id
    checks = {check.name: check.status.value for check in report.checks}
    assert checks == {
        "prompt_status": "pass",
        "source": "pass",
        "skill_version": "pass",
        "nonce_signature": "pass",
        "prompt_present": "pass",
        "structure": "pass",
        "voice_consent": "pass",
    }
    record = fetch(client, report.review_id)
    assert record.gate is ReviewGate.Q0
    assert record.subject_type.value == "prompt"
    assert record.subject_id == "p"
    assert record.status is ReviewStatus.DECIDED
    assert record.mode is ReviewMode.AUTO
    assert record.authoritative is True
    assert record.verdict is ReviewVerdict.PASS
    assert record.expected_version == 1
    assert record.evidence["blocked"] is False
    assert any(c["name"] == "structure" for c in record.evidence["checks"])

    dry = run_q0_gate(client.app.state.db, "p", record=False)
    assert dry.passed is True and dry.review_id is None


def test_q0_rejects_invalid_provenance_and_structure(client):
    cases = [
        {"source": "human"},
        {"skill_version": ""},
        {"nonce": ""},
        {"signature": ""},
        {"status": "open"},
        {"prompt": "integrated_multimodal_description: x\noverall_soundscape: y\nnon_diegetic_music: z\ntimeline: 0-10s"},
    ]
    for overrides in cases:
        seed_prompt(client, **overrides)
        report = run_q0_gate(client.app.state.db, "p", record=False)
        assert report.passed is False, overrides
        assert report.verdict is ReviewVerdict.FAIL
        assert report.blocked is True

    # Invalid provenance is recorded as a failed, blocked Q0 review.
    seed_prompt(client, source="manual")
    report = run_q0_gate(client.app.state.db, "p")
    assert report.blocked is True
    record = fetch(client, report.review_id)
    assert record.gate is ReviewGate.Q0
    assert record.verdict is ReviewVerdict.FAIL
    assert record.evidence["blocked"] is True
    failed = [c["name"] for c in record.evidence["checks"] if c["status"] == "fail"]
    assert failed == ["source"]


def test_q0_nonce_signature_verification_and_structure_error(client):
    seed_prompt(client)
    report = run_q0_gate(
        client.app.state.db, "p", record=False, verify_nonce="wrong-nonce"
    )
    failed = [c.name for c in report.checks if c.status.value == "fail"]
    assert failed == ["nonce_signature"]
    assert report.blocked is True

    report = run_q0_gate(
        client.app.state.db,
        "p",
        record=False,
        verify_nonce="nonce-abc",
        verify_signature="sig-xyz",
    )
    assert report.passed is True


def test_q0_external_dub_requires_voice_consent(client):
    seed_prompt(client)
    _db_write(client, "UPDATE series SET audio_policy='external_dub' WHERE id='a'")
    no_consent = run_q0_gate(client.app.state.db, "p", record=False)
    failed = [c.name for c in no_consent.checks if c.status.value == "fail"]
    assert failed == ["voice_consent"]
    assert no_consent.blocked is True

    with_consent = run_q0_gate(
        client.app.state.db, "p", record=False, voice_consent_ok=True
    )
    assert with_consent.passed is True

    _db_write(client, "UPDATE series SET audio_policy='native' WHERE id='a'")
    native = run_q0_gate(client.app.state.db, "p", record=False)
    assert native.passed is True


def test_q0_structure_validator_unit():
    assert validate_prompt_structure(GOOD_PROMPT) == []
    clock = (
        "integrated_multimodal_description: a\noverall_soundscape: b\n"
        "non_diegetic_music: c\n00:12.25"
    )
    assert validate_prompt_structure(clock) == []
    assert validate_prompt_structure("") == ["prompt is empty"]
    missing = validate_prompt_structure("integrated_multimodal_description: x 12.25s")
    assert any("missing required field" in error for error in missing)
    too_short = validate_prompt_structure(
        "integrated_multimodal_description: a\noverall_soundscape: b\n"
        "non_diegetic_music: c\n0-10s"
    )
    assert any("timeline must end at 12.25s" in error for error in too_short)
    too_long = validate_prompt_structure(
        "integrated_multimodal_description: a\noverall_soundscape: b\n"
        "non_diegetic_music: c\n0-13.5s"
    )
    assert any("timeline exceeds" in error for error in too_long)


def test_q0_missing_prompt_subject_404(client):
    with pytest.raises(Error) as excinfo:
        run_q0_gate(client.app.state.db, "missing", record=False)
    assert excinfo.value.code == "not_found"
    assert excinfo.value.status == 404


# ---------------------------------------------------------------------------
# Q1 video technical checks (injectable probe)
# ---------------------------------------------------------------------------


class FakeVideoProbe:
    def __init__(self, measurements):
        self.measurements = measurements

    def probe(self, path):
        return self.measurements


class RaisingVideoProbe:
    def probe(self, path):
        raise RuntimeError("video probe exploded")


def good_video(path="clip.mp4", **overrides):
    values = {
        "path": path,
        "decodable": True,
        "width": 1376,
        "height": 768,
        "frame_count": 294,
        "duration_sec": 12.25,
        "fps": 24.0,
        "has_audio_stream": True,
        "black_frames": 0,
        "frozen_frames": 0,
        "errors": (),
    }
    values.update(overrides)
    return VideoMeasurements(**values)


def test_q1_pass_records_review(client):
    seed_prompt(client)
    seed_render(client, "r1")
    report = run_q1_check(
        client.app.state.db,
        "render",
        "r1",
        probe=FakeVideoProbe(good_video()),
    )
    assert report.gate is ReviewGate.Q1
    assert report.passed is True
    assert report.verdict is ReviewVerdict.PASS
    assert report.blocked is False
    names = {check.name: check.status.value for check in report.checks}
    assert names == {
        "decodable": "pass",
        "resolution": "pass",
        "frame_count": "pass",
        "duration": "pass",
        "audio_stream": "pass",
        "black_frames": "pass",
        "frozen_frames": "pass",
        "probe_health": "pass",
    }
    record = fetch(client, report.review_id)
    assert record.gate is ReviewGate.Q1
    assert record.subject_type.value == "render"
    assert record.subject_id == "r1"
    assert record.status is ReviewStatus.DECIDED
    assert record.mode is ReviewMode.AUTO
    assert record.verdict is ReviewVerdict.PASS
    assert record.evidence["checks"][0]["name"] == "decodable"


def test_q1_failures_are_non_blocking(client):
    seed_render(client, "r1")
    bad = good_video(
        width=1280,
        height=720,
        frame_count=240,
        duration_sec=10.0,
        has_audio_stream=False,
        black_frames=2,
        frozen_frames=1,
    )
    report = run_q1_check(
        client.app.state.db, "render", "r1", probe=FakeVideoProbe(bad), record=False
    )
    assert report.verdict is ReviewVerdict.FAIL
    assert report.passed is False
    assert report.blocked is False  # Q1 never blocks rendering
    failed = {c.name for c in report.checks if c.status.value == "fail"}
    assert failed == {
        "resolution",
        "frame_count",
        "duration",
        "audio_stream",
        "black_frames",
        "frozen_frames",
    }

    recorded = run_q1_check(
        client.app.state.db, "render", "r1", probe=FakeVideoProbe(bad)
    )
    record = fetch(client, recorded.review_id)
    assert record.gate is ReviewGate.Q1
    assert record.verdict is ReviewVerdict.FAIL
    assert record.evidence["blocked"] is False


def test_q1_unsure_when_unmeasurable(client):
    seed_render(client, "r1")
    probe = FakeVideoProbe(
        VideoMeasurements(
            path="clip.mp4",
            errors=(VideoProbeError("ffprobe_missing", "ffprobe not found"),),
        )
    )
    report = run_q1_check(
        client.app.state.db, "render", "r1", probe=probe, record=False
    )
    assert report.verdict is ReviewVerdict.UNSURE
    assert report.passed is False
    assert report.blocked is False
    statuses = {c.name: c.status.value for c in report.checks}
    assert statuses["decodable"] == "unsure"
    assert statuses["probe_health"] == "unsure"
    assert "fail" not in statuses.values()

    # Default (no probe) must never pass.
    default_report = check_video_q1("clip.mp4")
    assert default_report.verdict is ReviewVerdict.UNSURE


def test_q1_probe_exception_and_missing_target(client):
    seed_render(client, "r1")
    report = check_video_q1("clip.mp4", probe=RaisingVideoProbe())
    assert report.verdict is ReviewVerdict.UNSURE
    probe_health = next(c for c in report.checks if c.name == "probe_health")
    assert probe_health.status.value == "unsure"
    assert "probe_exception" in probe_health.measured

    with pytest.raises(Error) as excinfo:
        run_q1_check(client.app.state.db, "render", "missing", record=False)
    assert excinfo.value.status == 404

    seed_render(client, "r2", path=None)
    with pytest.raises(Error) as excinfo:
        run_q1_check(client.app.state.db, "render", "r2", record=False)
    assert excinfo.value.status == 422


# ---------------------------------------------------------------------------
# Q1a audio technical checks (app.audio.qa fake probe / real ffmpeg)
# ---------------------------------------------------------------------------


class FakeAudioProbe:
    def __init__(self, measurements):
        self.measurements = measurements
        self.calls = []

    def probe(self, path):
        self.calls.append(path)
        return self.measurements


class RaisingAudioProbe:
    def probe(self, path):
        raise RuntimeError("audio probe exploded")


def good_audio(path="audio.wav", **overrides):
    values = {
        "path": path,
        "duration_sec": 12.2,
        "integrated_lufs": -16.0,
        "true_peak_db": -1.5,
        "loudness_range_lu": 5.0,
        "max_volume_db": -2.0,
        "mean_volume_db": -20.0,
        "silence_segments": (),
        "silence_available": True,
        "clipping_samples": 0,
        "has_audio_stream": True,
        "sample_rate": 48000,
        "channels": 2,
        "errors": (),
    }
    values.update(overrides)
    return AudioMeasurements(**values)


def test_q1a_pass_with_fake_probe(client):
    seed_prompt(client)
    seed_render(client, "r1", path="audio.wav")
    report = run_q1a_check(
        client.app.state.db, "render", "r1", probe=FakeAudioProbe(good_audio())
    )
    assert report.gate is ReviewGate.Q1A
    assert report.passed is True
    assert report.verdict is ReviewVerdict.PASS
    assert report.blocked is False
    assert report.needs_human_review is False
    names = {check.name: check.status.value for check in report.checks}
    assert names == {
        "audio_stream": "pass",
        "duration": "pass",
        "loudness_lufs": "pass",
        "true_peak": "pass",
        "silence": "pass",
        "clipping": "pass",
        "probe_health": "pass",
    }
    record = fetch(client, report.review_id)
    assert record.gate is ReviewGate.Q1A
    assert record.subject_type.value == "render"
    assert record.subject_id == "r1"
    assert record.status is ReviewStatus.DECIDED
    assert record.mode is ReviewMode.AUTO
    assert record.verdict is ReviewVerdict.PASS
    assert record.evidence["audio_report"]["status"] == "pass"
    assert record.evidence["blocked"] is False


def test_q1a_fail_is_non_blocking_and_not_listening(client):
    seed_prompt(client)
    seed_render(client, "r1", path="audio.wav")
    bad = good_audio(
        duration_sec=13.0,
        integrated_lufs=-10.0,
        true_peak_db=0.0,
        silence_segments=(SilenceSegment(1.0, 5.0, 4.0),),
        clipping_samples=5,
    )
    report = run_q1a_check(
        client.app.state.db, "render", "r1", probe=FakeAudioProbe(bad)
    )
    assert report.verdict is ReviewVerdict.FAIL
    assert report.passed is False
    assert report.blocked is False  # Q1a never blocks rendering/delivery
    assert report.needs_human_review is True
    assert report.evidence["listening_pronunciation_auto_reject"] is False
    failed = {c.name for c in report.checks if c.status.value == "fail"}
    assert failed == {
        "duration",
        "loudness_lufs",
        "true_peak",
        "silence",
        "clipping",
    }
    # No human-listening / pronunciation item is decided by Q1a.
    assert all(
        not any(word in c.name for word in ("pronunciation", "listening", "voice"))
        for c in report.checks
    )
    record = fetch(client, report.review_id)
    assert record.gate is ReviewGate.Q1A
    assert record.verdict is ReviewVerdict.FAIL
    assert record.evidence["blocked"] is False
    assert record.evidence["needs_human_review"] is True


def test_q1a_unsure_when_measurements_missing(client):
    seed_render(client, "r1", path="audio.wav")
    missing = AudioMeasurements(
        path="audio.wav",
        silence_available=False,
        errors=(ProbeErrorInfo("ffmpeg_missing", "ffmpeg not found"),),
    )
    report = run_q1a_check(
        client.app.state.db,
        "render",
        "r1",
        probe=FakeAudioProbe(missing),
        record=False,
    )
    assert report.verdict is ReviewVerdict.UNSURE
    assert report.passed is False
    assert report.blocked is False
    assert report.needs_human_review is True
    statuses = {c.name: c.status.value for c in report.checks}
    assert statuses["duration"] == "unsure"
    assert statuses["loudness_lufs"] == "unsure"
    assert statuses["true_peak"] == "unsure"
    assert statuses["silence"] == "unsure"
    assert statuses["clipping"] == "unsure"
    assert statuses["probe_health"] == "unsure"
    assert "fail" not in statuses.values()


def test_q1a_probe_exception_and_invalid_input(client):
    report = evaluate_q1a("audio.wav", probe=RaisingAudioProbe())
    assert report.gate is ReviewGate.Q1A
    assert report.verdict is ReviewVerdict.UNSURE
    probe_health = next(c for c in report.checks if c.name == "probe_health")
    assert probe_health.status.value == "unsure"

    with pytest.raises(Error) as excinfo:
        evaluate_q1a("audio.wav", expected_max_duration=0)
    assert excinfo.value.status == 422

    with pytest.raises(Error) as excinfo:
        run_q1a_check(client.app.state.db, "render", "missing", record=False)
    assert excinfo.value.status == 404


real_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="real ffmpeg/ffprobe not available",
)


@real_ffmpeg
def test_q1a_real_ffmpeg_tone(client, tmp_path):
    audio = tmp_path / "q1a tone.wav"
    subprocess.run(
        [
            shutil.which("ffmpeg"),
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2:sample_rate=48000",
            "-af",
            "loudnorm=I=-16:TP=-1:LRA=11",
            "-c:a",
            "pcm_s16le",
            str(audio),
            "-y",
        ],
        check=True,
        capture_output=True,
    )
    seed_render(client, "r1", path=str(audio))
    report = run_q1a_check(
        client.app.state.db,
        "render",
        "r1",
        probe=FfmpegAudioProbe(),
        record=False,
        expected_max_duration=2.5,
    )
    assert report.passed is True, [c.model_dump() for c in report.checks]
    statuses = {c.name: c.status.value for c in report.checks}
    assert statuses["duration"] == "pass"
    assert statuses["loudness_lufs"] == "pass"
    assert statuses["true_peak"] == "pass"
    assert statuses["clipping"] == "pass"
    assert statuses["probe_health"] == "pass"
