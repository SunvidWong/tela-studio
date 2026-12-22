"""Subtitle retiming tests (pure retiming, endpoint, dubbing integration)."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
from test_audio_api_support import (
    BASE,
    add_token,
    auth,
    create_voice,
    ctx,  # noqa: F401 (pytest fixture)
    headers,
    set_adapters,
)

from app.audio.subtitle_retime import (
    SubtitleRetimeError,
    render_cues_srt,
    retime_cues_to_durations,
)
from app.audio.timeline import SubtitleCue
from app.audio_api import AudioAdapters, FakeTranslator, FakeTTSProvider
from app.audio_api.adapters import TTSRequest


def _cues():
    return [
        SubtitleCue(index=0, start_sec=0.0, end_sec=2.0, text="Hello"),
        SubtitleCue(index=1, start_sec=3.0, end_sec=5.0, text="Middle"),
        SubtitleCue(index=2, start_sec=6.0, end_sec=8.0, text="End"),
    ]


def _write_wav(path: Path, duration_sec: float, sample_rate: int = 8000):
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(duration_sec * sample_rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * frames)
    return path


def test_retime_cues_uses_tts_durations_and_preserves_total():
    result = retime_cues_to_durations(
        _cues(),
        [1.5, 3.5, 1.0],
        total_duration_sec=10.0,
    )
    assert result.total_duration_sec == 10.0
    assert result.duration_source == "tts"
    assert result.duration_scale == 1.0
    assert [cue.index for cue in result.cues] == [0, 1, 2]
    assert result.cues[0].start_sec == pytest.approx(0.0)
    assert result.cues[0].end_sec == pytest.approx(1.5)
    assert result.cues[1].start_sec == pytest.approx(2.5)
    assert result.cues[1].end_sec == pytest.approx(6.0)
    assert result.cues[2].start_sec == pytest.approx(7.0)
    assert result.cues[2].end_sec == pytest.approx(8.0)
    assert result.speech_after_sec == pytest.approx(6.0)
    assert result.gap_total_sec == pytest.approx(4.0)
    for first, second in zip(result.cues, result.cues[1:], strict=False):
        assert first.end_sec <= second.start_sec + 1e-9
    for cue in result.cues:
        assert 0.0 <= cue.start_sec < cue.end_sec <= 10.0 + 1e-9
        assert cue.meta["retimed"] is True
    payload = result.to_dict()
    assert payload["cues"][0]["aligned"] == "tts"
    assert payload["cues"][0]["target_duration_sec"] == pytest.approx(1.5)
    srt = render_cues_srt(result.cues)
    assert "Hello" in srt and "--> 00:00:01,500" in srt


def test_retime_cues_scales_down_when_tts_exceeds_timeline():
    result = retime_cues_to_durations(
        _cues(),
        [3.0, 3.0, 3.0],
        total_duration_sec=5.0,
        min_cue_sec=0.05,
    )
    assert result.duration_scale == pytest.approx(5.0 / 9.0, rel=1e-4)
    assert result.speech_after_sec == pytest.approx(5.0, abs=1e-6)
    assert result.cues[-1].end_sec <= 5.0 + 1e-9
    for first, second in zip(result.cues, result.cues[1:], strict=False):
        assert first.end_sec <= second.start_sec + 1e-9


def test_retime_cues_missing_durations_mapping_and_validation():
    cues = _cues()
    result = retime_cues_to_durations(
        cues,
        {0: 1.0, 2: 2.0},
        total_duration_sec=10.0,
    )
    assert result.cues[1].end_sec - result.cues[1].start_sec == pytest.approx(2.0)
    with pytest.raises(SubtitleRetimeError):
        retime_cues_to_durations(cues, [1.0], total_duration_sec=10.0)
    with pytest.raises(SubtitleRetimeError):
        retime_cues_to_durations(cues, [1.0] * 3, total_duration_sec=0)
    with pytest.raises(SubtitleRetimeError):
        retime_cues_to_durations(cues, [1.0] * 3, total_duration_sec=10, min_cue_sec=0)
    with pytest.raises(SubtitleRetimeError):
        retime_cues_to_durations(cues, None, total_duration_sec=10, fallback_to_original=False)
    # Empty cue list is an identity retime.
    empty = retime_cues_to_durations([], [], total_duration_sec=3.0)
    assert empty.cues == () and empty.mode == "identity"


def test_retime_cues_whisper_segments_override_timing():
    result = retime_cues_to_durations(
        _cues(),
        [1.5, 3.5, 1.0],
        total_duration_sec=10.0,
        segments=[
            {"start_sec": 3.2, "end_sec": 4.2, "text": "Middle"},
            {"start_sec": 7.5, "end_sec": 8.5, "text": "End"},
        ],
        match_threshold=0.5,
    )
    assert result.mode == "whisper"
    assert result.whisper_matched == 2
    middle = result.cues[1]
    assert middle.start_sec == pytest.approx(3.2)
    assert middle.end_sec == pytest.approx(4.2)
    assert middle.meta["aligned"] == "whisper"
    end = result.cues[2]
    assert end.start_sec == pytest.approx(7.5)
    assert end.end_sec == pytest.approx(8.5)
    assert result.cues[0].end_sec <= middle.start_sec + 1e-9
    assert middle.end_sec <= end.start_sec + 1e-9
    assert result.cues[-1].end_sec <= 10.0 + 1e-9


class FakeTranscriber:
    name = "fake-whisper"

    def __init__(self, segments):
        self.segments = segments
        self.calls: list[str] = []

    def transcribe(self, path, language=None):
        self.calls.append(path)
        return self.segments


def test_retime_endpoint_with_audio_path_and_whisper(ctx, monkeypatch):
    monkeypatch.delenv("TELA_WHISPER_CMD", raising=False)
    _write_wav(ctx.tmp_path / "audio" / "line0.wav", 0.8)
    response = ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": [
                {"index": 0, "start_sec": 0.0, "end_sec": 2.0, "text": "Hello"},
                {"index": 1, "start_sec": 3.0, "end_sec": 5.0, "text": "Middle"},
            ],
            "durations": [{"index": 0, "audio_path": "audio/line0.wav"}, 1.5],
            "total_duration_sec": 6.0,
        },
        headers=auth(ctx, "producer"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["schema"] == "tela.audio.subtitles.retime.v1"
    assert body["total_duration_sec"] == 6.0
    assert body["cues"][0]["end_sec"] - body["cues"][0]["start_sec"] == pytest.approx(0.8, abs=0.01)
    assert body["cues"][1]["end_sec"] - body["cues"][1]["start_sec"] == pytest.approx(1.5)
    assert body["whisper"]["used"] is False

    # Transcript-based alignment.
    aligned = ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": [
                {"index": 0, "start_sec": 0.0, "end_sec": 2.0, "text": "Hello"},
                {"index": 1, "start_sec": 3.0, "end_sec": 5.0, "text": "Middle"},
            ],
            "durations": [1.0, 2.0],
            "total_duration_sec": 6.0,
            "transcript": [{"start": 2.6, "end": 4.1, "text": "Middle"}],
        },
        headers=auth(ctx, "producer"),
    )
    assert aligned.status_code == 200, aligned.text
    payload = aligned.json()
    assert payload["whisper"]["used"] is True and payload["whisper"]["matched"] == 1
    assert payload["cues"][1]["start_sec"] == pytest.approx(2.6)
    assert payload["cues"][1]["end_sec"] == pytest.approx(4.1)
    assert payload["cues"][1]["aligned"] == "whisper"

    # Injected whisper provider on disk audio path.
    transcriber = FakeTranscriber(
        [{"start": 2.7, "end": 4.0, "text": "Middle"}]
    )
    ctx.app.state.transcriber = transcriber
    whispered = ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": [
                {"index": 0, "start_sec": 0.0, "end_sec": 2.0, "text": "Hello"},
                {"index": 1, "start_sec": 3.0, "end_sec": 5.0, "text": "Middle"},
            ],
            "durations": [1.0, 2.0],
            "total_duration_sec": 6.0,
            "audio_path": "audio/line0.wav",
            "whisper": True,
        },
        headers=auth(ctx, "producer"),
    )
    assert whispered.status_code == 200, whispered.text
    assert whispered.json()["whisper"]["source"] == "whisper"
    assert whispered.json()["whisper"]["matched"] == 1
    assert transcriber.calls and transcriber.calls[0].endswith("line0.wav")

    # Errors / scopes.
    assert ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={"cues": [{"start_sec": 0, "end_sec": 1, "text": "Hi"}], "durations": [1]},
        headers=auth(ctx, "reader"),
    ).status_code == 403
    assert ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={"cues": [{"start_sec": 0, "end_sec": 1, "text": "Hi"}], "durations": [1]},
    ).status_code == 401
    assert ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={"cues": [{"start_sec": 0, "end_sec": 1, "text": "Hi"}]},
        headers=auth(ctx, "producer"),
    ).status_code == 200  # falls back to original durations
    assert ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": [{"start_sec": 0, "end_sec": 1, "text": "Hi"}],
            "durations": [1],
            "audio_path": "../outside.wav",
            "whisper": True,
        },
        headers=auth(ctx, "producer"),
    ).status_code == 422
    ctx.app.state.transcriber = None
    missing = ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": [{"start_sec": 0, "end_sec": 1, "text": "Hi"}],
            "durations": [1],
            "audio_path": "audio/line0.wav",
            "whisper": True,
        },
        headers=auth(ctx, "producer"),
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "transcriber_unavailable"


def test_dubbing_job_auto_retimes_subtitles_to_tts_durations(ctx):
    voice = create_voice(ctx)
    durations = {"你好！": 0.8, "看！一只小海星。": 1.5, "跟我念！海星！": 1.8}
    recorded: list[dict] = []

    def _duration(request: TTSRequest) -> float:
        recorded.append({"text": request.text, "index": request.index})
        return durations.get(request.text, 1.0)

    set_adapters(
        ctx,
        AudioAdapters(
            translator=FakeTranslator(
                {
                    "Hello!": "你好！",
                    "Look! A little starfish.": "看！一只小海星。",
                    "Say it with me! Starfish!": "跟我念！海星！",
                }
            ),
            tts=FakeTTSProvider(durations=_duration),
        ),
    )
    lines = [
        {"start_frame": 0, "end_frame": 72, "text": "Hello!", "speaker": "ollie"},
        {"start_frame": 96, "end_frame": 192, "text": "Look! A little starfish.", "speaker": "ollie"},
        {"start_frame": 192, "end_frame": 294, "text": "Say it with me! Starfish!", "speaker": "ollie"},
    ]
    response = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "source_language": "en",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": lines,
        },
        headers=headers(ctx, "producer", "dub-retime-1"),
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "succeeded"
    subtitles = job["subtitles"]
    assert subtitles["schema"] == "tela.audio.subtitles.retime.v1"
    assert subtitles["total_duration_sec"] == pytest.approx(12.25)
    assert subtitles["duration_source"] == "tts"
    assert subtitles["cue_count"] == 3
    assert subtitles["cues"][0]["end_sec"] - subtitles["cues"][0]["start_sec"] == pytest.approx(0.8)
    assert subtitles["cues"][1]["end_sec"] - subtitles["cues"][1]["start_sec"] == pytest.approx(1.5)
    assert subtitles["cues"][2]["end_sec"] - subtitles["cues"][2]["start_sec"] == pytest.approx(1.8)
    assert subtitles["cues"][-1]["end_sec"] <= 12.25 + 1e-9
    assert subtitles["cues"][0]["text"] == "你好！"
    assert all(item["subtitle"]["start_sec"] < item["subtitle"]["end_sec"] for item in job["results"])
    assert job["results"][1]["subtitle"]["start_sec"] == pytest.approx(subtitles["cues"][1]["start_sec"])
    srt_path = Path(subtitles["srt_path"])
    assert srt_path.is_file() and srt_path.is_relative_to(ctx.tmp_path)
    assert srt_path.read_text(encoding="utf8").count("-->") == 3
    sidecar = json.loads(Path(job["output"]["path"]).read_text(encoding="utf8"))
    assert sidecar["subtitles"]["srt_sha256"] == subtitles["srt_sha256"]
    assert sidecar["artifacts"]["subtitles"]["cue_count"] == 3
    assert len(job["stems"]) == 4  # existing stem contract unchanged (3 lines + dialogue)

    # Explicit transcript segments use Whisper alignment.
    aligned = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "source_language": "en",
            "translate": True,
            "voice_map": {"ollie": voice["id"]},
            "lines": lines,
            "subtitle_segments": [
                {"start_sec": 4.0, "end_sec": 5.2, "text": "看！一只小海星。"}
            ],
        },
        headers=headers(ctx, "producer", "dub-retime-2"),
    )
    assert aligned.status_code == 201, aligned.text
    aligned_body = aligned.json()
    assert aligned_body["subtitles"]["whisper_matched"] == 1
    assert aligned_body["subtitles"]["cues"][1]["aligned"] == "whisper"
    assert aligned_body["results"][1]["subtitle"]["start_sec"] == pytest.approx(4.0)

    # Retiming can be disabled.
    disabled = ctx.client.post(
        BASE + "/dubbing/jobs",
        json={
            "episode_id": "ep1",
            "script_version": 1,
            "target_language": "zh",
            "voice_map": {"ollie": voice["id"]},
            "lines": lines,
            "retime_subtitles": False,
        },
        headers=headers(ctx, "producer", "dub-retime-3"),
    )
    assert disabled.status_code == 201, disabled.text
    assert disabled.json()["subtitles"] is None
    assert "subtitles" not in disabled.json()["results"][0]


def test_retime_series_scoped_key_cannot_read_other_series_audio(ctx):
    _write_wav(ctx.tmp_path / "projects" / "s1" / "audio" / "a.wav", 0.8)
    _write_wav(ctx.tmp_path / "projects" / "s2" / "audio" / "b.wav", 0.8)
    add_token(ctx, "s1_only_retime", ["produce", "read"], series=["s1"])
    cues = [{"index": 0, "start_sec": 0.0, "end_sec": 2.0, "text": "Hi"}]
    denied = ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": cues,
            "durations": [{"index": 0, "audio_path": "projects/s2/audio/b.wav"}],
            "total_duration_sec": 2.0,
        },
        headers=auth(ctx, "s1_only_retime"),
    )
    assert denied.status_code == 403, denied.text
    whisper_denied = ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": cues,
            "durations": [0.8],
            "total_duration_sec": 2.0,
            "audio_path": "projects/s2/audio/b.wav",
            "whisper": True,
        },
        headers=auth(ctx, "s1_only_retime"),
    )
    assert whisper_denied.status_code == 403, whisper_denied.text
    allowed = ctx.client.post(
        BASE + "/audio/subtitles:retime",
        json={
            "cues": cues,
            "durations": [{"index": 0, "audio_path": "projects/s1/audio/a.wav"}],
            "total_duration_sec": 2.0,
        },
        headers=auth(ctx, "s1_only_retime"),
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["cues"][0]["end_sec"] - allowed.json()["cues"][0]["start_sec"] == pytest.approx(0.8, abs=0.01)
