"""Minimal stdio JSON-RPC fallback used when the official ``mcp`` SDK is absent.

This is intentionally small and honest: it implements the subset of MCP needed
for ``initialize``, ``tools/list`` and ``tools/call`` over newline-delimited
JSON-RPC on stdin/stdout. Streamable HTTP is NOT implemented here; the CLI
reports a clear error instead of pretending HTTP support exists.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from . import prompts, resources
from .client import StudioApiClient
from .tool_specs import TOOL_DESCRIPTIONS, TOOL_NAMES, TOOL_SCHEMAS
from .tools import _fail, call_tool_by_name

SERVER_VERSION = "0.3.0"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"

ReadLine = Callable[[], Awaitable[str]]
WriteLine = Callable[[str], Awaitable[None]]


def tool_result_payload(result: dict[str, Any]) -> dict[str, Any]:
    """Convert a unified tool result dict to an MCP CallToolResult-shaped dict."""
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    return {
        "content": [{"type": "text", "text": text}],
        "isError": not bool(result.get("ok")),
    }


def _jsonrpc_error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": error}


class FallbackMCPServer:
    """SDK-free MCP server exposing the same tool catalog over stdio."""

    def __init__(
        self,
        api_client: StudioApiClient,
        *,
        name: str = "tela-studio",
        version: str = SERVER_VERSION,
    ) -> None:
        self.api_client = api_client
        self.name = name
        self.version = version

    async def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool_name,
                "description": TOOL_DESCRIPTIONS[tool_name],
                "inputSchema": TOOL_SCHEMAS[tool_name],
            }
            for tool_name in TOOL_NAMES
        ]

    async def call_tool(self, name: str, arguments: Any = None) -> dict[str, Any]:
        if name not in TOOL_SCHEMAS:
            result = _fail("unknown_tool", f"unknown tool: {name}", status="not_found")
            return tool_result_payload(result)
        result = await call_tool_by_name(self.api_client, name, arguments)
        return tool_result_payload(result)

    async def list_resources(self) -> list[dict[str, Any]]:
        return resources.list_resources()

    async def list_resource_templates(self) -> list[dict[str, Any]]:
        return resources.list_resource_templates()

    async def read_resource(self, uri: str) -> dict[str, Any]:
        text = await resources.read_resource_text(self.api_client, uri)
        return {
            "contents": [
                {"uri": uri, "mimeType": resources.MIME_TYPE, "text": text}
            ]
        }

    async def list_prompts(self) -> list[dict[str, Any]]:
        return prompts.list_prompts()

    async def get_prompt(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return prompts.render_prompt_messages(name, arguments)

    async def handle_message(self, message: Any) -> dict[str, Any] | None:
        if isinstance(message, list):
            # JSON-RPC batch (rare for MCP); handle as a list of responses.
            responses = []
            for item in message:
                response = await self.handle_message(item)
                if response is not None:
                    responses.append(response)
            return responses  # type: ignore[return-value]
        if not isinstance(message, dict):
            return _jsonrpc_error(None, -32600, "invalid request")
        method = message.get("method")
        msg_id = message.get("id")
        is_notification = "id" not in message
        params = message.get("params") or {}
        if not isinstance(params, dict):
            params = {}

        if not isinstance(method, str):
            if is_notification:
                return None
            return _jsonrpc_error(msg_id, -32600, "invalid request")

        if method == "initialize":
            requested = params.get("protocolVersion")
            protocol = requested if isinstance(requested, str) and requested else DEFAULT_PROTOCOL_VERSION
            result: Any = {
                "protocolVersion": protocol,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"listChanged": False, "subscribe": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": self.name, "version": self.version},
            }
        elif method in {"notifications/initialized", "notifications/cancelled"}:
            return None
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": await self.list_tools()}
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(name, str) or not name:
                if is_notification:
                    return None
                return _jsonrpc_error(msg_id, -32602, "invalid params: missing tool name")
            result = await self.call_tool(name, arguments)
        elif method == "resources/list":
            result = {"resources": resources.list_resources()}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": resources.list_resource_templates()}
        elif method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri:
                if is_notification:
                    return None
                return _jsonrpc_error(msg_id, -32602, "invalid params: missing uri")
            try:
                text = await resources.read_resource_text(self.api_client, uri)
            except resources.UnknownResourceError:
                if is_notification:
                    return None
                return _jsonrpc_error(msg_id, -32602, f"unknown resource: {uri}")
            except resources.ResourceAccessError as exc:
                if is_notification:
                    return None
                return _jsonrpc_error(
                    msg_id,
                    -32603,
                    f"{exc.code}: {exc.message}",
                    {
                        "uri": uri,
                        "status": exc.result.get("status"),
                        "error": exc.result.get("error"),
                    },
                )
            result = {
                "contents": [
                    {"uri": uri, "mimeType": resources.MIME_TYPE, "text": text}
                ]
            }
        elif method == "prompts/list":
            result = {"prompts": prompts.list_prompts()}
        elif method == "prompts/get":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                if is_notification:
                    return None
                return _jsonrpc_error(msg_id, -32602, "invalid params: missing prompt name")
            arguments = params.get("arguments") or {}
            try:
                result = prompts.render_prompt_messages(name, arguments)
            except (prompts.UnknownPromptError, prompts.PromptArgumentsError) as exc:
                if is_notification:
                    return None
                return _jsonrpc_error(msg_id, -32602, str(exc))
        else:
            if is_notification:
                return None
            return _jsonrpc_error(msg_id, -32601, f"method not found: {method}")

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    async def serve_stdio(
        self, read_line: ReadLine | None = None, write_line: WriteLine | None = None
    ) -> None:
        if read_line is None:
            async def _stdin_read() -> str:
                return await asyncio.to_thread(sys.stdin.readline)

            read_line = _stdin_read
        if write_line is None:
            def _stdout_write(line: str) -> None:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()

            async def _write(line: str) -> None:
                _stdout_write(line)

            write_line = _write

        while True:
            line = await read_line()
            if line == "":
                break
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except (ValueError, TypeError):
                response: Any = _jsonrpc_error(None, -32700, "parse error")
            else:
                response = await self.handle_message(message)
            if response is None:
                continue
            await write_line(json.dumps(response, ensure_ascii=False, separators=(",", ":")))


async def run_fallback_stdio(api_client: StudioApiClient) -> None:
    server = FallbackMCPServer(api_client)
    await server.serve_stdio()
