"""Tests for the MCP server layer (SDK smoke tests + fallback stdio server)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.mcp_server import server as server_mod
from app.mcp_server.client import StudioApiClient
from app.mcp_server.fallback import FallbackMCPServer
from app.mcp_server.tool_specs import TOOL_NAMES, TOOL_SCHEMAS

requires_sdk = pytest.mark.skipif(
    not server_mod.sdk_available(),
    reason="official mcp SDK is not installed (fallback server still tested)",
)
requires_sdk_v2 = pytest.mark.skipif(
    server_mod.sdk_flavor() != "mcpserver",
    reason="direct call_tool context injection tests target mcp 2.x MCPServer",
)


def make_routed_client(
    routes: dict[tuple[str, str], Any], *, token: str | None = "tok-123"
) -> tuple[StudioApiClient, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        entry = routes.get((request.method, request.url.path))
        if entry is None:
            return httpx.Response(404, json={"code": "not_found", "message": "no route"})
        if callable(entry):
            return entry(request)
        if isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[0], int):
            status, payload = entry
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json=entry)

    return StudioApiClient(transport=httpx.MockTransport(handler), token=token), calls


class FakeContext:
    """Minimal duck-typed Context carrying HTTP headers (like mcp 2.x Context)."""

    def __init__(self, headers: dict[str, str] | None = None) -> None:
        if headers is not None:
            self.headers = headers


STATUS_ROUTES = {
    ("GET", "/api/v1/health"): {"status": "ok"},
    ("GET", "/api/v1/system/host"): {"system": "Windows"},
    ("GET", "/api/v1/providers"): [{"id": "ollama", "kind": "ollama", "available": True}],
    ("GET", "/api/v1/providers/ollama/models"): [{"id": "qwen4", "available": True}],
    ("GET", "/api/v1/jobs"): [{"id": "job_1", "status": "running"}],
    ("GET", "/api/v1/usage"): {"calls": 1},
}


# --------------------------------------------------------------- bearer helpers


def test_extract_bearer_token_edge_cases():
    assert server_mod.extract_bearer_token(None) == (None, None)
    assert server_mod.extract_bearer_token({}) == (None, None)
    assert server_mod.extract_bearer_token({"authorization": "Bearer abc.def"}) == (
        "abc.def",
        None,
    )
    assert server_mod.extract_bearer_token({"Authorization": "bearer xyz"}) == (
        "xyz",
        None,
    )
    token, error = server_mod.extract_bearer_token({"authorization": "Basic abc"})
    assert token is None
    assert error and "Bearer" in error and "abc" not in error
    token, error = server_mod.extract_bearer_token({"authorization": "Bearer "})
    assert token is None and error
    token, error = server_mod.extract_bearer_token({"authorization": 123})  # type: ignore[dict-item]
    assert token is None and error


def test_resolve_client_for_request_precedence(monkeypatch):
    monkeypatch.delenv("TELA_STUDIO_TOKEN", raising=False)
    base = StudioApiClient(token="base-token")
    assert server_mod.resolve_client_for_request(base, None) is base
    with_header = server_mod.resolve_client_for_request(
        base, {"authorization": "Bearer header-token"}
    )
    assert with_header is not base
    assert with_header.http is base.http
    no_token_base = StudioApiClient()
    monkeypatch.setenv("TELA_STUDIO_TOKEN", "env-token")
    env_client = server_mod.resolve_client_for_request(no_token_base, None)
    assert env_client is not no_token_base
    assert env_client.has_token is True
    with pytest.raises(Exception) as excinfo:
        server_mod.resolve_client_for_request(base, {"authorization": "Basic bad"})
    assert getattr(excinfo.value, "code", None) == "invalid_authorization"
    assert "bad" not in str(excinfo.value)


# ------------------------------------------------------------------- SDK tests


@requires_sdk
@pytest.mark.asyncio
async def test_create_server_registers_seven_tools_any_sdk():
    client = StudioApiClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    srv = server_mod.create_server(client)
    assert not isinstance(srv, FallbackMCPServer)
    registered = await srv.list_tools()
    assert [getattr(tool, "name", None) for tool in registered] == list(TOOL_NAMES)
    for tool in registered:
        schema = getattr(tool, "input_schema", None)
        if schema is None:
            schema = getattr(tool, "inputSchema", None)
        assert isinstance(schema, dict)
        assert schema.get("additionalProperties") is False


@requires_sdk_v2
@pytest.mark.asyncio
async def test_create_server_registers_seven_tools_with_strict_schemas():
    client = StudioApiClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    srv = server_mod.create_server(client)
    assert not isinstance(srv, FallbackMCPServer)
    registered = await srv.list_tools()
    assert [tool.name for tool in registered] == list(TOOL_NAMES)
    for tool in registered:
        schema = tool.input_schema
        static = TOOL_SCHEMAS[tool.name]
        assert schema.get("additionalProperties") is False
        assert set(schema.get("properties", {}).keys()) == set(static["properties"].keys())
        assert set(schema.get("required") or []) == set(static["required"])
        assert tool.description

    by_name = {tool.name: tool.input_schema for tool in registered}
    submit = by_name["submit_prompt"]
    assert "idempotency_key" in submit["required"]
    assert submit["properties"]["idempotency_key"]["minLength"] == 1
    assert submit["properties"]["idempotency_key"]["maxLength"] == 256
    assert submit["properties"]["expected_version"]["minimum"] == 1
    assert submit["properties"]["source"]["const"] == "h3-prompt-writing"
    wait = by_name["wait_for_event"]
    assert wait["properties"]["timeout"]["maximum"] == 25
    assert wait["properties"]["timeout"]["minimum"] == 0
    assert "since" in wait["properties"] and "cursor" in wait["properties"]
    assert by_name["studio_status"]["properties"] == {}


@requires_sdk_v2
@pytest.mark.asyncio
async def test_call_tool_returns_strict_json_and_enforces_schema():
    client, calls = make_routed_client(STATUS_ROUTES)
    srv = server_mod.create_server(client)
    result = await srv.call_tool("studio_status", {})
    payload = json.loads(result.content[0].text)
    assert payload["ok"] is True
    assert payload["status"] == "ok"
    assert payload["error"] is None
    assert payload["data"]["models"]["data"]["models_count"] == 1
    assert len(calls) == 6

    # Extra properties are rejected before hitting the API or backend.
    extra = await srv.call_tool("get_job", {"job_id": "job_1", "extra": 1})
    assert extra.is_error is True
    err_payload = json.loads(extra.content[0].text)
    assert err_payload["ok"] is False
    assert err_payload["error"]["code"] == "invalid_input"
    assert err_payload["error"]["details"]["fields"] == ["extra"]
    assert len(calls) == 6

    # Schema validation (required fields / max timeout) fails in the SDK layer.
    with pytest.raises(Exception):
        await srv.call_tool("get_job", {})
    with pytest.raises(Exception):
        await srv.call_tool("wait_for_event", {"timeout": 26})

    # Backend errors are returned as the unified JSON envelope.
    missing = await srv.call_tool("get_job", {"job_id": "missing"})
    missing_payload = json.loads(missing.content[0].text)
    assert missing_payload["ok"] is False
    assert missing_payload["error"]["code"] == "job_not_found"
    assert missing_payload["error"]["details"]["job_id"] == "missing"


@requires_sdk_v2
@pytest.mark.asyncio
async def test_http_bearer_header_is_forwarded_and_never_echoed(monkeypatch):
    monkeypatch.delenv("TELA_STUDIO_TOKEN", raising=False)
    client, calls = make_routed_client(STATUS_ROUTES, token="base-token")
    srv = server_mod.create_server(client)

    ok = await srv.call_tool(
        "studio_status", {}, context=FakeContext({"authorization": "Bearer header-token"})
    )
    payload = json.loads(ok.content[0].text)
    assert payload["ok"] is True
    assert len(calls) == 6
    assert {req.headers["authorization"] for req in calls} == {"Bearer header-token"}
    assert "header-token" not in ok.content[0].text
    assert "base-token" not in ok.content[0].text

    before = len(calls)
    bad = await srv.call_tool(
        "studio_status", {}, context=FakeContext({"authorization": "Basic wrong"})
    )
    bad_payload = json.loads(bad.content[0].text)
    assert bad_payload["ok"] is False
    assert bad_payload["status"] == "unauthorized"
    assert bad_payload["error"]["code"] == "invalid_authorization"
    assert len(calls) == before
    assert "wrong" not in bad.content[0].text


@requires_sdk_v2
@pytest.mark.asyncio
async def test_stdio_env_token_is_used_when_no_request_headers(monkeypatch):
    monkeypatch.setenv("TELA_STUDIO_TOKEN", "env-token-xyz")
    client, calls = make_routed_client(STATUS_ROUTES, token=None)
    srv = server_mod.create_server(client)
    result = await srv.call_tool("list_models", {}, context=FakeContext(headers=None))
    payload = json.loads(result.content[0].text)
    assert payload["ok"] is True
    assert payload["data"]["counts"] == {"providers": 1, "models": 1}
    assert calls
    assert {req.headers["authorization"] for req in calls} == {"Bearer env-token-xyz"}
    assert "env-token-xyz" not in result.content[0].text


@requires_sdk_v2
def test_streamable_http_app_builds_without_network():
    client = StudioApiClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    srv = server_mod.create_server(client)
    app = srv.streamable_http_app()
    paths = [getattr(route, "path", "") for route in app.routes]
    assert "/mcp" in paths


def parse_sse_json(text: str) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for frame in text.replace("\r\n", "\n").split("\n\n"):
        data_lines = [
            line[len("data:"):].lstrip()
            for line in frame.splitlines()
            if line.startswith("data:")
        ]
        if data_lines:
            messages.append(json.loads("\n".join(data_lines)))
    return messages


@requires_sdk_v2
@pytest.mark.asyncio
async def test_streamable_http_reads_bearer_from_request_headers(monkeypatch):
    """Real Streamable HTTP transport (over ASGI, no sockets) forwards Bearer header."""
    monkeypatch.delenv("TELA_STUDIO_TOKEN", raising=False)
    client, calls = make_routed_client(STATUS_ROUTES, token="base-token")
    srv = server_mod.create_server(client)
    app = srv.streamable_http_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:7861", trust_env=False
        ) as http:
            headers = {
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Authorization": "Bearer http-hdr-token",
            }
            init = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "1"},
                },
            }
            init_resp = await http.post("/mcp", json=init, headers=headers)
            assert init_resp.status_code == 200
            session_id = init_resp.headers.get("mcp-session-id")
            assert session_id
            session_headers = {
                **headers,
                "mcp-session-id": session_id,
                "mcp-protocol-version": "2025-06-18",
            }
            notify_resp = await http.post(
                "/mcp",
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                headers=session_headers,
            )
            assert notify_resp.status_code in (200, 202)
            call = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "list_models", "arguments": {}},
            }
            call_resp = await http.post("/mcp", json=call, headers=session_headers)
            assert call_resp.status_code == 200
            messages = parse_sse_json(call_resp.text)
            result_msg = next(m for m in messages if m.get("id") == 2)
            payload = json.loads(result_msg["result"]["content"][0]["text"])
            assert payload["ok"] is True
            assert payload["data"]["counts"] == {"providers": 1, "models": 1}
            assert "http-hdr-token" not in call_resp.text
            assert "base-token" not in call_resp.text
    assert calls
    assert {req.headers["authorization"] for req in calls} == {"Bearer http-hdr-token"}


# ------------------------------------------------------------- fallback server


@pytest.mark.asyncio
async def test_fallback_server_tools_and_jsonrpc_dispatch():
    client, _calls = make_routed_client(
        {("GET", "/api/v1/jobs/job_1"): {"id": "job_1", "status": "done"}}
    )
    fb = FallbackMCPServer(client)
    tools_list = await fb.list_tools()
    assert [t["name"] for t in tools_list] == list(TOOL_NAMES)
    assert {t["name"]: t["inputSchema"] for t in tools_list} == TOOL_SCHEMAS

    init = await fb.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        }
    )
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["serverInfo"]["name"] == "tela-studio"
    assert "tools" in init["result"]["capabilities"]

    listed = await fb.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [t["name"] for t in listed["result"]["tools"]] == list(TOOL_NAMES)

    called = await fb.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_job", "arguments": {"job_id": "job_1"}},
        }
    )
    assert called["result"]["isError"] is False
    payload = json.loads(called["result"]["content"][0]["text"])
    assert payload["ok"] is True
    assert payload["data"]["id"] == "job_1"

    unknown_tool = await fb.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "not_a_tool", "arguments": {}},
        }
    )
    assert unknown_tool["result"]["isError"] is True
    unknown_payload = json.loads(unknown_tool["result"]["content"][0]["text"])
    assert unknown_payload["error"]["code"] == "unknown_tool"

    bad_args = await fb.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "get_job", "arguments": {"job_id": "job_1", "x": 1}},
        }
    )
    bad_payload = json.loads(bad_args["result"]["content"][0]["text"])
    assert bad_payload["error"]["code"] == "invalid_input"

    unknown_method = await fb.handle_message(
        {"jsonrpc": "2.0", "id": 6, "method": "does/not/exist"}
    )
    assert unknown_method["error"]["code"] == -32601

    notification = await fb.handle_message(
        {"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert notification is None
    await client.aclose()


@pytest.mark.asyncio
async def test_fallback_serve_stdio_line_protocol():
    client, _ = make_routed_client(
        {("GET", "/api/v1/jobs/job_1"): {"id": "job_1", "status": "done"}}
    )
    fb = FallbackMCPServer(client)
    incoming = iter(
        [
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n',
            "not json\n",
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
            '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
            '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"get_job","arguments":{"job_id":"job_1"}}}\n',
        ]
    )
    written: list[str] = []

    async def read_line() -> str:
        return next(incoming, "")

    async def write_line(line: str) -> None:
        written.append(line)

    await fb.serve_stdio(read_line, write_line)
    await client.aclose()
    assert len(written) == 4
    messages = [json.loads(line) for line in written]
    assert messages[0]["result"]["serverInfo"]["name"] == "tela-studio"
    assert messages[1]["error"]["code"] == -32700
    assert len(messages[2]["result"]["tools"]) == len(TOOL_NAMES)
    tool_payload = json.loads(messages[3]["result"]["content"][0]["text"])
    assert tool_payload["ok"] is True
    assert tool_payload["data"]["status"] == "done"


def test_cli_argument_defaults_keep_http_local(monkeypatch):
    parser = server_mod.build_arg_parser()
    args = parser.parse_args([])
    assert args.transport == "stdio"
    assert args.host == "127.0.0.1"
    assert args.port == 7861
    assert args.base_url is None
    http_args = parser.parse_args(["--transport", "http", "--host", "127.0.0.1", "--port", "9001"])
    assert http_args.transport == "http"
    assert http_args.port == 9001
