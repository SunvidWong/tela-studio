import json
from collections import Counter
from pathlib import Path

import pytest
from test_delivery_support import (
    BASE,
    EP,
    SERIES,
    create_approved_cut,
    make_delivery_client,
    provision_token,
)


@pytest.fixture
def dclient(tmp_path):
    with make_delivery_client(tmp_path) as client:
        yield client


CLEAN_TRANSCRIPT = [
    {"start_sec": 0.2, "end_sec": 6.0, "text": "Hello Ollie, let us begin."},
    {"start_sec": 6.3, "end_sec": 12.0, "text": "Great work today!"},
]


def test_dialogue_check_clean_record_and_idempotency(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    response = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={
            "cut_id": cut["id"],
            "transcript": CLEAN_TRANSCRIPT,
        },
        headers={"Idempotency-Key": "dlg-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == "clean"
    assert body["passed"] is True
    assert body["auto_reject"] is False
    assert body["rejection_reason"] is None
    assert body["flags"] == []
    assert body["summary"] == {
        "script_lines": 2,
        "transcript_segments": 2,
        "matched": 2,
        "missing": 0,
        "extra": 0,
        "repeat_mismatch": 0,
        "flags": 0,
    }
    assert body["whisper"]["used"] is True
    assert body["whisper"]["source"] == "request.transcript"
    assert body["version"] == 1
    artifact = body["artifact"]
    assert artifact["artifact_id"]
    path = Path(artifact["path"])
    assert path.is_file() and path.is_relative_to(dclient.tmp_path)
    stored = json.loads(path.read_text(encoding="utf8"))
    assert stored["flags"] == [] and stored["auto_reject"] is False
    download = dclient.get(artifact["url"])
    assert download.status_code == 200
    assert download.json()["verdict"] == "clean"

    with dclient.app.state.db.connect() as db:
        event = db.execute(
            "SELECT * FROM event WHERE type='episode.stage_changed' AND payload_json LIKE '%dialogue_checked%'"
        ).fetchone()
        assert event is not None

    # Same idempotency key + same body replays without creating a new version.
    replay = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "transcript": CLEAN_TRANSCRIPT},
        headers={"Idempotency-Key": "dlg-1"},
    )
    assert replay.status_code == 200
    assert replay.json()["version"] == 1
    assert replay.json()["artifact"]["artifact_id"] == artifact["artifact_id"]

    # A new call versions the record; record=false writes nothing.
    second = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "transcript": CLEAN_TRANSCRIPT},
    )
    assert second.status_code == 200 and second.json()["version"] == 2
    unrecorded = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "transcript": CLEAN_TRANSCRIPT, "record": False},
    )
    assert unrecorded.status_code == 200
    assert unrecorded.json()["artifact"] is None
    assert unrecorded.json()["version"] is None


