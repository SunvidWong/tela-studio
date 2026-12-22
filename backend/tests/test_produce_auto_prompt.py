"""Produce auto prompt writing, review hook and human handoff tests.

All external effects are mocked/local: deterministic prompt writer, mock
render engine, fake VLM runner, local SQLite and tmp_path data root.
"""

from __future__ import annotations

import json
from pathlib import Path

from test_agent_e2e_support import (
    GOOD_PROMPT,
    create_series_episode,
    rest_env,
    submit_prompt,
    write_valid_script,
)

from app.production.prompt_writer import DeterministicPromptWriter
from app.reviews.models import VlmCheckResult, VlmReviewResult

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


class FlakyWriter:
    """First attempt returns an invalid prompt, second returns a valid draft."""

    name = "flaky-writer"
    provider = "local-fake"
    model = "flaky-v1"

    def __init__(self):
        self.calls = []

    def write_prompt(self, request):
        self.calls.append(
            {
                "attempt": request["attempt"],
                "feedback": list(request["feedback"]),
                "audio_policy": request["audio_policy"],
            }
        )
        if request["attempt"] == 1:
            return {"prompt": "invalid draft", "provider": "local-fake", "model": "flaky-v1"}
        draft = DeterministicPromptWriter().write_prompt(request)
        return {
            "prompt": draft.prompt,
            "provider": self.provider,
            "model": self.model,
        }


class FailingWriter:
    """Raises once, then keeps returning structurally invalid prompts."""

    name = "failing-writer"

    def __init__(self):
        self.calls = 0

    def write_prompt(self, request):
        self.calls += 1
        if request["attempt"] == 1:
            raise RuntimeError("writer exploded")
        return "still missing the required fields and timeline"


class FakeShadowRunner:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.calls = []

    def is_configured(self):
        return True

    def review(self, render_id, request):
        self.calls.append((render_id, request))
        if self.fail:
            raise RuntimeError("vlm backend down")
        return VlmReviewResult(
            provider="fake-vlm",
            model="fake-vl-1",
            request_id="vlm-req-1",
            checks=[
                VlmCheckResult(
                    name="character_count",
                    verdict="pass",
                    confidence=0.9,
                )
            ],
            summary="shadow says ok",
            confidence=0.9,
        )


def _auto_prompt_rows(env):
    with env.app.state.db.connect() as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT * FROM prompt_task ORDER BY rowid"
            ).fetchall()
        ]


