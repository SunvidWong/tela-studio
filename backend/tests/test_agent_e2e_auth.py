"""W3 auth/scopes E2E: real FastAPI routes + core API keys (401/403/404)."""

from __future__ import annotations

import pytest

from test_agent_e2e_support import (
    BASE,
    TARGET_SENTENCE,
    create_prompt_task,
    create_series_episode,
    rest_env,
    write_valid_script,
)

ROUTE = {
    "targets": [
        {
            "provider": "fake",
            "model": "fake-chat",
            "snapshot": "fake-chat@2026-11",
            "price": {"input_token": 1, "output_token": 2, "call": 5},
        }
    ],
    "local_only": True,
    "budget": {"per_episode": 1_000_000, "per_day": 5_000_000, "per_call": 100_000},
    "timeout": 30.0,
}


def _code(response):
    return response.json().get("code")


def test_scope_matrix_401_403_404_and_series_scope(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env, series_id="s1", role="writer")
        episode_id = base["episode_id"]
        shots = base["shots"]
        _valid, written, _payload = write_valid_script(env, episode_id, shots)
        assert written.status_code == 200
        task = create_prompt_task(env, episode_id, shots[0])

        other_series = env.post(
            "other",
            "/series",
            json={
                "id": "s2",
                "name": "Other",
                "characters": ["ollie"],
                "segment_count": 1,
            },
        )
        assert other_series.status_code == 201, other_series.text
        other_episode = env.post(
            "other",
            "/series/s2/episodes",
            json={"title": "Other ep", "target_sentences": [TARGET_SENTENCE]},
        )
        assert other_episode.status_code == 201, other_episode.text
        other_episode_id = other_episode.json()["id"]

        protected = [
            "/series",
            "/series/s1",
            f"/episodes/{episode_id}",
            "/prompt-tasks",
            "/reviews/queue",
            "/providers",
            "/usage",
            "/voices",
            "/events?since=0&timeout=0",
            "/jobs",
        ]
        for path in protected:
            response = env.client.get(BASE + path)
            assert response.status_code == 401, path
            assert _code(response) == "unauthorized"
            assert response.headers.get("X-Request-ID") == response.json()["request_id"]

        bad_token = env.client.get(
            BASE + "/series", headers={"Authorization": "Bearer not-a-real-token"}
        )
        assert bad_token.status_code == 401 and _code(bad_token) == "unauthorized"
        bad_scheme = env.client.get(
            BASE + "/series", headers={"Authorization": "Basic dXNlcjpwYXNz"}
        )
        assert bad_scheme.status_code == 401

        # read scope can read, cannot write/produce/review/models.
        assert env.get("reader", "/series").status_code == 200
        assert [item["id"] for item in env.get("reader", "/series").json()] == ["s1"]
        assert env.get("reader", "/series/s1").status_code == 200
        assert env.get("reader", f"/episodes/{episode_id}").status_code == 200
        assert env.get("reader", "/jobs").status_code == 200
        assert env.get("reader", "/providers").status_code == 200
        assert env.get("reader", "/usage").status_code == 200
        assert env.get("reader", "/reviews/queue").status_code == 200
        assert env.get("reader", "/voices").status_code == 200
        events = env.get("reader", "/events", params={"since": 0, "timeout": 0})
        assert events.status_code == 200
        assert events.headers["content-type"].startswith("text/event-stream")

        create_series_body = {
            "id": "s3",
            "name": "Forbidden",
            "characters": ["ollie"],
            "segment_count": 1,
        }
        read_create = env.post("reader", "/series", json=create_series_body)
        assert read_create.status_code == 403 and _code(read_create) == "forbidden"
        read_tasks = env.get("reader", "/prompt-tasks", params={"status": "open"})
        assert read_tasks.status_code == 403
        read_claim = env.post("reader", f"/prompt-tasks/{task['id']}/claim")
        assert read_claim.status_code == 403
        read_verdict = env.post(
            "reader",
            "/reviews/rv_missing/verdict",
            json={
                "expected_version": 1,
                "verdict": "pass",
                "reviewer": "alice",
            },
            key="read-verdict",
        )
        assert read_verdict.status_code == 403
        read_provider_test = env.post("reader", "/providers/fake/test")
        assert read_provider_test.status_code == 403

        # produce scope without read can list prompt tasks (producer route), not read.
        producer_tasks = env.get(
            "producer_only", "/prompt-tasks", params={"status": "open"}
        )
        assert producer_tasks.status_code == 200
        assert env.get("producer_only", "/series").status_code == 403
        assert env.get("producer_only", "/jobs").status_code == 403

        # series scope: writer only sees s1 and is rejected on s2 resources.
        assert env.get("other", "/series").json()[0]["id"] == "s2"
        assert env.get("other", "/series/s1").status_code == 403
        assert env.get("writer", "/series/s2").status_code == 403
        assert env.get("writer", f"/episodes/{other_episode_id}").status_code == 403
        assert env.get("writer", "/series/s2/episodes").status_code == 403
        assert env.get("writer", "/series/s1/episodes").status_code == 200

        # 404 for missing resources (scoped tokens still get 404 only for missing).
        assert env.get("writer", "/series/missing").status_code == 404
        assert env.get("writer", "/episodes/missing").status_code == 404
        missing_task = env.get("writer", "/prompt-tasks/missing")
        assert missing_task.status_code == 404 and _code(missing_task) == "not_found"
        assert env.get("reader", "/jobs/missing").status_code == 404
        missing_review = env.get("reader", "/reviews/rv_missing")
        assert missing_review.status_code == 404 and _code(missing_review) == "not_found"
        assert env.get("reader", f"/episodes/{episode_id}/script/versions/99").status_code == 404
        assert env.get("reader", "/providers/missing/models").status_code == 404
        assert env.post("models", "/providers/missing/test").status_code == 404
        assert env.get("reader", "/renders/r_missing").status_code == 404
        assert (
            env.get("reader", f"/episodes/{episode_id}/artifacts/art_missing").status_code
            == 404
        )

        # per-token rate limit and daily write limit return 429.
        assert env.get("limited", "/series").status_code == 429
        limited_write = env.post("write_limited", "/series", json=create_series_body)
        assert limited_write.status_code == 429 and _code(limited_write) == "rate_limited"


