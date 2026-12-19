"""Produce stage controls: until, dry_run, strict, frozen-cut assemble, injections."""

from __future__ import annotations

import json
from pathlib import Path

from test_agent_e2e_support import (
    create_series_episode,
    rest_env,
    write_valid_script,
)

STAGE_ORDER = [
    "validate",
    "prompt_tasks",
    "renders",
    "reviews",
    "cut_draft",
    "assemble",
    "subtitles",
    "dialogue_check",
]


class FakeTranscriber:
    name = "fake-transcriber"

    def __init__(self, segments):
        self.segments = list(segments)
        self.calls = []

    def transcribe(self, path, language=None):
        self.calls.append((path, language))
        return list(self.segments)


def test_produce_until_stops_at_each_stage(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text

        validate = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "validate"},
        )
        assert validate.status_code == 202, validate.text
        validate_doc = validate.json()
        assert validate_doc["status"] == "partial"
        stages = {stage["name"]: stage["status"] for stage in validate_doc["stages"]}
        assert stages["validate"] == "succeeded"
        assert all(stages[name] == "skipped" for name in STAGE_ORDER[1:])
        assert validate_doc["prompt_tasks"]["created"] == 0
        assert validate_doc["current_stage"] == "validate"
        with env.app.state.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM prompt_task").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM production_job").fetchone()[0] == 1

        prompts = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "prompts", "auto_prompt": True},
        )
        assert prompts.status_code == 202, prompts.text
        prompts_doc = prompts.json()
        assert prompts_doc["status"] == "partial"
        assert prompts_doc["prompt_tasks"]["created"] == 2
        assert prompts_doc["prompt_writing"]["submitted"] == 2
        assert prompts_doc["renders"]["status"] == "skipped"
        stages = {stage["name"]: stage["status"] for stage in prompts_doc["stages"]}
        assert stages["prompt_tasks"] == "succeeded"
        assert all(stages[name] == "skipped" for name in STAGE_ORDER[2:])
        with env.app.state.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM gen_render").fetchone()[0] == 0

        renders = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "renders"},
        )
        assert renders.status_code == 202, renders.text
        renders_doc = renders.json()
        assert renders_doc["status"] == "partial"
        assert renders_doc["renders"]["status"] == "succeeded"
        assert renders_doc["renders"]["submitted"] == 2
        assert renders_doc["renders"]["completed"] == 2
        assert renders_doc["renders"]["reused"] == 0
        assert renders_doc["reviews"]["status"] == "skipped"
        stages = {stage["name"]: stage["status"] for stage in renders_doc["stages"]}
        assert stages["reviews"] == "skipped"
        assert all(stages[name] == "skipped" for name in STAGE_ORDER[4:])

        reviews = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "reviews"},
        )
        assert reviews.status_code == 202, reviews.text
        reviews_doc = reviews.json()
        assert reviews_doc["reviews"]["status"] == "succeeded"
        assert reviews_doc["reviews"]["q2"]["pending"] == 2
        assert len(reviews_doc["pending_review_ids"]) == 2
        stages = {stage["name"]: stage["status"] for stage in reviews_doc["stages"]}
        assert stages["cut_draft"] == "skipped"
        assert all(stages[name] == "skipped" for name in STAGE_ORDER[5:])
        assert reviews_doc["cut_id"] is None

        cut_draft = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "cut_draft"},
        )
        assert cut_draft.status_code == 202, cut_draft.text
        cut_doc = cut_draft.json()
        assert cut_doc["cut_draft"]["created"] is True
        assert cut_doc["cut_draft"]["cut"]["status"] == "draft"
        stages = {stage["name"]: stage["status"] for stage in cut_doc["stages"]}
        assert stages["assemble"] == "skipped"
        assert all(stages[name] == "skipped" for name in STAGE_ORDER[6:])
        cut_id = cut_doc["cut_draft"]["cut_id"]

        assemble = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "assemble"},
        )
        assert assemble.status_code == 202, assemble.text
        assemble_doc = assemble.json()
        assert assemble_doc["cut_draft"]["reused"] is True
        assert assemble_doc["cut_draft"]["cut_id"] == cut_id
        assert assemble_doc["assemble"]["status"] == "degraded"
        stages = {stage["name"]: stage["status"] for stage in assemble_doc["stages"]}
        assert stages["subtitles"] == "skipped"
        assert stages["dialogue_check"] == "skipped"

        subtitles = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "subtitles"},
        )
        assert subtitles.status_code == 202, subtitles.text
        subtitles_doc = subtitles.json()
        assert subtitles_doc["subtitles"]["status"] == "succeeded"
        stages = {stage["name"]: stage["status"] for stage in subtitles_doc["stages"]}
        assert stages["dialogue_check"] == "skipped"
        assert subtitles_doc["dialogue_check"]["status"] == "skipped"

        full = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "dialogue_check"},
        )
        assert full.status_code == 202, full.text
        full_doc = full.json()
        assert full_doc["status"] == "awaiting_human_review"
        stages = {stage["name"]: stage["status"] for stage in full_doc["stages"]}
        assert stages == {
            "validate": "succeeded",
            "prompt_tasks": "succeeded",
            "renders": "succeeded",
            "reviews": "succeeded",
            "cut_draft": "succeeded",
            "assemble": "degraded",
            "subtitles": "succeeded",
            "dialogue_check": "unsupported",
        }
        with env.app.state.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM episode_cut").fetchone()[0] == 1


