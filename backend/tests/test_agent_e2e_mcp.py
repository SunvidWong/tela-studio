"""W3 MCP 7-tool E2E through an in-process FastAPI app (no sockets, no LLM)."""

from __future__ import annotations

import json

import httpx
import pytest

from app.mcp_server import tools
from app.mcp_server.client import StudioApiClient
from app.providers.base import ProviderError
from app.providers.fake import FakeProvider
from test_agent_e2e_support import (
    BASE,
    GOOD_PROMPT,
    TARGET_SENTENCE,
    async_env,
    storyboard_payload,
)


async def _seed_base(env) -> tuple[str, list[str]]:
    series = await env.post(
        "writer",
        "/series",
        json={
            "id": "s1",
            "name": "Ollie",
            "characters": ["ollie", "pinch"],
            "segment_count": 2,
        },
    )
    assert series.status_code == 201, series.text
    episode = await env.post(
        "writer",
        "/series/s1/episodes",
        json={"title": "Ep1", "target_sentences": [TARGET_SENTENCE]},
    )
    assert episode.status_code == 201, episode.text
    episode_doc = episode.json()
    episode_id = episode_doc["id"]
    shots = [shot["id"] for shot in episode_doc["shots"]]
    payload = storyboard_payload(shots)
    validated = await env.post(
        "writer", f"/episodes/{episode_id}/script:validate", json={"script": payload}
    )
    assert validated.status_code == 200 and validated.json()["valid"] is True
    written = await env.put(
        "writer",
        f"/episodes/{episode_id}/script",
        json={"expected_version": 0, "script": payload},
    )
    assert written.status_code == 200, written.text
    return episode_id, shots


async def _create_task(env, episode_id: str, shot_id: str) -> str:
    response = await env.post(
        "writer",
        f"/episodes/{episode_id}/prompt-tasks",
        json={"type": "video", "shot_ids": [shot_id]},
    )
    assert response.status_code == 201, response.text
    return response.json()["tasks"][0]["id"]


def _client(env, token: str) -> StudioApiClient:
    return StudioApiClient(
        http_client=env.http,
        base_url="http://tela.test" + BASE,
        token=token,
    )


