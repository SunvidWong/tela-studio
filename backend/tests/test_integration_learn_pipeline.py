"""Integration tests: P1-2 windowing service, endpoint and prompt tasks."""

from __future__ import annotations

import pytest
from test_agent_e2e_support import rest_env
from test_pipeline_support import make_valid_storyboard

from app.core.auth import provision
from app.core.errors import Error
from app.pipeline.models import Beat
from app.pipeline.window_service import plan_prompt_windows

BASE = "/api/v1"

H3_PROMPT = """subject_definitions:
- 小葉：短髮少女，紅色外套。
- 阿海：漁夫，藍色上衣。

summary:
小葉在黃昏沙灘撿到一隻貝殼，阿海走過來搭話。

retention_analysis:
小葉與阿海的外觀、服裝與場景光線保持一致。

detailed_description:
[Shot 1] 0.00–3.00 秒
小葉走進沙灘，低頭尋找貝殼。<d>[Chinese] 今天的風真舒服。</d>
[Shot 2] 3.00–4.50 秒
小葉蹲下撿起貝殼，鏡頭推近。<d>[Chinese] 這隻貝殼好漂亮。</d>
[Shot 3] At 00:09.500
阿海從畫面右側走來，揮手打招呼。<d>[Chinese] 你在找什麼？</d>
[Shot 4] At 00:11.000
阿海指著遠方燈塔，小葉抬頭。<d>[Chinese] 那邊有船。</d>
[Shot 5]
鏡頭拉遠，兩人並肩看海。<d>[Chinese] 明天再來。</d>

overall_soundscape:
海浪聲與腳步聲，角色對話清楚。

non_diegetic_music:
輕柔吉他配樂，音量低於對白。
"""


def _beats():
    return [
        Beat(
            order=1,
            start_frame=0,
            end_frame=200,
            characters=["ollie"],
            action_camera_zh="Ollie walks on the beach.",
            dialogue_en="Hello there!",
            speaker="ollie",
            translation_zh="你好。",
        ),
        Beat(
            order=2,
            start_frame=250,
            end_frame=400,
            characters=["ollie"],
            action_camera_zh="Ollie picks up a shell.",
            dialogue_en="Look at this!",
            speaker="ollie",
            translation_zh="你看這個。",
        ),
        Beat(
            order=3,
            start_frame=450,
            end_frame=600,
            characters=["ollie"],
            action_camera_zh="Ollie looks at the sea.",
            dialogue_en="See you tomorrow.",
            speaker="ollie",
            translation_zh="明天見。",
        ),
    ]


def _login(client, scopes=("read", "produce")):
    token = {"value": ""}
    with client.app.state.db.write() as db:
        provision(
            db,
            "learn-pipeline-test",
            list(scopes),
            lambda value: token.update(value=value),
            None,
        )
    client.headers["Authorization"] = "Bearer " + token["value"]
    return token["value"]