def test_produce_dry_run_with_auto_prompt_plan_and_invalid_until(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        with env.app.state.db.connect() as db:
            events_before = db.execute("SELECT COUNT(*) FROM event").fetchone()[0]
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={
                "dry_run": True,
                "auto_prompt": True,
                "auto_vlm_shadow": True,
                "strict": True,
                "assemble_execute": True,
                "until": "full",
            },
        )
        assert response.status_code == 200, response.text
        doc = response.json()
        assert doc["status"] == "planned"
        assert doc["dry_run"] is True
        assert doc["auto_prompt"] is True
        assert doc["auto_vlm_shadow"] is True
        assert doc["strict"] is True
        assert doc["assemble_execute"] is True
        plan = doc["plan"]
        assert plan["stages"] == STAGE_ORDER
        assert plan["until_stage"] == "dialogue_check"
        assert plan["prompt_tasks"]["created"] == 2
        assert plan["prompt_writing"]["auto_prompt"] is True
        assert plan["prompt_writing"]["would_write"] == 2
        assert plan["prompt_writing"]["status"] == "planned"
        assert plan["reviews"]["vlm_shadow"].startswith("would request")
        assert plan["assemble"]["execute"] is True
        assert plan["cut_draft"]["would_create"] == 0
        assert plan["handoff"]["status"] == "awaiting_human_review"
        assert "deliver" in plan["not_implemented"]
        with env.app.state.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM production_job").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM prompt_task").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM event").fetchone()[0] == events_before
            assert db.execute(
                "SELECT COUNT(*) FROM event WHERE type LIKE 'production.%'"
            ).fetchone()[0] == 0

        invalid = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "nonsense-stage"},
        )
        assert invalid.status_code == 422
        assert invalid.json()["code"] == "invalid_input"


def test_produce_strict_returns_409_for_draft_cut_and_marks_job_failed(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text

        strict = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "strict": True, "until": "assemble"},
        )
        assert strict.status_code == 409, strict.text
        error = strict.json()
        assert error["code"] == "cut_not_frozen"
        assert error["details"]["stage"] == "assemble"
        production_id = error["details"]["production_id"]
        assert production_id.startswith("prod_")
        assert error["details"]["stages"]["assemble"] == "degraded"
        fetched = env.get("reader", f"/productions/{production_id}")
        assert fetched.status_code == 200
        fetched_doc = fetched.json()
        assert fetched_doc["status"] == "failed"
        assert fetched_doc["error"]
        assert fetched_doc["result"]["assemble"]["status"] == "degraded"
        with env.app.state.db.connect() as db:
            cut = db.execute("SELECT * FROM episode_cut").fetchone()
            assert cut["status"] == "draft"
            assert cut["approved_by"] is None
            q2 = db.execute(
                "SELECT * FROM review WHERE gate='Q2' AND status='pending'"
            ).fetchall()
            assert len(q2) == 2

        # Same request without strict returns the structured handoff document.
        relaxed = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "full"},
        )
        assert relaxed.status_code == 202, relaxed.text
        relaxed_doc = relaxed.json()
        assert relaxed_doc["status"] == "awaiting_human_review"
        assert relaxed_doc["assemble"]["status"] == "degraded"