@pytest.mark.asyncio
async def test_mcp_seven_tools_e2e_against_inprocess_app(tmp_path):
    async with async_env(tmp_path) as env:
        episode_id, shots = await _seed_base(env)
        task_id = await _create_task(env, episode_id, shots[0])
        client = _client(env, env.tokens["writer"])
        token = env.tokens["writer"]
        assert token not in repr(client) and token not in str(client)
        assert isinstance(env.http._transport, httpx.ASGITransport)

        # 1) studio_status
        status_result = await tools.call_tool_by_name(client, "studio_status", {})
        assert status_result["ok"] is True, status_result
        assert status_result["status"] == "ok"
        data = status_result["data"]
        assert data["reachable"] is True and data["overall"] == "ok"
        assert data["health"]["data"] == {"status": "ok"}
        assert data["host"]["data"]["system"]
        models_section = data["models"]
        assert models_section["ok"] is True
        assert models_section["data"]["models_count"] == 2
        assert models_section["data"]["availability"] == {
            "available": 2,
            "unavailable": 0,
            "unknown": 0,
        }
        provider = models_section["data"]["providers"][0]
        assert provider["id"] == "fake"
        assert provider["locality"] == "local"
        assert provider["models_count"] == 2
        assert data["jobs"]["ok"] is True and data["jobs"]["data"]["total"] == 0
        assert data["usage"]["ok"] is True
        assert token not in json.dumps(status_result)

        # 2) list_models (real generation provider endpoint returns string model names)
        models_result = await tools.call_tool_by_name(client, "list_models", {})
        assert models_result["ok"] is True, models_result
        assert models_result["data"]["counts"] == {"providers": 1, "models": 2}
        assert {item["id"] for item in models_result["data"]["models"]} == {
            "fake-chat",
            "fake-vl",
        }
        assert all(item["locality"] == "local" for item in models_result["data"]["models"])
        filtered = await tools.call_tool_by_name(
            client, "list_models", {"provider_id": "fake"}
        )
        assert filtered["ok"] is True
        missing_provider = await tools.call_tool_by_name(
            client, "list_models", {"provider_id": "missing"}
        )
        assert missing_provider["ok"] is False
        assert missing_provider["status"] == "not_found"
        assert missing_provider["error"]["code"] == "provider_not_found"

        # 3) next_prompt_task
        next_result = await tools.call_tool_by_name(
            client, "next_prompt_task", {"idempotency_key": "mcp-claim-1"}
        )
        assert next_result["ok"] is True, next_result
        assert next_result["status"] == "claimed"
        task_view = next_result["data"]["task"]
        assert next_result["data"]["task_id"] == task_id
        assert task_view["id"] == task_id and task_view["shot_id"] == shots[0]
        assert task_view["expected_version"] == 1
        lease = next_result["data"]["lease"]
        assert lease["expected_version"] == 1
        assert lease["lease_token"] and lease["nonce"] and lease["signature"]
        empty_result = await tools.call_tool_by_name(client, "next_prompt_task", {})
        assert empty_result["ok"] is True
        assert empty_result["status"] == "empty"
        assert empty_result["data"] == {"task": None, "lease": None}

        # 4) heartbeat_prompt_task
        heartbeat = await tools.call_tool_by_name(
            client,
            "heartbeat_prompt_task",
            {
                "task_id": task_id,
                "lease_token": lease["lease_token"],
                "idempotency_key": "mcp-hb-1",
            },
        )
        assert heartbeat["ok"] is True, heartbeat
        assert heartbeat["status"] == "renewed"
        assert heartbeat["data"]["lease"]["lease_token"] == lease["lease_token"]
        assert heartbeat["data"]["lease"]["expires_at"] >= lease["expires_at"]
        bad_heartbeat = await tools.call_tool_by_name(
            client,
            "heartbeat_prompt_task",
            {
                "task_id": task_id,
                "lease_token": "not-the-lease",
                "idempotency_key": "mcp-hb-bad",
            },
        )
        assert bad_heartbeat["ok"] is False
        assert bad_heartbeat["status"] == "conflict"
        assert bad_heartbeat["error"]["code"] == "lease_expired"
        assert bad_heartbeat.get("http_status") == 409

        # 5) submit_prompt: schema validation, 422/409 passthrough, replay, conflict
        missing_key = await tools.call_tool_by_name(
            client,
            "submit_prompt",
            {
                "task_id": task_id,
                "lease_token": lease["lease_token"],
                "expected_version": lease["expected_version"],
                "prompt": GOOD_PROMPT,
                "nonce": lease["nonce"],
                "signature": lease["signature"],
                "skill_version": "2026-11",
            },
        )
        assert missing_key["ok"] is False
        assert missing_key["status"] == "rejected"
        assert missing_key["error"]["code"] == "invalid_input"
        assert "idempotency_key" in missing_key["error"]["details"]["fields"]

        submit_args = {
            "task_id": task_id,
            "lease_token": lease["lease_token"],
            "expected_version": lease["expected_version"],
            "prompt": GOOD_PROMPT,
            "nonce": lease["nonce"],
            "signature": lease["signature"],
            "skill_version": "2026-11",
            "idempotency_key": "mcp-submit-1",
        }
        bad_sig = await tools.call_tool_by_name(
            client,
            "submit_prompt",
            {**submit_args, "signature": "bad-signature", "idempotency_key": "mcp-sig-bad"},
        )
        assert bad_sig["ok"] is False
        assert bad_sig["status"] == "rejected"
        assert bad_sig["error"]["code"] == "invalid_provenance"
        assert bad_sig.get("http_status") == 422

        stale = await tools.call_tool_by_name(
            client,
            "submit_prompt",
            {**submit_args, "expected_version": 2, "idempotency_key": "mcp-stale"},
        )
        assert stale["ok"] is False
        assert stale["status"] == "conflict"
        assert stale["error"]["code"] == "stale_version"
        assert stale.get("http_status") == 409

        submitted = await tools.call_tool_by_name(client, "submit_prompt", submit_args)
        assert submitted["ok"] is True, submitted
        assert submitted["status"] == "submitted"
        assert submitted["http_status"] == 200
        assert submitted["data"]["status"] == "submitted"
        assert submitted["data"]["expected_version"] == 2
        assert submitted["data"]["prompt"] == GOOD_PROMPT
        assert token not in json.dumps(submitted)
        replay = await tools.call_tool_by_name(client, "submit_prompt", submit_args)
        assert replay == submitted
        conflict = await tools.call_tool_by_name(
            client,
            "submit_prompt",
            {**submit_args, "prompt": GOOD_PROMPT + " changed"},
        )
        assert conflict["ok"] is False
        assert conflict["status"] == "conflict"
        assert conflict["error"]["code"] == "idempotency_conflict"
        assert conflict.get("http_status") == 409

        # lease expiry 409 passthrough on a fresh task
        task2_id = await _create_task(env, episode_id, shots[0])
        next2 = await tools.call_tool_by_name(
            client, "next_prompt_task", {"idempotency_key": "mcp-claim-2"}
        )
        assert next2["ok"] is True and next2["data"]["task_id"] == task2_id
        lease2 = next2["data"]["lease"]
        with env.app.state.db.write() as db:
            db.execute(
                "UPDATE prompt_task SET lease_expires_at=0 WHERE id=?", (task2_id,)
            )
        expired_hb = await tools.call_tool_by_name(
            client,
            "heartbeat_prompt_task",
            {"task_id": task2_id, "lease_token": lease2["lease_token"]},
        )
        assert expired_hb["ok"] is False
        assert expired_hb["status"] == "conflict"
        assert expired_hb["error"]["code"] == "lease_expired"
        assert expired_hb.get("http_status") == 409
        expired_submit = await tools.call_tool_by_name(
            client,
            "submit_prompt",
            {
                "task_id": task2_id,
                "lease_token": lease2["lease_token"],
                "expected_version": lease2["expected_version"],
                "prompt": GOOD_PROMPT,
                "nonce": lease2["nonce"],
                "signature": lease2["signature"],
                "skill_version": "2026-11",
                "idempotency_key": "mcp-submit-expired",
            },
        )
        assert expired_submit["ok"] is False
        assert expired_submit["status"] == "conflict"
        assert expired_submit["error"]["code"] == "lease_expired"
        assert expired_submit.get("http_status") == 409

        # 6) get_job (queued -> succeeded after the mock engine runs in-process)
        render = await env.post(
            "writer",
            f"/shots/{shots[0]}/render",
            json={"type": "video", "seed": 7},
        )
        assert render.status_code == 202, render.text
        job_id = render.json()["job_id"]
        queued_job = await tools.call_tool_by_name(
            client, "get_job", {"job_id": job_id}
        )
        assert queued_job["ok"] is True, queued_job
        assert queued_job["data"]["id"] == job_id
        assert queued_job["data"]["status"] == "queued"
        outcome = env.app.state.generation.run_once()
        assert outcome is not None and outcome.state == "succeeded"
        done_job = await tools.call_tool_by_name(client, "get_job", {"job_id": job_id})
        assert done_job["ok"] is True
        assert done_job["data"]["status"] == "succeeded"
        assert done_job["data"]["render"]["status"] == "succeeded"
        assert [
            event["type"] for event in done_job["data"]["events"]
        ] == ["job.queued", "job.started", "job.done"]
        missing_job = await tools.call_tool_by_name(
            client, "get_job", {"job_id": "job_missing"}
        )
        assert missing_job["ok"] is False
        assert missing_job["status"] == "not_found"
        assert missing_job["error"]["code"] == "job_not_found"
        assert missing_job.get("http_status") == 404

        # 7) wait_for_event: cursor monotonic, bounded timeout, schema cap, 410 cursor expiry
        batch = await tools.call_tool_by_name(
            client, "wait_for_event", {"since": 0, "timeout": 0}
        )
        assert batch["ok"] is True, batch
        assert batch["status"] == "events"
        batch_data = batch["data"]
        cursors = [event["cursor"] for event in batch_data["events"]]
        assert cursors and cursors == sorted(cursors) and len(set(cursors)) == len(cursors)
        cursor = batch_data["cursor"]
        assert cursor >= max(cursors)
        types = {event["type"] for event in batch_data["events"]}
        assert {"series.created", "prompt_task.opened", "job.done"} <= types

        tail = await tools.call_tool_by_name(
            client, "wait_for_event", {"since": cursor, "timeout": 0}
        )
        assert tail["ok"] is True
        assert tail["status"] == "timeout"
        assert tail["data"]["events"] == []
        assert tail["data"]["timed_out"] is True
        assert tail["data"]["cursor"] == cursor

        task3_id = await _create_task(env, episode_id, shots[1])
        new_events = await tools.call_tool_by_name(
            client, "wait_for_event", {"since": cursor, "timeout": 0}
        )
        assert new_events["ok"] is True
        assert new_events["status"] == "events"
        new_cursors = [event["cursor"] for event in new_events["data"]["events"]]
        assert new_cursors == sorted(new_cursors) and min(new_cursors) > cursor
        assert new_events["data"]["cursor"] > cursor
        assert any(
            event["type"] == "prompt_task.opened"
            and event["target"] == task3_id
            for event in new_events["data"]["events"]
        )

        too_long = await tools.call_tool_by_name(
            client, "wait_for_event", {"timeout": 26}
        )
        assert too_long["ok"] is False
        assert too_long["status"] == "rejected"
        assert too_long["error"]["code"] == "invalid_input"
        assert too_long["error"]["details"]["fields"] == ["timeout"]

        clamped = await tools.wait_for_event(client, since=0, timeout=100)
        assert clamped["ok"] is True
        assert clamped["data"]["timeout_seconds"] == 25.0
        assert clamped["data"]["timeout_clamped"] is True

        # Expire the cursor window by trimming the oldest events, then expect 410.
        with env.app.state.db.write() as db:
            rows = db.execute("SELECT cursor FROM event ORDER BY cursor").fetchall()
            assert len(rows) > 2
            cutoff = rows[2]["cursor"]
            db.execute("DELETE FROM event WHERE cursor <= ?", (cutoff,))
        expired = await tools.call_tool_by_name(
            client, "wait_for_event", {"since": 0, "timeout": 0}
        )
        assert expired["ok"] is False
        assert expired["status"] == "cursor_expired"
        assert expired["error"]["code"] == "cursor_expired"
        assert expired.get("http_status") == 410
        assert expired["error"]["details"]["recovery"] == "refetch_snapshot"
        assert token not in json.dumps(expired)


