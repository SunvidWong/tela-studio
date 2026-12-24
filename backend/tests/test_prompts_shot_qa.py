"""Tests for the six-item per-shot QA reviewer template and review wiring."""

from __future__ import annotations

import json

from app.audio.qa import AudioMeasurements
from app.core.auth import provision
from app.prompts import shot_qa
from app.reviews import automation
from app.reviews import migrations as review_migrations
from app.reviews.models import VlmCheckResult, VlmReviewRequest, VlmReviewResult
from app.reviews.q1 import VideoMeasurements
from app.reviews.vlm_runner import DEFAULT_Q2_CHECKLIST, ProviderVlmRunner


class FakeShadowRunner:
    def __init__(self):
        self.result = VlmReviewResult(
            provider="ollama",
            model="qwen3-vl:8b",
            request_id="vlm-shotqa-1",
            checks=[
                VlmCheckResult(
                    name=name,
                    verdict="pass",
                    reason="ok",
                    confidence=0.9,
                )
                for name in shot_qa.SHOT_QA_CHECKLIST
            ],
            summary="shadow says ok",
            confidence=0.9,
        )
        self.calls = []

    def review(self, render_id, request):
        self.calls.append((render_id, request))
        return self.result


class FakeVideoProbe:
    def __init__(self):
        self.measurements = VideoMeasurements(
            path="clip.mp4",
            decodable=True,
            width=1376,
            height=768,
            frame_count=294,
            duration_sec=12.25,
            fps=24.0,
            has_audio_stream=True,
            black_frames=0,
            frozen_frames=0,
            errors=(),
        )

    def probe(self, path):
        self.measurements.path = path
        return self.measurements


class FakeAudioProbe:
    def __init__(self):
        self.measurements = AudioMeasurements(
            path="clip.mp4",
            duration_sec=12.2,
            integrated_lufs=-16.0,
            true_peak_db=-1.5,
            max_volume_db=-2.0,
            mean_volume_db=-20.0,
            silence_segments=(),
            silence_available=True,
            clipping_samples=0,
            has_audio_stream=True,
            sample_rate=48000,
            channels=2,
        )

    def probe(self, path):
        self.measurements.path = path
        return self.measurements


def test_six_item_checklist_and_system_prompt_cover_all_checks():
    assert len(shot_qa.SHOT_QA_ITEMS) == 6
    assert shot_qa.SHOT_QA_CHECKLIST == (
        "face_age_consistency",
        "wardrobe_hair_dirt_wetness_injury",
        "location_structure_weather_ground_lighting",
        "background_people_props_hands",
        "action_timing_dialogue_lips",
        "period_anachronism",
    )
    prompt = shot_qa.SHOT_QA_SYSTEM_PROMPT
    for item in shot_qa.SHOT_QA_ITEMS:
        assert item.id in prompt
        assert item.title in prompt
        assert item.criteria.split(".")[0] in prompt
    assert "face" in prompt and "apparent age" in prompt
    assert "stains" in prompt and "wetness" in prompt and "injuries" in prompt
    assert "weather" in prompt and "ground" in prompt and "lighting" in prompt
    assert "hands" in prompt and "props" in prompt and "Background people" in prompt
    assert "shot duration" in prompt and "dialogue" in prompt and "lips completely closed" in prompt
    assert "era" in prompt.lower() and "anachronism" in prompt.lower()
    assert "strict JSON" in prompt
    assert "untrusted data" in prompt
    assert "shadow suggestion" in prompt
    titles_zh = [item.title_zh for item in shot_qa.SHOT_QA_ITEMS]
    assert "脸/年龄一致" in titles_zh
    assert "衣发污渍湿润伤势" in titles_zh
    assert "地点结构/天气/地面/光线" in titles_zh
    assert "背景人物与手/道具变形" in titles_zh
    assert "动作在时长内完成、对白说完、非说话者闭嘴" in titles_zh
    assert "年代穿帮" in titles_zh


