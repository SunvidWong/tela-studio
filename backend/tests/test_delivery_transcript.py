"""Subtitles wrapping/gloss, Whisper CLI provider (env), dialogue alignment."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    SHOT,
    create_approved_cut,
    make_delivery_client,
    seed_render,
)

from app.delivery.subtitles import parse_ass_events, parse_srt, wrap_cue_text


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


LONG_LINE = (
    "Hello Ollie, today we are going to count the shiny shells on the sunny beach together."
)

_ISOLATED_HOST_ENV_VARS = (
    "TELA_WHISPER_CMD",
    "TELA_WHISPER_TIMEOUT",
    "TELA_VOICE_CLONE_ADAPTER_MODE",
    "TELA_VOICE_CLONE_CMD",
    "TELA_QWEN_TTS_CLONE_LANGUAGE",
    "TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY",
    "TELA_QWEN_TTS_CLONE_MODEL_DIR",
    "TELA_QWEN_TTS_CLONE_CMD",
    "TELA_TTS_CMD",
    "TELA_VOICE_DESIGN_CMD",
)


def _set_storyboard(client, beats):
    with client.app.state.db.write() as db:
        db.execute(
            "UPDATE shot SET storyboard_json=? WHERE id=?", (json.dumps({"beats": beats}), SHOT)
        )


def test_wrap_cue_text_rules():
    assert wrap_cue_text("Short line.", max_chars=42) == ["Short line."]
    lines = wrap_cue_text(LONG_LINE, max_chars=42, max_lines=2)
    assert len(lines) == 2
    assert all(len(line) <= 42 for line in lines) or len(lines[-1]) > 42
    assert " ".join(lines).split() == LONG_LINE.split()  # no words dropped
    long_word = "x" * 60
    parts = wrap_cue_text(long_word, max_chars=20, max_lines=4)
    assert parts and all(len(part) <= 20 for part in parts)
    assert "".join(parts) == long_word
    # max_lines caps the line count without losing tokens.
    capped = wrap_cue_text(LONG_LINE, max_chars=20, max_lines=2)
    assert len(capped) == 2
    assert " ".join(capped).split() == LONG_LINE.split()
    assert wrap_cue_text("", max_chars=42) == []


def test_subtitles_wrap_long_lines_and_render_chinese_gloss(dclient):
    _set_storyboard(
        dclient,
        [
            {
                "start_frame": 0,
                "end_frame": 147,
                "text": LONG_LINE,
                "text_zh": "哈囉 Ollie，今天我們一起來數沙灘上的貝殼。",
                "speaker": "Stella",
                "target": True,
            },
            {
                "start_frame": 147,
                "end_frame": 294,
                "text": "Great work today!",
                "speaker": "Ollie",
            },
        ],
    )
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "max_line_chars": 42, "max_lines": 2},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    cues = body["cues"]
    assert cues[0]["text"] == LONG_LINE  # English original stays authoritative
    assert len(cues[0]["wrapped"]) == 2
    assert cues[0]["gloss"] == "哈囉 Ollie，今天我們一起來數沙灘上的貝殼。"
    assert cues[1]["gloss"] is None
    assert body["gloss_count"] == 1
    assert body["line_wrap"] == {
        "max_line_chars": 42,
        "max_lines": 2,
        "include_gloss": True,
    }

    srt_text = Path(body["srt"]["path"]).read_text(encoding="utf8")
    parsed = parse_srt(srt_text)
    assert len(parsed) == 2
    first_block = parsed[0]["text"].split("\n")
    assert first_block[:-1] == cues[0]["wrapped"]
    assert first_block[-1] == cues[0]["gloss"]
    assert LONG_LINE not in first_block  # wrapped, not one long line
    assert "哈囉 Ollie" in srt_text
    assert srt_text.endswith("\n") and "\r\n" not in srt_text

    ass_text = Path(body["ass"]["path"]).read_text(encoding="utf8")
    events = parse_ass_events(ass_text)
    assert len(events) == 2
    assert "\\N" in events[0]["text"]
    assert "哈囉 Ollie" in events[0]["text"]
    assert events[0]["style"] == "Target"

    # Gloss can be switched off (English-only subtitles).
    english_only = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "include_gloss": False},
    )
    assert english_only.status_code == 200
    eo = english_only.json()
    assert eo["gloss_count"] == 0
    assert eo["cues"][0]["gloss"] is None
    english_srt = Path(eo["srt"]["path"]).read_text(encoding="utf8")
    assert "哈囉 Ollie" not in english_srt
    assert len(parse_srt(english_srt)) == 2
    assert LONG_LINE not in english_srt


def test_subtitles_structured_empty_and_no_source_422(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    with dclient.app.state.db.write() as db:
        db.execute("UPDATE shot SET storyboard_json=NULL WHERE id=?", (SHOT,))
    no_source = dclient.post(f"{BASE}/episodes/{EP}/subtitles", json={"cut_id": cut["id"]})
    assert no_source.status_code == 422
    assert no_source.json()["code"] == "no_script_lines"

    # Beats exist but carry no dialogue -> structured empty result, no invention.
    _set_storyboard(
        dclient,
        [{"start_frame": 0, "end_frame": 147, "speaker": "Stella"}],
    )
    empty = dclient.post(f"{BASE}/episodes/{EP}/subtitles", json={"cut_id": cut["id"]})
    assert empty.status_code == 200, empty.text
    body = empty.json()
    assert body["count"] == 0
    assert body["cues"] == []
    assert "no_script_lines_found" in body["warnings"]
    assert Path(body["srt"]["path"]).read_text(encoding="utf8") == ""


FAKE_WHISPER = """
import json, sys
audio = next((a for a in sys.argv[1:] if a.endswith(('.wav', '.mp4', '.m4a'))), '')
if 'fail' in audio:
    sys.stderr.write('boom')
    sys.exit(3)
