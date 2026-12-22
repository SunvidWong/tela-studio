"""Listen-back QA tests: ASR similarity, speech rate, audio health, endpoint."""

from __future__ import annotations

import wave
from pathlib import Path

import pytest
from test_audio_api_support import BASE, add_token, auth, ctx  # noqa: F401 (pytest fixture)

from app.audio.qa import AudioMeasurements, SilenceSegment
from app.audio_api.listen_qa import (
    ListenQaError,
    ListenQaThresholds,
    ListenQaUnavailable,
    run_listen_qa,
)


class FakeTranscriber:
    name = "fake-whisper"

    def __init__(self, segments):
        self.segments = segments
        self.calls: list[tuple[str, str | None]] = []

    def transcribe(self, path, language=None):
        self.calls.append((path, language))
        return self.segments


class FakeProbe:
    def __init__(self, measurements: AudioMeasurements):
        self.measurements = measurements
        self.calls: list[str] = []

    def probe(self, path: str) -> AudioMeasurements:
        self.calls.append(path)
        return self.measurements


def _passing(**overrides) -> AudioMeasurements:
    values = {
        "path": "line.wav",
        "duration_sec": 2.3,
        "integrated_lufs": -16.0,
        "true_peak_db": -1.5,
        "loudness_range_lu": 5.0,
        "max_volume_db": -2.0,
        "mean_volume_db": -20.0,
        "silence_segments": (),
        "silence_available": True,
        "clipping_samples": 0,
        "has_audio_stream": True,
        "sample_rate": 24000,
        "channels": 1,
        "errors": (),
    }
    values.update(overrides)
    return AudioMeasurements(**values)


def _write_wav(path: Path, duration_sec: float = 2.0, sample_rate: int = 8000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * int(duration_sec * sample_rate))
    return path


def test_listen_qa_passes_matching_asr():
    lines = [
        {"index": 0, "text": "Hello Ollie!", "duration_sec": 1.0},
        {"index": 1, "text": "Let us begin.", "duration_sec": 1.2},
    ]
    transcriber = FakeTranscriber(
        [
            {"start_sec": 0.0, "end_sec": 1.0, "text": "Hello Ollie"},
            {"start_sec": 1.1, "end_sec": 2.2, "text": "Let us begin"},
        ]
    )
    probe = FakeProbe(_passing())
    report = run_listen_qa(
        "line.wav",
        lines,
        transcriber=transcriber,
        probe=probe,
        language="en",
    )
    assert probe.calls == ["line.wav"]
    assert transcriber.calls == [("line.wav", "en")]
    assert report["schema"] == "tela.audio.listen_qa.v1"
    assert report["status"] == "pass"
    assert report["passed"] is True
    assert report["needs_human_review"] is False
    assert report["score"] >= 80
    assert report["checks"]["text"] == "pass"
    assert report["checks"]["coverage"] == "pass"
    assert report["checks"]["audio"] == "pass"
    assert report["text"]["similarity"] >= 0.9
    assert report["text"]["word_error_rate"] <= 0.2
    assert [line["matched"] for line in report["lines"]] == [True, True]
    assert all(line["similarity"] >= 0.8 for line in report["lines"])
    assert report["speech_rate"]["unit"] == "words_per_sec"
    assert report["speech_rate"]["overall"] == pytest.approx(5 / 2.2, rel=1e-2)
    assert report["issues"] == []
    assert report["audio"]["probe_ok"] is True