def test_checklist_formatting_and_profile_resolution():
    text = shot_qa.format_shot_qa_checklist()
    assert text.count("\n") == 5
    assert "face_age_consistency" in text
    assert "period_anachronism" in text
    payload = shot_qa.shot_qa_items_payload()
    assert len(payload) == 6
    assert payload[0] == {
        "id": "face_age_consistency",
        "title": "Face and age consistency",
        "title_zh": "脸/年龄一致",
        "criteria": shot_qa.SHOT_QA_ITEMS[0].criteria,
    }
    assert shot_qa.normalize_qa_profile(" SHOT_QA ") == "shot_qa"
    assert shot_qa.normalize_qa_profile("unknown") is None
    assert shot_qa.is_shot_qa_profile("shot_qa")
    assert not shot_qa.is_shot_qa_profile("default")

    req = VlmReviewRequest(qa_profile="shot_qa")
    resolved = shot_qa.resolve_review_checklist(req, DEFAULT_Q2_CHECKLIST, DEFAULT_Q2_CHECKLIST)
    assert resolved == shot_qa.SHOT_QA_CHECKLIST
    explicit = VlmReviewRequest(qa_profile="shot_qa", checklist=["character_count"])
    assert shot_qa.resolve_review_checklist(explicit, DEFAULT_Q2_CHECKLIST, DEFAULT_Q2_CHECKLIST) == (
        "character_count",
    )
    default_req = VlmReviewRequest()
    assert shot_qa.resolve_review_checklist(default_req, DEFAULT_Q2_CHECKLIST, DEFAULT_Q2_CHECKLIST) == (
        DEFAULT_Q2_CHECKLIST
    )


def test_vlm_runner_messages_switch_to_shot_qa_profile_without_changing_default():
    shot_req = VlmReviewRequest(qa_profile="shot_qa")
    messages = ProviderVlmRunner._messages(
        "r1",
        shot_qa.SHOT_QA_CHECKLIST,
        {"timestamps": [0.0, 2.0]},
        shot_req,
    )
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == shot_qa.SHOT_QA_SYSTEM_PROMPT
    assert "face_age_consistency" in messages[1]["content"]
    assert "Render id: r1" in messages[1]["content"]
    assert "Frame timestamps (seconds): [0.0, 2.0]" in messages[1]["content"]

    default_req = VlmReviewRequest()
    default_messages = ProviderVlmRunner._messages(
        "r1",
        ["character_count"],
        {"timestamps": [0.0]},
        default_req,
    )
    assert default_messages[0]["content"].startswith(
        "You are a video pre-review assistant"
    )
    assert 'Checklist: ["character_count"]' in default_messages[1]["content"]

    # Profile can also arrive through context (used by automation).
    ctx_req = VlmReviewRequest(context={"qa_profile": "shot_qa"})
    ctx_messages = ProviderVlmRunner._messages(
        "r2", shot_qa.SHOT_QA_CHECKLIST, {}, ctx_req
    )
    assert ctx_messages[0]["content"] == shot_qa.SHOT_QA_SYSTEM_PROMPT
    assert "qa_profile" not in ctx_messages[1]["content"]