print(json.dumps({"segments": [
    {"start": 0.35, "end": 5.9, "text": "hello ollie let us begin"},
    {"start": 6.2, "end": 12.0, "text": "great work today"},
]}))
"""


def _install_fake_whisper(client, monkeypatch, *, audio_name="final_mix.wav"):
    script = Path(client.tmp_path) / "fake_whisper.py"
    script.write_text(FAKE_WHISPER, encoding="utf8")
    audio = Path(client.tmp_path) / "probe_audio" / audio_name
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(b"RIFF-fake-audio")
    monkeypatch.setenv("TELA_WHISPER_CMD", f"{sys.executable} {script}")
    return audio


def test_whisper_cli_command_split_preserves_windows_paths(monkeypatch):
    from app.delivery import transcript

    monkeypatch.setattr(transcript, "_IS_WINDOWS", True)
    parts = transcript._split_command(
        r'D:\TelaStudio\app\.venv\Scripts\python.exe "D:\TelaStudio\temp\fake whisper.py"'
    )
    assert parts == [
        r"D:\TelaStudio\app\.venv\Scripts\python.exe",
        r"D:\TelaStudio\temp\fake whisper.py",
    ]
    provider = transcript.WhisperCliProvider(r"C:\Python314\python.exe C:\scripts\whisper_cli.py")
    assert provider.argv == [r"C:\Python314\python.exe", r"C:\scripts\whisper_cli.py"]

    # POSIX splitting behaviour is unchanged.
    monkeypatch.setattr(transcript, "_IS_WINDOWS", False)
    assert transcript._split_command('python "my script.py"') == ["python", "my script.py"]


def test_whisper_cli_provider_retimes_subtitles_and_feeds_dialogue_check(dclient, monkeypatch):
    cut = create_approved_cut(dclient, ("r1",))
    audio = _install_fake_whisper(dclient, monkeypatch)

    subtitles = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "retime": True, "language": "en", "audio_path": str(audio)},
    )
    assert subtitles.status_code == 200, subtitles.text
    body = subtitles.json()
    assert body["whisper"]["used"] is True
    assert body["whisper"]["source"] == "env.TELA_WHISPER_CMD"
    assert body["whisper"]["segments"] == 2
    assert body["whisper"]["matched"] == 2
    assert body["cues"][0]["start_sec"] == 0.35
    assert body["cues"][0]["end_sec"] == 5.9
    assert body["cues"][1]["start_sec"] == 6.2
    assert body["cues"][0]["meta"]["aligned"] == "whisper"
    # Text stays the script English original.
    assert [cue["text"] for cue in body["cues"]] == [
        "Hello Ollie, let us begin.",
        "Great work today!",
    ]
    assert body["alignment"]["transcript_source"] == "env.TELA_WHISPER_CMD"
    assert body["alignment"]["aligned_cues"] == 2
    assert body["alignment"]["audio_exists"] is True
    assert "00:00:00,350 --> 00:00:05,900" in Path(body["srt"]["path"]).read_text(
        encoding="utf8"
    )

    # Same provider drives dialogue-check (no fabricated transcript needed).
    check = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "language": "en", "audio_path": str(audio)},
    )
    assert check.status_code == 200, check.text
    doc = check.json()
    assert doc["whisper"]["source"] == "env.TELA_WHISPER_CMD"
    assert doc["whisper"]["used"] is True
    assert doc["passed"] is True
    assert doc["flags"] == []
    assert doc["auto_reject"] is False
    assert doc["timing"]["drift_flags"] == 0

    # The recorded check is aligned with the subtitles generated for this cut.
    alignment = doc["subtitle_alignment"]
    assert alignment["available"] is True
    assert alignment["consistent"] is True
    assert alignment["text_matched"] == 2
    # Subtitles were retimed to the ASR start (0.35s) vs the script window (0.0s).
    assert alignment["max_start_delta_sec"] == 0.35
    assert alignment["tolerance_sec"] == doc["timing"]["max_drift_sec"]
    assert alignment["cues"] == 2

    # A selected line that is missing from the ASR output is flagged, never rejected.
    flagged = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={
            "cut_id": cut["id"],
            "transcript": [
                {"start_sec": 0.3, "end_sec": 5.5, "text": "Hello Ollie let us begin"}
            ],
        },
    )
    assert flagged.status_code == 200
    flagged_doc = flagged.json()
    assert flagged_doc["passed"] is False
    assert flagged_doc["auto_reject"] is False
    types = [flag["type"] for flag in flagged_doc["flags"]]
    assert types[0] == "missing_line"
    assert "repeat_count_mismatch" in types
    assert all(flag["auto_reject"] is False for flag in flagged_doc["flags"])
    assert flagged_doc["flags"][0]["suggested_clip"]["end_sec"] > 6.0


def test_whisper_cli_provider_failure_is_503(dclient, monkeypatch):
    cut = create_approved_cut(dclient, ("r1",))
    failed_audio = _install_fake_whisper(dclient, monkeypatch, audio_name="fail.wav")
    response = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "audio_path": str(failed_audio)},
    )
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "transcriber_failed"
    assert "boom" in response.json()["details"]["detail"]

    monkeypatch.setenv("TELA_WHISPER_CMD", str(Path(dclient.tmp_path) / "no-such-whisper"))
    missing = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "audio_path": str(failed_audio)},
    )
    assert missing.status_code == 503
    assert missing.json()["code"] == "transcriber_failed"

    # Without any provider configured dialogue-check stays a 422 (never invents speech).
    monkeypatch.delenv("TELA_WHISPER_CMD", raising=False)
    none_provider = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check", json={"cut_id": cut["id"]}
    )
    assert none_provider.status_code == 422
    assert none_provider.json()["code"] == "transcriber_unavailable"


def test_subtitles_audio_path_defaults_to_latest_assembled_render(dclient):
    seed_render(dclient, "r1", path=str(dclient.tmp_path / "clips" / "r1.mp4"))
    cut = create_approved_cut(dclient, ("r1",))
    planned = dclient.post(
        f"{BASE}/episodes/{EP}/assemble", json={"cut_id": cut["id"]}
    )
    assert planned.status_code == 200
    subtitles = dclient.post(f"{BASE}/episodes/{EP}/subtitles", json={"cut_id": cut["id"]})
    assert subtitles.status_code == 200
    whisper = subtitles.json()["whisper"]
    assert whisper["used"] is False and whisper["source"] == "none"
    # No executed render yet -> points at the planned final mix location inside data_root.
    assert whisper["audio_path"].endswith("final_mix.wav")
    assert Path(whisper["audio_path"]).is_relative_to(dclient.tmp_path.resolve())
    assert whisper["audio_exists"] is False


def test_host_feature_env_is_cleared_by_conftest():
    leaked = [name for name in _ISOLATED_HOST_ENV_VARS if name in os.environ]
    assert leaked == []


def test_conftest_isolates_host_whisper_env_from_delivery_tests():
    """A host env.ps1 export of capability env must not leak into tests."""

    env = dict(os.environ)
    env["TELA_WHISPER_CMD"] = (
        f'"{sys.executable}" -c "import sys; sys.exit(1)" --audio {{audio}}'
    )
    env["TELA_WHISPER_TIMEOUT"] = "5"
    env["TELA_VOICE_CLONE_ADAPTER_MODE"] = "command"
    env["TELA_VOICE_CLONE_CMD"] = "no-such-clone --out-path {out_path}"
    env["TELA_QWEN_TTS_CLONE_LANGUAGE"] = "English"
    env["TELA_QWEN_TTS_CLONE_X_VECTOR_ONLY"] = "1"
    env["TELA_QWEN_TTS_CLONE_MODEL_DIR"] = "D:/fake-base"
    env["TELA_QWEN_TTS_CLONE_CMD"] = "no-such-qwen-clone"
    env["TELA_TTS_CMD"] = "no-such-tts"
    env["TELA_VOICE_DESIGN_CMD"] = "no-such-voice-design"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests/test_delivery_transcript.py"
            "::test_host_feature_env_is_cleared_by_conftest",
            "tests/test_delivery_transcript.py"
            "::test_subtitles_wrap_long_lines_and_render_chinese_gloss",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
