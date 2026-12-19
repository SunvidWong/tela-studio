import json
import re
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    SHOT,
    create_approved_cut,
    create_cut,
    make_delivery_client,
    seed_render,
)

from app.delivery.subtitles import (
    format_ass_time,
    format_srt_time,
    parse_ass_events,
    parse_srt,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


def test_subtitles_srt_ass_burn_and_versioning(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    payload = {
        "cut_id": cut["id"],
        "retime": True,
        "target_sentences": ["Great work today!"],
        "orientation": "landscape",
    }
    response = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json=payload,
        headers={"Idempotency-Key": "sub-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == 1
    assert body["count"] == 2
    assert body["cut_id"] == cut["id"]
    assert body["cut_version"] == cut["version"]
    assert body["retime"] is True
    # Text always comes from the script English original.
    assert [cue["text"] for cue in body["cues"]] == [
        "Hello Ollie, let us begin.",
        "Great work today!",
    ]
    assert body["target_indices"] == [0, 1]

    srt_path = Path(body["srt"]["path"])
    ass_path = Path(body["ass"]["path"])
    assert srt_path.is_file() and ass_path.is_file()
    assert srt_path.is_relative_to(dclient.tmp_path)
    assert ass_path.is_relative_to(dclient.tmp_path)
    assert srt_path.suffix == ".srt" and ass_path.suffix == ".ass"

    srt_text = srt_path.read_text(encoding="utf8")
    parsed_srt = parse_srt(srt_text)
    assert [cue["index"] for cue in parsed_srt] == [1, 2]
    assert [cue["text"] for cue in parsed_srt] == [
        "Hello Ollie, let us begin.",
        "Great work today!",
    ]
    assert re.search(r"\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}", srt_text)
    assert parsed_srt[0]["start_sec"] == 0.0
    assert parsed_srt[0]["end_sec"] == 6.125
    assert parsed_srt[1]["start_sec"] == 6.125
    assert parsed_srt[1]["end_sec"] == 12.25

    ass_text = ass_path.read_text(encoding="utf8")
    assert "[Script Info]" in ass_text and "[V4+ Styles]" in ass_text
    assert "[Events]" in ass_text
    assert "PlayResX: 1376" in ass_text and "PlayResY: 768" in ass_text
    assert "Style: Default," in ass_text and "Style: Target," in ass_text
    assert "&H0000FFFF" in ass_text  # yellow target highlight BGR
    events = parse_ass_events(ass_text)
    assert len(events) == 2
    assert [event["text"] for event in events] == [
        "Hello Ollie, let us begin.",
        "Great work today!",
    ]
    assert [event["style"] for event in events] == ["Target", "Target"]
    assert re.match(r"^\d+:\d{2}:\d{2}\.\d{2}$", events[0]["start"])
    assert events[0]["start_sec"] == 0.0
    assert events[0]["end_sec"] == 6.13

    burn = body["burn_in"]
    assert burn["enabled"] is True
    assert burn["orientation"] == "landscape"
    assert burn["safe_area"]["margin_x"] == 60
    assert burn["safe_area"]["margin_y"] == 40
    assert burn["font_family"] == "Arial"
    assert burn["highlight_color"] == "#FFFF00"
    assert "ass='" in burn["video_filter"]
    assert "ffmpeg" == burn["ffmpeg_burn_command"][0]
    assert "-vf" in burn["ffmpeg_burn_command"]
    assert burn["output_video"].endswith("EP01_full_subs.mp4")

    # Artifact download / metadata endpoints and checksums.
    srt_download = dclient.get(body["srt"]["url"])
    assert srt_download.status_code == 200
    assert srt_download.text == srt_text
    ass_download = dclient.get(body["ass"]["url"])
    assert ass_download.status_code == 200
    assert ass_download.text == ass_text
    meta = dclient.get(
        f"{BASE}/episodes/{EP}/artifacts/{body['srt']['artifact_id']}"
    )
    assert meta.status_code == 200 and meta.json()["kind"] == "srt"
    assert meta.json()["metadata"]["count"] == 2

    # Idempotency-Key replay returns identical result without creating files.
    replay = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json=payload,
        headers={"Idempotency-Key": "sub-1"},
    )
    assert replay.status_code == 200
    assert replay.json()["version"] == 1
    assert replay.json()["srt"]["path"] == body["srt"]["path"]
    conflict = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json=payload | {"orientation": "portrait"},
        headers={"Idempotency-Key": "sub-1"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    # New version never overwrites the old files.
    second = dclient.post(f"{BASE}/episodes/{EP}/subtitles", json=payload)
    assert second.status_code == 200
    second_body = second.json()
    assert second_body["version"] == 2
    assert second_body["srt"]["path"] != body["srt"]["path"]
    assert second_body["ass"]["path"] != body["ass"]["path"]
    assert Path(body["srt"]["path"]).read_text(encoding="utf8") == srt_text
    assert Path(body["ass"]["path"]).read_text(encoding="utf8") == ass_text
    assert Path(second_body["srt"]["path"]).is_file()

    # Formatter sanity checks.
    assert format_srt_time(3661.5) == "01:01:01,500"
    assert format_ass_time(3661.5) == "1:01:01.50"


def test_subtitles_portrait_safe_area_and_burn_options(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={
            "cut_id": cut["id"],
            "burn_in": {
                "enabled": True,
                "orientation": "portrait",
                "safe_area": {
                    "width": 1080,
                    "height": 1920,
                    "margin_x": 80,
                    "margin_y": 120,
                },
                "font_family": "DejaVu Sans",
                "font_size": 52,
                "highlight_color": "#FF0000",
            },
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    burn = body["burn_in"]
    assert burn["orientation"] == "portrait"
    assert burn["safe_area"]["width"] == 1080
    assert burn["safe_area"]["height"] == 1920
    assert burn["font_family"] == "DejaVu Sans"
    assert burn["font_size"] == 52
    assert burn["highlight_color"] == "#FF0000"
    ass_text = Path(body["ass"]["path"]).read_text(encoding="utf8")
    assert "PlayResX: 1080" in ass_text and "PlayResY: 1920" in ass_text
    assert ",80,80,120,1" in ass_text
    assert "&H000000FF" in ass_text  # red in ASS BGR

    disabled = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "burn_in": False},
    )
    assert disabled.status_code == 200
    disabled_burn = disabled.json()["burn_in"]
    assert disabled_burn["enabled"] is False
    assert disabled_burn["video_filter"] is None
    assert disabled_burn["ffmpeg_burn_command"] is None
    # SRT/ASS are still generated when burn-in is disabled.
    assert Path(disabled.json()["ass"]["path"]).is_file()


def test_subtitles_retime_trim_reorder_and_whisper_hook(dclient):
    # Two shots: s1-01 has the fixture storyboard, s1-02 has one line.
    with dclient.app.state.db.write() as db:
        db.execute(
            "INSERT INTO shot(id,episode_id,status,storyboard_json) VALUES('s1-02',?,?,?)",
            (
                EP,
                "ready",
                json.dumps(
                    {
                        "beats": [
                            {
                                "start_frame": 0,
                                "end_frame": 294,
                                "text": "Second shot line.",
                            }
                        ]
                    }
                ),
            ),
        )
    seed_render(dclient, "r1", shot_id=SHOT, path=str(dclient.tmp_path / "r1.mp4"))
    seed_render(dclient, "r2", shot_id="s1-02", path=str(dclient.tmp_path / "r2.mp4"))
    cut = create_approved_cut(
        dclient,
            ("r2", "r1"),
        clips=[
            {"render_id": "r2", "trim_head_frames": 48},  # 2s head trim
            {"render_id": "r1", "trim_head_frames": 24},  # 1s head trim
        ],
    )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "retime": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    cues = body["cues"]
    # Edited order: r2 placed first at 0 with 10.25s remaining, then r1.
    assert len(cues) == 3
    assert cues[0]["text"] == "Second shot line."
    assert cues[0]["start_sec"] == 0.0
    assert cues[0]["end_sec"] == 10.25
    assert cues[0]["segment_id"] == "r2"
    assert cues[1]["text"] == "Hello Ollie, let us begin."
    assert cues[1]["start_sec"] == 10.25
    assert cues[1]["end_sec"] == 15.375
    assert cues[2]["text"] == "Great work today!"
    assert cues[2]["start_sec"] == 15.375
    assert cues[2]["end_sec"] == 21.5
    assert body["total_duration_sec"] == 21.5
    assert body["beats_origin"] == "storyboard"

    # retime=False keeps source-window times instead of edited offsets.
    raw = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "retime": False},
    )
    assert raw.status_code == 200
    raw_cues = raw.json()["cues"]
    r2_cue = next(c for c in raw_cues if c["segment_id"] == "r2")
    assert r2_cue["start_sec"] == 0.0 and r2_cue["end_sec"] == 12.25
    r1_cues = [c for c in raw_cues if c["segment_id"] == "r1"]
    assert r1_cues[0]["start_sec"] == 0.0 and r1_cues[0]["end_sec"] == 6.125

    # Injectable fake Whisper: timings come from ASR, text stays script English.
    class FakeWhisper:
        def __init__(self):
            self.calls = []

        def transcribe(self, path, language=None):
            self.calls.append((path, language))
            return {
                "segments": [
                    {
                        "start": 0.4,
                        "end": 2.2,
                        "text": "SECOND SHOT LINE",
                    },
                    {
                        "start": 10.6,
                        "end": 12.0,
                        "text": "hello ollie let us begin",
                    },
                    {
                        "start": 15.8,
                        "end": 19.5,
                        "text": "GREAT WORK TODAY",
                    },
                ]
            }

    fake = FakeWhisper()
    dclient.app.state.whisper = fake
    whispered = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "retime": True, "language": "en"},
    )
    assert whispered.status_code == 200, whispered.text
    wb = whispered.json()
    assert wb["whisper"]["used"] is True
    assert wb["whisper"]["source"] == "app.state.whisper"
    assert wb["whisper"]["segments"] == 3
    assert wb["whisper"]["matched"] == 3
    assert [cue["text"] for cue in wb["cues"]] == [
        "Second shot line.",
        "Hello Ollie, let us begin.",
        "Great work today!",
    ]
    assert wb["cues"][0]["start_sec"] == 0.4
    assert wb["cues"][0]["end_sec"] == 2.2
    assert wb["cues"][1]["start_sec"] == 10.6
    assert wb["cues"][1]["end_sec"] == 12.0
    assert wb["cues"][2]["start_sec"] == 15.8
    assert wb["cues"][2]["end_sec"] == 19.5
    assert all(cue["meta"]["aligned"] == "whisper" for cue in wb["cues"])
    assert fake.calls and fake.calls[0][1] == "en"
    srt_text = Path(wb["srt"]["path"]).read_text(encoding="utf8")
    assert "SECOND SHOT LINE" not in srt_text
    assert "Second shot line." in srt_text
    assert "00:00:00,400 --> 00:00:02,200" in srt_text

    # Explicit request transcript overrides the injected hook.
    override = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={
            "cut_id": cut["id"],
            "retime": True,
            "transcript": [
                {"start_sec": 0.2, "end_sec": 1.0, "text": "Second shot line."},
                {"start_sec": 10.5, "end_sec": 11.5, "text": "Hello Ollie let us begin"},
                {
                    "start_sec": 16.0,
                    "end_sec": 18.0,
                    "text": "Great work today",
                },
            ],
        },
    )
    assert override.status_code == 200
    ob = override.json()
    assert ob["whisper"]["source"] == "request.transcript"
    assert ob["cues"][0]["start_sec"] == 0.2 and ob["cues"][0]["end_sec"] == 1.0
    assert ob["cues"][2]["start_sec"] == 16.0