def test_dialogue_check_flags_missing_extra_and_repeat_mismatch(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    beats = [
        {"start_frame": 0, "end_frame": 98, "text": "Hello Ollie."},
        {"start_frame": 98, "end_frame": 196, "text": "Hello Ollie."},
        {"start_frame": 196, "end_frame": 294, "text": "Great work today!"},
    ]
    transcript = [
        {"start_sec": 0.5, "end_sec": 2.5, "text": "Hello Ollie"},
        {"start_sec": 5.0, "end_sec": 6.5, "text": "Something completely different"},
        {"start_sec": 8.0, "end_sec": 10.0, "text": "Hello Ollie"},
        {"start_sec": 10.5, "end_sec": 12.0, "text": "Hello Ollie"},
    ]
    response = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={
            "cut_id": cut["id"],
            "beats": beats,
            "transcript": transcript,
            "match_threshold": 0.6,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == "flagged"
    assert body["passed"] is False
    assert body["auto_reject"] is False
    types = Counter(flag["type"] for flag in body["flags"])
    assert types["missing_line"] == 1
    assert types["extra_line"] == 2
    assert types["repeat_count_mismatch"] == 2
    assert body["summary"]["missing"] == 1
    assert body["summary"]["extra"] == 2
    assert body["summary"]["repeat_mismatch"] == 2
    assert body["summary"]["matched"] == 2
    assert all(flag["auto_reject"] is False for flag in body["flags"])
    assert all(flag["severity"] == "flag" for flag in body["flags"])

    missing = next(flag for flag in body["flags"] if flag["type"] == "missing_line")
    assert missing["text"] == "Great work today!"
    suggested = missing["suggested_clip"]
    assert suggested["source"] == "script"
    assert suggested["start_sec"] > 0 and suggested["end_sec"] > suggested["start_sec"]

    extras = [flag for flag in body["flags"] if flag["type"] == "extra_line"]
    assert sorted(flag["transcript_text"] for flag in extras) == [
        "Hello Ollie",
        "Something completely different",
    ]
    for extra in extras:
        assert extra["suggested_clip"]["source"] == "transcript"
        assert extra["suggested_clip"]["start_sec"] >= 0.5

    repeats = [
        flag for flag in body["flags"] if flag["type"] == "repeat_count_mismatch"
    ]
    hello_repeat = next(flag for flag in repeats if flag["text"] == "Hello Ollie.")
    assert hello_repeat["expected_count"] == 2
    assert hello_repeat["actual_count"] == 3
    assert len(hello_repeat["script_occurrences"]) == 2
    assert len(hello_repeat["transcript_occurrences"]) == 3
    great_repeat = next(flag for flag in repeats if flag["text"] == "Great work today!")
    assert great_repeat["expected_count"] == 1
    assert great_repeat["actual_count"] == 0

    # Suggested clips carry playable time ranges for human listen-back.
    assert body["suggested_clips"]
    for clip in body["suggested_clips"]:
        assert clip["end_sec"] > clip["start_sec"]
        assert clip["reason"] in (
            "missing_line",
            "extra_line",
            "repeat_count_mismatch",
            "timing_drift",
        )
    assert "never auto-rejects" in body["note"]

    # Timing drift: the second "Hello Ollie." was recognized ~3.9s after its
    # script window, which is reported as a flag with a listen-back clip.
    drift = [f for f in body["flags"] if f["type"] == "timing_drift"]
    assert drift and drift[0]["auto_reject"] is False
    assert abs(drift[0]["drift_sec"]) > body["timing"]["max_drift_sec"]
    assert body["timing"]["drift_flags"] == len(drift)
    assert body["timing"]["max_observed_drift_sec"] > 1.0
    assert any(c["reason"] == "timing_drift" for c in body["suggested_clips"])
    assert body["subtitle_alignment"]["available"] is False


def test_dialogue_check_injected_transcriber_scopes_and_unavailable(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    # Nothing injected and no transcript -> 422.
    unavailable = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check", json={"cut_id": cut["id"]}
    )
    assert unavailable.status_code == 422
    assert unavailable.json()["code"] == "transcriber_unavailable"

    class FakeWhisper:
        def __init__(self):
            self.calls = []

        def transcribe(self, path, language=None):
            self.calls.append((path, language))
            return CLEAN_TRANSCRIPT

    fake = FakeWhisper()
    dclient.app.state.transcriber = fake
    # Read-only token is allowed for dialogue-check (read/produce scope).
    provision_token(dclient, ["read"], series=[SERIES])
    response = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "language": "en"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == "clean"
    assert body["whisper"]["source"] == "app.state.transcriber"
    assert fake.calls and fake.calls[0][1] == "en"

    # A wrong-scope token is rejected.
    provision_token(dclient, ["review"], series=[SERIES])
    forbidden = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "transcript": CLEAN_TRANSCRIPT},
    )
    assert forbidden.status_code == 403


def test_dialogue_check_no_script_422(dclient):
    cut = create_approved_cut(dclient, ("r1",))
    with dclient.app.state.db.write() as db:
        db.execute(
            "UPDATE shot SET storyboard_json=NULL WHERE episode_id=?", (EP,)
        )
    response = dclient.post(
        f"{BASE}/episodes/{EP}/dialogue-check",
        json={"cut_id": cut["id"], "transcript": CLEAN_TRANSCRIPT},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "no_script_lines"
