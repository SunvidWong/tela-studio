"""MCP system-status/observability tools, resources and real-app E2E."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from test_agent_e2e_support import async_env

from app.library import ops
from app.mcp_server import resources, tools
from app.mcp_server.client import StudioApiClient
from app.mcp_server.rest_specs import REST_TOOLS
from app.mcp_server.tool_specs import TOOL_SCHEMAS

NEW_TOOLS = (
    "get_system_status",
    "get_system_disk",
    "get_system_gpu",
    "get_gpu_history",
    "get_c_scan_status",
    "list_c_scan_history",
    "get_system_backups",
    "get_openapi_summary",
)


def make_client(
    responses: dict[tuple[str, str], Any] | None = None,
    *,
    token: str = "tok-sys",
) -> tuple[StudioApiClient, list[httpx.Request]]:
    calls: list[httpx.Request] = []
    table = responses or {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        entry = table.get((request.method, request.url.path))
        if entry is None:
            entry = {"ok": True}
        if callable(entry):
            return entry(request)
        if isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[0], int):
            return httpx.Response(entry[0], json=entry[1])
        return httpx.Response(200, json=entry)

    client = StudioApiClient(transport=httpx.MockTransport(handler), token=token)
    return client, calls


def _query(request: httpx.Request) -> dict[str, str]:
    return dict(request.url.params)


def test_new_system_tools_registered_as_get_rest_tools():
    assert len(REST_TOOLS) == 91
    for name in NEW_TOOLS:
        assert name in REST_TOOLS
        spec = REST_TOOLS[name]
        assert spec.method == "GET"
        assert spec.idempotency == "none"
        assert spec.path.startswith("/system/")
        schema = TOOL_SCHEMAS[name]
        assert schema["additionalProperties"] is False
        assert "idempotency_key" not in schema["properties"]


@pytest.mark.asyncio
async def test_new_system_tools_map_query_parameters_to_rest():
    client, calls = make_client()
    try:
        status = await tools.call_tool_by_name(
            client, "get_system_status", {"recent_limit": 3}
        )
        history = await tools.call_tool_by_name(
            client,
            "get_gpu_history",
            {"hours": 2.5, "limit": 50, "gpu_index": 1},
        )
        scans = await tools.call_tool_by_name(
            client,
            "list_c_scan_history",
            {"limit": 10, "include_findings": False, "alerts_only": True},
        )
        summary = await tools.call_tool_by_name(client, "get_openapi_summary", {})
        backups = await tools.call_tool_by_name(client, "get_system_backups", {})
        gpu = await tools.call_tool_by_name(client, "get_system_gpu", {})
    finally:
        await client.aclose()
    assert status["ok"] is True and status["status"] == "ok"
    assert calls[0].url.path == "/api/v1/system/status"
    assert _query(calls[0]) == {"recent_limit": "3"}
    assert history["ok"] is True
    assert calls[1].url.path == "/api/v1/system/gpu/history"
    assert _query(calls[1]) == {"hours": "2.5", "limit": "50", "gpu_index": "1"}
    assert scans["ok"] is True
    assert calls[2].url.path == "/api/v1/system/c-scan/history"
    assert _query(calls[2]) == {
        "limit": "10",
        "include_findings": "false",
        "alerts_only": "true",
    }
    assert summary["ok"] is True
    assert calls[3].url.path == "/api/v1/system/openapi-summary"
    assert calls[3].url.params.multi_items() == []
    assert backups["ok"] is True and calls[4].url.path == "/api/v1/system/backups"
    assert gpu["ok"] is True and calls[5].url.path == "/api/v1/system/gpu"


@pytest.mark.asyncio
async def test_system_tools_validate_constraints_before_http():
    client, calls = make_client()
    try:
        too_big = await tools.call_tool_by_name(
            client, "get_system_status", {"recent_limit": 51}
        )
        bad_limit = await tools.call_tool_by_name(
            client, "list_c_scan_history", {"limit": 0}
        )
        bad_index = await tools.call_tool_by_name(
            client, "get_gpu_history", {"gpu_index": 65}
        )
        unknown = await tools.call_tool_by_name(client, "get_system_gpu", {"x": 1})
    finally:
        await client.aclose()
    assert calls == []
    for result in (too_big, bad_limit, bad_index, unknown):
        assert result["ok"] is False
        assert result["status"] == "rejected"
        assert result["error"]["code"] == "invalid_input"


def test_system_resources_registered_and_resolved():
    static_uris = {item["uri"] for item in resources.list_resources()}
    expected = {
        "tela://system/status": "get_system_status",
        "tela://system/disk": "get_system_disk",
        "tela://system/gpu": "get_system_gpu",
        "tela://system/gpu/history": "get_gpu_history",
        "tela://system/c-scan": "get_c_scan_status",
        "tela://system/c-scan/history": "list_c_scan_history",
        "tela://system/backups": "get_system_backups",
        "tela://openapi/summary": "get_openapi_summary",
    }
    for uri, tool_name in expected.items():
        assert uri in static_uris, uri
        assert resources.resolve_resource_uri(uri) == (tool_name, {})
    # Existing URIs are untouched; total static catalog grew from 13 to 21.
    assert len(resources.STATIC_RESOURCES) == 21
    assert len(resources.RESOURCE_TEMPLATES) == 13


@pytest.mark.asyncio
async def test_system_resources_read_through_mock_transport():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"status": "ok", "count": 1})

    client = StudioApiClient(transport=httpx.MockTransport(handler), token="tok-res")
    try:
        envelope = await resources.read_resource_envelope(
            client, "tela://system/c-scan/history"
        )
        assert envelope["ok"] is True
        assert envelope["tool"] == "list_c_scan_history"
        assert envelope["data"] == {"status": "ok", "count": 1}
        assert calls[-1].method == "GET"
        assert calls[-1].url.path == "/api/v1/system/c-scan/history"
        openapi = await resources.read_resource_envelope(
            client, "tela://openapi/summary"
        )
        assert openapi["tool"] == "get_openapi_summary"
        assert calls[-1].url.path == "/api/v1/system/openapi-summary"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_system_status_tools_and_resources_against_real_app(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "_find_nvidia_smi", lambda: None)
    async with async_env(tmp_path) as env:
        def client_for(role: str) -> StudioApiClient:
            return StudioApiClient(
                http_client=env.http,
                base_url="http://tela.test/api/v1",
                token=env.tokens[role],
            )

        reader = client_for("reader")
        try:
            result = await tools.call_tool_by_name(
                reader, "get_system_status", {"recent_limit": 2}
            )
            assert result["ok"] is True, result
            assert result["status"] == "ok"
            data = result["data"]
            assert data["status"] == "ok"
            assert data["service"] == {"status": "ok"}
            assert data["disk"]["read_only"] is True
            assert data["jobs"]["total"] == 0
            assert data["jobs"]["recent_renders"] == []
            assert data["c_scan_history"]["status"] == "empty"

            gpu = await tools.call_tool_by_name(reader, "get_system_gpu", {})
            assert gpu["ok"] is True
            assert gpu["data"]["status"] in ("unknown", "available")
            assert "processes" in gpu["data"]

            history = await tools.call_tool_by_name(
                reader, "get_gpu_history", {"limit": 5}
            )
            assert history["ok"] is True
            # No samples on this host -> empty envelope with the summary shape.
            assert history["data"]["samples"] == []
            assert "summary" in history["data"]

            scans = await tools.call_tool_by_name(
                reader, "list_c_scan_history", {"limit": 5}
            )
            assert scans["ok"] is True
            assert scans["data"]["entries"] == []
            assert scans["data"]["thresholds"]["findings_threshold"] == 0

            summary = await tools.call_tool_by_name(reader, "get_openapi_summary", {})
            assert summary["ok"] is True
            assert summary["data"]["path_count"] >= 180
            assert summary["data"]["operation_count"] >= 220
            assert any(group["group"] == "system" for group in summary["data"]["groups"])
        finally:
            await reader.aclose()

        envelope = await resources.read_resource_envelope(
            client_for("reader"), "tela://system/status"
        )
        assert envelope["ok"] is True
        assert envelope["tool"] == "get_system_status"
        assert envelope["data"]["status"] == "ok"

        # A voice-only token lacks the read scope: same 403 as REST.
        with pytest.raises(resources.ResourceAccessError) as excinfo:
            await resources.read_resource_text(
                client_for("voice"), "tela://system/status"
            )
        err = excinfo.value
        assert err.code == "forbidden"
        assert err.http_status == 403
        text = json.dumps(err.result)
        assert env.tokens["voice"] not in text
