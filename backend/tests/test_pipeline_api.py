from __future__ import annotations

import itertools
import json

import pytest
from test_pipeline_support import (
    ScriptedGenerator,
    broken_timeline_candidate,
    good_candidate,
    make_valid_storyboard,
)

from app.core.auth import provision

BASE = "/api/v1"


def login(client, scopes=("read", "produce"), series=None, agent="pipeline-test"):
    token = {"value": ""}
    with client.app.state.db.write() as db:
        provision(
            db,
            agent,
            list(scopes),
            lambda value: token.update(value=value),
            series,
        )
    client.headers["Authorization"] = "Bearer " + token["value"]
    return token["value"]


@pytest.fixture
def writer(client):
    login(client)
    return client


def create_series(client, series_id="s1", **overrides):
    body = {
        "id": series_id,
        "name": f"Series {series_id}",
        "characters": ["ollie", "pinch"],
        "style_lora": "3dsrx",
    }
    body.update(overrides)
    response = client.post(BASE + "/series", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def create_episode(
    client,
    series_id="s1",
    episode_id="EP01",
    number=1,
    targets=("Hello, Ollie!", "Good job!"),
    **overrides,
):
    body = {
        "id": episode_id,
        "number": number,
        "title": f"Episode {number}",
        "target_sentences": list(targets),
    }
    body.update(overrides)
    response = client.post(
        f"{BASE}/series/{series_id}/episodes", json=body
    )
    assert response.status_code == 201, response.text
    return response.json()


def valid_script(
    episode_id="EP01",
    targets=("Hello, Ollie!", "Good job!"),
    characters=("ollie", "pinch"),
    segment_count=9,
):
    shot_ids = [
        f"{episode_id}-{index:02d}" for index in range(1, segment_count + 1)
    ]
    return make_valid_storyboard(
        shot_ids, targets=targets, characters=characters
    )


def script_body(episode_id="EP01", expected_version=0, **kwargs):
    script = valid_script(episode_id, **kwargs)
    return {
        "expected_version": expected_version,
        "source": "manual",
        "script": script.model_dump(mode="json"),
    }


def setup_scripted_episode(client, episode_id="EP01", number=1, **kwargs):
    create_series(client)
    create_episode(client, episode_id=episode_id, number=number, **kwargs)
    response = client.put(
        f"{BASE}/episodes/{episode_id}/script",
        json=script_body(episode_id, **kwargs),
    )
    assert response.status_code == 200, response.text
    return response.json()


# --------------------------------------------------------------------------- auth


def test_auth_401_403_and_series_scope(client):
    client.headers.pop("authorization", None)
    assert client.get(BASE + "/series").status_code == 401
    assert client.post(
        BASE + "/series", json={"id": "s1", "name": "S"}
    ).status_code == 401
    client.headers["Authorization"] = "Bearer not-a-token"
    assert client.get(BASE + "/series").status_code == 401

    login(client, ["read"])
    assert client.get(BASE + "/series").status_code == 200
    denied = client.post(BASE + "/series", json={"id": "s1", "name": "S"})
    assert denied.status_code == 403
    assert denied.json()["code"] == "forbidden"

    login(client, ["produce"])
    assert client.get(BASE + "/series").status_code == 403
    created = client.post(BASE + "/series", json={"id": "s1", "name": "S"})
    assert created.status_code == 201
    created_episode = client.post(
        BASE + "/series/s1/episodes",
        json={"id": "EP01", "number": 1},
    )
    assert created_episode.status_code == 201
    # read scope is needed for non-mutating endpoints.
    assert client.get(BASE + "/series/s1").status_code == 403

    login(client, ["read", "produce"], series=["a"])
    assert [item["id"] for item in client.get(BASE + "/series").json()] == ["a"]
    forbidden = client.get(BASE + "/series/s1")
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "forbidden"
    assert client.get(BASE + "/episodes/EP01").status_code == 403
    # Core-seeded episode 'e' belongs to series 'a' and stays visible.
    assert client.get(BASE + "/episodes/e").status_code == 200


# --------------------------------------------------------------------------- series


def test_series_crud_geometry_and_audio_policy(writer):
    client = writer
    assert client.get(BASE + "/series").status_code == 200
    series = create_series(client)
    assert series["id"] == "s1"
    assert series["width"] == 1376 and series["height"] == 768
    assert series["aspect"] == "16:9"
    assert series["frame_count"] == 294 and series["fps"] == 24
    assert series["duration_seconds"] == 12.25
    assert series["audio_policy"] == "native"
    assert series["style_lora"] == "3dsrx"
    assert series["rule_set_version"] == "2026-11"
    assert series["segment_count"] == 9
    assert series["characters"] == ["ollie", "pinch"]
    assert series["version"] == 1

    duplicate = client.post(
        BASE + "/series", json={"id": "s1", "name": "dup"}
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "already_exists"

    assert client.get(BASE + "/series/s1").json() == series
    assert client.get(BASE + "/series/missing").status_code == 404

    vertical = create_series(client, "s2", aspect="9:16")
    assert vertical["width"] == 768 and vertical["height"] == 1376
    assert vertical["aspect"] == "9:16"

    assert (
        client.post(
            BASE + "/series",
            json={"id": "bad1", "name": "x", "aspect": "4:3"},
        ).status_code
        == 422
    )
    bad_ratio = client.post(
        BASE + "/series",
        json={
            "id": "bad2",
            "name": "x",
            "aspect": "16:9",
            "width": 1000,
            "height": 1000,
        },
    )
    assert bad_ratio.status_code == 422
    assert bad_ratio.json()["code"] == "invalid_input"
    assert (
        client.post(
            BASE + "/series",
            json={"id": "bad3", "name": "x", "audio_policy": "bogus"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            BASE + "/series",
            json={"id": "bad4", "name": "x", "frame_count": 0},
        ).status_code
        == 422
    )
    unknown_rules = client.post(
        BASE + "/series",
        json={"id": "bad5", "name": "x", "rule_set_version": "2099-01"},
    )
    assert unknown_rules.status_code == 422
    assert unknown_rules.json()["code"] == "unknown_rule_set"

    updated = client.patch(
        BASE + "/series/s1",
        json={"expected_version": 1, "name": "Ollie S1"},
    )
    assert updated.status_code == 200
    assert updated.json()["version"] == 2
    assert updated.json()["name"] == "Ollie S1"

    stale = client.patch(
        BASE + "/series/s1",
        json={"expected_version": 1, "name": "stale"},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 2

    rotated = client.patch(
        BASE + "/series/s1",
        json={"expected_version": 2, "aspect": "9:16"},
    )
    assert rotated.status_code == 200
    assert rotated.json()["width"] == 768
    assert rotated.json()["height"] == 1376
    assert rotated.json()["version"] == 3

    bad_update = client.patch(
        BASE + "/series/s1",
        json={"expected_version": 3, "width": 1000, "height": 1000},
    )
    assert bad_update.status_code == 422

    policy = client.put(
        BASE + "/series/s1/audio-policy",
        json={"expected_version": 3, "audio_policy": "external_dub"},
    )
    assert policy.status_code == 200
    assert policy.json()["audio_policy"] == "external_dub"
    assert policy.json()["version"] == 4
    stale_policy = client.put(
        BASE + "/series/s1/audio-policy",
        json={"expected_version": 3, "audio_policy": "native"},
    )
    assert stale_policy.status_code == 409
    same_policy = client.put(
        BASE + "/series/s1/audio-policy",
        json={"expected_version": 4, "audio_policy": "external_dub"},
    )
    assert same_policy.status_code == 200
    assert same_policy.json()["version"] == 4
    native = client.put(
        BASE + "/series/s1/audio-policy",
        json={"expected_version": 4, "audio_policy": "native_music_off"},
    )
    assert native.json()["audio_policy"] == "native_music_off"
    assert native.json()["version"] == 5
    null_update = client.patch(
        BASE + "/series/s1",
        json={"expected_version": 5, "segment_count": None},
    )
    assert null_update.status_code == 422
    assert null_update.json()["code"] == "invalid_input"

    rule_sets = client.get(BASE + "/rule-sets")
    assert {item["version"] for item in rule_sets.json()} >= {
        "2026-11",
        "2026-12",
    }
    assert client.get(BASE + "/rule-sets/2026-11").status_code == 200
    assert client.get(BASE + "/rule-sets/nope").status_code == 404


def test_series_idempotency(writer):
    client = writer
    headers = {"Idempotency-Key": "series-key"}
    body = {"id": "s9", "name": "Idem"}
    first = client.post(BASE + "/series", json=body, headers=headers)
    assert first.status_code == 201
    replay = client.post(BASE + "/series", json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json() == first.json()
    conflict = client.post(
        BASE + "/series", json=body | {"name": "Changed"}, headers=headers
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"


# --------------------------------------------------------------------------- episodes


def test_episode_creation_initial_shots_and_listing(writer):
    client = writer
    create_series(client)
    episode = create_episode(client)
    assert episode["id"] == "EP01"
    assert episode["series_id"] == "s1"
    assert episode["number"] == 1
    assert episode["current_script_version"] == 0
    assert episode["target_sentences"] == ["Hello, Ollie!", "Good job!"]
    assert len(episode["shots"]) == 9
    for index, shot in enumerate(episode["shots"], start=1):
        assert shot["id"] == f"EP01-{index:02d}"
        assert shot["position"] == index
        assert shot["mode"] == "I2VA"
        assert shot["status"] == "planned"
        assert shot["characters"] == ["ollie", "pinch"]
        beats = shot["storyboard"]["beats"]
        assert len(beats) == 3
        assert beats[0]["start_frame"] == 0
        assert beats[-1]["end_frame"] == 294
        assert [beat["order"] for beat in beats] == [1, 2, 3]
        for previous, current in itertools.pairwise(beats):
            assert previous["end_frame"] == current["start_frame"]

    listing = client.get(BASE + "/series/s1/episodes")
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == ["EP01"]

    auto = client.post(BASE + "/series/s1/episodes", json={})
    assert auto.status_code == 201
    assert auto.json()["number"] == 2
    assert auto.json()["id"] == "s1-EP02"
    assert auto.json()["shots"][0]["id"] == "s1-EP02-01"

    duplicate_id = client.post(
        BASE + "/series/s1/episodes", json={"id": "EP01", "number": 7}
    )
    assert duplicate_id.status_code == 409
    duplicate_number = client.post(
        BASE + "/series/s1/episodes", json={"id": "EP03", "number": 1}
    )
    assert duplicate_number.status_code == 409
    assert duplicate_number.json()["code"] == "already_exists"
    empty_target = client.post(
        BASE + "/series/s1/episodes",
        json={"id": "bad", "number": 9, "target_sentences": ["   "]},
    )
    assert empty_target.status_code == 422
    assert empty_target.json()["code"] == "invalid_input"

    two_segments = client.post(
        BASE + "/series/s1/episodes",
        json={"id": "EP04", "number": 4, "segment_count": 2},
    )
    assert two_segments.status_code == 201
    assert len(two_segments.json()["shots"]) == 2
    assert two_segments.json()["shots"][1]["storyboard"]["beats"][-1][
        "end_frame"
    ] == 294

    detail = client.get(BASE + "/episodes/EP01")
    assert detail.status_code == 200
    assert detail.json()["shots"] == episode["shots"]
    assert client.get(BASE + "/episodes/missing").status_code == 404
    assert (
        client.get(BASE + "/series/missing/episodes").status_code == 404
    )


# --------------------------------------------------------------------------- script validation


def test_script_validate_endpoint(writer):
    client = writer
    create_series(client)
    create_episode(client)

    skeleton = client.get(BASE + "/episodes/EP01/storyboard")
    assert skeleton.status_code == 200
    body = skeleton.json()
    assert body["version"] == 0 and body["source"] == "skeleton"
    assert len(body["script"]["segments"]) == 9
    assert all(len(seg["beats"]) == 3 for seg in body["script"]["segments"])

    script = valid_script()
    response = client.post(
        BASE + "/episodes/EP01/script:validate",
        json={"script": script.model_dump(mode="json")},
    )
    assert response.status_code == 200
    result = response.json()
    assert result["valid"] is True
    assert result["problems"] == []
    assert result["rule_set_version"] == "2026-11"
    assert result["frame_count"] == 294
    assert result["fps"] == 24
    assert result["duration_seconds"] == 12.25
    assert result["error_count"] == 0

    broken = script.model_copy(deep=True)
    broken.segments[0].beats[1].start_frame = 100
    response = client.post(
        BASE + "/episodes/EP01/script:validate",
        json={"script": broken.model_dump(mode="json")},
    )
    assert response.status_code == 200
    result = response.json()
    assert result["valid"] is False
    assert result["error_count"] >= 1
    assert any(p["code"] == "timeline_gap" for p in result["problems"])
    problem = next(
        p for p in result["problems"] if p["code"] == "timeline_gap"
    )
    assert set(problem) == {"code", "path", "message", "severity"}
    assert problem["severity"] == "error"
    assert problem["path"] == "segments[0].beats[1]"

    # Invalid payload shape -> unified 422.
    malformed = client.post(
        BASE + "/episodes/EP01/script:validate", json={"script": {"x": 1}}
    )
    assert malformed.status_code == 422
    assert malformed.json()["code"] == "invalid_input"
    unknown_rules = client.post(
        BASE + "/episodes/EP01/script:validate",
        json={
            "script": script.model_dump(mode="json"),
            "rule_set_version": "nope",
        },
    )
    assert unknown_rules.status_code == 422
    assert unknown_rules.json()["code"] == "unknown_rule_set"
    assert (
        client.post(
            BASE + "/episodes/missing/script:validate",
            json={"script": script.model_dump(mode="json")},
        ).status_code
        == 404
    )


def test_script_write_versions_diff_and_conflicts(writer):
    client = writer
    create_series(client)
    create_episode(client)

    first = client.put(
        BASE + "/episodes/EP01/script", json=script_body(expected_version=0)
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["version"] == 1
    assert first_body["source"] == "manual"
    assert first_body["validation"]["valid"] is True
    assert first_body["author_agent"] == "pipeline-test"
    assert len(first_body["script"]["segments"]) == 9
    assert client.get(BASE + "/episodes/EP01").json()[
        "current_script_version"
    ] == 1
    assert (
        client.get(BASE + "/episodes/EP01/script").json()["version"] == 1
    )

    stale = client.put(
        BASE + "/episodes/EP01/script", json=script_body(expected_version=0)
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    assert stale.json()["details"]["current_version"] == 1

    broken_body = script_body(expected_version=1)
    broken_body["script"]["segments"][0]["beats"][1]["start_frame"] = 100
    rejected = client.put(
        BASE + "/episodes/EP01/script", json=broken_body
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "invalid_script"
    assert any(
        problem["code"] == "timeline_gap"
        for problem in rejected.json()["details"]["problems"]
    )
    assert len(
        client.get(BASE + "/episodes/EP01/script/versions").json()
    ) == 1

    second_body = script_body(expected_version=1)
    second_body["script"]["segments"][0]["beats"][0][
        "action_camera_zh"
    ] = "新的中景固定鏡位，動作自然連貫。"
    headers = {"Idempotency-Key": "script-put"}
    second = client.put(
        BASE + "/episodes/EP01/script", json=second_body, headers=headers
    )
    assert second.status_code == 200
    assert second.json()["version"] == 2
    # Replaying the same idempotency key returns the original result.
    replay = client.put(
        BASE + "/episodes/EP01/script", json=second_body, headers=headers
    )
    assert replay.status_code == 200
    assert replay.json() == second.json()
    assert len(
        client.get(BASE + "/episodes/EP01/script/versions").json()
    ) == 2
    conflict = client.put(
        BASE + "/episodes/EP01/script",
        json=second_body | {"source": "imported"},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    versions = client.get(BASE + "/episodes/EP01/script/versions").json()
    assert [item["version"] for item in versions] == [1, 2]
    assert all(item["valid"] for item in versions)
    old = client.get(BASE + "/episodes/EP01/script/versions/1").json()
    new = client.get(BASE + "/episodes/EP01/script/versions/2").json()
    assert old["script"]["segments"][0]["beats"][0][
        "action_camera_zh"
    ] != new["script"]["segments"][0]["beats"][0]["action_camera_zh"]
    assert client.get(BASE + "/episodes/EP01/script/versions/1").json() == old

    diff = client.get(
        BASE + "/episodes/EP01/script/diff",
        params={"from_version": 1, "to_version": 2},
    )
    assert diff.status_code == 200
    diff_body = diff.json()
    assert diff_body["identical"] is False
    assert any(
        change["path"] == "segments[0].beats[0].action_camera_zh"
        and change["op"] == "replace"
        for change in diff_body["changes"]
    )
    same = client.get(
        BASE + "/episodes/EP01/script/diff",
        params={"from_version": 1, "to_version": 1},
    )
    assert same.json()["identical"] is True
    assert same.json()["changes"] == []
    assert (
        client.get(
            BASE + "/episodes/EP01/script/diff",
            params={"from_version": 1, "to_version": 99},
        ).status_code
        == 404
    )
    assert (
        client.get(BASE + "/episodes/EP01/script/versions/99").status_code
        == 404
    )

    # POST /storyboard creates the next immutable version as well.
    third_body = script_body(expected_version=2)
    third = client.post(
        BASE + "/episodes/EP01/storyboard", json=third_body
    )
    assert third.status_code == 201
    assert third.json()["version"] == 3
    assert (
        client.get(BASE + "/episodes/EP01/storyboard").json()["version"]
        == 3
    )


def test_cross_episode_target_dedupe(writer):
    client = writer
    create_series(client)
    create_episode(client, episode_id="EP01", number=1)
    saved = client.put(
        BASE + "/episodes/EP01/script", json=script_body("EP01")
    )
    assert saved.status_code == 200

    create_episode(
        client,
        episode_id="EP02",
        number=2,
        targets=("Hello, Ollie!",),
    )
    duplicate_script = valid_script(
        "EP02", targets=("Hello, Ollie!",)
    )
    validation = client.post(
        BASE + "/episodes/EP02/script:validate",
        json={"script": duplicate_script.model_dump(mode="json")},
    )
    assert validation.status_code == 200
    assert validation.json()["valid"] is False
    assert any(
        problem["code"] == "duplicate_target_cross_episode"
        and "EP01" in problem["message"]
        for problem in validation.json()["problems"]
    )
    duplicate_put = client.put(
        BASE + "/episodes/EP02/script",
        json={
            "expected_version": 0,
            "script": duplicate_script.model_dump(mode="json"),
        },
    )
    assert duplicate_put.status_code == 422
    assert duplicate_put.json()["code"] == "invalid_script"

    fresh = valid_script("EP02", targets=("How are you?",))
    ok = client.put(
        BASE + "/episodes/EP02/script",
        json={
            "expected_version": 0,
            "script": fresh.model_dump(mode="json"),
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["validation"]["valid"] is True


# --------------------------------------------------------------------------- generation


def test_generate_script_success(writer):
    client = writer
    create_series(client)
    create_episode(client, episode_id="EP03", number=1)
    response = client.post(
        BASE + "/episodes/EP03/script:generate",
        json={
            "expected_version": 0,
            "outline": "Ollie and Pinch greet each other.",
            "target_sentences": ["Hello, Ollie!", "Good job!"],
            "scenes": ["教室", "公園"],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "accepted"
    assert body["version"] == 1
    assert body["generator"] == "deterministic-fake"
    assert body["source"] == "generated"
    assert body["model"] == "fake-storyboard-v1"
    assert body["attempts"] == [
        {"attempt": 1, "ok": True, "problem_codes": []}
    ]
    assert body["validation"]["valid"] is True
    assert len(body["script"]["segments"]) == 9
    assert body["script"]["segments"][-1]["beats"][-1]["end_frame"] == 294

    stale = client.post(
        BASE + "/episodes/EP03/script:generate",
        json={
            "expected_version": 0,
            "target_sentences": ["Hello, Ollie!"],
        },
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    malformed = client.post(
        BASE + "/episodes/EP03/script:generate",
        json={"expected_version": 1, "target_sentences": []},
    )
    assert malformed.status_code == 422
    assert malformed.json()["code"] == "invalid_input"


def test_generate_script_rejected_after_two_retries(writer):
    client = writer
    create_series(client)
    create_episode(
        client,
        episode_id="EP04",
        number=1,
        targets=("Look at the mirror.",),
    )
    response = client.post(
        BASE + "/episodes/EP04/script:generate",
        json={
            "expected_version": 0,
            "target_sentences": ["Look at the mirror."],
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "generation_rejected"
    details = body["details"]
    assert details["status"] == "rejected"
    assert len(details["attempts"]) == 3
    assert all(not attempt["ok"] for attempt in details["attempts"])
    assert any(p["code"] == "banned_term" for p in details["problems"])
    assert client.get(BASE + "/episodes/EP04/script/versions").json() == []
    assert client.get(BASE + "/episodes/EP04").json()[
        "current_script_version"
    ] == 0


def test_generate_script_retries_with_feedback_then_succeeds(writer):
    client = writer
    create_series(client)
    create_episode(client, episode_id="EP05", number=1)
    generator = ScriptedGenerator(
        [broken_timeline_candidate, broken_timeline_candidate, good_candidate]
    )
    client.app.state.storyboard_generator = generator
    response = client.post(
        BASE + "/episodes/EP05/script:generate",
        json={
            "expected_version": 0,
            "target_sentences": ["Hello, Ollie!", "Good job!"],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "accepted"
    assert body["version"] == 1
    assert [attempt["ok"] for attempt in body["attempts"]] == [
        False,
        False,
        True,
    ]
    assert body["attempts"][0]["problem_codes"] == ["timeline_gap"]
    assert [call[0] for call in generator.calls] == [1, 2, 3]
    assert generator.calls[0][1] == []
    assert "timeline_gap" in generator.calls[1][1]
    assert "timeline_gap" in generator.calls[2][1]


# --------------------------------------------------------------------------- prompt tasks


def test_prompt_task_creation_work_order_and_core_integration(writer):
    client = writer
    create_series(client)
    create_episode(client, episode_id="EP06", number=1)

    missing = client.post(
        BASE + "/episodes/EP06/prompt-tasks", json={}
    )
    assert missing.status_code == 409
    assert missing.json()["code"] == "script_missing"

    saved = client.put(
        BASE + "/episodes/EP06/script", json=script_body("EP06")
    )
    assert saved.status_code == 200

    created = client.post(
        BASE + "/episodes/EP06/prompt-tasks", json={}
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["episode_id"] == "EP06"
    assert body["script_version"] == 1
    assert body["type"] == "video"
    assert body["count"] == 9
    tasks = body["tasks"]
    assert [task["shot_id"] for task in tasks] == [
        f"EP06-{index:02d}" for index in range(1, 10)
    ]
    first_task = tasks[0]
    assert first_task["status"] == "open"
    assert first_task["expected_version"] == 1
    assert first_task["source"] == "h3-prompt-writing"
    assert first_task["skill_version"] == "2026-11"
    assert first_task["nonce"] is None
    assert first_task["signature"] is None
    assert first_task["prompt"] is None
    payload = first_task["payload"]
    assert payload["episode_id"] == "EP06"
    assert payload["frame_count"] == 294
    assert payload["timeline"]["end_frame"] == 294
    assert payload["timeline"]["seconds"] == 12.25
    assert payload["rules"]["required_source"] == "h3-prompt-writing"
    assert payload["rules"]["required_skill_version"] == "2026-11"
    assert payload["rules"]["trigger"] == "3dsrx"
    assert payload["rules"]["fields"] == [
        "integrated_multimodal_description",
        "overall_soundscape",
        "non_diegetic_music",
    ]
    assert payload["rules"]["timeline_end_frame"] == 294
    assert payload["rules"]["timeline_end_seconds"] == 12.25
    assert payload["rules"]["music_instruction"] == (
        "low volume under the dialogue"
    )
    assert payload["provenance"] == {
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": None,
        "signature": None,
    }
    requirements = first_task["validation"]["requirements"]
    assert requirements["source"] == "h3-prompt-writing"
    assert requirements["timeline_end_frame"] == 294
    assert requirements["timeline_end_seconds"] == 12.25
    assert first_task["validation"]["status"] == "pending"
    assert len(payload["beats"]) == 3
    assert {"ollie", "pinch"} <= set(payload["characters"])

    with client.app.state.db.connect() as db:
        rows = db.execute(
            "SELECT * FROM prompt_task WHERE shot_id LIKE 'EP06-%' "
            "ORDER BY shot_id"
        ).fetchall()
        opened_events = db.execute(
            "SELECT COUNT(*) FROM event WHERE type='prompt_task.opened' "
            "AND target IN (SELECT id FROM prompt_task WHERE shot_id LIKE 'EP06-%')"
        ).fetchone()[0]
    assert len(rows) == 9
    assert opened_events == 9
    for row in rows:
        assert row["status"] == "open"
        assert row["source"] == "h3-prompt-writing"
        assert row["skill_version"] == "2026-11"
        assert row["nonce"] is None and row["signature"] is None
        assert json.loads(row["payload_json"])["rules"]["trigger"] == "3dsrx"
        assert json.loads(row["validation_json"])["status"] == "pending"

    duplicate = client.post(BASE + "/episodes/EP06/prompt-tasks", json={})
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "task_exists"
    assert duplicate.json()["details"]["task_id"] == first_task["id"]

    # Core prompt-task API can list and claim work orders created here.
    open_tasks = client.get(BASE + "/prompt-tasks?status=open")
    assert open_tasks.status_code == 200
    assert first_task["id"] in [item["id"] for item in open_tasks.json()]
    fetched = client.get(f"{BASE}/prompt-tasks/{first_task['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["shot_id"] == "EP06-01"
    claimed = client.post(f"{BASE}/prompt-tasks/{first_task['id']}/claim")
    assert claimed.status_code == 200, claimed.text
    grant = claimed.json()
    assert grant["nonce"] and grant["signature"] and grant["lease_token"]
    assert grant["expected_version"] == 1
    listed = client.get(BASE + "/episodes/EP06/prompt-tasks").json()
    claimed_task = next(
        task for task in listed["tasks"] if task["id"] == first_task["id"]
    )
    assert claimed_task["status"] == "claimed"
    assert claimed_task["nonce"] == grant["nonce"]
    assert claimed_task["payload"]["rules"]["trigger"] == "3dsrx"

    submitted = client.put(
        f"{BASE}/prompt-tasks/{first_task['id']}",
        headers={"Idempotency-Key": "submit-prompt-1"},
        json={
            "lease_token": grant["lease_token"],
            "expected_version": grant["expected_version"],
            "source": "h3-prompt-writing",
            "skill_version": "2026-11",
            "nonce": grant["nonce"],
            "signature": grant["signature"],
            "prompt": "integrated_multimodal_description:\n3dsrx, test",
            "provider": "ollama",
            "model": "qwen4:35b-a3b",
        },
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "submitted"
    after_submit = client.get(BASE + "/episodes/EP06/prompt-tasks").json()
    submitted_task = next(
        task for task in after_submit["tasks"] if task["id"] == first_task["id"]
    )
    # Work-order payload survives core claim/submit.
    assert submitted_task["payload"]["validation"]["requirements"][
        "timeline_end_frame"
    ] == 294
    assert submitted_task["status"] == "submitted"

    # Different prompt type is a separate work-order stream.
    first_frame = client.post(
        BASE + "/episodes/EP06/prompt-tasks",
        json={"type": "first_frame", "shot_ids": ["EP06-01"]},
    )
    assert first_frame.status_code == 201
    assert first_frame.json()["count"] == 1
    assert first_frame.json()["tasks"][0]["type"] == "first_frame"


def test_prompt_task_validation_errors_and_audio_policy(writer):
    client = writer
    create_series(client)
    create_episode(client, episode_id="EP07", number=1)
    client.put(BASE + "/episodes/EP07/script", json=script_body("EP07"))

    unknown = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"shot_ids": ["EP07-99"]},
    )
    assert unknown.status_code == 404
    duplicate_ids = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"shot_ids": ["EP07-01", "EP07-01"]},
    )
    assert duplicate_ids.status_code == 422
    assert duplicate_ids.json()["code"] == "invalid_input"
    stale = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"expected_script_version": 0},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "stale_version"
    bad_type = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"type": "audio"},
    )
    assert bad_type.status_code == 422
    assert bad_type.json()["code"] == "invalid_input"
    empty_shots = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"shot_ids": []},
    )
    assert empty_shots.status_code == 422
    assert empty_shots.json()["code"] == "invalid_input"
    assert (
        client.get(BASE + "/episodes/missing/prompt-tasks").status_code
        == 404
    )

    headers = {"Idempotency-Key": "pt-key"}
    subset = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"shot_ids": ["EP07-01"], "expected_script_version": 1},
        headers=headers,
    )
    assert subset.status_code == 201
    replay = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"shot_ids": ["EP07-01"], "expected_script_version": 1},
        headers=headers,
    )
    assert replay.status_code == 201
    assert replay.json() == subset.json()
    conflict = client.post(
        BASE + "/episodes/EP07/prompt-tasks",
        json={"shot_ids": ["EP07-02"], "expected_script_version": 1},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"

    # native_music_off work orders explicitly ask for no music.
    create_series(
        client, "s2", audio_policy="native_music_off", characters=["ollie"]
    )
    create_episode(
        client,
        series_id="s2",
        episode_id="EP20",
        number=1,
        targets=("How are you?",),
    )
    saved = client.put(
        BASE + "/episodes/EP20/script",
        json=script_body(
            "EP20",
            targets=("How are you?",),
            characters=("ollie",),
        ),
    )
    assert saved.status_code == 200, saved.text
    task = client.post(
        BASE + "/episodes/EP20/prompt-tasks",
        json={"shot_ids": ["EP20-01"]},
    )
    assert task.status_code == 201
    payload = task.json()["tasks"][0]["payload"]
    assert payload["audio_policy"] == "native_music_off"
    assert payload["rules"]["music_instruction"] == "no music"
    assert payload["validation"]["requirements"]["music_instruction"] == (
        "no music"
    )