@pytest.mark.asyncio
async def test_mcp_auth_scope_and_token_not_leaked(tmp_path):
    async with async_env(tmp_path) as env:
        await _seed_base(env)
        reader_client = _client(env, env.tokens["reader"])
        forbidden = await tools.call_tool_by_name(
            reader_client, "next_prompt_task", {}
        )
        assert forbidden["ok"] is False
        assert forbidden["status"] == "forbidden"
        assert forbidden["error"]["code"] == "forbidden"
        assert forbidden.get("http_status") == 403

        secret_token = "tok-mcp-invalid-12345"
        bad_client = _client(env, secret_token)
        assert secret_token not in repr(bad_client)
        assert secret_token not in str(bad_client)
        unauthorized = await tools.call_tool_by_name(bad_client, "list_models", {})
        assert unauthorized["ok"] is False
        assert unauthorized["status"] == "unauthorized"
        assert unauthorized["error"]["code"] == "unauthorized"
        assert unauthorized.get("http_status") == 401
        payload_text = json.dumps(unauthorized)
        assert secret_token not in payload_text

        partial = await tools.call_tool_by_name(bad_client, "studio_status", {})
        assert partial["ok"] is False
        assert partial["status"] == "partial"
        assert partial["error"]["code"] == "partial_failure"
        assert set(partial["error"]["details"]["failed_sections"]) == {
            "host",
            "models",
            "jobs",
            "usage",
        }
        # Health is public, so it is the only reachable section.
        assert partial["data"]["health"]["ok"] is True
        assert partial["data"]["reachable"] is True
        assert secret_token not in json.dumps(partial)

        missing = await tools.call_tool_by_name(bad_client, "get_job", {"job_id": "x"})
        assert missing["ok"] is False
        assert secret_token not in json.dumps(missing)


