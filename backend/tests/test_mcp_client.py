"""Tests for app.mcp_server.client.StudioApiClient (no network, MockTransport)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.mcp_server.client import (
    DEFAULT_BASE_URL,
    StudioApiClient,
    StudioApiError,
    _parse_sse_events,
)


def make_client(handler: Any, **kwargs: Any) -> StudioApiClient:
    transport = httpx.MockTransport(handler)
    return StudioApiClient(transport=transport, **kwargs)


# --------------------------------------------------------------- defaults & env


def test_default_base_url_and_repr_hides_token():
    client = StudioApiClient(token="tok-super-secret")
    assert client.base_url == DEFAULT_BASE_URL == "http://127.0.0.1:8000/api/v1"
    assert client.has_token is True
    assert "tok-super-secret" not in repr(client)
    assert "tok-super-secret" not in str(client)


def test_default_base_url_matches_core_settings_port(monkeypatch):
    from app.core.config import Settings

    assert DEFAULT_BASE_URL == f"http://127.0.0.1:{Settings.model_fields['port'].default}/api/v1"
    monkeypatch.setenv("TELA_STUDIO_API_URL", "http://127.0.0.1:9000/api/v1")
    assert StudioApiClient.from_env().base_url == "http://127.0.0.1:9000/api/v1"


def test_from_env_reads_url_and_token(monkeypatch):
    monkeypatch.setenv("TELA_STUDIO_API_URL", "http://127.0.0.1:9999/api/v1")
    monkeypatch.setenv("TELA_STUDIO_TOKEN", "env-secret-token")
    client = StudioApiClient.from_env()
    assert client.base_url == "http://127.0.0.1:9999/api/v1"
    assert client.has_token is True
    assert "env-secret-token" not in repr(client)


def test_from_env_without_token_and_defaults(monkeypatch):
    monkeypatch.delenv("TELA_STUDIO_API_URL", raising=False)
    monkeypatch.delenv("TELA_STUDIO_BASE_URL", raising=False)
    monkeypatch.delenv("TELA_STUDIO_TOKEN", raising=False)
    client = StudioApiClient.from_env()
    assert client.base_url == DEFAULT_BASE_URL
    assert client.has_token is False


def test_with_token_shares_http_and_does_not_leak():
    base = StudioApiClient(http_client=httpx.AsyncClient(trust_env=False), token="base-tok")
    clone = base.with_token("header-tok")
    assert clone is not base
    assert clone.http is base.http
    assert clone.has_token is True
    assert "header-tok" not in repr(clone)


# -------------------------------------------------------------- endpoint mapping


@pytest.mark.asyncio
async def test_endpoint_mapping_headers_and_bodies():
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        seen.append(
            {
                "method": request.method,
                "path": request.url.path,
                "query": dict(request.url.params),
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "body": body,
            }
        )
        path = request.url.path
        if path.endswith("/health"):
            return httpx.Response(200, json={"status": "ok"})
        if path.endswith("/system/host"):
            return httpx.Response(200, json={"system": "Darwin"})
        if path.endswith("/usage"):
            return httpx.Response(200, json={"calls": 3})
        if path == "/api/v1/providers":
            return httpx.Response(200, json=[{"id": "ollama"}])
        if request.url.raw_path == b"/api/v1/providers/prov%2F1/models":
            return httpx.Response(200, json=[{"id": "qwen4"}])
        if path == "/api/v1/prompt-tasks":
            return httpx.Response(200, json=[{"id": "pt_1", "status": "open"}])
        if path == "/api/v1/prompt-tasks/pt_1":
            if request.method == "PUT":
                return httpx.Response(200, json={"status": "ready", "problems": []})
            return httpx.Response(200, json={"id": "pt_1"})
        if path == "/api/v1/prompt-tasks/pt_1/claim":
            return httpx.Response(
                200,
                json={
                    "lease_token": "lease_1",
                    "expires_at": 123.0,
                    "expected_version": 3,
                    "nonce": "n",
                    "signature": "s",
                },
            )
        if path == "/api/v1/prompt-tasks/pt_1/heartbeat":
            return httpx.Response(200, json={"lease_token": "lease_1", "expires_at": 456.0})
        if path == "/api/v1/jobs":
            return httpx.Response(200, json=[{"id": "job_1", "status": "running"}])
        if path == "/api/v1/jobs/job_1":
            return httpx.Response(200, json={"id": "job_1", "status": "done"})
        return httpx.Response(404, json={"error": "not_found"})

    client = make_client(handler, token="tok-123")
    try:
        assert await client.health() == {"status": "ok"}
        assert await client.system_host() == {"system": "Darwin"}
        assert await client.get_usage() == {"calls": 3}
        assert await client.get_providers() == [{"id": "ollama"}]
        assert await client.get_provider_models("prov/1") == [{"id": "qwen4"}]
        tasks = await client.list_prompt_tasks(status="open", limit=1)
        assert tasks == [{"id": "pt_1", "status": "open"}]
        assert await client.get_prompt_task("pt_1") == {"id": "pt_1"}
        claim = await client.claim_prompt_task("pt_1", idempotency_key="idem-claim")
        assert claim["lease_token"] == "lease_1"
        hb = await client.heartbeat_prompt_task("pt_1", "lease_1", idempotency_key="idem-hb")
        assert hb["expires_at"] == 456.0
        submit_resp = await client.submit_prompt(
            "pt_1", {"lease_token": "lease_1", "prompt": "hi"}, idempotency_key="idem-sub"
        )
        assert submit_resp.status_code == 200
        assert submit_resp.data == {"status": "ready", "problems": []}
        jobs = await client.list_jobs(status="done")
        assert jobs == [{"id": "job_1", "status": "running"}]
        assert await client.get_job("job_1") == {"id": "job_1", "status": "done"}
    finally:
        await client.aclose()

    assert len(seen) == 12
    for item in seen:
        assert item["headers"]["authorization"] == "Bearer tok-123"
        assert item["path"].startswith("/api/v1/")
    by_path = {(i["method"], i["path"]): i for i in seen}
    tasks_req = by_path[("GET", "/api/v1/prompt-tasks")]
    assert tasks_req["query"] == {"status": "open", "limit": "1"}
    claim_req = by_path[("POST", "/api/v1/prompt-tasks/pt_1/claim")]
    assert claim_req["headers"]["idempotency-key"] == "idem-claim"
    assert claim_req["body"] is None
    hb_req = by_path[("POST", "/api/v1/prompt-tasks/pt_1/heartbeat")]
    assert hb_req["body"] == {"lease_token": "lease_1"}
    assert hb_req["headers"]["idempotency-key"] == "idem-hb"
    submit_req = by_path[("PUT", "/api/v1/prompt-tasks/pt_1")]
    assert submit_req["headers"]["idempotency-key"] == "idem-sub"
    assert submit_req["body"] == {"lease_token": "lease_1", "prompt": "hi"}
    jobs_req = by_path[("GET", "/api/v1/jobs")]
    assert jobs_req["query"] == {"status": "done"}
    # A request without caller-supplied key must not invent one for claim/heartbeat.
    assert "idempotency-key" not in by_path[("GET", "/api/v1/health")]["headers"]


@pytest.mark.asyncio
async def test_claim_without_idempotency_key_omits_header():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"lease_token": "l", "expires_at": 1.0})

    client = make_client(handler)
    try:
        await client.claim_prompt_task("pt_1")
    finally:
        await client.aclose()
    assert "idempotency-key" not in seen[0].headers


@pytest.mark.asyncio
async def test_submit_requires_idempotency_key_locally():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={})

    client = make_client(handler)
    try:
        with pytest.raises(StudioApiError) as excinfo:
            await client.submit_prompt("pt_1", {"prompt": "x"})
        assert excinfo.value.code == "invalid_input"
        with pytest.raises(StudioApiError):
            await client.submit_prompt("pt_1", {"prompt": "x"}, idempotency_key="   ")
        with pytest.raises(StudioApiError):
            await client.submit_prompt("pt_1", {"prompt": "x"}, idempotency_key="k" * 257)
    finally:
        await client.aclose()
    assert calls == 0


# --------------------------------------------------------------- error handling


@pytest.mark.asyncio
async def test_error_parsing_409_422_404_and_token_scrubbed():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/prompt-tasks/pt_1"):
            return httpx.Response(422, json={
                "code": "invalid_input",
                "message": "bad token tok-123 in message",
                "details": {"fields": [["body", "prompt"]], "echo": "tok-123"},
                "request_id": "req-1",
            })
        if path.endswith("/prompt-tasks/pt_2"):
            return httpx.Response(409, json={"error": "stale_version_or_lease_expired"})
        if path.endswith("/jobs/missing"):
            return httpx.Response(404, json={"code": "not_found", "message": "not found"})
        if path.endswith("/health"):
            return httpx.Response(401, json={"code": "unauthorized", "message": "no"})
        return httpx.Response(500, text="boom tok-123")

    client = make_client(handler, token="tok-123")
    try:
        resp = await client.submit_prompt("pt_1", {"prompt": "x"}, idempotency_key="k")
        assert resp.status_code == 422
        err = client.error_from_response(resp, default_code="validation_failed")
        assert err.code == "invalid_input"
        assert "tok-123" not in err.message
        assert err.details["echo"] == "[REDACTED]"
        assert err.request_id == "req-1"

        resp409 = await client.submit_prompt("pt_2", {"prompt": "x"}, idempotency_key="k")
        assert resp409.status_code == 409
        err409 = client.error_from_response(resp409)
        assert err409.code == "stale_version_or_lease_expired"
        assert err409.http_status == 409

        with pytest.raises(StudioApiError) as excinfo:
            await client.get_job("missing")
        assert excinfo.value.code == "job_not_found"
        assert excinfo.value.http_status == 404
        assert excinfo.value.details["backend_code"] == "not_found"

        with pytest.raises(StudioApiError) as excinfo:
            await client.health()
        assert excinfo.value.code == "unauthorized"
        assert excinfo.value.http_status == 401
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_transport_errors_are_normalized_without_token():
    def raise_connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("cannot connect with tok-123", request=request)

    client = make_client(raise_connect, token="tok-123")
    try:
        with pytest.raises(StudioApiError) as excinfo:
            await client.health()
        err = excinfo.value
        assert err.code == "upstream_unreachable"
        assert "tok-123" not in err.message
        assert "tok-123" not in json.dumps(err.tool_error())
        assert err.details["endpoint"] == "GET /health"
    finally:
        await client.aclose()

    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow tok-123", request=request)

    client = make_client(raise_timeout, token="tok-123")
    try:
        with pytest.raises(StudioApiError) as excinfo:
            await client.get_job("job_1")
        assert excinfo.value.code == "upstream_timeout"
        assert "tok-123" not in json.dumps(excinfo.value.tool_error())
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_injected_http_client_is_not_closed_by_aclose():
    injected = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"status": "ok"})
    ), trust_env=False)
    client = StudioApiClient(http_client=injected)
    await client.aclose()
    assert injected.is_closed is False
    await injected.aclose()

    owned = make_client(lambda request: httpx.Response(200, json={"status": "ok"}))
    await owned.aclose()
    assert owned.http.is_closed is True


# ----------------------------------------------------------------------- events


def test_parse_sse_events_handles_multiline_retry_and_bad_json():
    text = (
        "retry: 2000\n\n"
        "id: 7\n"
        'data: {"type":"job.done","cursor":7,"payload":{"a":1}}\n\n'
        ": comment\n"
        "id: 8\n"
        'data: {"type":"job.progress",\n'
        'data: "cursor":8}\n\n'
        "id: 9\n"
        "data: not-json\n\n"
    )
    events = _parse_sse_events(text)
    assert [e["cursor"] for e in events] == [7, 8, 9]
    assert events[0]["type"] == "job.done"
    assert events[1]["type"] == "job.progress"
    assert events[2]["raw"] == "not-json"


@pytest.mark.asyncio
async def test_events_since_parses_sse_and_json():
    seen: list[httpx.Request] = []
    mode = {"sse": True}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if mode["sse"]:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text=(
                    "retry: 2000\n\n"
                    'id: 6\ndata: {"type":"job.started","cursor":6,"payload":{"id":"j"}}\n\n'
                    'id: 9\ndata: {"type":"job.done","cursor":9,"payload":{"id":"j"}}\n\n'
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "since": 5,
                "cursor": 11,
                "events": [{"type": "job.done", "cursor": 11, "payload": "{\"ok\":true}"}],
            },
        )

    client = make_client(handler, token="tok-123")
    try:
        batch = await client.events_since(5, timeout=3)
        assert batch["since"] == 5
        assert batch["cursor"] == 9
        assert [e["cursor"] for e in batch["events"]] == [6, 9]
        assert batch["timed_out"] is False
        assert batch["timeout_seconds"] == 3.0
        req = seen[0]
        assert dict(req.url.params) == {"since": "5", "timeout": "3.0"}
        assert req.headers["accept"] == "text/event-stream"
        assert req.headers["authorization"] == "Bearer tok-123"

        mode["sse"] = False
        batch2 = await client.events_since(5, timeout=0)
        assert batch2["cursor"] == 11
        assert batch2["events"][0]["payload"] == {"ok": True}
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_events_since_cursor_expired_and_validation():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(410, json={"code": "cursor_expired", "message": "old"})

    client = make_client(handler, token="tok-123")
    try:
        with pytest.raises(StudioApiError) as excinfo:
            await client.events_since(1, timeout=1)
        err = excinfo.value
        assert err.code == "cursor_expired"
        assert err.http_status == 410
        assert err.details["recovery"] == "refetch_snapshot"
        assert err.details["since"] == 1

        with pytest.raises(StudioApiError) as excinfo:
            await client.events_since(-1)
        assert excinfo.value.code == "invalid_input"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_wait_for_events_clamps_to_25s_and_never_spins_forever():
    fake_now = {"t": 0.0}
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        fake_now["t"] += seconds

    requested_timeouts: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_timeouts.append(float(request.url.params["timeout"]))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text="retry: 2000\n\n"
        )

    client = make_client(
        handler,
        token="tok-123",
        sleep=fake_sleep,
        clock=lambda: fake_now["t"],
    )
    try:
        result = await client.wait_for_events(since=4, timeout=99)
    finally:
        await client.aclose()
    assert result["timeout_seconds"] == 25.0
    assert result["timeout_clamped"] is True
    assert result["timed_out"] is True
    assert result["events"] == []
    assert result["cursor"] == 4
    assert result["since"] == 4
    assert result["polls"] <= 100
    assert max(requested_timeouts) <= 25.0
    assert min(requested_timeouts) >= 0.0
    assert fake_now["t"] <= 25.0 + 1e-6
    assert sum(sleeps) <= 25.0


@pytest.mark.asyncio
async def test_wait_for_events_polls_then_returns_events():
    fake_now = {"t": 0.0}

    async def fake_sleep(seconds: float) -> None:
        fake_now["t"] += seconds

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text="")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text='id: 12\ndata: {"type":"job.done","cursor":12}\n\n',
        )

    client = make_client(
        handler,
        token="tok-123",
        sleep=fake_sleep,
        clock=lambda: fake_now["t"],
        max_wait_seconds=2.0,
    )
    try:
        result = await client.wait_for_events(since=10, timeout=2.0)
    finally:
        await client.aclose()
    assert calls["n"] == 2
    assert result["events"][0]["cursor"] == 12
    assert result["cursor"] == 12
    assert result["timed_out"] is False
    assert result["timeout_clamped"] is False

    with pytest.raises(StudioApiError) as excinfo:
        await client.wait_for_events(since=0, timeout=-1)
    assert excinfo.value.code == "invalid_input"