def test_admin_local_only_and_voice_train_approval_scopes(tmp_path):
    with rest_env(tmp_path) as env:
        assert env.get("admin", "/model-routes").status_code == 200
        created = env.post("admin", "/model-routes/prompt.write", json=ROUTE)
        assert created.status_code == 200, created.text
        assert created.json()["version"] == 1
        stale = env.post("admin", "/model-routes/prompt.write", json=ROUTE)
        assert stale.status_code == 422 and _code(stale) == "expected_version_required"
        assert env.post("writer", "/model-routes/prompt.write", json=ROUTE).status_code == 403
        assert env.post("models", "/model-routes/prompt.write", json=ROUTE).status_code == 403
        assert env.post(None, "/model-routes/prompt.write", json=ROUTE).status_code == 401

        # models scope: provider test only.
        assert env.post("models", "/providers/fake/test").status_code == 200
        assert env.post("admin", "/providers/fake/test").status_code == 200
        assert env.post("reader", "/providers/fake/test").status_code == 403
        assert env.post("writer", "/providers/fake/test").status_code == 403

        # approval queue: requester needs produce/voice/train; decision needs local admin.
        approval = env.post(
            "writer",
            "/approvals",
            json={"type": "gpu_export", "target": "job_1", "payload": {"note": "x"}},
        )
        assert approval.status_code == 201, approval.text
        approval_id = approval.json()["id"]
        assert env.get("reader", f"/approvals/{approval_id}").status_code == 200
        assert env.post("reader", "/approvals", json={"type": "gpu_export", "target": "j"}).status_code == 403
        assert (
            env.post("reviewer", f"/approvals/{approval_id}/approve", json={}).status_code
            == 403
        )
        assert (
            env.post("writer", f"/approvals/{approval_id}/approve", json={}).status_code
            == 403
        )
        approved = env.post(
            "admin", f"/approvals/{approval_id}/approve", json={"reason": "ok"}
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["approval"]["status"] == "approved"
        assert approved.json()["approval"]["decided_by"] == "admin"
        already = env.post("admin", f"/approvals/{approval_id}/reject", json={})
        assert already.status_code == 409 and _code(already) == "already_decided"

        # voice/train scopes: voice creation/design accepts voice or train, not read/produce.
        design = {
            "name": "Ollie Voice",
            "description": "bright child voice",
            "language": "en",
            "style": "cheerful",
        }
        assert env.post(None, "/voices:design", json=design).status_code == 401
        assert env.post("producer_only", "/voices:design", json=design).status_code == 403
        assert env.post("reader", "/voices:design", json=design).status_code == 403
        voice_created = env.post("voice", "/voices:design", json=design)
        assert voice_created.status_code == 201, voice_created.text
        assert voice_created.json()["voice"]["status"] == "designed"
        trainer_created = env.post("trainer", "/voices:design", json=design)
        assert trainer_created.status_code == 201, trainer_created.text
        # voice-only token cannot read (read scope is separate).
        assert env.get("voice", "/voices").status_code == 403
        listed = env.get("reader", "/voices")
        assert listed.status_code == 200
        assert len(listed.json()) == 2

    # Admin token from a non-loopback address is rejected even for read/admin routes.
    with rest_env(tmp_path / "lan", client_host=("127.0.0.1", 50123)) as lan:
        assert lan.get("admin", "/model-routes").status_code == 403
        lan_create = lan.post("admin", "/model-routes/prompt.write", json=ROUTE)
        assert lan_create.status_code == 403 and _code(lan_create) == "forbidden"
        assert lan.get("reader", "/series").status_code == 200
        assert lan.post("models", "/providers/fake/test").status_code == 200


def test_public_review_create_endpoint(tmp_path):
    with rest_env(tmp_path) as env:
        base = create_series_episode(env)
        episode_id = base["episode_id"]
        _valid, written, _script = write_valid_script(
            env, episode_id, base["shots"]
        )
        assert written.status_code == 200
        task = create_prompt_task(env, episode_id, base["shots"][0])
        response = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "prompt",
                "subject_id": task["id"],
                "expected_version": 1,
                "gate": "Q2",
                "contact_sheet_url": "https://example.invalid/sheets/p1.jpg",
                "tags": ["q2"],
                "notes": "pending human review",
            },
        )
        assert response.status_code == 201, response.text
        created = response.json()
        assert created["status"] == "pending"
        assert created["gate"] == "Q2"
        assert created["subject_type"] == "prompt"
        assert created["subject_id"] == task["id"]
        assert created["expected_version"] == 1
        assert created["verdict"] is None
        assert created["contact_sheet_url"] == "https://example.invalid/sheets/p1.jpg"
        assert created["tags"] == ["q2"]
        assert created["notes"] == "pending human review"
        assert created["agent_name"] == "reviewer"

        # Q2/Q3 cannot be auto-passed at creation time.
        auto_pass = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "prompt",
                "subject_id": task["id"],
                "expected_version": 1,
                "gate": "Q2",
                "verdict": "pass",
                "reviewer": "alice",
            },
        )
        assert auto_pass.status_code == 422
        assert _code(auto_pass) == "invalid_input"
        assert "verdict" in auto_pass.json()["details"]["fields"]

        # expected_version must match the subject's current version.
        stale = env.post(
            "reviewer",
            "/reviews",
            json={
                "subject_type": "prompt",
                "subject_id": task["id"],
                "expected_version": 99,
                "gate": "Q3",
            },
        )
        assert stale.status_code == 409
        assert _code(stale) == "stale_version"

        # review scope is required.
        forbidden = env.post(
            "writer",
            "/reviews",
            json={
                "subject_type": "prompt",
                "subject_id": task["id"],
                "expected_version": 1,
                "gate": "Q2",
            },
        )
        assert forbidden.status_code == 403


@pytest.mark.xfail(
    reason="Admin API key issuing/revocation endpoints (plan GET/POST/revoke /api-keys) are not implemented; core.auth.provision is internal only",
    strict=False,
)
def test_admin_api_keys_endpoint_gap(tmp_path):
    with rest_env(tmp_path) as env:
        response = env.post(
            "admin",
            "/api-keys",
            json={"agent": "new-agent", "scopes": ["read"], "series": ["s1"]},
        )
        assert response.status_code in (200, 201)


@pytest.mark.xfail(
    reason="GET /api/v1/agents/connections (Agent connection status) is not implemented",
    strict=False,
)
def test_agents_connections_endpoint_gap(tmp_path):
    with rest_env(tmp_path) as env:
        assert env.get("reader", "/agents/connections").status_code == 200
