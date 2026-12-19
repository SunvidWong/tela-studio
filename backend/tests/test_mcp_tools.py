"""Tests for the seven MVP tool handlers in app.mcp_server.tools."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.mcp_server import tools
from app.mcp_server.client import StudioApiClient


def make_routed_client(
    routes: dict[tuple[str, str], Any],
    *,
    token: str = "tok-123",
    **kwargs: Any,
) -> tuple[StudioApiClient, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        entry = routes.get((request.method, request.url.path))
        if entry is None:
            entry = routes.get((request.method, "*"))
        if entry is None:
            return httpx.Response(404, json={"code": "not_found", "message": "no route"})
        if callable(entry):
            return entry(request)
        if isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[0], int):
            status, payload = entry
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json=entry)

    client = StudioApiClient(transport=httpx.MockTransport(handler), token=token, **kwargs)
    return client, calls


def sse(request: httpx.Request, text: str, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status, headers={"content-type": "text/event-stream"}, text=text
    )


def query(request: httpx.Request) -> dict[str, str]:
    return dict(request.url.params)


def assert_envelope(result: dict[str, Any]) -> None:
    assert set(result) >= {"ok", "status", "data", "error"}
    assert isinstance(result["ok"], bool)
    assert isinstance(result["status"], str)
    if result["ok"]:
        assert result["error"] is None
    else:
        assert isinstance(result["error"], dict)
        assert set(result["error"]) == {"code", "message", "details"}
        assert isinstance(result["error"]["code"], str)
        assert isinstance(result["error"]["message"], str)
        assert isinstance(result["error"]["details"], dict)


# ---------------------------------------------------------------- studio_status


@pytest.mark.asyncio
async def test_studio_status_ok_sanitizes_secrets_and_summarizes():
    routes = {
        ("GET", "/api/v1/health"): {"status": "ok"},
        ("GET", "/api/v1/system/host"): {"system": "Windows", "machine": "AMD64"},
        ("GET", "/api/v1/providers"): [
            {
                "id": "ollama",
                "kind": "ollama",
                "available": True,
                "api_key": "sk-secret-ollama",
                "headers": {"Authorization": "Bearer provider-secret"},
            },
            {
                "id": "openai",
                "kind": "openai",
                "status": "ok",
                "api_key": "sk-other",
            },
        ],
        ("GET", "/api/v1/providers/ollama/models"): [
            {"id": "qwen4", "available": True, "max_tokens": 4096},
        ],
        ("GET", "/api/v1/providers/openai/models"): {
            "models": [{"name": "gpt-6.3-astra", "status": "down"}, {"id": "mystery"}]
        },
        ("GET", "/api/v1/jobs"): [
            {"id": "job_1", "status": "running"},
            {"id": "job_2", "status": "done"},
            {"id": "job_3", "status": "queued"},
        ],
        ("GET", "/api/v1/usage"): {
            "calls": 2,
            "max_tokens": 100,
            "tokens": 5,
            "api_key": "sk-usage",
            "provider_key": "sk-provider-key",
        },
    }
    client, _ = make_routed_client(routes)
    try:
        result = await tools.studio_status(client)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "ok"
    data = result["data"]
    assert data["reachable"] is True
    assert data["overall"] == "ok"
    assert data["health"] == {"ok": True, "data": {"status": "ok"}, "error": None}
    assert data["host"]["data"]["system"] == "Windows"
    assert data["host"]["ok"] is True
    models = data["models"]
    assert models["ok"] is True
    assert models["data"]["models_count"] == 3
    assert models["data"]["availability"] == {
        "available": 1,
        "unavailable": 1,
        "unknown": 1,
    }
    providers = {p["id"]: p for p in models["data"]["providers"]}
    assert providers["ollama"]["locality"] == "local"
    assert providers["ollama"]["models_count"] == 1
    assert providers["openai"]["locality"] == "online"
    assert providers["openai"]["models_count"] == 2
    assert data["jobs"]["data"] == {
        "total": 3,
        "by_status": {"running": 1, "done": 1, "queued": 1},
        "active": 2,
    }
    assert data["usage"]["ok"] is True
    assert data["usage"]["data"]["calls"] == 2
    assert data["usage"]["data"]["max_tokens"] == 100
    text = json.dumps(result)
    for secret in (
        "sk-secret-ollama",
        "sk-other",
        "sk-usage",
        "sk-provider-key",
        "provider-secret",
        "tok-123",
    ):
        assert secret not in text
    assert "api_key" not in text


@pytest.mark.asyncio
async def test_studio_status_partial_reports_failed_sections():
    routes = {
        ("GET", "/api/v1/health"): {"status": "ok"},
        ("GET", "/api/v1/system/host"): (500, {"code": "host_error", "message": "boom"}),
        ("GET", "/api/v1/providers"): (503, {"code": "providers_unavailable"}),
        ("GET", "/api/v1/jobs"): [{"id": "job_1", "status": "running"}],
        ("GET", "/api/v1/usage"): (503, {"code": "usage_unavailable"}),
    }
    client, _ = make_routed_client(routes)
    try:
        result = await tools.studio_status(client)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is False
    assert result["status"] == "partial"
    assert result["error"]["code"] == "partial_failure"
    failed = set(result["error"]["details"]["failed_sections"])
    assert failed == {"host", "models", "usage"}
    data = result["data"]
    assert data["reachable"] is True
    assert data["overall"] == "partial"
    assert data["health"]["ok"] is True
    assert data["jobs"]["ok"] is True
    assert data["host"]["ok"] is False
    assert data["host"]["error"]["code"] == "host_error"
    assert data["models"]["ok"] is False
    assert data["usage"]["ok"] is False


@pytest.mark.asyncio
async def test_studio_status_all_fail_is_unknown_not_success():
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client, _ = make_routed_client({("GET", "*"): fail})
    try:
        result = await tools.studio_status(client)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is False
    assert result["status"] == "unknown"
    assert result["error"]["code"] == "upstream_unreachable"
    assert result["data"]["reachable"] is False
    assert result["data"]["overall"] == "unknown"
    failed = set(result["error"]["details"]["failed_sections"])
    assert failed == {"health", "host", "models", "jobs", "usage"}


# ------------------------------------------------------------------ list_models


@pytest.mark.asyncio
async def test_list_models_provider_filter_and_partial_embedded_fallback():
    routes = {
        ("GET", "/api/v1/providers"): [
            {"id": "p1", "kind": "ollama", "available": True},
            {
                "id": "p2",
                "kind": "dashscope",
                "available": False,
                "models": [{"id": "embedded-model", "available": True}],
            },
            {"id": "p3", "kind": "mystery"},
        ],
        ("GET", "/api/v1/providers/p1/models"): [{"id": "m1", "api_key": "sk-m1"}],
        ("GET", "/api/v1/providers/p2/models"): (500, {"error": "upstream_down"}),
        ("GET", "/api/v1/providers/p3/models"): (403, {"code": "forbidden"}),
    }
    client, _calls = make_routed_client(routes)
    try:
        result = await tools.list_models(client)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is False
    assert result["status"] == "partial"
    assert result["error"]["code"] == "partial_failure"
    assert len(result["error"]["details"]["errors"]) == 2
    data = result["data"]
    assert data["partial"] is True
    assert data["counts"] == {"providers": 3, "models": 2}
    providers = {p["id"]: p for p in data["providers"]}
    assert providers["p1"]["models_status"] == "ok"
    assert providers["p1"]["models_source"] == "api"
    assert providers["p2"]["models_status"] == "ok"
    assert providers["p2"]["models_source"] == "embedded"
    assert providers["p2"]["models_count"] == 1
    assert providers["p3"]["models_status"] == "unknown"
    model_ids = [m["id"] for m in data["models"]]
    assert model_ids == ["m1", "embedded-model"]
    assert "sk-m1" not in json.dumps(result)
    assert "api_key" not in json.dumps(result)


@pytest.mark.asyncio
async def test_list_models_single_provider_filter_and_not_found():
    routes = {
        ("GET", "/api/v1/providers"): [
            {"id": "ollama", "kind": "ollama", "available": True},
            {"id": "openai", "kind": "openai"},
        ],
        ("GET", "/api/v1/providers/ollama/models"): [{"id": "qwen4", "available": True}],
        ("GET", "/api/v1/providers/openai/models"): [{"id": "gpt", "available": True}],
    }
    client, calls = make_routed_client(routes)
    try:
        result = await tools.list_models(client, provider_id="openai")
        missing = await tools.list_models(client, provider_id="does-not-exist")
    finally:
        await client.aclose()
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["data"]["counts"] == {"providers": 1, "models": 1}
    assert result["data"]["models"][0]["provider_id"] == "openai"
    assert result["data"]["models"][0]["locality"] == "online"
    paths = [r.url.path for r in calls]
    assert "/api/v1/providers/ollama/models" not in paths
    assert paths.count("/api/v1/providers/openai/models") == 1
    assert missing["ok"] is False
    assert missing["status"] == "not_found"
    assert missing["error"]["code"] == "provider_not_found"


@pytest.mark.asyncio
async def test_list_models_all_model_endpoints_fail_and_providers_fail():
    routes = {
        ("GET", "/api/v1/providers"): [
            {"id": "p1", "kind": "ollama"},
            {"id": "p2", "kind": "openai"},
        ],
        ("GET", "/api/v1/providers/p1/models"): (500, {"error": "down"}),
        ("GET", "/api/v1/providers/p2/models"): (500, {"error": "down"}),
    }
    client, _ = make_routed_client(routes)
    try:
        result = await tools.list_models(client)
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["error"]["code"] == "models_unavailable"
    assert result["data"]["counts"] == {"providers": 2, "models": 0}
    assert len(result["error"]["details"]["errors"]) == 2

    client2, _ = make_routed_client(
        {("GET", "/api/v1/providers"): (503, {"code": "providers_unavailable"})}
    )
    try:
        result2 = await tools.list_models(client2)
    finally:
        await client2.aclose()
    assert result2["ok"] is False
    assert result2["error"]["code"] == "providers_unavailable"
    assert result2.get("http_status") == 503


# -------------------------------------------------------------- next_prompt_task


@pytest.mark.asyncio
async def test_next_prompt_task_empty():
    routes = {("GET", "/api/v1/prompt-tasks"): []}
    client, calls = make_routed_client(routes)
    try:
        result = await tools.next_prompt_task(client)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "empty"
    assert result["data"] == {"task": None, "lease": None}
    assert result["error"] is None
    assert len(calls) == 1
    assert query(calls[0]) == {"status": "open", "limit": "1"}
    assert calls[0].method == "GET"


@pytest.mark.asyncio
async def test_next_prompt_task_claims_with_idempotency_header():
    task = {
        "id": "pt_8812",
        "shot": "EP07-03",
        "mode": "I2VA",
        "expected_version": 3,
        "rules": {"trigger": "3dsrx"},
    }
    claim = {
        "lease_token": "lease_7f3a",
        "expires_at": 1700000000.0,
        "expected_version": 3,
        "nonce": "nonce-1",
        "signature": "sig-1",
    }
    routes = {
        ("GET", "/api/v1/prompt-tasks"): [task],
        ("POST", "/api/v1/prompt-tasks/pt_8812/claim"): claim,
    }
    client, calls = make_routed_client(routes)
    try:
        result = await tools.next_prompt_task(client)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "claimed"
    assert result["data"]["task_id"] == "pt_8812"
    assert result["data"]["task"] == task
    assert result["data"]["lease"] == claim
    claim_call = next(c for c in calls if c.method == "POST")
    assert claim_call.headers["idempotency-key"]
    assert claim_call.headers["authorization"] == "Bearer tok-123"
    assert claim_call.content == b""


@pytest.mark.asyncio
async def test_next_prompt_task_uses_supplied_key_and_reports_conflict():
    routes = {
        ("GET", "/api/v1/prompt-tasks"): [{"id": "pt_1", "status": "open"}],
        ("POST", "/api/v1/prompt-tasks/pt_1/claim"): (409, {"error": "already_claimed"}),
    }
    client, calls = make_routed_client(routes)
    try:
        result = await tools.next_prompt_task(client, idempotency_key="my-key-123")
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is False
    assert result["status"] == "conflict"
    assert result["error"]["code"] == "already_claimed"
    assert result["error"]["details"]["task_id"] == "pt_1"
    assert result["http_status"] == 409
    assert result["data"] == {"task_id": "pt_1"}
    assert calls[1].headers["idempotency-key"] == "my-key-123"


@pytest.mark.asyncio
async def test_next_prompt_task_invalid_key_and_invalid_upstream():
    routes = {("GET", "/api/v1/prompt-tasks"): [{"id": "pt_1"}]}
    client, calls = make_routed_client(routes)
    try:
        rejected = await tools.next_prompt_task(client, idempotency_key="x" * 257)
        assert rejected["ok"] is False
        assert rejected["status"] == "rejected"
        assert rejected["error"]["code"] == "invalid_input"
        assert rejected["error"]["details"]["fields"] == ["idempotency_key"]
        assert calls == []
    finally:
        await client.aclose()

    client2, _ = make_routed_client(
        {("GET", "/api/v1/prompt-tasks"): (500, {"code": "db_error", "message": "db"})}
    )
    try:
        result = await tools.next_prompt_task(client2)
    finally:
        await client2.aclose()
    assert result["ok"] is False
    assert result["error"]["code"] == "db_error"

    client3, calls3 = make_routed_client(
        {("GET", "/api/v1/prompt-tasks"): [{"status": "open"}]}
    )
    try:
        result3 = await tools.next_prompt_task(client3)
    finally:
        await client3.aclose()
    assert result3["ok"] is False
    assert result3["error"]["code"] == "invalid_upstream_response"
    assert len(calls3) == 1


# ---------------------------------------------------------- heartbeat_prompt_task


@pytest.mark.asyncio
async def test_heartbeat_success_and_conflict():
    routes = {
        ("POST", "/api/v1/prompt-tasks/pt_1/heartbeat"): {
            "lease_token": "lease_7f3a",
            "expires_at": 1700000300.0,
        }
    }
    client, calls = make_routed_client(routes)
    try:
        result = await tools.heartbeat_prompt_task(
            client, task_id="pt_1", lease_token="lease_7f3a", idempotency_key="hb-1"
        )
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "renewed"
    assert result["data"] == {
        "task_id": "pt_1",
        "lease": {"lease_token": "lease_7f3a", "expires_at": 1700000300.0},
    }
    assert len(calls) == 1
    req = calls[0]
    assert json.loads(req.content) == {"lease_token": "lease_7f3a"}
    assert req.headers["idempotency-key"] == "hb-1"

    client2, calls2 = make_routed_client(
        {("POST", "/api/v1/prompt-tasks/pt_1/heartbeat"): (409, {"error": "lease_expired"})}
    )
    try:
        conflict = await tools.heartbeat_prompt_task(
            client2, task_id="pt_1", lease_token="lease_7f3a"
        )
    finally:
        await client2.aclose()
    assert conflict["ok"] is False
    assert conflict["status"] == "conflict"
    assert conflict["error"]["code"] == "lease_expired"
    assert conflict["http_status"] == 409
    assert conflict["data"] == {"task_id": "pt_1"}
    assert "idempotency-key" not in calls2[0].headers


@pytest.mark.asyncio
async def test_heartbeat_local_validation_makes_no_request():
    client, calls = make_routed_client({})
    try:
        result = await tools.heartbeat_prompt_task(
            client, task_id="pt_1", lease_token="  ", idempotency_key="x" * 257
        )
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["error"]["code"] == "invalid_input"
    fields = result["error"]["details"]["fields"]
    assert "lease_token" in fields
    assert "idempotency_key" in fields
    assert calls == []


# ----------------------------------------------------------------- submit_prompt


def submit_kwargs(**overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "task_id": "pt_8812",
        "lease_token": "lease_7f3a",
        "expected_version": 3,
        "prompt": "integrated_multimodal_description:\n3dsrx, ...",
        "nonce": "nonce-1",
        "signature": "sig-1",
        "skill_version": "2026-11",
        "idempotency_key": "idem-submit-1",
    }
    kwargs.update(overrides)
    return kwargs


@pytest.mark.asyncio
async def test_submit_prompt_200_body_and_header():
    routes = {
        ("PUT", "/api/v1/prompt-tasks/pt_8812"): {"status": "ready", "problems": []},
    }
    client, calls = make_routed_client(routes)
    try:
        result = await tools.submit_prompt(
            client, **submit_kwargs(provider="ollama", model="qwen4")
        )
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "submitted"
    assert result["http_status"] == 200
    assert result["data"] == {"status": "ready", "problems": []}
    req = calls[0]
    assert req.method == "PUT"
    assert req.headers["idempotency-key"] == "idem-submit-1"
    body = json.loads(req.content)
    assert body == {
        "lease_token": "lease_7f3a",
        "expected_version": 3,
        "source": "h3-prompt-writing",
        "skill_version": "2026-11",
        "nonce": "nonce-1",
        "signature": "sig-1",
        "prompt": "integrated_multimodal_description:\n3dsrx, ...",
        "provider": "ollama",
        "model": "qwen4",
    }
    assert "idempotency_key" not in body
    assert "tok-123" not in req.content.decode()


@pytest.mark.asyncio
async def test_submit_prompt_422_plan_and_core_shapes():
    def plan_422(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "status": "rejected",
                "problems": ["timeline must end at 12.25s, ends at 10s"],
            },
        )

    client, _ = make_routed_client({("PUT", "/api/v1/prompt-tasks/pt_8812"): plan_422})
    try:
        result = await tools.submit_prompt(client, **submit_kwargs())
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["http_status"] == 422
    assert result["error"]["code"] == "validation_failed"
    assert result["error"]["details"]["problems"] == [
        "timeline must end at 12.25s, ends at 10s"
    ]
    assert result["error"]["details"]["http_status"] == 422
    assert result["error"]["details"]["task_id"] == "pt_8812"
    assert result["data"]["status"] == "rejected"

    def core_422(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "code": "invalid_input",
                "message": "invalid input",
                "details": {"fields": [["body", "prompt"]]},
                "request_id": "req-422",
            },
        )

    client2, _ = make_routed_client({("PUT", "/api/v1/prompt-tasks/pt_8812"): core_422})
    try:
        result2 = await tools.submit_prompt(client2, **submit_kwargs())
    finally:
        await client2.aclose()
    assert result2["ok"] is False
    assert result2["status"] == "rejected"
    assert result2["error"]["code"] == "invalid_input"
    assert result2["error"]["details"]["fields"] == [["body", "prompt"]]
    assert result2["error"]["details"]["request_id"] == "req-422"


@pytest.mark.asyncio
async def test_submit_prompt_409_stale_or_expired_preserves_error():
    routes = {
        ("PUT", "/api/v1/prompt-tasks/pt_8812"): (
            409,
            {"error": "stale_version_or_lease_expired"},
        )
    }
    client, _ = make_routed_client(routes)
    try:
        result = await tools.submit_prompt(client, **submit_kwargs())
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is False
    assert result["status"] == "conflict"
    assert result["http_status"] == 409
    assert result["error"]["code"] == "stale_version_or_lease_expired"
    assert result["error"]["details"]["task_id"] == "pt_8812"
    assert result["data"] == {"error": "stale_version_or_lease_expired"}

    routes2 = {
        ("PUT", "/api/v1/prompt-tasks/pt_8812"): (
            409,
            {"code": "lease_expired", "message": "lease expired", "details": {}},
        )
    }
    client2, _ = make_routed_client(routes2)
    try:
        result2 = await tools.submit_prompt(client2, **submit_kwargs())
    finally:
        await client2.aclose()
    assert result2["status"] == "conflict"
    assert result2["error"]["code"] == "lease_expired"


@pytest.mark.asyncio
async def test_submit_prompt_local_validation_makes_no_request():
    client, calls = make_routed_client({})
    try:
        result = await tools.submit_prompt(
            client,
            **submit_kwargs(
                task_id=" ",
                lease_token="",
                expected_version=0,
                prompt="",
                nonce="",
                signature="",
                skill_version="",
                idempotency_key=None,
                source="other-source",
            ),
        )
        missing_key = await tools.submit_prompt(
            client, **submit_kwargs(idempotency_key=None)
        )
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["error"]["code"] == "invalid_input"
    fields = set(result["error"]["details"]["fields"])
    assert {
        "task_id",
        "lease_token",
        "expected_version",
        "prompt",
        "nonce",
        "signature",
        "skill_version",
        "idempotency_key",
        "source",
    } <= fields
    assert missing_key["ok"] is False
    assert missing_key["error"]["code"] == "invalid_input"
    assert "idempotency_key" in missing_key["error"]["details"]["fields"]
    assert "http_status" not in result
    assert calls == []


@pytest.mark.asyncio
async def test_submit_prompt_backend_500_and_transport_error():
    routes = {
        ("PUT", "/api/v1/prompt-tasks/pt_8812"): (500, {"code": "db_error", "message": "boom"}),
    }
    client, _ = make_routed_client(routes)
    try:
        result = await tools.submit_prompt(client, **submit_kwargs())
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "error"
    assert result["error"]["code"] == "db_error"
    assert result["http_status"] == 500

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client2, _ = make_routed_client({("PUT", "*"): boom})
    try:
        result2 = await tools.submit_prompt(client2, **submit_kwargs())
    finally:
        await client2.aclose()
    assert result2["ok"] is False
    assert result2["error"]["code"] == "upstream_unreachable"
    assert result2["data"] == {"task_id": "pt_8812"}


# ------------------------------------------------------------------------ get_job


@pytest.mark.asyncio
async def test_get_job_success_and_not_found():
    job = {"id": "job_5521", "status": "running", "progress": 0.5}
    client, calls = make_routed_client({("GET", "/api/v1/jobs/job_5521"): job})
    try:
        result = await tools.get_job(client, job_id="job_5521")
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["data"] == job
    assert len(calls) == 1

    client2, _ = make_routed_client(
        {("GET", "/api/v1/jobs/missing"): (404, {"code": "not_found", "message": "not found"})}
    )
    try:
        missing = await tools.get_job(client2, job_id="missing")
    finally:
        await client2.aclose()
    assert missing["ok"] is False
    assert missing["status"] == "not_found"
    assert missing["error"]["code"] == "job_not_found"
    assert missing["error"]["details"]["job_id"] == "missing"
    assert missing["error"]["details"]["http_status"] == 404

    client3, calls3 = make_routed_client({})
    try:
        rejected = await tools.get_job(client3, job_id=" ")
    finally:
        await client3.aclose()
    assert rejected["ok"] is False
    assert rejected["status"] == "rejected"
    assert calls3 == []


# ----------------------------------------------------------------- wait_for_event


@pytest.mark.asyncio
async def test_wait_for_event_returns_events_and_cursor():
    body = (
        "retry: 2000\n\n"
        'id: 6\ndata: {"type":"job.started","cursor":6,"payload":{"job":"j1"}}\n\n'
        'id: 9\ndata: {"type":"job.done","cursor":9,"payload":{"job":"j1"}}\n\n'
    )
    client, calls = make_routed_client(
        {("GET", "/api/v1/events"): lambda request: sse(request, body)}
    )
    try:
        result = await tools.wait_for_event(client, since=5, timeout=10)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "events"
    data = result["data"]
    assert [e["cursor"] for e in data["events"]] == [6, 9]
    assert data["cursor"] == 9
    assert data["since"] == 5
    assert data["timed_out"] is False
    assert data["timeout_seconds"] == 10.0
    assert data["timeout_clamped"] is False
    assert query(calls[0]) == {"since": "5", "timeout": "10.0"}
    assert calls[0].headers["accept"] == "text/event-stream"


@pytest.mark.asyncio
async def test_wait_for_event_cursor_overrides_since():
    body = 'id: 8\ndata: {"type":"job.done","cursor":8}\n\n'
    client, calls = make_routed_client(
        {("GET", "/api/v1/events"): lambda request: sse(request, body)}
    )
    try:
        result = await tools.wait_for_event(client, since=1, cursor=7, timeout=5)
    finally:
        await client.aclose()
    assert result["ok"] is True
    assert result["data"]["since"] == 7
    assert result["data"]["cursor"] == 8
    assert query(calls[0])["since"] == "7"


@pytest.mark.asyncio
async def test_wait_for_event_clamps_timeout_and_never_blocks_forever():
    fake_now = {"t": 0.0}

    async def fake_sleep(seconds: float) -> None:
        fake_now["t"] += seconds

    timeouts: list[float] = []

    def empty_wait(request: httpx.Request) -> httpx.Response:
        timeouts.append(float(request.url.params["timeout"]))
        return sse(request, "retry: 2000\n\n")

    client, calls = make_routed_client(
        {("GET", "/api/v1/events"): empty_wait},
        sleep=fake_sleep,
        clock=lambda: fake_now["t"],
    )
    try:
        result = await tools.wait_for_event(client, timeout=99)
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "timeout"
    data = result["data"]
    assert data["events"] == []
    assert data["cursor"] == 0
    assert data["timed_out"] is True
    assert data["timeout_seconds"] == 25.0
    assert data["timeout_clamped"] is True
    assert data["polls"] <= 100
    assert max(timeouts) <= 25.0
    assert fake_now["t"] <= 25.0 + 1e-6
    assert len(calls) <= 100


@pytest.mark.asyncio
async def test_wait_for_event_event_types_filter_advances_cursor():
    body = (
        'id: 1\ndata: {"type":"job.progress","cursor":1}\n\n'
        'id: 2\ndata: {"type":"job.done","cursor":2}\n\n'
    )
    client, _ = make_routed_client(
        {("GET", "/api/v1/events"): lambda request: sse(request, body)}
    )
    try:
        filtered = await tools.wait_for_event(
            client, since=0, timeout=5, event_types=["job.done"]
        )
        only_progress = await tools.wait_for_event(
            client, since=0, timeout=5, event_types=["job.progress"]
        )
        none_match = await tools.wait_for_event(
            client, since=0, timeout=5, event_types=["review.needed"]
        )
    finally:
        await client.aclose()
    assert filtered["ok"] is True
    assert [e["cursor"] for e in filtered["data"]["events"]] == [2]
    assert filtered["data"]["cursor"] == 2
    assert only_progress["status"] == "events"
    assert [e["cursor"] for e in only_progress["data"]["events"]] == [1]
    assert only_progress["data"]["cursor"] == 2
    assert none_match["ok"] is True
    assert none_match["data"]["events"] == []
    assert none_match["data"]["cursor"] == 2
    assert none_match["data"]["timed_out"] is False


@pytest.mark.asyncio
async def test_wait_for_event_cursor_expired_and_invalid_args():
    client, _ = make_routed_client(
        {
            ("GET", "/api/v1/events"): (
                410,
                {"code": "cursor_expired", "message": "cursor too old"},
            )
        }
    )
    try:
        expired = await tools.wait_for_event(client, since=1, timeout=5)
    finally:
        await client.aclose()
    assert_envelope(expired)
    assert expired["ok"] is False
    assert expired["status"] == "cursor_expired"
    assert expired["http_status"] == 410
    assert expired["error"]["code"] == "cursor_expired"
    assert expired["error"]["details"]["recovery"] == "refetch_snapshot"
    assert expired["error"]["details"]["since"] == 1

    client2, calls2 = make_routed_client({})
    try:
        bad_since = await tools.wait_for_event(client2, since=-1)
        bad_timeout = await tools.wait_for_event(client2, timeout=-0.5)
        bad_bool = await tools.wait_for_event(client2, timeout=True)  # type: ignore[arg-type]
        bad_types = await tools.wait_for_event(client2, event_types=[""])
    finally:
        await client2.aclose()
    for bad in (bad_since, bad_timeout, bad_bool, bad_types):
        assert bad["ok"] is False
        assert bad["status"] == "rejected"
        assert bad["error"]["code"] == "invalid_input"
    assert calls2 == []


# ------------------------------------------------------------ dispatch & security


@pytest.mark.asyncio
async def test_call_tool_by_name_is_strict():
    client, calls = make_routed_client(
        {("GET", "/api/v1/jobs/job_1"): {"id": "job_1", "status": "done"}}
    )
    try:
        unknown = await tools.call_tool_by_name(client, "not_a_real_tool", {})
        extra = await tools.call_tool_by_name(
            client, "get_job", {"job_id": "job_1", "unexpected": 1}
        )
        missing = await tools.call_tool_by_name(client, "get_job", {})
        over_cap = await tools.call_tool_by_name(client, "wait_for_event", {"timeout": 26})
        ok = await tools.call_tool_by_name(client, "get_job", {"job_id": "job_1"})
    finally:
        await client.aclose()
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "unknown_tool"
    assert extra["ok"] is False
    assert extra["status"] == "rejected"
    assert extra["error"]["details"]["fields"] == ["unexpected"]
    assert missing["ok"] is False
    assert missing["error"]["code"] == "invalid_input"
    assert over_cap["ok"] is False
    assert over_cap["error"]["code"] == "invalid_input"
    assert ok["ok"] is True
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_token_never_appears_in_tool_output():
    routes = {
        ("GET", "/api/v1/providers"): [
            {
                "id": "p1",
                "kind": "ollama",
                "note": "token is tok-123 here",
                "nested": [{"value": "Bearer tok-123"}],
            }
        ],
        ("GET", "/api/v1/providers/p1/models"): (
            500,
            {
                "code": "boom",
                "message": "failed with tok-123",
                "details": {"echo": "token tok-123"},
            },
        ),
    }
    client, _ = make_routed_client(routes)
    try:
        result = await tools.list_models(client)
    finally:
        await client.aclose()
    assert result["ok"] is False
    text = json.dumps(result)
    assert "tok-123" not in text
    assert "Bearer [REDACTED]" in text
    assert "[REDACTED]" in text


@pytest.mark.asyncio
async def test_unexpected_exception_is_sanitized(monkeypatch):
    class BrokenClient:
        async def health(self):  # pragma: no cover - not reached individually
            raise RuntimeError("tok-123 secret explosion")

        async def system_host(self):
            raise RuntimeError("tok-123 secret explosion")

        async def get_providers(self):
            raise RuntimeError("tok-123 secret explosion")

        async def list_jobs(self):
            raise RuntimeError("tok-123 secret explosion")

        async def get_usage(self):
            raise RuntimeError("tok-123 secret explosion")

    result = await tools.studio_status(BrokenClient())  # type: ignore[arg-type]
    text = json.dumps(result)
    assert "tok-123" not in text
    assert "RuntimeError" in text
    assert result["ok"] is False