def test_listen_qa_flags_mismatch_truncation_and_audio_problems():
    lines = [
        {"index": 0, "text": "Hello Ollie!", "duration_sec": 1.0},
        {"index": 1, "text": "Let us begin.", "duration_sec": 1.2},
    ]
    transcriber = FakeTranscriber(
        [{"start_sec": 0.0, "end_sec": 1.0, "text": "Totally different words"}]
    )
    probe = FakeProbe(
        _passing(
            duration_sec=2.0,
            integrated_lufs=-32.0,
            true_peak_db=0.5,
            silence_segments=(SilenceSegment(0.0, 1.5, 1.5),),
            clipping_samples=4,
        )
    )
    report = run_listen_qa(
        "line.wav",
        lines,
        transcriber=transcriber,
        probe=probe,
        expected_total_duration_sec=5.0,
    )
    codes = {issue["code"] for issue in report["issues"]}
    assert report["status"] == "fail"
    assert report["passed"] is False
    assert report["needs_human_review"] is True
    assert "text_mismatch" in codes
    assert "line_missing" in codes or "truncation_suspected" in codes
    assert "truncation_suspected" in codes
    assert "audio_truncated" in codes
    assert "long_silence" in codes or "excessive_silence" in codes
    assert "clipping_detected" in codes
    assert "true_peak_exceeded" in codes
    assert "loudness_out_of_range" in codes
    assert report["checks"]["truncation"] == "fail"
    assert report["score"] < 60
    assert report["audio"]["silence_total_sec"] == pytest.approx(1.5)
    assert report["audio"]["clipping_samples"] == 4


def test_listen_qa_speech_rate_anomalies_and_cjk():
    fast_line = "one two three four five six seven eight nine ten eleven twelve"
    report = run_listen_qa(
        "fast.wav",
        [{"index": 0, "text": fast_line, "duration_sec": 1.0}],
        transcript=[{"start": 0.0, "end": 1.0, "text": fast_line}],
        probe=FakeProbe(_passing(duration_sec=1.0)),
        language="en",
    )
    codes = {issue["code"] for issue in report["issues"]}
    assert "speech_rate_fast" in codes
    assert report["checks"]["speech_rate"] == "warn"
    assert report["status"] in ("warn", "fail")
    assert report["lines"][0]["speech_rate"]["status"] == "fast"

    slow = run_listen_qa(
        "slow.wav",
        [{"index": 0, "text": "Hello", "duration_sec": 4.0}],
        transcript=[{"start": 0.0, "end": 4.0, "text": "Hello"}],
        probe=FakeProbe(_passing(duration_sec=4.0)),
        language="en",
    )
    assert any(issue["code"] == "speech_rate_slow" for issue in slow["issues"])
    assert slow["speech_rate"]["unit"] == "words_per_sec"

    zh_text = "今天我们一起学习英语吧"
    cjk = run_listen_qa(
        "zh.wav",
        [{"index": 0, "text": zh_text, "duration_sec": 0.7}],
        transcript=[{"start": 0.0, "end": 0.7, "text": zh_text}],
        probe=FakeProbe(_passing(duration_sec=0.7)),
        language="zh",
    )
    assert cjk["speech_rate"]["unit"] == "chars_per_sec"
    assert cjk["text"]["unit"] == "chars_per_sec"
    assert any(issue["code"] == "speech_rate_fast" for issue in cjk["issues"])
    assert cjk["text"]["similarity"] == 1.0


def test_listen_qa_errors_and_thresholds():
    with pytest.raises(ListenQaUnavailable):
        run_listen_qa("a.wav", ["Hi"], transcriber=None, transcript=None, probe=FakeProbe(_passing()))
    with pytest.raises(ListenQaError):
        run_listen_qa("a.wav", [], transcriber=FakeTranscriber([]), probe=FakeProbe(_passing()))
    with pytest.raises(ListenQaError):
        ListenQaThresholds.from_mapping({"min_similarity": 2})
    with pytest.raises(ListenQaError):
        run_listen_qa(
            "",
            ["Hi"],
            transcript=[{"start": 0, "end": 1, "text": "Hi"}],
            probe=FakeProbe(_passing()),
        )
    # Empty ASR output is a failure.
    report = run_listen_qa(
        "a.wav",
        ["Hello"],
        transcriber=FakeTranscriber([]),
        probe=FakeProbe(_passing()),
    )
    assert report["status"] == "fail"
    assert any(issue["code"] == "no_speech_recognized" for issue in report["issues"])
    # Custom strict speed threshold produces a warning.
    strict = run_listen_qa(
        "a.wav",
        [{"index": 0, "text": "Hello there friend", "duration_sec": 2.0}],
        transcript=[{"start": 0.0, "end": 2.0, "text": "Hello there friend"}],
        probe=FakeProbe(_passing(duration_sec=2.0)),
        language="en",
        thresholds={"max_words_per_sec": 1.0},
    )
    assert any(issue["code"] == "speech_rate_fast" for issue in strict["issues"])


