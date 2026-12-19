"""Minimal POST /episodes/{ep}/produce planning stub contract."""

from __future__ import annotations

from test_agent_e2e_support import (
    TARGET_SENTENCE,
    create_series_episode,
    rest_env,
    write_valid_script,
)


def _code(response):
    return response.json().get("code")


def test_produce_planned_stub_validation_scopes_and_idempotency(tmp_path):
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
        assert doc["status"] == "planned"
        assert doc["executed"] is False
        assert doc["implemented"] is False
        assert doc["episode_id"] == episode_id
        assert doc["series_id"] == "s1"
        assert doc["script_version"] == 1
        assert doc["until"] == "delivered"
        assert doc["review"] == "vlm_then_human"
        assert doc["priority"] == 5
        assert doc["job"] is None and doc["job_id"] is None
        assert doc["events"] == f"/api/v1/events?episode={episode_id}"
        assert "not implemented" in doc["message"].lower()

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
        matching = env.post(
            "writer",
            f"/episodes/{episode_id}/produce",
            json={**body, "expected_script_version": 1},
        )
        assert matching.status_code == 202, matching.text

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

        # the planning attempt is audited without pretending completion.
        audit = env.get(
            "reader", "/audit/events", params={"type": "episode.produce_planned"}
        )
        assert audit.status_code == 200
        rows = audit.json()["events"]
        assert rows
        assert all(event["payload"]["executed"] is False for event in rows)
        assert all(event["payload"]["implemented"] is False for event in rows)
        assert any(event["actor"] == "writer" for event in rows)
        assert env.get("reader", "/audit/events", params={"type": "job.queued"}).json()[
            "events"
        ] == []