def test_produce_auto_prompt_full_flow_stops_at_human_review(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text

        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "full"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "awaiting_human_review", doc
        assert doc["until"] == "full"
        assert [stage["name"] for stage in doc["stages"]] == STAGE_ORDER
        stages = {stage["name"]: stage["status"] for stage in doc["stages"]}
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

        # Prompt tasks were written and submitted through the core contract.
        assert doc["prompt_tasks"]["created"] == 2
        assert doc["prompt_tasks"]["existing"] == 0
        prompt_writing = doc["prompt_writing"]
        assert prompt_writing["status"] == "succeeded"
        assert prompt_writing["submitted"] == 2
        assert prompt_writing["failed"] == 0
        assert prompt_writing["writer"]["name"] == "deterministic-local"
        rows = _auto_prompt_rows(env)
        assert len(rows) == 2
        for row in rows:
            assert row["status"] == "submitted"
            assert row["source"] == "h3-prompt-writing"
            assert row["skill_version"] == "2026-11"
            assert row["nonce"] and row["signature"]
            assert row["author_agent"] == "writer"
            assert row["provider"] == "local-deterministic"
            assert row["model"] == "t3dsrx-h3-prompt-v1"
            prompt = row["prompt"]
            assert "3dsrx," in prompt
            assert "integrated_multimodal_description:" in prompt
            assert "overall_soundscape:" in prompt
            assert "non_diegetic_music:" in prompt
            assert "12.25s" in prompt
            validation = json.loads(row["validation_json"])
            assert validation["challenge"] is True
            assert validation["structure"]["valid"] is True
            assert validation["q0"]["verdict"] == "pass"
        assert all(
            item["status"] == "submitted" and item["q0"]["passed"]
            for item in prompt_writing["items"]
        )

        # Renders + automatic reviews: Q0/Q1/Q1a/Q2 exist once, Q2 pending.
        renders = doc["renders"]
        assert renders["submitted"] == 2
        assert renders["completed"] == 2
        assert renders["failed"] == 0
        assert renders["auto_executed"] is True
        for entry in renders["shots"]:
            assert entry["status"] == "succeeded"
            assert Path(entry["output_path"]).is_file()
        reviews = doc["reviews"]
        assert reviews["q0"]["existing"] == 2
        assert reviews["q0"]["created"] == 0
        assert reviews["q1"]["existing"] == 2
        assert reviews["q1a"]["existing"] == 2
        assert reviews["q2"]["existing"] == 2
        assert reviews["q2"]["pending"] == 2
        assert reviews["pending_review_ids"]
        assert len(reviews["pending_review_ids"]) == 2
        assert doc["pending_review_ids"] == reviews["pending_review_ids"]
        with env.app.state.db.connect() as db:
            gate_counts = dict(
                db.execute(
                    "SELECT gate, COUNT(*) FROM review GROUP BY gate"
                ).fetchall()
            )
            assert gate_counts == {"Q0": 2, "Q1": 2, "Q1a": 2, "Q2": 2}
            assert db.execute(
                "SELECT COUNT(*) FROM review WHERE gate='Q3'"
            ).fetchone()[0] == 0
            pending = db.execute(
                "SELECT * FROM review WHERE gate='Q2'"
            ).fetchall()
            assert all(row["status"] == "pending" and row["verdict"] is None for row in pending)

        # Cut draft: created, ordered by shot, not approved/frozen.
        cut_draft = doc["cut_draft"]
        assert cut_draft["created"] is True
        assert cut_draft["cut"]["status"] == "draft"
        assert cut_draft["frozen"] is False
        assert cut_draft["cut"]["approved_by"] is None
        cut_id = cut_draft["cut_id"]
        assert doc["cut_id"] == cut_id
        assert cut_draft["render_ids"] == [
            entry["render_id"] for entry in renders["shots"]
        ]

        # Assemble degraded honestly on the draft cut (no freeze, no fake run).
        assemble = doc["assemble"]
        assert assemble["status"] == "degraded"
        assert assemble["executed"] is False
        assert assemble["degraded"] is True
        assert assemble["reasons"][0]["code"] == "cut_not_frozen"
        assert assemble["needs_human_action"] == "cut_approve_freeze"

        # Subtitles generated draft SRT/ASS; dialogue-check unsupported record.
        subtitles = doc["subtitles"]
        assert subtitles["status"] == "succeeded"
        assert subtitles["count"] >= 1
        assert Path(subtitles["srt"]["path"]).is_file()
        assert Path(subtitles["ass"]["path"]).is_file()
        assert subtitles["srt"]["kind"] == "srt"
        assert subtitles["ass"]["kind"] == "ass"
        dialogue = doc["dialogue_check"]
        assert dialogue["status"] == "unsupported"
        assert dialogue["verdict"] == "unsupported"
        assert dialogue["reasons"][0]["code"] == "transcriber_unavailable"

        # Handoff todo/links; nothing automatic beyond human gates.
        handoff = doc["handoff"]
        assert handoff["status"] == "awaiting_human_review"
        assert handoff["pending_review_ids"] == reviews["pending_review_ids"]
        assert handoff["cut_id"] == cut_id
        assert handoff["cut_status"] == "draft"
        assert handoff["not_delivered"] is True
        assert handoff["auto_passed_q2"] is False
        assert handoff["auto_frozen_cut"] is False
        assert handoff["links"]["delivery_audit"] == (
            f"/api/v1/episodes/{episode_id}/delivery-audit"
        )
        assert handoff["links"]["production"] == f"/api/v1/productions/{doc['production_id']}"
        action_names = [item["action"] for item in handoff["next_actions"]]
        assert "review_q2" in action_names
        assert "approve_cut" in action_names
        assert "q3_final_review" in action_names
        assert "deliver" in action_names
        artifact_kinds = {item["kind"] for item in handoff["artifacts"]}
        assert {"srt", "ass"} <= artifact_kinds
        assert "deliver" in doc["result"]["not_implemented"]
        assert "cut_approve_freeze" in doc["result"]["not_implemented"]
        assert "resolve_bridge" not in doc["result"]["not_implemented"]
        assert "resolve_bridge_auto" in doc["result"]["handoff"]["links"]
        assert "q3_final_review" in doc["result"]["not_implemented"]
        for removed in (
            "prompt_writing",
            "q1_video_probe",
            "q1a_audio_probe",
            "vlm_shadow_review",
            "cut_edit",
            "assemble",
            "subtitles",
            "dialogue_check",
        ):
            assert removed not in doc["result"]["not_implemented"]

        with env.app.state.db.connect() as db:
            cut_row = db.execute(
                "SELECT * FROM episode_cut WHERE id=?", (cut_id,)
            ).fetchone()
            assert cut_row["status"] == "draft"
            assert cut_row["approved_by"] is None
            assert db.execute(
                "SELECT COUNT(*) FROM delivery_receipt"
            ).fetchone()[0] == 0
            assert db.execute(
                "SELECT COUNT(*) FROM event WHERE type LIKE '%delivered%'"
            ).fetchone()[0] == 0
            assert db.execute(
                "SELECT COUNT(*) FROM event WHERE type='production.queued'"
            ).fetchone()[0] == 1
            assert db.execute(
                "SELECT COUNT(*) FROM event WHERE type='production.prompt_written'"
            ).fetchone()[0] == 2
            idem_keys = [
                row["key"]
                for row in db.execute(
                    "SELECT key FROM idempotency WHERE key LIKE 'produce:%'"
                ).fetchall()
            ]
            # 2 shots x claim/heartbeat/submit + 2 render submit keys.
            assert len(idem_keys) == 8
            assert sum("prompt-claim" in key for key in idem_keys) == 2
            assert sum("prompt-heartbeat" in key for key in idem_keys) == 2
            assert sum("prompt-submit" in key for key in idem_keys) == 2

        # GET /productions/{id} returns complete stages/results/handoff.
        fetched = env.get("reader", f"/productions/{doc['production_id']}")
        assert fetched.status_code == 200
        fetched_doc = fetched.json()
        assert fetched_doc["status"] == "awaiting_human_review"
        assert [stage["name"] for stage in fetched_doc["stages"]] == STAGE_ORDER
        for key in (
            "prompt_tasks",
            "prompt_writing",
            "renders",
            "reviews",
            "cut_draft",
            "assemble",
            "subtitles",
            "dialogue_check",
            "handoff",
            "pending_review_ids",
            "cut_id",
            "artifacts",
            "links",
        ):
            assert key in fetched_doc
        assert fetched_doc["cut_id"] == cut_id
        assert fetched_doc["pending_review_ids"] == reviews["pending_review_ids"]

        # Re-running produce is idempotent: no duplicate prompts/renders/reviews/cut.
        again = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "full"},
        )
        assert again.status_code == 202, again.text
        again_doc = again.json()
        assert again_doc["production_id"] != doc["production_id"]
        assert again_doc["status"] == "awaiting_human_review"
        assert again_doc["prompt_tasks"]["created"] == 0
        assert again_doc["prompt_tasks"]["existing"] == 2
        assert again_doc["prompt_writing"]["submitted"] == 0
        assert again_doc["prompt_writing"]["already_submitted"] == 2
        assert again_doc["renders"]["submitted"] == 0
        assert again_doc["renders"]["reused"] == 2
        assert again_doc["renders"]["completed"] == 2
        assert again_doc["reviews"]["q0"]["created"] == 0
        assert again_doc["reviews"]["q1"]["created"] == 0
        assert again_doc["reviews"]["q1a"]["created"] == 0
        assert again_doc["reviews"]["q2"]["created"] == 0
        assert again_doc["reviews"]["q2"]["existing"] == 2
        assert again_doc["reviews"]["q2"]["pending"] == 2
        assert again_doc["cut_draft"]["cut_id"] == cut_id
        assert again_doc["cut_draft"]["created"] is False
        assert again_doc["cut_draft"]["reused"] is True
        assert again_doc["subtitles"]["reused"] is True
        assert again_doc["subtitles"]["srt"]["artifact_id"] == subtitles["srt"]["artifact_id"]
        # Draft cut assemble degrades again with the same structured reason
        # (no assemble artifact is created for a non-frozen cut).
        assert again_doc["assemble"]["status"] == "degraded"
        assert again_doc["assemble"]["reasons"][0]["code"] == "cut_not_frozen"
        with env.app.state.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM prompt_task").fetchone()[0] == 2
            assert db.execute("SELECT COUNT(*) FROM gen_render").fetchone()[0] == 2
            assert db.execute("SELECT COUNT(*) FROM episode_cut").fetchone()[0] == 1
            assert db.execute(
                "SELECT COUNT(*) FROM review WHERE gate='Q2' AND status='pending'"
            ).fetchone()[0] == 2
            assert db.execute(
                "SELECT COUNT(*) FROM delivery_artifact WHERE kind='srt'"
            ).fetchone()[0] == 1
            assert db.execute(
                "SELECT COUNT(*) FROM delivery_artifact WHERE kind='ass'"
            ).fetchone()[0] == 1
            assert db.execute(
                "SELECT COUNT(*) FROM idempotency WHERE key LIKE 'produce:%'"
            ).fetchone()[0] == 8