def test_subtitles_input_variants_and_errors(dclient):
    # Explicit lines without any cut works.
    response = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={
            "lines": [
                {"text": "Line one.", "start_sec": 0.0, "end_sec": 2.0},
                {"text": "Line two.", "start_sec": 2.0, "end_sec": 4.0},
            ]
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["cut_id"] is None
    assert [cue["text"] for cue in body["cues"]] == ["Line one.", "Line two."]
    assert body["cues"][1]["start_sec"] == 2.0

    script_response = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={
            "script": {
                "beats": [
                    {"start_frame": 0, "end_frame": 24, "text": "From script."}
                ]
            },
            "fps": 24,
        },
    )
    assert script_response.status_code == 200
    assert script_response.json()["cues"][0]["text"] == "From script."
    assert script_response.json()["beats_origin"] == "request.script"

    overlapping = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={
            "beats": [
                {"start_frame": 0, "end_frame": 100, "text": "A"},
                {"start_frame": 50, "end_frame": 150, "text": "B"},
            ]
        },
    )
    assert overlapping.status_code == 422
    assert overlapping.json()["code"] == "invalid_script"

    missing_cut = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles", json={"cut_id": "nope"}
    )
    assert missing_cut.status_code == 404

    cut = create_cut(dclient, ("r1",))
    invalid = dclient.post(
        f"{BASE}/episodes/{EP}/subtitles",
        json={"cut_id": cut["id"], "highlight_color": "not-a-color"},
    )
    # Bad color is rejected when ASS is rendered (422 invalid_color).
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_color"