@pytest.mark.asyncio
async def test_mcp_provider_secret_scrubbing(tmp_path):
    async with async_env(tmp_path) as env:
        await _seed_base(env)
        secret = "sk-mcp-secret-98765"
        env.app.state.generation.providers.register(
            FakeProvider(
                "broken",
                ["m"],
                local=False,
                error=ProviderError(f"upstream 500 key={secret} Bearer {secret}"),
            )
        )
        client = _client(env, env.tokens["writer"])
        models_result = await tools.call_tool_by_name(client, "list_models", {})
        text = json.dumps(models_result)
        assert secret not in text
        assert "api_key" not in text.lower()
        assert env.tokens["writer"] not in text
        providers = {item["id"]: item for item in models_result["data"]["providers"]}
        assert providers["broken"]["ok"] in (False, True)  # listing degrades, never 500
        status_result = await tools.call_tool_by_name(client, "studio_status", {})
        status_text = json.dumps(status_result)
        assert secret not in status_text
        assert env.tokens["writer"] not in status_text


@pytest.mark.asyncio
async def test_mcp_next_prompt_task_work_order_payload_gap(tmp_path):
    async with async_env(tmp_path) as env:
        episode_id, shots = await _seed_base(env)
        await _create_task(env, episode_id, shots[0])
        client = _client(env, env.tokens["writer"])
        result = await tools.call_tool_by_name(client, "next_prompt_task", {})
        assert result["ok"] is True
        task = result["data"]["task"]
        assert "payload" in task
        assert task["payload"]["rules"]["trigger"] == "3dsrx"
        assert task["payload"]["shot_id"] == shots[0]
        assert {"ollie", "pinch"} <= set(task["payload"]["characters"])
        assert task["payload"]["timeline"]["end_frame"] == 294
        assert "requirements" in task["validation"]
