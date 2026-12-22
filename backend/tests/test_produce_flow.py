"""One-click episode production MVP flow tests (no network / GPU)."""

from __future__ import annotations

import json
from pathlib import Path

from test_agent_e2e_support import (
    GOOD_PROMPT,
    INVALID_PROMPT,
    create_prompt_task,
    create_series_episode,
    rest_env,
    submit_prompt,
    write_valid_script,
)

from app.core.db import Database
from app.pipeline import migrations as pipeline_migrations
from app.production import migrations as production_migrations


def _counts(env, shots):
    placeholders = ",".join("?" for _ in shots)
    with env.app.state.db.connect() as db:
        return {
            "prompt_tasks": db.execute(
                f"SELECT COUNT(*) FROM prompt_task WHERE shot_id IN ({placeholders})",
                tuple(shots),
            ).fetchone()[0],
            "production_jobs": db.execute(
                "SELECT COUNT(*) FROM production_job"
            ).fetchone()[0],
            "production_stages": db.execute(
                "SELECT COUNT(*) FROM production_stage"
            ).fetchone()[0],
            "events": db.execute("SELECT COUNT(*) FROM event").fetchone()[0],
        }


def _event_count(env, event_type):
    with env.app.state.db.connect() as db:
        return db.execute(
            "SELECT COUNT(*) FROM event WHERE type=?", (event_type,)
        ).fetchone()[0]


def _prepare_submitted_prompts(env, base, prompts=None):
    episode_id = base["episode_id"]
    tasks = []
    for index, shot_id in enumerate(base["shots"]):
        task = create_prompt_task(env, episode_id, shot_id)
        prompt = (prompts or {}).get(index, GOOD_PROMPT)
        submit_prompt(env, task["id"], prompt=prompt)
        tasks.append(task)
    return tasks


def test_produce_dry_run_is_read_only_and_plans_counts(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        # Initializes production schema without creating rows.
        assert env.get("reader", "/productions/prod_missing").status_code == 404
        before = _counts(env, base["shots"])
        assert before["production_jobs"] == 0

        body = {"dry_run": True, "priority": 3, "until": "delivered"}
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json=body,
            key="dry-1",
        )
        assert response.status_code == 200, response.text
        doc = response.json()
        assert doc["status"] == "planned"
        assert doc["dry_run"] is True
        assert doc["executed"] is False
        assert doc["implemented"] is True
        assert doc["job"] is None and doc["job_id"] is None
        assert doc["production_id"] is None
        assert doc["episode_id"] == episode_id
        assert doc["script_version"] == 1
        plan = doc["plan"]
        assert plan["prompt_tasks"]["created"] == 2
        assert plan["prompt_tasks"]["existing"] == 0
        assert [item["action"] for item in plan["prompt_tasks"]["items"]] == [
            "create",
            "create",
        ]
        assert plan["renders"] == {
            "would_submit": 0,
            "reuse": 0,
            "awaiting_prompt": 2,
            "q0_blocked": 0,
        }
        assert len(plan["shots"]) == 2
        assert all(item["render"]["status"] == "awaiting_prompt" for item in plan["shots"])
        assert "deliver" in plan["not_implemented"]
        assert "no prompt tasks" in doc["message"].lower()

        assert _counts(env, base["shots"]) == before
        assert _event_count(env, "production.queued") == 0

        replay = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json=body,
            key="dry-1",
        )
        assert replay.status_code == 200 and replay.json() == doc
        conflict = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={**body, "priority": 4},
            key="dry-1",
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "idempotency_conflict"
        assert _counts(env, base["shots"]) == before