def test_produce_auto_prompt_false_then_manual_submit_continues(tmp_path):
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
            json={"until": "prompts"},
        )
        assert first.status_code == 202, first.text
        doc = first.json()
        assert doc["status"] == "partial"
        assert doc["prompt_tasks"]["created"] == 2
        assert doc["prompt_tasks"]["existing"] == 0
        assert doc["prompt_writing"]["status"] == "skipped"
        assert doc["prompt_writing"]["auto_prompt"] is False
        assert doc["prompt_writing"]["reason"] == "auto_prompt_disabled"
        assert doc["renders"]["status"] == "skipped"
        with env.app.state.db.connect() as db:
            rows = db.execute("SELECT * FROM prompt_task").fetchall()
        assert len(rows) == 2
        assert all(row["status"] == "open" and row["prompt"] is None for row in rows)

        # Manual agent claim/submit flow still drives the rest of produce.
        with env.app.state.db.connect() as db:
            task_ids = [row["id"] for row in db.execute("SELECT id FROM prompt_task")]
        for task_id in task_ids:
            submit_prompt(env, task_id, prompt=GOOD_PROMPT)

        second = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "dialogue_check"},
        )
        assert second.status_code == 202, second.text
        second_doc = second.json()
        assert second_doc["status"] == "awaiting_human_review"
        assert second_doc["prompt_tasks"]["created"] == 0
        assert second_doc["prompt_tasks"]["existing"] == 2
        assert second_doc["renders"]["completed"] == 2
        assert second_doc["reviews"]["q0"]["existing"] == 2
        assert second_doc["reviews"]["q2"]["pending"] == 2
        assert second_doc["cut_draft"]["created"] is True
        assert "deliver" in second_doc["result"]["not_implemented"]