def test_produce_frozen_cut_assemble_plan_and_execute_degraded(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        first = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True},
        )
        assert first.status_code == 202, first.text
        first_doc = first.json()
        cut_id = first_doc["cut_draft"]["cut_id"]
        assert first_doc["cut_draft"]["cut"]["status"] == "draft"

        # Human approves/freezes the cut through the delivery API.
        approve = env.post(
            "writer",
            f"/cuts/{cut_id}/approve",
            json={"expected_version": 1, "note": "human approved"},
        )
        assert approve.status_code == 200, approve.text
        frozen = approve.json()
        assert frozen["status"] == "frozen"
        assert frozen["version"] == 2
        assert frozen["approved_by"] == "writer"

        plan = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "assemble"},
        )
        assert plan.status_code == 202, plan.text
        plan_doc = plan.json()
        assert plan_doc["cut_draft"]["reused"] is True
        assert plan_doc["cut_draft"]["cut_id"] == cut_id
        assert plan_doc["cut_draft"]["cut"]["status"] == "frozen"
        assemble = plan_doc["assemble"]
        assert assemble["status"] == "succeeded"
        assert assemble["executed"] is False
        assert assemble["degraded"] is False
        assert assemble["plan_only"] is True
        assert assemble["job_id"].startswith("job_")
        assert assemble["artifact"]["kind"] == "assemble_plan"
        assert assemble["plan"]["commands"] >= 1

        execute = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "assemble", "assemble_execute": True},
        )
        assert execute.status_code == 202, execute.text
        exec_doc = execute.json()
        exec_assemble = exec_doc["assemble"]
        assert exec_assemble["execute_requested"] is True
        assert exec_assemble["executed"] is False
        assert exec_assemble["degraded"] is True
        assert exec_assemble["status"] == "degraded"
        assert exec_assemble["reasons"]
        assert exec_assemble["output"]["placeholder"] is True
        assert exec_assemble["artifact"]["placeholder"] is True
        with env.app.state.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM episode_cut").fetchone()[0] == 1
            assert db.execute(
                "SELECT COUNT(*) FROM delivery_artifact WHERE kind='assembled_video'"
            ).fetchone()[0] == 0

        strict_exec = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "assemble", "assemble_execute": True, "strict": True},
        )
        assert strict_exec.status_code == 422, strict_exec.text
        error = strict_exec.json()
        assert error["code"] == "assemble_preflight_failed"
        assert error["details"]["stage"] == "assemble"
        assert error["details"]["production_id"].startswith("prod_")


def test_produce_dialogue_check_flags_with_injected_transcriber(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        env.app.state.transcriber = FakeTranscriber(
            [
                {"text": "Hello, Ollie!", "start_sec": 0.1, "end_sec": 1.2},
            ]
        )
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "awaiting_human_review"
        dialogue = doc["dialogue_check"]
        assert dialogue["status"] == "flagged"
        assert dialogue["verdict"] == "flagged"
        assert dialogue["passed"] is False
        assert dialogue["flag_count"] >= 1
        assert dialogue["auto_reject"] is False
        assert dialogue["artifact"]["kind"] == "dialogue_check"
        assert Path(dialogue["artifact"]["path"]).is_file()
        subtitles = doc["subtitles"]
        assert subtitles["status"] == "succeeded"
        assert subtitles["alignment"]["transcript_source"] != "none"
        # Flagged dialogue check never auto-rejects or changes the pending Q2.
        with env.app.state.db.connect() as db:
            q2 = db.execute(
                "SELECT * FROM review WHERE gate='Q2' AND status='pending'"
            ).fetchall()
        assert len(q2) == 2
        assert all(row["verdict"] is None for row in q2)


def test_produce_injected_render_failure_is_structured_not_500(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        service = env.app.state.generation.service
        original = service.submit_shot_render
        failing_shot = base["shots"][1]

        def flaky_submit(request, user, shot_id, body, key):
            if shot_id == failing_shot:
                raise RuntimeError("injected render failure")
            return original(request, user, shot_id, body, key)

        service.submit_shot_render = flaky_submit
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "full"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "failed"
        renders = doc["renders"]
        assert renders["status"] == "failed"
        assert renders["completed"] == 1
        assert renders["failed"] == 1
        failed_entry = next(
            entry for entry in renders["shots"] if entry["shot_id"] == failing_shot
        )
        assert failed_entry["status"] == "failed"
        assert failed_entry["error"]["code"] == "render_submit_failed"
        cut_draft = doc["cut_draft"]
        assert cut_draft["status"] == "partial"
        assert cut_draft["created"] is True
        assert cut_draft["missing_shot_ids"] == [failing_shot]
        assert len(cut_draft["render_ids"]) == 1
        assert doc["reviews"]["q2"]["pending"] == 1
        assert doc["assemble"]["status"] == "degraded"
        assert doc["subtitles"]["status"] == "succeeded"