def test_produce_mock_renders_and_pending_reviews(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        _prepare_submitted_prompts(env, base)

        dry = env.post(
            "writer", f"/episodes/{episode_id}/produce", json={"dry_run": True}
        )
        assert dry.status_code == 200, dry.text
        dry_plan = dry.json()["plan"]
        assert dry_plan["prompt_tasks"]["created"] == 0
        assert dry_plan["prompt_tasks"]["existing"] == 2
        assert dry_plan["renders"]["would_submit"] == 2
        assert all(item["q0"]["status"] == "pass" for item in dry_plan["shots"])

        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={"until": "delivered"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "awaiting_human_review", doc
        assert doc["executed"] is True and doc["implemented"] is True
        assert doc["prompt_tasks"]["created"] == 0
        assert doc["prompt_tasks"]["existing"] == 2
        renders = doc["renders"]
        assert renders["status"] == "succeeded"
        assert renders["submitted"] == 2
        assert renders["completed"] == 2
        assert renders["failed"] == 0
        assert renders["auto_executed"] is True
        assert len(renders["shots"]) == 2
        for entry in renders["shots"]:
            assert entry["status"] == "succeeded"
            assert entry["job_state"] == "succeeded"
            assert entry["reused"] is False
            assert entry["render_id"].startswith("r_")
            assert Path(entry["output_path"]).is_file()
        reviews = doc["reviews"]
        assert reviews["status"] == "succeeded"
        # Render-success automation already created Q0/Q1/Q1a/Q2 rows; the
        # production review stage reuses them (idempotent, no duplicates).
        assert reviews["q0"]["created"] == 0
        assert reviews["q0"]["existing"] == 2
        assert reviews["q2"]["created"] == 0
        assert reviews["q2"]["existing"] == 2
        assert reviews["q2"]["pending"] == 2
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
        # Automatic Q0/Q1/Q1a/Q2 rows were created by the render hook and
        # reused idempotently by the review stage.
        assert doc["reviews"]["q1"]["existing"] == 2
        assert doc["reviews"]["q1a"]["existing"] == 2
        assert len(doc["pending_review_ids"]) == 2
        assert doc["handoff"]["status"] == "awaiting_human_review"
        assert doc["handoff"]["not_delivered"] is True
        assert doc["handoff"]["links"]["delivery_audit"].endswith(
            f"/episodes/{episode_id}/delivery-audit"
        )
        cut_draft = doc["cut_draft"]
        assert cut_draft["status"] == "succeeded"
        assert cut_draft["created"] is True
        assert cut_draft["cut"]["status"] == "draft"
        assert cut_draft["frozen"] is False
        assert cut_draft["render_ids"] == [
            entry["render_id"] for entry in renders["shots"]
        ]
        assemble = doc["assemble"]
        assert assemble["status"] == "degraded"
        assert assemble["executed"] is False
        assert assemble["degraded"] is True
        assert assemble["reasons"][0]["code"] == "cut_not_frozen"
        subtitles = doc["subtitles"]
        assert subtitles["status"] == "succeeded"
        assert Path(subtitles["srt"]["path"]).is_file()
        assert Path(subtitles["ass"]["path"]).is_file()
        assert subtitles["count"] >= 1
        dialogue = doc["dialogue_check"]
        assert dialogue["status"] == "unsupported"
        assert dialogue["verdict"] == "unsupported"
        assert dialogue["reasons"][0]["code"] == "transcriber_unavailable"
        assert "deliver" in doc["result"]["not_implemented"]
        assert "cut_approve_freeze" in doc["result"]["not_implemented"]
        assert "resolve_bridge" not in doc["result"]["not_implemented"]
        assert "resolve_bridge_auto" in doc["result"]["handoff"]["links"]
        assert "prompt_writing" not in doc["result"]["not_implemented"]

        with env.app.state.db.connect() as db:
            q0_rows = db.execute(
                "SELECT * FROM review WHERE subject_type='prompt' AND gate='Q0'"
            ).fetchall()
            q2_rows = db.execute(
                "SELECT * FROM review WHERE subject_type='render' AND gate='Q2'"
            ).fetchall()
            renders_rows = db.execute(
                "SELECT * FROM gen_render WHERE shot_id IN (?,?)",
                tuple(base["shots"]),
            ).fetchall()
            needed = db.execute(
                "SELECT COUNT(*) FROM event WHERE type='review.needed'"
            ).fetchone()[0]
            queued = db.execute(
                "SELECT COUNT(*) FROM event WHERE type='job.queued'"
            ).fetchone()[0]
            cut_rows = db.execute("SELECT * FROM episode_cut").fetchall()
            q3_rows = db.execute("SELECT * FROM review WHERE gate='Q3'").fetchall()
            receipt_rows = db.execute(
                "SELECT COUNT(*) FROM delivery_receipt"
            ).fetchone()[0]
        assert len(q0_rows) == 2
        assert all(row["verdict"] == "pass" and row["status"] == "decided" for row in q0_rows)
        assert len(q2_rows) == 2
        assert all(row["status"] == "pending" and row["verdict"] is None for row in q2_rows)
        assert len(renders_rows) == 2
        assert all(row["status"] == "succeeded" for row in renders_rows)
        assert needed == 2
        assert queued == 2
        assert len(cut_rows) == 1
        assert cut_rows[0]["status"] == "draft"
        assert cut_rows[0]["approved_by"] is None
        assert q3_rows == []
        assert receipt_rows == 0

        queue = env.get("reader", "/reviews/queue", params={"gate": "Q2"})
        assert queue.status_code == 200
        assert len(queue.json()) == 2

        fetched = env.get("reader", f"/productions/{doc['production_id']}")
        assert fetched.status_code == 200
        assert fetched.json()["status"] == "awaiting_human_review"
        assert "deliver" in fetched.json()["result"]["not_implemented"]
        assert [stage["name"] for stage in fetched.json()["stages"]] == [
            "validate",
            "prompt_tasks",
            "renders",
            "reviews",
            "cut_draft",
            "assemble",
            "subtitles",
            "dialogue_check",
        ]
        assert fetched.json()["pending_review_ids"] == doc["pending_review_ids"]
        assert fetched.json()["cut_id"] == cut_draft["cut_id"]

        # Re-running produce reuses the existing renders and pending Q2 rows.
        again = env.post(
            "writer", f"/episodes/{episode_id}/produce", json={}
        )
        assert again.status_code == 202, again.text
        again_doc = again.json()
        assert again_doc["production_id"] != doc["production_id"]
        assert again_doc["status"] == "awaiting_human_review"
        assert again_doc["prompt_tasks"]["created"] == 0
        assert again_doc["prompt_tasks"]["existing"] == 2
        assert again_doc["renders"]["reused"] == 2
        assert again_doc["renders"]["submitted"] == 0
        assert again_doc["renders"]["completed"] == 2
        assert again_doc["reviews"]["q0"]["existing"] == 2
        assert again_doc["reviews"]["q1"]["created"] == 0
        assert again_doc["reviews"]["q1"]["existing"] == 2
        assert again_doc["reviews"]["q2"]["created"] == 0
        assert again_doc["reviews"]["q2"]["existing"] == 2
        assert again_doc["reviews"]["q2"]["pending"] == 2
        assert again_doc["cut_draft"]["created"] is False
        assert again_doc["cut_draft"]["reused"] is True
        assert again_doc["cut_draft"]["cut_id"] == cut_draft["cut_id"]
        assert again_doc["subtitles"]["reused"] is True
        assert again_doc["subtitles"]["srt"]["artifact_id"] == subtitles["srt"]["artifact_id"]
        with env.app.state.db.connect() as db:
            assert db.execute(
                "SELECT COUNT(*) FROM gen_render WHERE shot_id IN (?,?)",
                tuple(base["shots"]),
            ).fetchone()[0] == 2
            assert db.execute(
                "SELECT COUNT(*) FROM review WHERE gate='Q2' AND status='pending'"
            ).fetchone()[0] == 2
            assert db.execute("SELECT COUNT(*) FROM episode_cut").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM prompt_task").fetchone()[0] == 2
            assert db.execute(
                "SELECT COUNT(*) FROM delivery_artifact WHERE kind='srt'"
            ).fetchone()[0] == 1
            assert db.execute(
                "SELECT COUNT(*) FROM delivery_artifact WHERE kind='ass'"
            ).fetchone()[0] == 1
        assert len(
            env.get("reader", "/reviews/queue", params={"gate": "Q2"}).json()
        ) == 2


def test_produce_opens_reviews_after_manual_mock_render_completion(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        _prepare_submitted_prompts(env, base)
        env.app.state.production_auto_execute = False

        first = env.post("writer", f"/episodes/{episode_id}/produce", json={})
        assert first.status_code == 202, first.text
        first_doc = first.json()
        assert first_doc["status"] == "partial"
        assert first_doc["renders"]["status"] == "queued"
        assert first_doc["renders"]["submitted"] == 2
        assert first_doc["renders"]["queued"] == 2
        assert first_doc["renders"]["completed"] == 0
        assert first_doc["renders"]["auto_executed"] is False
        assert first_doc["reviews"]["status"] == "awaiting_render"
        assert first_doc["reviews"]["q2"]["pending"] == 0
        assert first_doc["reviews"]["q0"]["created"] == 2
        first_stages = {
            stage["name"]: stage["status"] for stage in first_doc["stages"]
        }
        assert first_stages["renders"] == "queued"
        assert first_stages["reviews"] == "awaiting_render"
        assert first_stages["cut_draft"] == "skipped"
        assert first_stages["assemble"] == "skipped"
        assert first_stages["subtitles"] == "skipped"
        assert first_stages["dialogue_check"] == "skipped"
        assert first_doc["cut_draft"]["reason"] == "no_completed_renders"
        assert env.get("reader", "/reviews/queue", params={"gate": "Q2"}).json() == []

        outcomes = []
        for _ in range(2):
            outcome = env.app.state.generation.service.run_once()
            assert outcome is not None and outcome.state == "succeeded"
            outcomes.append(outcome)
        assert len(outcomes) == 2

        second = env.post("writer", f"/episodes/{episode_id}/produce", json={})
        assert second.status_code == 202, second.text
        second_doc = second.json()
        assert second_doc["status"] == "awaiting_human_review"
        assert second_doc["renders"]["reused"] == 2
        assert second_doc["renders"]["submitted"] == 0
        assert second_doc["renders"]["completed"] == 2
        assert second_doc["reviews"]["q0"]["existing"] == 2
        assert second_doc["reviews"]["q1"]["existing"] == 2
        assert second_doc["reviews"]["q1a"]["existing"] == 2
        assert second_doc["reviews"]["q2"]["created"] == 0
        assert second_doc["reviews"]["q2"]["existing"] == 2
        assert second_doc["reviews"]["q2"]["pending"] == 2
        assert second_doc["cut_draft"]["created"] is True
        assert second_doc["cut_draft"]["cut"]["status"] == "draft"
        queue = env.get("reader", "/reviews/queue", params={"gate": "Q2"})
        assert len(queue.json()) == 2


def test_produce_q0_blocked_shot_is_not_rendered(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        _prepare_submitted_prompts(
            env, base, prompts={0: GOOD_PROMPT, 1: INVALID_PROMPT}
        )

        response = env.post("writer", f"/episodes/{episode_id}/produce", json={})
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "partial"
        assert doc["renders"]["q0_blocked"] == 1
        assert doc["renders"]["submitted"] == 1
        assert doc["renders"]["completed"] == 1
        assert doc["renders"]["status"] == "partial"
        blocked = next(
            entry for entry in doc["renders"]["shots"] if entry["status"] == "q0_blocked"
        )
        assert blocked["shot_id"] == base["shots"][1]
        assert blocked["problems"]
        assert doc["reviews"]["q0"]["created"] == 1
        assert doc["reviews"]["q0"]["existing"] == 1
        assert doc["reviews"]["q2"]["pending"] == 1
        q0_shot = next(
            item
            for item in doc["reviews"]["shots"]
            if item["shot_id"] == base["shots"][1]
        )
        assert q0_shot["q0"]["blocked"] is True
        assert q0_shot["q0"]["verdict"] == "fail"

        with env.app.state.db.connect() as db:
            assert db.execute(
                "SELECT COUNT(*) FROM gen_render WHERE shot_id=?",
                (base["shots"][1],),
            ).fetchone()[0] == 0
            failed_q0 = db.execute(
                "SELECT * FROM review WHERE gate='Q0' AND verdict='fail'"
            ).fetchall()
        assert len(failed_q0) == 1
        assert len(env.get("reader", "/reviews/queue", params={"gate": "Q2"}).json()) == 1


def test_produce_until_prompts_skips_render_and_executes_validation(tmp_path):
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
            json={"until": "prompts"},
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "partial"
        assert doc["prompt_tasks"]["created"] == 2
        assert doc["renders"]["status"] == "skipped"
        assert doc["reviews"]["status"] == "skipped"
        stages = {stage["name"]: stage["status"] for stage in doc["stages"]}
        assert stages == {
            "validate": "succeeded",
            "prompt_tasks": "succeeded",
            "renders": "skipped",
            "reviews": "skipped",
            "cut_draft": "skipped",
            "assemble": "skipped",
            "subtitles": "skipped",
            "dialogue_check": "skipped",
        }
        assert doc["prompt_writing"]["status"] == "skipped"
        assert doc["prompt_writing"]["reason"] == "auto_prompt_disabled"
        assert _event_count(env, "job.queued") == 0
        with env.app.state.db.connect() as db:
            rows = db.execute(
                "SELECT * FROM prompt_task WHERE shot_id IN (?,?) ORDER BY shot_id",
                tuple(base["shots"]),
            ).fetchall()
        assert len(rows) == 2
        assert all(row["source"] == "h3-prompt-writing" for row in rows)
        assert all(row["skill_version"] == "2026-11" for row in rows)
        assert all(row["nonce"] is None and row["signature"] is None for row in rows)
        payloads = [json.loads(row["payload_json"]) for row in rows]
        assert all(p["rules"]["required_source"] == "h3-prompt-writing" for p in payloads)
        assert all(p["provenance"]["nonce"] is None for p in payloads)


def test_produce_invalid_script_returns_422_problems(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, payload = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text
        broken = json.loads(json.dumps(payload))
        broken["segments"][0]["beats"][1]["start_frame"] = 100
        with env.app.state.db.write() as db:
            db.execute(
                "UPDATE script_version SET script_json=? WHERE episode_id=? AND version=1",
                (json.dumps(broken), episode_id),
            )
        response = env.post("writer", f"/episodes/{episode_id}/produce", json={})
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "invalid_script"
        assert any(
            problem["code"] == "timeline_gap"
            for problem in body["details"]["problems"]
        )
        with env.app.state.db.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM production_job").fetchone()[0] == 0
            assert db.execute(
                "SELECT COUNT(*) FROM prompt_task WHERE shot_id IN (?,?)",
                tuple(base["shots"]),
            ).fetchone()[0] == 0


def test_production_migrations_are_idempotent(tmp_path):
    db = Database(tmp_path / "compose.db")
    db.init()
    with db.write() as conn:
        pipeline_migrations.ensure_schema(conn)
        production_migrations.ensure_schema(conn)
        production_migrations.ensure_schema(conn)
    with db.write() as conn:
        production_migrations.apply(conn)
    with db.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"production_schema", "production_job", "production_stage"} <= tables
        assert conn.execute(
            "SELECT COUNT(*) FROM production_schema WHERE name=?",
            (production_migrations.SCHEMA_NAME,),
        ).fetchone()[0] == 1
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(production_job)")
        }
        assert {
            "episode_id",
            "series_id",
            "script_version",
            "status",
            "dry_run",
            "result_json",
        } <= columns
        stage_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(production_stage)")
        }
        assert {"production_id", "name", "status", "details_json"} <= stage_columns