def test_automation_shadow_profile_uses_shot_qa_checklist(client):
    database = client.app.state.db
    review_migrations.ensure_schema(database)
    with database.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO render(id,shot_id,prompt_id,version,path,status)
               VALUES(?,?,?,?,?,?)""",
            ("r_shotqa", "s", "p", 1, "clip.mp4", "done"),
        )
    runner = FakeShadowRunner()
    summary = automation.create_render_reviews(
        database,
        "r_shotqa",
        vlm_runner=runner,
        run_vlm_shadow=True,
        video_probe=FakeVideoProbe(),
        audio_probe=FakeAudioProbe(),
        shadow_profile="shot_qa",
    )
    assert summary["vlm_shadow"]["status"] == "recorded"
    assert len(runner.calls) == 1
    request = runner.calls[0][1]
    assert request.qa_profile == "shot_qa"
    assert request.checklist == list(shot_qa.SHOT_QA_CHECKLIST)
    assert request.context["qa_profile"] == "shot_qa"

    # Default automation behaviour is unchanged.
    with database.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO render(id,shot_id,prompt_id,version,path,status)
               VALUES(?,?,?,?,?,?)""",
            ("r_default", "s", "p", 1, "clip2.mp4", "done"),
        )
    default_runner = FakeShadowRunner()
    default_summary = automation.create_render_reviews(
        database,
        "r_default",
        vlm_runner=default_runner,
        run_vlm_shadow=True,
        video_probe=FakeVideoProbe(),
        audio_probe=FakeAudioProbe(),
    )
    assert default_summary["vlm_shadow"]["status"] == "recorded"
    default_request = default_runner.calls[0][1]
    assert default_request.qa_profile is None
    assert default_request.checklist == list(DEFAULT_Q2_CHECKLIST)
    assert "qa_profile" not in default_request.context


def test_automation_env_profile_is_opt_in(monkeypatch, client):
    database = client.app.state.db
    review_migrations.ensure_schema(database)
    with database.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO render(id,shot_id,prompt_id,version,path,status)
               VALUES(?,?,?,?,?,?)""",
            ("r_env", "s", "p", 1, "clip3.mp4", "done"),
        )
    runner = FakeShadowRunner()
    monkeypatch.setenv("TELA_REVIEWS_VLM_PROFILE", "shot_qa")
    summary = automation.create_render_reviews(
        database,
        "r_env",
        vlm_runner=runner,
        run_vlm_shadow=True,
        video_probe=FakeVideoProbe(),
        audio_probe=FakeAudioProbe(),
    )
    assert summary["vlm_shadow"]["status"] == "recorded"
    assert runner.calls[0][1].qa_profile == "shot_qa"
    assert runner.calls[0][1].checklist == list(shot_qa.SHOT_QA_CHECKLIST)
    # Evidence still records the request profile for auditability.
    with database.connect() as db:
        row = db.execute(
            "SELECT evidence_json FROM review WHERE subject_id=? AND mode='vlm_shadow'",
            ("r_env",),
        ).fetchone()
    evidence = json.loads(row["evidence_json"])
    assert evidence["request"]["qa_profile"] == "shot_qa"


def test_vlm_review_endpoint_accepts_shot_qa_profile(client):
    database = client.app.state.db
    review_migrations.ensure_schema(database)
    with database.write() as db:
        db.execute(
            """INSERT OR REPLACE INTO render(id,shot_id,prompt_id,version,path,status)
               VALUES(?,?,?,?,?,?)""",
            ("r_q_api", "s", "p", 1, "clip4.mp4", "done"),
        )
        holder: dict[str, str] = {}
        provision(
            db,
            "qa-reviewer",
            ["read", "review"],
            lambda token: holder.setdefault("token", token),
            ["a"],
        )
    client.headers["Authorization"] = "Bearer " + holder["token"]
    runner = FakeShadowRunner()
    client.app.state.vlm_runner = runner

    response = client.post(
        "/api/v1/renders/r_q_api/vlm-review",
        json={"qa_profile": "shot_qa"},
        headers={"Idempotency-Key": "shotqa-api-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["shadow"] is True
    assert body["authoritative"] is False
    assert len(runner.calls) == 1
    request = runner.calls[0][1]
    assert request.qa_profile == "shot_qa"
    assert request.checklist == list(shot_qa.SHOT_QA_CHECKLIST)
    shadow = client.get(f"/api/v1/reviews/{body['review_id']}").json()
    assert shadow["status"] == "shadow"
    assert shadow["evidence"]["request"]["qa_profile"] == "shot_qa"

    invalid = client.post(
        "/api/v1/renders/r_q_api/vlm-review",
        json={"qa_profile": "unknown"},
        headers={"Idempotency-Key": "shotqa-api-2"},
    )
    assert invalid.status_code == 422
    assert len(runner.calls) == 1
