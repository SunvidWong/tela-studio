"""MCP surface for production: get_production + produce_episode parameters."""

from __future__ import annotations

import json

import httpx

from app.mcp_server import tools
from app.mcp_server.client import StudioApiClient
from app.mcp_server.rest_specs import REST_TOOLS
from app.mcp_server.tool_specs import TOOL_SCHEMAS


def _client(routes):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        status, payload = routes.get((request.method, request.url.path), (200, {"ok": True}))
        return httpx.Response(status, json=payload)

    client = StudioApiClient(
        "http://tela.test/api/v1",
        token="tok-produce",
        transport=httpx.MockTransport(handler),
    )
    return client, calls


async def test_get_production_tool_maps_to_rest_get():
    assert "get_production" in TOOL_SCHEMAS
    assert "get_production" in REST_TOOLS
    schema = TOOL_SCHEMAS["get_production"]
    assert schema["required"] == ["production_id"]
    assert schema["additionalProperties"] is False
    assert "idempotency_key" not in schema["properties"]
    spec = REST_TOOLS["get_production"]
    assert spec.method == "GET"
    assert spec.path == "/productions/{production_id}"

    doc = {
        "production_id": "prod_abc",
        "status": "awaiting_human_review",
        "stages": [{"name": "assemble", "status": "degraded"}],
        "handoff": {"links": {"delivery_audit": "/api/v1/episodes/ep1/delivery-audit"}},
    }
    client, calls = _client({("GET", "/api/v1/productions/prod_abc"): (200, doc)})
    result = await tools.call_tool_by_name(
        client, "get_production", {"production_id": "prod_abc"}
    )
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["data"]["production_id"] == "prod_abc"
    assert result["data"]["status"] == "awaiting_human_review"
    assert len(calls) == 1
    assert calls[0].method == "GET"
    assert calls[0].url.path == "/api/v1/productions/prod_abc"
    assert calls[0].headers["Authorization"] == "Bearer tok-produce"

    missing = await tools.call_tool_by_name(client, "get_production", {})
    assert missing["ok"] is False
    assert missing["status"] == "rejected"
    assert len(calls) == 1


async def test_produce_episode_schema_and_rest_body_forwarding():
    schema = TOOL_SCHEMAS["produce_episode"]
    properties = schema["properties"]
    for name in (
        "auto_prompt",
        "auto_vlm_shadow",
        "strict",
        "assemble_execute",
        "subtitles_retime",
        "until",
        "dry_run",
    ):
        assert name in properties
    assert properties["auto_prompt"]["type"] == "boolean"
    assert properties["auto_prompt"]["default"] is False
    assert properties["auto_vlm_shadow"]["default"] is False
    assert properties["strict"]["default"] is False
    assert properties["assemble_execute"]["default"] is False
    assert properties["subtitles_retime"]["default"] is True

    accepted = {
        "production_id": "prod_xyz",
        "status": "awaiting_human_review",
        "stages": [],
    }
    client, calls = _client(
        {
            (
                "POST",
                "/api/v1/episodes/ep1/produce",
            ): (202, accepted)
        }
    )
    result = await tools.call_tool_by_name(
        client,
        "produce_episode",
        {
            "episode_id": "ep1",
            "auto_prompt": True,
            "auto_vlm_shadow": True,
            "strict": False,
            "assemble_execute": True,
            "until": "full",
            "idempotency_key": "produce-key-1",
        },
    )
    assert result["ok"] is True
    assert result["status"] == "accepted"
    assert result["data"]["production_id"] == "prod_xyz"
    assert len(calls) == 1
    request = calls[0]
    assert request.headers["Idempotency-Key"] == "produce-key-1"
    body = json.loads(request.content)
    assert body == {
        "auto_prompt": True,
        "auto_vlm_shadow": True,
        "strict": False,
        "assemble_execute": True,
        "until": "full",
        "priority": 0,
        "dry_run": False,
        "subtitles_retime": True,
    }
