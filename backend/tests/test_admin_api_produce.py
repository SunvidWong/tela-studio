"""Produce endpoint contract (admin_api route moved to app.production).

The old planning stub is now the real staged MVP orchestrator while keeping
the same URL, auth scope, error format and idempotency contract.
"""

from __future__ import annotations

import json

from test_agent_e2e_support import (
    TARGET_SENTENCE,
    create_series_episode,
    rest_env,
    write_valid_script,
)


def _code(response):
    return response.json().get("code")


def test_produce_validation_scopes_events_and_idempotency(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200, written.text

        assert env.client.post(
            f"/api/v1/episodes/{episode_id}/produce", json={}
        ).status_code == 401
        assert env.post("reader", f"/episodes/{episode_id}/produce", json={}).status_code == 403
        assert env.post("reviewer", f"/episodes/{episode_id}/produce", json={}).status_code == 403

        body = {"until": "delivered", "review": "vlm_then_human", "priority": 5}
        response = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json=body,
            key="produce-1",
        )
        assert response.status_code == 202, response.text
        doc = response.json()
        assert doc["status"] == "partial"  # prompts were just opened, nothing to render yet
        assert doc["dry_run"] is False
        assert doc["executed"] is True
        assert doc["implemented"] is True
        production_id = doc["production_id"]
        assert production_id.startswith("prod_")
        assert doc["job"] == production_id and doc["job_id"] == production_id
        assert doc["episode_id"] == episode_id
        assert doc["series_id"] == "s1"
        assert doc["script_version"] == 1
        assert doc["until"] == "delivered"
        assert doc["review"] == "vlm_then_human"
        assert doc["priority"] == 5
        assert doc["events"] == f"/api/v1/events?episode={episode_id}"
        assert doc["prompt_tasks"]["created"] == 2
        assert doc["prompt_tasks"]["existing"] == 0
        assert doc["renders"]["status"] == "awaiting_prompt"
        assert doc["renders"]["awaiting_prompt"] == 2
        stages = {stage["name"]: stage["status"] for stage in doc["stages"]}
        assert stages == {
            "validate": "succeeded",
            "prompt_tasks": "succeeded",
            "renders": "awaiting_prompt",
            "reviews": "awaiting_prompt",
            "cut_draft": "skipped",
            "assemble": "skipped",
            "subtitles": "skipped",
            "dialogue_check": "skipped",
        }
        assert "not implemented" in doc["message"].lower()
        assert "deliver" in doc["result"]["not_implemented"]
        assert doc["handoff"]["pending_review_ids"] == []
        assert doc["cut_id"] is None
        assert doc["links"]["delivery_audit"] == (
            f"/api/v1/episodes/{episode_id}/delivery-audit"
        )

        fetched = env.get("reader", f"/productions/{production_id}")
        assert fetched.status_code == 200, fetched.text
        fetched_doc = fetched.json()
        assert fetched_doc["production_id"] == production_id
        assert fetched_doc["status"] == "partial"
        assert [stage["name"] for stage in fetched_doc["stages"]] == [
            "validate",
            "prompt_tasks",
            "renders",
            "reviews",
            "cut_draft",
            "assemble",
            "subtitles",
            "dialogue_check",
        ]
        assert env.get("reader", "/productions/prod_missing").status_code == 404
        assert env.get("other", f"/productions/{production_id}").status_code == 403
        assert env.client.get(f"/api/v1/productions/{production_id}").status_code == 401

        # production.queued is in the core event log with the requested payload.
        with env.app.state.db.connect() as db:
            rows = db.execute(
                "SELECT * FROM event WHERE type='production.queued' AND target=?",
                (production_id,),
            ).fetchall()
            assert len(rows) == 1
            payload = json.loads(rows[0]["payload_json"])
        assert payload["production_id"] == production_id
        assert payload["episode_id"] == episode_id
        assert payload["script_version"] == 1
        assert payload["requested_by"] == "writer"
        assert payload["actor"] == "writer"
        assert payload["status"] == "queued"
        assert payload["dry_run"] is False
        assert payload["stages"] == [
            "validate",
            "prompt_tasks",
            "renders",
            "reviews",
            "cut_draft",
            "assemble",
            "subtitles",
            "dialogue_check",
        ]

        replay = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json=body,
            key="produce-1",
        )
        assert replay.status_code == 202 and replay.json() == doc
        conflict = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={**body, "priority": 9},
            key="produce-1",
        )
        assert conflict.status_code == 409 and _code(conflict) == "idempotency_conflict"

        stale = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={**body, "expected_script_version": 99},
        )
        assert stale.status_code == 409 and _code(stale) == "stale_version"
        assert stale.json()["details"]["current_version"] == 1
        matching = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={**body, "expected_script_version": 1},
        )
        assert matching.status_code == 202, matching.text
        second = matching.json()
        assert second["production_id"] != production_id
        assert second["prompt_tasks"]["created"] == 0
        assert second["prompt_tasks"]["existing"] == 2
        with env.app.state.db.connect() as db:
            assert db.execute(
                "SELECT COUNT(*) FROM prompt_task WHERE shot_id IN (?,?)",
                tuple(base["shots"]),
            ).fetchone()[0] == 2

        # admin token (produce or admin) can use the endpoint.
        assert env.post("admin", f"/episodes/{episode_id}/produce", json={}).status_code == 202

        # validation
        assert env.post(
            "writer", f"/episodes/{episode_id}/produce", json={"priority": "high"}
        ).status_code == 422
        assert env.post(
            "writer", f"/episodes/{episode_id}/produce", json={"bogus": True}
        ).status_code == 422

        # episode with no script -> 409 script_missing, missing episode -> 404
        no_script = env.post(
            "writer",
            "/series/s1/episodes",
            json={"title": "No script", "target_sentences": [TARGET_SENTENCE]},
        )
        assert no_script.status_code == 201, no_script.text
        no_script_id = no_script.json()["id"]
        missing_script = env.post(
            "writer", f"/episodes/{no_script_id}/produce", json={}
        )
        assert missing_script.status_code == 409
        assert _code(missing_script) == "script_missing"
        missing_episode = env.post(
            "writer", "/episodes/ep_missing/produce", json={}
        )
        assert missing_episode.status_code == 404
        assert _code(missing_episode) == "not_found"

        # cross-series token forbidden
        other = create_series_episode(env, series_id="s2", role="other")
        forbidden = env.post(
            "writer", f"/episodes/{other['episode_id']}/produce", json={}
        )
        assert forbidden.status_code == 403 and _code(forbidden) == "forbidden"

        # Audit shows the real production attempt; the old stub event is gone.
        audit = env.get(
            "reader", "/audit/events", params={"type": "production.queued"}
        )
        assert audit.status_code == 200
        rows = audit.json()["events"]
        assert rows
        assert any(event["payload"]["production_id"] == production_id for event in rows)
        assert any(event["actor"] == "writer" for event in rows)
        assert env.get(
            "reader", "/audit/events", params={"type": "episode.produce_planned"}
        ).json()["events"] == []
        # No prompts were submitted, so no render job was queued.
        assert env.get(
            "reader", "/audit/events", params={"type": "job.queued"}
        ).json()["events"] == []