def _create_series(client, series_id, *, frame_count=294, segment_count=2):
    response = client.post(
        f"{BASE}/series",
        json={
            "id": series_id,
            "name": f"Series {series_id}",
            "characters": ["ollie"],
            "frame_count": frame_count,
            "segment_count": segment_count,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_episode(
    client, series_id, episode_id, *, number=1, targets=("Hello, Ollie!",)
):
    response = client.post(
        f"{BASE}/series/{series_id}/episodes",
        json={
            "id": episode_id,
            "number": number,
            "title": "Episode 1",
            "target_sentences": list(targets),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _write_script(client, episode_id, shot_ids, *, frame_count=294):
    storyboard = make_valid_storyboard(
        shot_ids,
        targets=("Hello, Ollie!",),
        characters=("ollie",),
        frame_count=frame_count,
        beats_per_segment=3,
        repeat=2,
    )
    response = client.put(
        f"{BASE}/episodes/{episode_id}/script",
        json={
            "expected_version": 0,
            "source": "manual",
            "script": storyboard.model_dump(mode="json"),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


# --------------------------------------------------------------------------- service


def test_service_single_window_keeps_prompt_unchanged():
    prompt = "integrated_multimodal_description:\n3dsrx, single window prompt."
    result = plan_prompt_windows(294, prompt=prompt, window_frames=481)
    assert result["single_window"] is True and result["windowed"] is False
    assert result["mode"] == "single"
    assert result["window_count"] == 1
    assert result["segments"] == [prompt]
    assert result["contract"]["skipped"] is True


def test_service_splits_long_prompt_windows_and_vram_limit():
    result = plan_prompt_windows(
        600, prompt=H3_PROMPT, vram_gb=10, include_template=True
    )
    assert result["single_max_frames"] == 243
    assert result["window_frames"] == 243
    assert result["window_count"] == 3
    assert [w["start_frame"] for w in result["windows"]] == [0, 204, 357]
    assert result["segment_count"] == 3
    assert result["contract"]["ok"] is True
    assert result["contract"]["skipped"] is False
    segments = result["segments"]
    assert len(segments) == 3
    assert "[Shot 0]" not in segments[0]
    assert "[Shot 0]" in segments[1] and "[Shot 0]" in segments[2]
    assert "改寫工單" in result["rewrite_template"]


def test_service_splits_storyboard_beats_across_windows():
    result = plan_prompt_windows(
        600, beats=_beats(), window_frames=243
    )
    assert result["window_count"] == 3
    assert result["segment_count"] == 3
    assert result["contract"]["ok"] is True
    segments = result["segments"]
    assert "[Shot 1]" in segments[0] and "[Shot 0]" not in segments[0]
    assert "[Shot 2]" in segments[1] and "[Shot 0]" in segments[1]
    assert "[Shot 3]" in segments[2] and "[Shot 0]" in segments[2]


def test_service_precheck_errors_are_structured():
    with pytest.raises(Error) as count_exc:
        plan_prompt_windows(600, segments=["only one"], window_frames=243)
    assert count_exc.value.code == "window_segment_count_mismatch"
    assert count_exc.value.status == 422
    assert count_exc.value.details["expected"] == 3
    assert count_exc.value.details["actual"] == 1

    valid = plan_prompt_windows(600, prompt=H3_PROMPT, window_frames=243)
    segments = list(valid["segments"])
    tampered = [segments[0], segments[0], segments[2]]
    with pytest.raises(Error) as contract_exc:
        plan_prompt_windows(
            600, segments=tampered, window_frames=243, source_prompt=H3_PROMPT
        )
    assert contract_exc.value.code == "window_contract_failed"
    assert contract_exc.value.status == 422
    assert contract_exc.value.details["problems"]

    with pytest.raises(Error) as invalid_exc:
        plan_prompt_windows(100, prompt=H3_PROMPT, window_frames=243)
    assert invalid_exc.value.code == "invalid_window_plan"
    assert invalid_exc.value.status == 422

    with pytest.raises(Error) as windowed_exc:
        plan_prompt_windows(
            600, prompt=H3_PROMPT, window_frames=243, windowed=False
        )
    assert windowed_exc.value.code == "windowed_required"
    assert windowed_exc.value.status == 409
    assert windowed_exc.value.details["window_count"] == 3

    with pytest.raises(Error) as ambiguous:
        plan_prompt_windows(
            600, prompt=H3_PROMPT, beats=_beats(), window_frames=243
        )
    assert ambiguous.value.code == "invalid_input"
    assert ambiguous.value.status == 422


# --------------------------------------------------------------------------- API


@pytest.fixture
def api(client):
    _login(client)
    return client


def test_window_plan_endpoint_single_and_windowed(api):
    single = api.post(
        f"{BASE}/pipeline/window-plan",
        json={"total_frames": 294, "prompt": "single prompt"},
    )
    assert single.status_code == 200, single.text
    single_body = single.json()
    assert single_body["single_window"] is True
    assert single_body["segments"] == ["single prompt"]
    assert single_body["window_count"] == 1

    multi = api.post(
        f"{BASE}/pipeline/window-plan",
        json={
            "total_frames": 600,
            "window_frames": 243,
            "prompt": H3_PROMPT,
            "include_template": True,
        },
    )
    assert multi.status_code == 200, multi.text
    body = multi.json()
    assert body["windowed"] is True
    assert body["window_count"] == 3
    assert body["segment_count"] == 3
    assert body["contract"]["ok"] is True
    assert [w["start_frame"] for w in body["windows"]] == [0, 204, 357]
    assert "[Shot 0]" in body["segments"][1]
    assert "改寫工單" in body["rewrite_template"]

    vram = api.post(
        f"{BASE}/pipeline/window-plan",
        json={"total_frames": 600, "vram_gb": 10, "prompt": H3_PROMPT},
    )
    assert vram.status_code == 200, vram.text
    assert vram.json()["window_frames"] == 243
    assert vram.json()["single_max_frames"] == 243

    beats = api.post(
        f"{BASE}/pipeline/window-plan",
        json={
            "total_frames": 600,
            "window_frames": 243,
            "beats": [beat.model_dump(mode="json") for beat in _beats()],
        },
    )
    assert beats.status_code == 200, beats.text
    assert beats.json()["mode"] == "windowed"
    assert beats.json()["contract"]["ok"] is True


def test_window_plan_endpoint_precheck_errors(api):
    count_mismatch = api.post(
        f"{BASE}/pipeline/window-plan",
        json={"total_frames": 600, "window_frames": 243, "segments": ["a", "b"]},
    )
    assert count_mismatch.status_code == 422
    assert count_mismatch.json()["code"] == "window_segment_count_mismatch"
    assert count_mismatch.json()["details"]["expected"] == 3
    assert count_mismatch.json()["details"]["actual"] == 2

    valid = api.post(
        f"{BASE}/pipeline/window-plan",
        json={"total_frames": 600, "window_frames": 243, "prompt": H3_PROMPT},
    ).json()["segments"]
    tampered = api.post(
        f"{BASE}/pipeline/window-plan",
        json={
            "total_frames": 600,
            "window_frames": 243,
            "segments": [valid[0], valid[0], valid[2]],
            "source_prompt": H3_PROMPT,
        },
    )
    assert tampered.status_code == 422
    assert tampered.json()["code"] == "window_contract_failed"
    assert tampered.json()["details"]["problems"]

    invalid_frames = api.post(
        f"{BASE}/pipeline/window-plan",
        json={"total_frames": 100, "window_frames": 243, "prompt": H3_PROMPT},
    )
    assert invalid_frames.status_code == 422
    assert invalid_frames.json()["code"] == "invalid_window_plan"

    conflict = api.post(
        f"{BASE}/pipeline/window-plan",
        json={
            "total_frames": 600,
            "window_frames": 243,
            "prompt": H3_PROMPT,
            "windowed": False,
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "windowed_required"

    bad_prompt = api.post(
        f"{BASE}/pipeline/window-plan",
        json={
            "total_frames": 600,
            "window_frames": 243,
            "prompt": "just some text without sections",
        },
    )
    assert bad_prompt.status_code == 422
    assert bad_prompt.json()["code"] == "invalid_prompt"
    assert bad_prompt.json()["details"]["prompt_error"]["code"] == "unrecognized_prompt_format"


# --------------------------------------------------------------------------- prompt tasks


def test_prompt_tasks_windowed_opt_in_and_single_unchanged(api):
    _create_series(api, "big", frame_count=600, segment_count=3)
    _create_episode(api, "big", "BIG01")
    _write_script(
        api, "BIG01", ["BIG01-01", "BIG01-02", "BIG01-03"], frame_count=600
    )

    windowed = api.post(
        f"{BASE}/episodes/BIG01/prompt-tasks",
        json={
            "type": "video",
            "shot_ids": ["BIG01-01"],
            "windowed": True,
            "vram_gb": 10,
        },
    )
    assert windowed.status_code == 201, windowed.text
    body = windowed.json()
    assert body["windowing"]["enabled"] is True
    assert body["windowing"]["tasks"][0]["window_count"] == 3
    task = body["tasks"][0]
    block = task["payload"]["windowing"]
    assert block["windowed"] is True
    assert block["window_count"] == 3
    assert block["window_frames"] == 243
    assert block["overlap_frames"] == 39
    assert len(block["segments"]) == 3
    assert block["contract"]["ok"] is True
    assert task["validation"]["windowing"]["window_count"] == 3

    default = api.post(
        f"{BASE}/episodes/BIG01/prompt-tasks",
        json={"type": "video", "shot_ids": ["BIG01-02"]},
    )
    assert default.status_code == 201, default.text
    assert "windowing" not in default.json()
    assert "windowing" not in default.json()["tasks"][0]["payload"]

    # Single-window opt-in (294 <= default 481) leaves the work order unchanged.
    _create_series(api, "small", frame_count=294)
    _create_episode(api, "small", "SML01")
    _write_script(api, "SML01", ["SML01-01", "SML01-02"], frame_count=294)
    single = api.post(
        f"{BASE}/episodes/SML01/prompt-tasks",
        json={"type": "video", "shot_ids": ["SML01-01"], "windowed": True},
    )
    assert single.status_code == 201, single.text
    assert "windowing" not in single.json()
    assert "windowing" not in single.json()["tasks"][0]["payload"]

    bad_window = api.post(
        f"{BASE}/episodes/BIG01/prompt-tasks",
        json={
            "type": "video",
            "shot_ids": ["BIG01-03"],
            "windowed": True,
            "window_frames": 240,
        },
    )
    assert bad_window.status_code == 422
    assert bad_window.json()["code"] == "invalid_window_plan"


def test_production_prompt_stage_result_includes_windowing_summary(tmp_path):
    with rest_env(tmp_path) as env:
        series = env.post(
            "writer",
            "/series",
            json={
                "id": "s1",
                "name": "S1",
                "characters": ["ollie", "pinch"],
                "frame_count": 600,
                "segment_count": 2,
            },
        )
        assert series.status_code == 201, series.text
        episode = env.post(
            "writer",
            "/series/s1/episodes",
            json={"title": "Ep1", "target_sentences": ["Hello, Ollie!"]},
        )
        assert episode.status_code == 201, episode.text
        episode_id = episode.json()["id"]
        shot_ids = [shot["id"] for shot in episode.json()["shots"]]
        storyboard = make_valid_storyboard(
            shot_ids,
            targets=("Hello, Ollie!",),
            characters=("ollie", "pinch"),
            frame_count=600,
            beats_per_segment=3,
            repeat=2,
        )
        written = env.put(
            "writer",
            f"/episodes/{episode_id}/script",
            json={
                "expected_version": 0,
                "source": "manual",
                "script": storyboard.model_dump(mode="json"),
            },
        )
        assert written.status_code == 200, written.text
        task = env.post(
            "writer",
            f"/episodes/{episode_id}/prompt-tasks",
            json={
                "type": "video",
                "shot_ids": [shot_ids[0]],
                "windowed": True,
                "vram_gb": 10,
            },
        )
        assert task.status_code == 201, task.text
        assert task.json()["tasks"][0]["payload"]["windowing"]["window_count"] == 3

        produced = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "reviews"},
        )
        assert produced.status_code == 202, produced.text
        doc = produced.json()
        items = {item["shot_id"]: item for item in doc["prompt_writing"]["items"]}
        first = items[shot_ids[0]]
        assert first["windowing"] == {
            "windowed": True,
            "window_count": 3,
            "window_frames": 243,
            "overlap_frames": 39,
            "segment_count": 3,
            "contract_ok": True,
        }
        assert items[shot_ids[1]].get("windowing") is None