def test_produce_auto_prompt_retries_and_records_writer_failures(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        writer = FlakyWriter()
        env.app.state.production_prompt_writer = writer

        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "reviews"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["prompt_writing"]["status"] == "succeeded"
        assert doc["prompt_writing"]["submitted"] == 2
        assert len(writer.calls) == 4  # 2 shots x (invalid attempt + retry)
        first_attempts = [call for call in writer.calls if call["attempt"] == 1]
        retry_attempts = [call for call in writer.calls if call["attempt"] == 2]
        assert len(first_attempts) == 2 and len(retry_attempts) == 2
        assert all(
            any("missing required field" in problem for problem in call["feedback"])
            for call in retry_attempts
        )
        rows = _auto_prompt_rows(env)
        assert all(row["status"] == "submitted" for row in rows)
        assert all(row["provider"] == "local-fake" and row["model"] == "flaky-v1" for row in rows)
        for item in doc["prompt_writing"]["items"]:
            assert item["status"] == "submitted"
            assert len(item["attempts"]) == 2
            assert item["attempts"][0]["ok"] is False
            assert item["attempts"][1]["ok"] is True
            assert item["retries"] == 1
        assert doc["renders"]["completed"] == 2
        assert doc["reviews"]["q2"]["pending"] == 2
        assert doc["cut_draft"]["status"] == "skipped"

    with rest_env(tmp_path / "fail") as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        failing = FailingWriter()
        env.app.state.production_prompt_writer = failing

        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "full"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "partial"
        assert failing.calls == 6  # 2 shots x 3 bounded attempts
        prompt_writing = doc["prompt_writing"]
        assert prompt_writing["status"] == "failed"
        assert prompt_writing["submitted"] == 0
        assert prompt_writing["failed"] == 2
        for item in prompt_writing["items"]:
            assert item["status"] == "failed"
            assert item["reason"] == "q0_validation_failed"
            assert len(item["attempts"]) == 3
            assert item["attempts"][0]["problems"][0].startswith("writer_error:")
            assert item["retries"] == 2
        # Prompt tasks stay open; renders/reviews stop at awaiting_prompt.
        rows = _auto_prompt_rows(env)
        assert len(rows) == 2
        assert all(row["status"] == "open" and row["prompt"] is None for row in rows)
        assert doc["renders"]["status"] == "awaiting_prompt"
        assert doc["renders"]["awaiting_prompt"] == 2
        assert doc["renders"]["submitted"] == 0
        assert doc["reviews"]["status"] == "awaiting_prompt"
        assert doc["cut_draft"]["status"] == "skipped"
        assert doc["cut_draft"]["reason"] == "no_completed_renders"
        with env.app.state.db.connect() as db:
            assert db.execute(
                "SELECT COUNT(*) FROM event WHERE type='production.prompt_writing_failed'"
            ).fetchone()[0] == 2


def test_produce_prompt_writer_honours_audio_policy(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        version = base["series"]["version"]
        updated = env.put(
            "writer",
            "/series/s1/audio-policy",
            json={"expected_version": version, "audio_policy": "native_music_off"},
        )
        assert updated.status_code == 200, updated.text
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "full"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "awaiting_human_review"
        assert doc["prompt_writing"]["submitted"] == 2
        rows = _auto_prompt_rows(env)
        assert len(rows) == 2
        for row in rows:
            prompt = row["prompt"]
            assert "no music" in prompt.lower()
            assert "non_diegetic_music: no music." in prompt
            assert row["status"] == "submitted"
        assert doc["reviews"]["q0"]["existing"] == 2
        with env.app.state.db.connect() as db:
            q0 = db.execute("SELECT * FROM review WHERE gate='Q0'").fetchall()
        assert all(row["verdict"] == "pass" for row in q0)

    with rest_env(tmp_path / "dub") as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        updated = env.put(
            "writer",
            "/series/s1/audio-policy",
            json={"expected_version": base["series"]["version"], "audio_policy": "external_dub"},
        )
        assert updated.status_code == 200, updated.text
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "until": "prompts"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        rows = _auto_prompt_rows(env)
        assert len(rows) == 2
        for row in rows:
            assert row["status"] == "submitted"
            assert "external dub" in row["prompt"].lower()
        assert all(item["status"] == "submitted_q0_blocked" for item in doc["prompt_writing"]["items"])
        assert all(item["q0"]["verdict"] == "fail" for item in doc["prompt_writing"]["items"])


def test_produce_auto_vlm_shadow_is_advisory_and_failures_are_noted(tmp_path):
    with rest_env(tmp_path) as env:
        # Let produce be the only caller of review automation for this test.
        env.app.state.reviews_automation_enabled = False
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        runner = FakeShadowRunner()
        env.app.state.vlm_runner = runner

        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "auto_vlm_shadow": True},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "awaiting_human_review"
        assert len(runner.calls) == 2
        shadow = doc["reviews"]["vlm_shadow"]
        assert shadow["requested"] is True
        assert shadow["status"] == "recorded"
        assert shadow["records"] == 2
        with env.app.state.db.connect() as db:
            q2 = db.execute(
                "SELECT * FROM review WHERE gate='Q2' AND status='pending'"
            ).fetchall()
            shadow_rows = db.execute(
                "SELECT * FROM review WHERE gate='Q2' AND status='shadow'"
            ).fetchall()
            assert len(shadow_rows) == 2
            evidence = [json.loads(row["evidence_json"]) for row in q2]
            assert all("vlm_shadow" in item for item in evidence)
            assert all(item["vlm_shadow"]["status"] == "recorded" for item in evidence)
        assert len(q2) == 2
        assert all(row["status"] == "pending" and row["verdict"] is None for row in q2)
        assert len(doc["pending_review_ids"]) == 2
        assert doc["handoff"]["auto_passed_q2"] is False

    with rest_env(tmp_path / "vlm_fail") as env:
        env.app.state.reviews_automation_enabled = False
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        env.app.state.vlm_runner = FakeShadowRunner(fail=True)
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True, "auto_vlm_shadow": True},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "awaiting_human_review"
        shadow = doc["reviews"]["vlm_shadow"]
        assert shadow["requested"] is True
        assert shadow["status"] == "error"
        assert shadow["records"] == 0
        assert shadow["notes"]
        with env.app.state.db.connect() as db:
            q2 = db.execute(
                "SELECT * FROM review WHERE gate='Q2' AND status='pending'"
            ).fetchall()
        assert len(q2) == 2
        assert all(row["status"] == "pending" and row["verdict"] is None for row in q2)

    with rest_env(tmp_path / "vlm_disabled") as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"auto_prompt": True},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["reviews"]["vlm_shadow"]["requested"] is False
        assert doc["reviews"]["vlm_shadow"]["status"] == "not_run"
        assert doc["reviews"]["vlm_shadow"]["reason"] == "auto_vlm_shadow_false"