def test_listen_qa_endpoint_with_injected_whisper_and_probe(ctx):
    _write_wav(ctx.tmp_path / "audio" / "line.wav", 1.0)
    ctx.app.state.audio_probe = FakeProbe(_passing(duration_sec=1.0))
    ctx.app.state.transcriber = FakeTranscriber(
        [{"start_sec": 0.0, "end_sec": 1.0, "text": "你好奥利"}]
    )
    response = ctx.client.post(
        BASE + "/audio/listen-qa",
        json={
            "audio_path": "audio/line.wav",
            "lines": [{"index": 0, "text": "你好，奥利！", "duration_sec": 1.0}],
            "language": "zh",
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == "tela.audio.listen_qa.v1"
    assert body["status"] == "pass"
    assert body["text"]["similarity"] >= 0.8
    assert body["transcript"]["source"] == "app.state.transcriber"

    # Explicit transcript works without an ASR provider.
    ctx.app.state.transcriber = None
    transcript = ctx.client.post(
        BASE + "/audio/listen-qa",
        json={
            "audio_path": "audio/line.wav",
            "lines": ["Hello"],
            "transcript": [{"start": 0.0, "end": 1.0, "text": "Hello"}],
            "language": "en",
        },
        headers=auth(ctx, "producer"),
    )
    assert transcript.status_code == 200, transcript.text
    assert transcript.json()["transcript"]["source"] == "request.transcript"

    missing_provider = ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "audio/line.wav", "lines": ["Hello"]},
        headers=auth(ctx, "producer"),
    )
    assert missing_provider.status_code == 422
    assert missing_provider.json()["code"] == "transcriber_unavailable"

    # Validation / auth / path policy.
    assert ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "audio/line.wav", "lines": ["Hello"]},
        headers=auth(ctx, "reader"),
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "audio/line.wav", "lines": ["Hello"]},
    ).status_code == 401
    assert ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "../outside.wav", "lines": ["Hello"]},
        headers=auth(ctx, "producer"),
    ).status_code == 422
    assert ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "audio/missing.wav", "lines": ["Hello"]},
        headers=auth(ctx, "producer"),
    ).status_code == 404
    assert ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "audio/line.wav", "lines": []},
        headers=auth(ctx, "producer"),
    ).status_code == 422


def test_listen_qa_series_scoped_key_cannot_read_other_series_audio(ctx):
    _write_wav(ctx.tmp_path / "projects" / "s1" / "audio" / "a.wav", 1.0)
    _write_wav(ctx.tmp_path / "projects" / "s2" / "audio" / "b.wav", 1.0)
    _write_wav(ctx.tmp_path / "audio" / "shared.wav", 1.0)
    ctx.app.state.audio_probe = FakeProbe(_passing(duration_sec=1.0))
    add_token(ctx, "s1_only_qa", ["produce", "read"], series=["s1"])
    payload = {
        "lines": ["Hello"],
        "transcript": [{"start": 0.0, "end": 1.0, "text": "Hello"}],
    }
    denied = ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "projects/s2/audio/b.wav", **payload},
        headers=auth(ctx, "s1_only_qa"),
    )
    assert denied.status_code == 403, denied.text
    outside = ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "audio/shared.wav", **payload},
        headers=auth(ctx, "s1_only_qa"),
    )
    assert outside.status_code == 403, outside.text
    allowed = ctx.client.post(
        BASE + "/audio/listen-qa",
        json={"audio_path": "projects/s1/audio/a.wav", **payload},
        headers=auth(ctx, "s1_only_qa"),
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["transcript"]["source"] == "request.transcript"
