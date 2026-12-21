"""Tests for the expanded (W3) REST-backed MCP tools.

Covers:
- strict JSON schema invariants for every expanded tool,
- route-table agreement with the real FastAPI app (no invented endpoints),
- per-tool request mapping smoke (method/path/query/body/Idempotency-Key/auth),
- dedicated success / empty / 409 / 422 / 404 / partial cases,
- token never leaking into outputs, errors or repr,
- SDK registration smoke and fallback server listing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_agent_e2e_support import async_env, storyboard_payload

from app.core.config import Settings
from app.main import create_app
from app.mcp_server import server as server_mod
from app.mcp_server import tools
from app.mcp_server.client import StudioApiClient
from app.mcp_server.fallback import FallbackMCPServer
from app.mcp_server.rest_specs import REST_TOOLS
from app.mcp_server.tool_specs import (
    TOOL_DESCRIPTIONS,
    TOOL_NAMES,
    TOOL_SCHEMAS,
    validate_arguments,
)

EXPANDED_NAMES = tuple(REST_TOOLS)
MVP_NAMES = (
    "studio_status",
    "list_models",
    "next_prompt_task",
    "heartbeat_prompt_task",
    "submit_prompt",
    "get_job",
    "wait_for_event",
)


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


def make_client(
    routes: dict[tuple[str, str], Any] | None = None,
    *,
    token: str = "tok-expand",
) -> tuple[StudioApiClient, list[httpx.Request]]:
    calls: list[httpx.Request] = []
    table = routes or {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        entry = table.get((request.method, request.url.path))
        if entry is None and "*" in table:
            entry = table[("*", request.url.path)]
        if entry is None:
            return httpx.Response(200, json={"ok": True})
        if callable(entry):
            return entry(request)
        if isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[0], int):
            status, payload = entry
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json=entry)

    client = StudioApiClient(transport=httpx.MockTransport(handler), token=token)
    return client, calls


def _sample_value(prop: dict[str, Any], name: str) -> Any:
    enum = prop.get("enum")
    if enum is not None:
        values = [v for v in enum if v is not None]
        return values[0]
    raw_types = prop.get("type")
    types = [raw_types] if isinstance(raw_types, str) else list(raw_types or [])
    non_null = [t for t in types if t != "null"]
    if len(non_null) > 1:
        if name == "script":
            return {"segments": []}
        if name == "burn_in":
            return False
        if name == "version":
            return 1
        if name == "env_lock":
            return {}
        if name == "budget":
            return 100
        if name in ("compatible_engine_versions", "known_failures", "prohibited_uses"):
            return []
        return {}
    kind = non_null[0] if non_null else "object"
    if kind == "string":
        if name == "voice_map":
            return {"speaker1": "voice1"}
        pattern = prop.get("pattern")
        if pattern:
            if "\\." in pattern:
                return "1.0.0"
            if "a-z" in pattern:
                return "ab"
            return "ab"
        min_len = prop.get("minLength", 1)
        return "x" * max(int(min_len), 2)
    if kind == "integer":
        minimum = prop.get("minimum")
        if minimum is not None:
            return int(minimum)
        return 1
    if kind == "number":
        minimum = prop.get("minimum")
        if minimum is not None and minimum > 0:
            return float(minimum)
        return 0.5
    if kind == "boolean":
        return True
    if kind == "object":
        if name == "voice_map":
            return {"speaker1": "voice1"}
        return {}
    if kind == "array":
        count = int(prop.get("minItems", 1))
        items = prop.get("items") if isinstance(prop.get("items"), dict) else {}
        item_type = items.get("type")
        if item_type == "string":
            enum_items = items.get("enum")
            if enum_items:
                element = enum_items[0]
            else:
                element = "x" * max(int(items.get("minLength", 1)), 2)
            return [element] * count
        if item_type == "object":
            return [{}] * count
        return [{}] * count
    return None


def required_sample_args(tool_name: str) -> dict[str, Any]:
    schema = TOOL_SCHEMAS[tool_name]
    args: dict[str, Any] = {}
    for name in schema.get("required", []):
        if name == "idempotency_key":
            args[name] = f"idem-{tool_name}"[:256]
        else:
            args[name] = _sample_value(schema["properties"][name], name)
    return args


def _expected_query(params: dict[str, Any] | None) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for key, value in (params or {}).items():
        if isinstance(value, list):
            for item in value:
                items.append((key, str(item)))
        elif isinstance(value, bool):
            items.append((key, "true" if value else "false"))
        else:
            items.append((key, str(value)))
    return items


# ------------------------------------------------------------------ invariants


def test_catalog_extends_mvp_without_renaming():
    assert TOOL_NAMES[:7] == MVP_NAMES
    assert len(TOOL_NAMES) == len(set(TOOL_NAMES))
    assert len(EXPANDED_NAMES) > 50
    for name in TOOL_NAMES:
        assert name in TOOL_DESCRIPTIONS and TOOL_DESCRIPTIONS[name].strip()
        schema = TOOL_SCHEMAS[name]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
    for name in (
        "list_series",
        "list_episodes",
        "get_episode",
        "get_script",
        "write_script",
        "generate_script",
        "validate_script",
        "create_prompt_tasks",
        "produce_episode",
        "list_engines",
        "probe_engine",
        "free_engine",
        "render_shot",
        "retake_shot",
        "produce_render",
        "list_jobs",
        "cancel_job",
        "set_job_priority",
        "list_providers",
        "list_provider_models",
        "test_provider",
        "get_model_routes",
        "patch_model_routes",
        "get_usage",
        "list_reviews",
        "get_review",
        "create_review",
        "submit_verdict",
        "vlm_review",
        "list_cuts",
        "create_cut",
        "patch_cut",
        "approve_cut",
        "impact_cut",
        "get_tracks",
        "patch_tracks",
        "assemble_episode",
        "subtitles_episode",
        "dialogue_check",
        "deliver_episode",
        "resolve_export",
        "get_audit_report",
        "list_artifacts",
        "get_artifact",
        "list_voices",
        "create_voice",
        "design_voice",
        "clone_voice",
        "revoke_voice",
        "generate_music",
        "generate_sfx",
        "list_audio_tracks",
        "dubbing_start",
        "get_dubbing_job",
        "cancel_dubbing_job",
        "get_audio_delivery_gate",
        "set_audio_policy",
        "select_music",
        "list_datasets",
        "create_dataset_snapshot",
        "start_training",
        "get_training_job",
        "cancel_training_job",
        "evaluate_training_job",
        "list_skills",
        "promote_skill",
        "bake_skill",
        "export_skill",
        "list_approvals",
        "create_approval",
    ):
        assert name in TOOL_SCHEMAS
        assert name in REST_TOOLS
    # Public POST /reviews and POST /episodes/{ep}/produce now exist.
    assert "create_review" in TOOL_SCHEMAS
    assert "produce_episode" in TOOL_SCHEMAS


def test_documented_tool_catalog_matches_registered_tools():
    """README/API docs must record the real registered MCP catalog."""
    assert len(MVP_NAMES) == 7
    assert len(REST_TOOLS) == 83
    assert len(TOOL_NAMES) == 90
    assert len(set(TOOL_NAMES)) == len(TOOL_NAMES)
    assert set(TOOL_SCHEMAS) == set(TOOL_NAMES)
    assert set(REST_TOOLS) <= set(TOOL_NAMES)
    for key_tool in ("produce_episode", "get_production", "create_review", "deliver_episode"):
        assert key_tool in REST_TOOLS
        assert key_tool in TOOL_SCHEMAS

    repo_root = Path(__file__).resolve().parents[2]
    readme = (repo_root / "backend" / "app" / "mcp_server" / "README.md").read_text(encoding="utf8")
    api_doc = (repo_root / "docs" / "API_AND_MCP.md").read_text(encoding="utf8")
    assert "共 **90 個工具**" in readme
    assert "## 4. 工具目錄（90）" in readme
    assert "### 4.2 W3 擴充 83 工具" in readme
    assert "### 6.2 工具目錄（共 90 個＝7 MVP＋83 REST）" in api_doc
    assert "**REST 對應 83 工具**" in api_doc
    for name in TOOL_NAMES:
        assert f"`{name}`" in readme, f"{name} missing from mcp_server/README.md"
        assert f"`{name}`" in api_doc, f"{name} missing from docs/API_AND_MCP.md"


def test_rest_specs_match_schemas_and_strictness():
    for name, spec in REST_TOOLS.items():
        schema = TOOL_SCHEMAS[name]
        fields = {f.name: f for f in spec.fields}
        assert set(schema["properties"].keys()) == set(fields.keys()), name
        assert set(schema["required"]) == {f.name for f in spec.fields if f.required}, name
        assert schema["additionalProperties"] is False
        for placeholder in re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", spec.path):
            assert placeholder in fields
            assert fields[placeholder].required is True
        assert fields.get("idempotency_key") is None or spec.idempotency == "required"
        if spec.idempotency == "required":
            assert fields["idempotency_key"].location == "header"
            assert "idempotency_key" in schema["required"]
            assert fields["idempotency_key"].description
        # Writes always have an idempotency key; read-only GETs never do.
        if spec.method in ("PUT", "PATCH", "DELETE"):
            assert spec.idempotency == "required", name
        if spec.method == "GET":
            assert spec.idempotency == "none", name


def test_every_tool_route_exists_on_real_app(tmp_path):
    app = create_app(Settings(data_root=tmp_path))
    routes: set[tuple[str, str]] = set()

    def norm(path: str) -> str:
        return re.sub(r"\{[^}]+\}", "{}", path)

    def walk(items: list[Any], prefix: str = "") -> None:
        for route in items:
            context = getattr(route, "include_context", None)
            if context is not None:
                original = getattr(route, "original_router", None)
                sub_prefix = prefix + (getattr(context, "prefix", "") or "")
                if original is not None:
                    walk(getattr(original, "routes", []), sub_prefix)
                continue
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None) or set()
            if path:
                full = prefix + path if prefix else path
                for method in methods:
                    routes.add((method.upper(), norm(full)))

    walk(app.routes)
    missing = []
    for name, spec in REST_TOOLS.items():
        templates = [spec.path]
        if spec.branch is not None:
            templates.append(spec.branch[1])
        for template in templates:
            key = (spec.method, norm("/api/v1" + template))
            if key not in routes:
                missing.append((name, key))
    assert missing == []


# ------------------------------------------------------------ all-tool mapping


@pytest.mark.asyncio
async def test_every_expanded_tool_maps_arguments_to_rest():
    client, calls = make_client()
    try:
        for name, spec in REST_TOOLS.items():
            calls.clear()
            args = required_sample_args(name)
            validated = validate_arguments(name, args)
            built = tools.build_rest_request(spec, validated)
            result = await tools.call_tool_by_name(client, name, args)
            assert_envelope(result)
            assert result["ok"] is True, (name, result)
            assert result["status"] == "ok"
            assert result["data"] == {"ok": True}
            assert len(calls) == 1, name
            request = calls[0]
            assert request.method == spec.method
            assert request.url.path == "/api/v1" + built["path"]
            assert request.headers["authorization"] == "Bearer tok-expand"
            assert request.url.params.multi_items() == _expected_query(built["params"])
            if built["json_body"] is None:
                assert request.content == b""
            else:
                assert json.loads(request.content) == built["json_body"]
            if spec.idempotency == "required":
                assert request.headers["idempotency-key"] == args["idempotency_key"]
            else:
                assert "idempotency-key" not in request.headers
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_every_write_tool_requires_idempotency_key_before_any_http():
    client, calls = make_client()
    try:
        for name, spec in REST_TOOLS.items():
            if spec.idempotency != "required":
                continue
            calls.clear()
            args = required_sample_args(name)
            args.pop("idempotency_key", None)
            result = await tools.call_tool_by_name(client, name, args)
            assert result["ok"] is False
            assert result["status"] == "rejected"
            assert result["error"]["code"] == "invalid_input"
            assert result["error"]["details"]["fields"] == ["idempotency_key"]
            assert calls == [], name
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_extra_arguments_rejected_for_expanded_tools():
    client, calls = make_client()
    try:
        result = await tools.call_tool_by_name(
            client, "list_engines", {"extra": 1}
        )
        assert result["ok"] is False
        assert result["status"] == "rejected"
        assert result["error"]["details"]["fields"] == ["extra"]
        assert calls == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_nested_type_validation_rejects_bad_arguments():
    client, calls = make_client()
    try:
        bad_script = await tools.call_tool_by_name(
            client,
            "write_script",
            {
                "episode_id": "EP1",
                "expected_version": 1,
                "script": "not-an-object",
                "idempotency_key": "k1",
            },
        )
        assert bad_script["error"]["code"] == "invalid_input"
        bad_enum = await tools.call_tool_by_name(
            client,
            "write_script",
            {
                "episode_id": "EP1",
                "expected_version": 1,
                "script": {},
                "source": "made-up",
                "idempotency_key": "k1",
            },
        )
        assert bad_enum["error"]["code"] == "invalid_input"
        bad_min = await tools.call_tool_by_name(
            client,
            "write_script",
            {
                "episode_id": "EP1",
                "expected_version": -1,
                "script": {},
                "idempotency_key": "k1",
            },
        )
        assert bad_min["error"]["code"] == "invalid_input"
        assert calls == []
    finally:
        await client.aclose()


# --------------------------------------------------------------- script tools


@pytest.mark.asyncio
async def test_write_script_success_maps_body_and_idempotency_header():
    script = {"target_sentences": ["Hello"], "segments": []}
    routes = {
        ("PUT", "/api/v1/episodes/EP07/script"): {
            "episode_id": "EP07",
            "version": 2,
            "source": "manual",
            "script": script,
            "validation": {"valid": True, "problems": []},
        }
    }
    client, calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(
            client,
            "write_script",
            {
                "episode_id": "EP07",
                "expected_version": 1,
                "script": script,
                "idempotency_key": "write-key-1",
            },
        )
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["http_status"] == 200
    assert result["data"]["version"] == 2
    request = calls[0]
    assert request.method == "PUT"
    assert request.headers["idempotency-key"] == "write-key-1"
    assert request.headers["authorization"] == "Bearer tok-expand"
    assert json.loads(request.content) == {
        "expected_version": 1,
        "script": script,
        "source": "manual",
    }


@pytest.mark.asyncio
async def test_path_parameters_are_percent_encoded():
    client, calls = make_client()
    try:
        result = await tools.call_tool_by_name(
            client, "get_episode", {"episode_id": "EP 07/x"}
        )
    finally:
        await client.aclose()
    assert result["ok"] is True
    assert calls[0].url.raw_path == b"/api/v1/episodes/EP%2007%2Fx"


@pytest.mark.asyncio
async def test_get_script_and_validate_script_routes():
    client, calls = make_client()
    try:
        got = await tools.call_tool_by_name(client, "get_script", {"episode_id": "EP1"})
        validated = await tools.call_tool_by_name(
            client,
            "validate_script",
            {"episode_id": "EP1", "script": {"segments": []}},
        )
    finally:
        await client.aclose()
    assert got["ok"] is True
    assert validated["ok"] is True
    assert calls[0].method == "GET"
    assert calls[0].url.path == "/api/v1/episodes/EP1/script"
    assert calls[1].method == "POST"
    assert calls[1].url.path == "/api/v1/episodes/EP1/script:validate"
    assert "idempotency-key" not in calls[1].headers
    assert json.loads(calls[1].content) == {"script": {"segments": []}}


@pytest.mark.asyncio
async def test_generate_script_and_create_prompt_tasks_bodies():
    client, calls = make_client()
    try:
        generated = await tools.call_tool_by_name(
            client,
            "generate_script",
            {
                "episode_id": "EP1",
                "expected_version": 0,
                "target_sentences": ["S1", "S2"],
                "outline": "story",
                "idempotency_key": "gen-1",
            },
        )
        tasks = await tools.call_tool_by_name(
            client,
            "create_prompt_tasks",
            {"episode_id": "EP1", "idempotency_key": "tasks-1"},
        )
    finally:
        await client.aclose()
    assert generated["ok"] is True and tasks["ok"] is True
    assert calls[0].url.path == "/api/v1/episodes/EP1/script:generate"
    generate_body = json.loads(calls[0].content)
    assert generate_body == {
        "expected_version": 0,
        "target_sentences": ["S1", "S2"],
        "outline": "story",
    }
    assert calls[1].url.path == "/api/v1/episodes/EP1/prompt-tasks"
    assert json.loads(calls[1].content) == {"type": "video"}


# ------------------------------------------------------------- generation tools


@pytest.mark.asyncio
async def test_render_shot_202_accepted_and_retake_body():
    routes = {
        ("POST", "/api/v1/shots/S1/render"): (
            202,
            {"job_id": "job_1", "render_id": "r_1", "status": "queued"},
        ),
        ("POST", "/api/v1/shots/S1/retake"): (
            202,
            {"job_id": "job_2", "render_id": "r_2", "status": "queued"},
        ),
    }
    client, calls = make_client(routes)
    try:
        rendered = await tools.call_tool_by_name(
            client,
            "render_shot",
            {
                "shot_id": "S1",
                "prompt": "a scene",
                "priority": 5,
                "idempotency_key": "render-1",
            },
        )
        retaken = await tools.call_tool_by_name(
            client,
            "retake_shot",
            {
                "shot_id": "S1",
                "base_render_id": "r_1",
                "idempotency_key": "retake-1",
            },
        )
    finally:
        await client.aclose()
    assert rendered["ok"] is True
    assert rendered["status"] == "accepted"
    assert rendered["http_status"] == 202
    assert rendered["data"]["job_id"] == "job_1"
    body = json.loads(calls[0].content)
    assert body["prompt"] == "a scene"
    assert body["priority"] == 5
    assert body["engine"] == "mock"
    assert body["type"] == "video"
    assert retaken["status"] == "accepted"
    retake_body = json.loads(calls[1].content)
    assert retake_body["base_render_id"] == "r_1"
    assert "engine" not in retake_body
    assert calls[0].headers["idempotency-key"] == "render-1"
    assert calls[1].headers["idempotency-key"] == "retake-1"


@pytest.mark.asyncio
async def test_produce_render_requires_prompt_and_502_maps_to_error():
    routes = {
        ("POST", "/api/v1/renders"): (
            502,
            {
                "code": "provider_failed",
                "message": "provider failed",
                "details": {"provider": "fake"},
                "request_id": "req-502",
            },
        )
    }
    client, calls = make_client(routes)
    try:
        missing = await tools.call_tool_by_name(
            client, "produce_render", {"idempotency_key": "k1"}
        )
        failed = await tools.call_tool_by_name(
            client,
            "produce_render",
            {"prompt": "hello", "idempotency_key": "k2"},
        )
    finally:
        await client.aclose()
    assert missing["ok"] is False
    assert missing["status"] == "rejected"
    assert missing["error"]["details"]["fields"] == ["prompt"]
    assert failed["ok"] is False
    assert failed["status"] == "error"
    assert failed["error"]["code"] == "provider_failed"
    assert failed["error"]["details"]["provider"] == "fake"
    assert failed["error"]["details"]["request_id"] == "req-502"
    assert failed["http_status"] == 502
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_jobs_and_priority_and_cancel_body():
    client, calls = make_client()
    try:
        listed = await tools.call_tool_by_name(
            client, "list_jobs", {"status": "running"}
        )
        cancelled = await tools.call_tool_by_name(
            client,
            "cancel_job",
            {"job_id": "job_1", "expected_version": 3, "idempotency_key": "c1"},
        )
        patched = await tools.call_tool_by_name(
            client,
            "set_job_priority",
            {
                "job_id": "job_1",
                "priority": 10,
                "expected_version": 4,
                "idempotency_key": "p1",
            },
        )
    finally:
        await client.aclose()
    assert listed["ok"] and cancelled["ok"] and patched["ok"]
    assert calls[0].url.path == "/api/v1/jobs"
    assert calls[0].url.params.multi_items() == [("status", "running")]
    assert json.loads(calls[1].content) == {"expected_version": 3}
    assert calls[1].headers["idempotency-key"] == "c1"
    assert calls[2].method == "PATCH"
    assert json.loads(calls[2].content) == {"priority": 10, "expected_version": 4}


@pytest.mark.asyncio
async def test_model_routes_branch_and_patch_body():
    routes = {
        ("GET", "/api/v1/model-routes/script.generate"): {
            "task": "script.generate",
            "targets": [{"provider": "ollama", "model": "qwen4"}],
            "version": 2,
        },
        ("PATCH", "/api/v1/model-routes"): {"task": "script.generate", "version": 3},
    }
    client, calls = make_client(routes)
    try:
        listed = await tools.call_tool_by_name(client, "get_model_routes", {})
        single = await tools.call_tool_by_name(
            client, "get_model_routes", {"task": "script.generate"}
        )
        patched = await tools.call_tool_by_name(
            client,
            "patch_model_routes",
            {
                "task": "script.generate",
                "targets": [{"provider": "ollama", "model": "qwen4"}],
                "local_only": True,
                "expected_version": 2,
                "idempotency_key": "route-1",
            },
        )
    finally:
        await client.aclose()
    assert listed["ok"] and single["ok"] and patched["ok"]
    assert calls[0].url.path == "/api/v1/model-routes"
    assert calls[1].url.path == "/api/v1/model-routes/script.generate"
    assert calls[2].method == "PATCH"
    body = json.loads(calls[2].content)
    assert body == {
        "task": "script.generate",
        "targets": [{"provider": "ollama", "model": "qwen4"}],
        "local_only": True,
        "expected_version": 2,
    }
    assert calls[2].headers["idempotency-key"] == "route-1"


@pytest.mark.asyncio
async def test_model_routes_invalid_task_pattern_rejected_before_http():
    client, calls = make_client()
    try:
        result = await tools.call_tool_by_name(
            client, "get_model_routes", {"task": "Bad Task!"}
        )
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["error"]["details"]["fields"] == ["task"]
    assert calls == []


@pytest.mark.asyncio
async def test_engines_probe_free_provider_test_usage():
    client, calls = make_client()
    try:
        results = [
            await tools.call_tool_by_name(client, "list_engines", {}),
            await tools.call_tool_by_name(client, "probe_engine", {"engine_id": "mock"}),
            await tools.call_tool_by_name(client, "free_engine", {"engine_id": "mock"}),
            await tools.call_tool_by_name(
                client, "list_provider_models", {"provider_id": "ollama"}
            ),
            await tools.call_tool_by_name(
                client, "test_provider", {"provider_id": "ollama"}
            ),
            await tools.call_tool_by_name(
                client,
                "get_usage",
                {"provider": "ollama", "task": "review.vlm", "status": "ok"},
            ),
        ]
    finally:
        await client.aclose()
    assert all(r["ok"] for r in results)
    assert calls[0].method == "GET" and calls[0].url.path == "/api/v1/engines"
    assert calls[1].method == "POST"
    assert calls[1].url.path == "/api/v1/engines/mock/probe"
    assert "idempotency-key" not in calls[1].headers
    assert calls[2].url.path == "/api/v1/engines/mock/free"
    assert calls[3].url.path == "/api/v1/providers/ollama/models"
    assert calls[4].url.path == "/api/v1/providers/ollama/test"
    assert calls[5].url.path == "/api/v1/usage"
    assert calls[5].url.params.multi_items() == [
        ("provider", "ollama"),
        ("task", "review.vlm"),
        ("status", "ok"),
    ]


# ---------------------------------------------------------------- review tools


@pytest.mark.asyncio
async def test_submit_verdict_conflict_409_preserves_backend_error():
    routes = {
        ("POST", "/api/v1/reviews/rev_1/verdict"): (
            409,
            {
                "code": "stale_version",
                "message": "stale version",
                "details": {"current_version": 4},
                "request_id": "req-409",
            },
        )
    }
    client, calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(
            client,
            "submit_verdict",
            {
                "review_id": "rev_1",
                "expected_version": 3,
                "verdict": "pass",
                "reviewer": "agent:reviewer",
                "idempotency_key": "verdict-1",
            },
        )
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is False
    assert result["status"] == "conflict"
    assert result["http_status"] == 409
    assert result["error"]["code"] == "stale_version"
    assert result["error"]["details"]["current_version"] == 4
    assert result["error"]["details"]["request_id"] == "req-409"
    assert calls[0].headers["idempotency-key"] == "verdict-1"
    assert json.loads(calls[0].content) == {
        "expected_version": 3,
        "verdict": "pass",
        "reviewer": "agent:reviewer",
    }


@pytest.mark.asyncio
async def test_review_422_validation_fields_preserved():
    routes = {
        ("POST", "/api/v1/reviews/rev_1/verdict"): (
            422,
            {
                "code": "invalid_input",
                "message": "invalid input",
                "details": {"fields": [["body", "verdict"]]},
                "request_id": "req-422",
            },
        )
    }
    client, _calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(
            client,
            "submit_verdict",
            {
                "review_id": "rev_1",
                "expected_version": 1,
                "verdict": "pass",
                "reviewer": "r",
                "idempotency_key": "verdict-2",
            },
        )
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["http_status"] == 422
    assert result["error"]["code"] == "invalid_input"
    assert result["error"]["details"]["fields"] == [["body", "verdict"]]
    assert result["error"]["details"]["request_id"] == "req-422"


@pytest.mark.asyncio
async def test_review_404_maps_to_not_found():
    routes = {
        ("GET", "/api/v1/reviews/missing"): (
            404,
            {
                "code": "not_found",
                "message": "not found",
                "details": {"review_id": "missing"},
                "request_id": "req-404",
            },
        )
    }
    client, _calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(
            client, "get_review", {"review_id": "missing"}
        )
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "not_found"
    assert result["http_status"] == 404
    assert result["error"]["code"] == "not_found"
    assert result["error"]["details"]["review_id"] == "missing"


@pytest.mark.asyncio
async def test_vlm_review_and_list_reviews_filters():
    client, calls = make_client()
    try:
        vlm = await tools.call_tool_by_name(
            client,
            "vlm_review",
            {
                "render_id": "r_1",
                "checklist": ["character consistency"],
                "idempotency_key": "vlm-1",
            },
        )
        listed = await tools.call_tool_by_name(
            client,
            "list_reviews",
            {"subject_type": "render", "gate": "Q2", "status": "pending"},
        )
    finally:
        await client.aclose()
    assert vlm["ok"] and listed["ok"]
    assert calls[0].url.path == "/api/v1/renders/r_1/vlm-review"
    assert json.loads(calls[0].content) == {"checklist": ["character consistency"]}
    assert calls[1].url.path == "/api/v1/reviews/queue"
    assert calls[1].url.params.multi_items() == [
        ("subject_type", "render"),
        ("gate", "Q2"),
        ("status", "pending"),
    ]


# -------------------------------------------------------------- delivery tools


@pytest.mark.asyncio
async def test_cuts_and_tracks_expected_version_forwarding():
    client, calls = make_client()
    try:
        created = await tools.call_tool_by_name(
            client,
            "create_cut",
            {
                "episode_id": "EP1",
                "render_ids": ["r1", "r2"],
                "tracks": [{"type": "music", "asset_id": "a1", "version": 1}],
                "idempotency_key": "cut-1",
            },
        )
        patched = await tools.call_tool_by_name(
            client,
            "patch_cut",
            {
                "cut_id": "cut_1",
                "expected_version": 2,
                "note": "trim",
                "idempotency_key": "cut-2",
            },
        )
        approved = await tools.call_tool_by_name(
            client,
            "approve_cut",
            {
                "cut_id": "cut_1",
                "expected_version": 3,
                "note": "ok",
                "idempotency_key": "cut-3",
            },
        )
        tracks = await tools.call_tool_by_name(
            client,
            "patch_tracks",
            {
                "episode_id": "EP1",
                "expected_version": 4,
                "tracks": [{"type": "music", "asset_id": "a2", "version": 2}],
                "idempotency_key": "tracks-1",
            },
        )
    finally:
        await client.aclose()
    assert all(r["ok"] for r in [created, patched, approved, tracks])
    assert calls[0].url.path == "/api/v1/episodes/EP1/cuts"
    assert calls[1].method == "PATCH"
    assert calls[1].url.path == "/api/v1/cuts/cut_1"
    assert calls[2].url.path == "/api/v1/cuts/cut_1/approve"
    assert calls[3].method == "PATCH"
    assert calls[3].url.path == "/api/v1/episodes/EP1/tracks"
    assert json.loads(calls[1].content) == {"expected_version": 2, "note": "trim"}
    assert json.loads(calls[2].content) == {"expected_version": 3, "note": "ok"}
    assert json.loads(calls[3].content) == {
        "expected_version": 4,
        "tracks": [{"type": "music", "asset_id": "a2", "version": 2}],
    }
    assert calls[0].headers["idempotency-key"] == "cut-1"


@pytest.mark.asyncio
async def test_list_cuts_empty_dict_and_impact_body():
    routes = {
        ("GET", "/api/v1/episodes/EP1/cuts"): {
            "episode_id": "EP1",
            "series_id": "S",
            "count": 0,
            "cuts": [],
            "latest_cut_id": None,
            "latest_frozen_id": None,
        }
    }
    client, calls = make_client(routes)
    try:
        cuts = await tools.call_tool_by_name(
            client, "list_cuts", {"episode_id": "EP1"}
        )
        impact = await tools.call_tool_by_name(
            client,
            "impact_cut",
            {
                "cut_id": "cut_1",
                "change_type": "render",
                "render_id": "r_9",
            },
        )
    finally:
        await client.aclose()
    assert cuts["ok"] is True
    assert cuts["status"] == "empty"
    assert cuts["data"]["count"] == 0
    assert impact["ok"] is True
    assert json.loads(calls[1].content) == {
        "change_type": "render",
        "render_id": "r_9",
    }
    assert "idempotency-key" not in calls[1].headers


@pytest.mark.asyncio
async def test_assemble_subtitles_dialogue_deliver_export_artifacts():
    routes = {
        ("GET", "/api/v1/episodes/EP1/resolve-export"): {
            "episode_id": "EP1",
            "format": "fcpxml",
        },
        ("GET", "/api/v1/episodes/EP1/artifacts"): {
            "episode_id": "EP1",
            "count": 1,
            "artifacts": [{"id": "art_1", "kind": "subtitle"}],
        },
    }
    client, calls = make_client(routes)
    try:
        assembled = await tools.call_tool_by_name(
            client,
            "assemble_episode",
            {"episode_id": "EP1", "execute": True, "idempotency_key": "asm-1"},
        )
        subtitles = await tools.call_tool_by_name(
            client,
            "subtitles_episode",
            {
                "episode_id": "EP1",
                "cut_id": "cut_1",
                "language": "zh",
                "idempotency_key": "sub-1",
            },
        )
        dialogue = await tools.call_tool_by_name(
            client,
            "dialogue_check",
            {"episode_id": "EP1", "cut_id": "cut_1", "idempotency_key": "dlg-1"},
        )
        delivered = await tools.call_tool_by_name(
            client,
            "deliver_episode",
            {"episode_id": "EP1", "cut_id": "cut_1", "note": "ok", "idempotency_key": "del-1"},
        )
        exported = await tools.call_tool_by_name(
            client,
            "resolve_export",
            {"episode_id": "EP1", "format": "edl", "force": True},
        )
        artifacts = await tools.call_tool_by_name(
            client,
            "list_artifacts",
            {"episode_id": "EP1", "kind": "subtitle"},
        )
        artifact = await tools.call_tool_by_name(
            client,
            "get_artifact",
            {"episode_id": "EP1", "artifact_id": "art_1"},
        )
        report = await tools.call_tool_by_name(
            client, "get_audit_report", {"episode_id": "EP1"}
        )
    finally:
        await client.aclose()
    assert all(
        r["ok"] for r in [assembled, subtitles, dialogue, delivered, exported, artifacts, artifact, report]
    )
    assert json.loads(calls[0].content) == {"execute": True, "priority": 0}
    sub_body = json.loads(calls[1].content)
    assert sub_body["cut_id"] == "cut_1"
    assert sub_body["language"] == "zh"
    assert sub_body["orientation"] == "landscape"
    assert sub_body["retime"] is True
    assert calls[2].url.path == "/api/v1/episodes/EP1/dialogue-check"
    assert calls[3].url.path == "/api/v1/episodes/EP1/deliver"
    assert calls[4].url.path == "/api/v1/episodes/EP1/resolve-export"
    assert calls[4].url.params.multi_items() == [
        ("format", "edl"),
        ("force", "true"),
    ]
    assert calls[5].url.params.multi_items() == [("kind", "subtitle")]
    assert artifacts["data"]["count"] == 1
    assert calls[6].url.path == "/api/v1/episodes/EP1/artifacts/art_1"
    assert calls[7].url.path == "/api/v1/episodes/EP1/audit-report"


# ------------------------------------------------------------------ audio tools


@pytest.mark.asyncio
async def test_list_voices_empty_is_explicit_empty_status():
    routes = {("GET", "/api/v1/voices"): []}
    client, calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(client, "list_voices", {})
    finally:
        await client.aclose()
    assert_envelope(result)
    assert result["ok"] is True
    assert result["status"] == "empty"
    assert result["data"] == {"items": [], "count": 0}
    assert calls[0].url.path == "/api/v1/voices"


@pytest.mark.asyncio
async def test_list_series_wraps_lists_and_encodes_filters():
    routes = {
        ("GET", "/api/v1/series"): [{"id": "ollie", "version": 1}],
    }
    client, calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(client, "list_series", {})
        voices = await tools.call_tool_by_name(
            client,
            "list_audio_tracks",
            {"type": "music", "episode": "EP1", "license_status": "unverified"},
        )
    finally:
        await client.aclose()
    assert result["status"] == "ok"
    assert result["data"] == {"items": [{"id": "ollie", "version": 1}], "count": 1}
    assert calls[1].url.path == "/api/v1/audio/tracks"
    assert calls[1].url.params.multi_items() == [
        ("type", "music"),
        ("episode", "EP1"),
        ("license_status", "unverified"),
    ]
    assert voices["ok"] is True


@pytest.mark.asyncio
async def test_voice_create_design_clone_revoke_bodies_and_202():
    routes = {
        ("POST", "/api/v1/voices/voice_1/clone"): (
            202,
            {"status": "pending_approval", "approval_id": "apr_1"},
        )
    }
    client, calls = make_client(routes)
    try:
        created = await tools.call_tool_by_name(
            client,
            "create_voice",
            {
                "name": "Ollie",
                "language": "en",
                "consent_hash": "hash-12345678",
                "consent_scope": ["clone", "tts"],
                "expires_at": "2030-01-01",
                "idempotency_key": "v-1",
            },
        )
        designed = await tools.call_tool_by_name(
            client,
            "design_voice",
            {
                "name": "Nova",
                "description": "warm narrator",
                "idempotency_key": "v-2",
            },
        )
        cloned = await tools.call_tool_by_name(
            client,
            "clone_voice",
            {
                "voice_id": "voice_1",
                "ref_text": "reference transcript words",
                "idempotency_key": "v-3",
            },
        )
        revoked = await tools.call_tool_by_name(
            client,
            "revoke_voice",
            {"voice_id": "voice_1", "reason": "consent withdrawn", "idempotency_key": "v-4"},
        )
    finally:
        await client.aclose()
    assert created["ok"] and designed["ok"] and revoked["ok"]
    assert cloned["ok"] is True
    assert cloned["status"] == "accepted"
    assert cloned["http_status"] == 202
    assert calls[0].url.path == "/api/v1/voices"
    assert json.loads(calls[0].content)["name"] == "Ollie"
    assert calls[1].url.path == "/api/v1/voices:design"
    assert json.loads(calls[2].content) == {"ref_text": "reference transcript words"}
    assert calls[3].url.path == "/api/v1/voices/voice_1/revoke"
    assert json.loads(calls[3].content) == {"reason": "consent withdrawn"}


@pytest.mark.asyncio
async def test_music_sfx_select_tracks_and_delivery_gate_query():
    routes = {
        ("GET", "/api/v1/audio/delivery-gate"): (
            409,
            {
                "code": "delivery_blocked",
                "message": "delivery blocked",
                "details": {"reasons": ["license unverified"]},
                "request_id": "req-gate",
            },
        )
    }
    client, calls = make_client(routes)
    try:
        music = await tools.call_tool_by_name(
            client,
            "generate_music",
            {"prompt": "upbeat", "episode_id": "EP1", "idempotency_key": "m-1"},
        )
        sfx = await tools.call_tool_by_name(
            client,
            "generate_sfx",
            {"prompt": "whoosh", "duration_sec": 1.5, "idempotency_key": "s-1"},
        )
        selected = await tools.call_tool_by_name(
            client,
            "select_music",
            {"episode_id": "EP1", "asset_id": "asset_1", "idempotency_key": "sel-1"},
        )
        generation = await tools.call_tool_by_name(
            client, "get_audio_generation", {"generation_id": "musicgen_1"}
        )
        gate = await tools.call_tool_by_name(
            client,
            "get_audio_delivery_gate",
            {"episode_id": "EP1", "asset_id": ["a1", "a2"]},
        )
    finally:
        await client.aclose()
    assert music["ok"] and sfx["ok"] and selected["ok"] and generation["ok"]
    assert gate["ok"] is False
    assert gate["status"] == "conflict"
    assert gate["http_status"] == 409
    assert gate["error"]["code"] == "delivery_blocked"
    assert gate["error"]["details"]["reasons"] == ["license unverified"]
    music_body = json.loads(calls[0].content)
    assert music_body["prompt"] == "upbeat"
    assert music_body["duration_sec"] == 12.25
    assert music_body["instrumental"] is True
    assert music_body["episode_id"] == "EP1"
    sfx_body = json.loads(calls[1].content)
    assert sfx_body["duration_sec"] == 1.5
    assert calls[2].url.path == "/api/v1/episodes/EP1/music:select"
    assert json.loads(calls[2].content) == {
        "asset_id": "asset_1",
        "track_type": "music",
    }
    assert calls[3].url.path == "/api/v1/audio/generations/musicgen_1"
    gate_url = calls[4].url
    assert gate_url.path == "/api/v1/audio/delivery-gate"
    assert gate_url.params.multi_items() == [
        ("episode_id", "EP1"),
        ("asset_id", "a1"),
        ("asset_id", "a2"),
        ("informative", "false"),
    ]


@pytest.mark.asyncio
async def test_dubbing_jobs_and_audio_policy():
    client, calls = make_client()
    try:
        started = await tools.call_tool_by_name(
            client,
            "dubbing_start",
            {
                "episode_id": "EP1",
                "script_version": 2,
                "target_language": "zh",
                "voice_map": {"ollie": "voice_1"},
                "idempotency_key": "dub-1",
            },
        )
        fetched = await tools.call_tool_by_name(
            client, "get_dubbing_job", {"job_id": "dub_1"}
        )
        cancelled = await tools.call_tool_by_name(
            client,
            "cancel_dubbing_job",
            {"job_id": "dub_1", "expected_version": 2, "idempotency_key": "dub-2"},
        )
        policy = await tools.call_tool_by_name(
            client,
            "set_audio_policy",
            {
                "series_id": "ollie",
                "expected_version": 5,
                "audio_policy": "external_dub",
                "idempotency_key": "pol-1",
            },
        )
    finally:
        await client.aclose()
    assert all(r["ok"] for r in [started, fetched, cancelled, policy])
    assert calls[0].url.path == "/api/v1/dubbing/jobs"
    body = json.loads(calls[0].content)
    assert body["episode_id"] == "EP1"
    assert body["script_version"] == 2
    assert body["voice_map"] == {"ollie": "voice_1"}
    assert body["lip_sync"] is False
    assert calls[1].url.path == "/api/v1/dubbing/jobs/dub_1"
    assert json.loads(calls[2].content) == {"expected_version": 2}
    assert calls[3].method == "PUT"
    assert calls[3].url.path == "/api/v1/series/ollie/audio-policy"
    assert json.loads(calls[3].content) == {
        "expected_version": 5,
        "audio_policy": "external_dub",
    }


# --------------------------------------------------------------- training tools


@pytest.mark.asyncio
async def test_training_dataset_snapshot_job_skill_and_export():
    client, calls = make_client()
    try:
        dataset = await tools.call_tool_by_name(
            client,
            "create_dataset",
            {"name": "Ollie style", "kind": "style", "idempotency_key": "ds-1"},
        )
        item = await tools.call_tool_by_name(
            client,
            "add_dataset_item",
            {
                "dataset_id": "ds_1",
                "source_type": "render",
                "source_id": "r_1",
                "split": "train",
                "idempotency_key": "ds-2",
            },
        )
        snapshot = await tools.call_tool_by_name(
            client,
            "create_dataset_snapshot",
            {"dataset_id": "ds_1", "expected_version": 1, "idempotency_key": "ds-3"},
        )
        manifest = await tools.call_tool_by_name(
            client, "get_dataset_manifest", {"dataset_id": "ds_1"}
        )
        job = await tools.call_tool_by_name(
            client,
            "start_training",
            {
                "dataset_id": "ds_1",
                "base_model": "qwen-image-2.1",
                "idempotency_key": "tr-1",
            },
        )
        cancelled = await tools.call_tool_by_name(
            client,
            "cancel_training_job",
            {"job_id": "tr_1", "expected_version": 1, "idempotency_key": "tr-2"},
        )
        evaluated = await tools.call_tool_by_name(
            client,
            "evaluate_training_job",
            {
                "job_id": "tr_1",
                "eval_set": [f"prompt {i}" for i in range(10)],
                "idempotency_key": "tr-3",
            },
        )
        skill = await tools.call_tool_by_name(
            client,
            "create_skill",
            {
                "name": "ollie-lora",
                "semver": "1.2.3",
                "trigger_word": "3dsrx",
                "idempotency_key": "sk-1",
            },
        )
        promoted = await tools.call_tool_by_name(
            client,
            "promote_skill",
            {
                "skill_id": "skill_1",
                "expected_version": 2,
                "approval_request_id": "apr_1",
                "idempotency_key": "sk-2",
            },
        )
        baked = await tools.call_tool_by_name(
            client,
            "bake_skill",
            {
                "skill_id": "skill_1",
                "expected_version": 3,
                "quant": "int8",
                "idempotency_key": "sk-3",
            },
        )
        exported = await tools.call_tool_by_name(
            client,
            "export_skill",
            {"skill_id": "skill_1", "approval_request_id": "apr_1"},
        )
        listed = await tools.call_tool_by_name(
            client,
            "list_training_jobs",
            {"status": "running", "limit": 10},
        )
    finally:
        await client.aclose()
    assert all(
        r["ok"]
        for r in [
            dataset,
            item,
            snapshot,
            manifest,
            job,
            cancelled,
            evaluated,
            skill,
            promoted,
            baked,
            exported,
            listed,
        ]
    )
    assert calls[0].url.path == "/api/v1/training/datasets"
    assert json.loads(calls[0].content) == {
        "name": "Ollie style",
        "kind": "style",
        "description": "",
    }
    assert calls[1].url.path == "/api/v1/training/datasets/ds_1/items"
    assert json.loads(calls[1].content)["negative"] is False
    assert calls[2].url.path == "/api/v1/training/datasets/ds_1/snapshot"
    assert json.loads(calls[2].content) == {"expected_version": 1}
    assert calls[3].url.path == "/api/v1/training/datasets/ds_1/manifest"
    start_body = json.loads(calls[4].content)
    assert start_body["dataset_id"] == "ds_1"
    assert start_body["base_model"] == "qwen-image-2.1"
    assert start_body["trainer_adapter"] == "fake-trainer"
    assert start_body["priority"] == 0
    assert calls[5].url.path == "/api/v1/training/jobs/tr_1/cancel"
    assert calls[6].url.path == "/api/v1/training/jobs/tr_1/eval"
    assert len(json.loads(calls[6].content)["eval_set"]) == 10
    assert calls[7].url.path == "/api/v1/training/skills"
    skill_body = json.loads(calls[7].content)
    assert skill_body["semver"] == "1.2.3"
    assert skill_body["trigger_word"] == "3dsrx"
    assert skill_body["kind"] == "lora"
    assert skill_body["recommended_strength"] == 0.8
    assert skill_body["status"] == "draft"
    assert json.loads(calls[8].content) == {
        "expected_version": 2,
        "approval_request_id": "apr_1",
    }
    assert calls[9].url.path == "/api/v1/training/skills/skill_1/bake"
    assert json.loads(calls[9].content) == {"expected_version": 3, "quant": "int8"}
    assert calls[10].url.path == "/api/v1/training/skills/skill_1/export"
    assert calls[10].url.params.multi_items() == [("approval_request_id", "apr_1")]
    assert calls[11].url.path == "/api/v1/training/jobs"
    assert calls[11].url.params.multi_items() == [
        ("status", "running"),
        ("limit", "10"),
    ]


@pytest.mark.asyncio
async def test_create_skill_invalid_semver_rejected_before_http():
    client, calls = make_client()
    try:
        result = await tools.call_tool_by_name(
            client,
            "create_skill",
            {
                "name": "bad",
                "semver": "not-a-semver",
                "trigger_word": "ok!",
                "idempotency_key": "sk-bad",
            },
        )
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert "semver" in result["error"]["details"]["fields"]
    assert calls == []


# ------------------------------------------------------------------ approvals


@pytest.mark.asyncio
async def test_approvals_list_create_approve_reject_and_403():
    routes = {
        ("GET", "/api/v1/approvals"): [
            {"id": "apr_1", "type": "voice_clone", "status": "pending"}
        ],
        ("POST", "/api/v1/approvals"): (201, {"id": "apr_2", "status": "pending"}),
        ("POST", "/api/v1/approvals/apr_1/approve"): (
            403,
            {"code": "forbidden", "message": "forbidden", "details": {}},
        ),
    }
    client, calls = make_client(routes)
    try:
        listed = await tools.call_tool_by_name(
            client, "list_approvals", {"status": "pending"}
        )
        created = await tools.call_tool_by_name(
            client,
            "create_approval",
            {
                "type": "voice_clone",
                "target": "voice_1",
                "payload": {"note": "clone"},
                "idempotency_key": "apr-1",
            },
        )
        denied = await tools.call_tool_by_name(
            client,
            "approve_approval",
            {"approval_id": "apr_1", "reason": "ok", "idempotency_key": "apr-2"},
        )
        pending = await tools.call_tool_by_name(
            client, "get_approval", {"approval_id": "apr_1"}
        )
        rejected = await tools.call_tool_by_name(
            client,
            "reject_approval",
            {"approval_id": "apr_1", "reason": "no", "idempotency_key": "apr-3"},
        )
    finally:
        await client.aclose()
    assert listed["ok"] and created["ok"] and pending["ok"] and rejected["ok"]
    assert created["status"] == "created"
    assert created["http_status"] == 201
    assert denied["ok"] is False
    assert denied["status"] == "forbidden"
    assert denied["http_status"] == 403
    assert denied["error"]["code"] == "forbidden"
    assert calls[0].url.params.multi_items() == [("status", "pending")]
    assert calls[1].url.path == "/api/v1/approvals"
    assert json.loads(calls[1].content) == {
        "type": "voice_clone",
        "target": "voice_1",
        "payload": {"note": "clone"},
    }
    assert json.loads(calls[2].content) == {"reason": "ok"}


# ------------------------------------------------------- error shapes & token


@pytest.mark.asyncio
async def test_legacy_error_shapes_are_parsed_and_classified():
    cases = [
        (
            ("POST", "/api/v1/reviews/rev_1/verdict"),
            (422, {"status": "rejected", "problems": ["bad timeline"]}),
            "submit_verdict",
            {
                "review_id": "rev_1",
                "expected_version": 1,
                "verdict": "pass",
                "reviewer": "r",
                "idempotency_key": "k-422",
            },
            "rejected",
            "validation_failed",
        ),
        (
            ("POST", "/api/v1/cuts/cut_1/approve"),
            (409, {"error": "already_decided"}),
            "approve_cut",
            {
                "cut_id": "cut_1",
                "expected_version": 1,
                "idempotency_key": "k-409",
            },
            "conflict",
            "already_decided",
        ),
        (
            ("GET", "/api/v1/episodes/missing"),
            (404, {"detail": "Not Found"}),
            "get_episode",
            {"episode_id": "missing"},
            "not_found",
            "not_found",
        ),
    ]
    for route_key, response, tool_name, args, expected_status, expected_code in cases:
        client, _calls = make_client({route_key: response})
        try:
            result = await tools.call_tool_by_name(client, tool_name, args)
        finally:
            await client.aclose()
        assert result["ok"] is False
        assert result["status"] == expected_status, (tool_name, result)
        assert result["error"]["code"] == expected_code, (tool_name, result)
    # 422 legacy payload keeps problems/backend_status details.
    client, _calls = make_client(
        {
            ("POST", "/api/v1/reviews/rev_1/verdict"): (
                422,
                {"status": "rejected", "problems": ["bad timeline"]},
            )
        }
    )
    try:
        result = await tools.call_tool_by_name(
            client,
            "submit_verdict",
            {
                "review_id": "rev_1",
                "expected_version": 1,
                "verdict": "pass",
                "reviewer": "r",
                "idempotency_key": "k-422",
            },
        )
    finally:
        await client.aclose()
    assert result["error"]["details"]["problems"] == ["bad timeline"]
    assert result["error"]["details"]["backend_status"] == "rejected"


@pytest.mark.asyncio
async def test_token_never_leaks_from_expanded_tool_output_or_errors():
    secret = "tok-super-secret-xyz"
    routes = {
        ("GET", "/api/v1/providers"): [
            {
                "id": "p1",
                "api_key": secret,
                "note": f"token is {secret}",
                "headers": {"Authorization": f"Bearer {secret}"},
            }
        ],
        ("POST", "/api/v1/reviews/rev_1/verdict"): (
            409,
            {
                "code": "stale_version",
                "message": f"bad token {secret}",
                "details": {
                    "note": f"Bearer {secret}",
                    "leaked": secret,
                },
                "request_id": "req-tok",
            },
        ),
    }
    client, calls = make_client(routes, token=secret)
    try:
        listed = await tools.call_tool_by_name(client, "list_providers", {})
        conflict = await tools.call_tool_by_name(
            client,
            "submit_verdict",
            {
                "review_id": "rev_1",
                "expected_version": 1,
                "verdict": "pass",
                "reviewer": secret,
                "idempotency_key": "k-tok",
            },
        )
    finally:
        await client.aclose()
    assert calls[0].headers["authorization"] == f"Bearer {secret}"
    dumped_listed = json.dumps(listed)
    dumped_conflict = json.dumps(conflict)
    assert secret not in dumped_listed
    assert secret not in dumped_conflict
    assert "api_key" not in listed["data"]["items"][0]
    assert listed["data"]["items"][0]["note"] == "token is [REDACTED]"
    assert conflict["error"]["message"] == "bad token [REDACTED]"
    assert conflict["error"]["details"]["note"] == "Bearer [REDACTED]"
    assert conflict["error"]["details"]["leaked"] == "[REDACTED]"
    assert secret not in repr(client)
    assert secret not in str(client)


@pytest.mark.asyncio
async def test_body_size_limit_rejects_oversized_write_before_http():
    client, calls = make_client()
    try:
        huge = {"target_sentences": [], "segments": [{"blob": "x" * 300000}]}
        result = await tools.call_tool_by_name(
            client,
            "write_script",
            {
                "episode_id": "EP1",
                "expected_version": 1,
                "script": huge,
                "idempotency_key": "big-1",
            },
        )
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["error"]["code"] == "invalid_input"
    assert result["error"]["details"]["max_bytes"] == tools.MAX_REST_BODY_BYTES
    assert calls == []


@pytest.mark.asyncio
async def test_partial_status_still_reported_by_studio_status():
    routes = {
        ("GET", "/api/v1/health"): {"status": "ok"},
        ("GET", "/api/v1/system/host"): {"system": "Windows"},
        ("GET", "/api/v1/providers"): [
            {"id": "ollama", "kind": "ollama", "available": True}
        ],
        ("GET", "/api/v1/providers/ollama/models"): (503, {"code": "models_down"}),
        ("GET", "/api/v1/jobs"): [],
        ("GET", "/api/v1/usage"): {"calls": 0},
    }
    client, _calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(client, "studio_status", {})
    finally:
        await client.aclose()
    assert result["ok"] is False
    assert result["status"] == "partial"
    assert result["data"]["models"]["ok"] is False


@pytest.mark.asyncio
async def test_heartbeat_lease_token_still_forwarded():
    routes = {
        ("POST", "/api/v1/prompt-tasks/pt_1/heartbeat"): {
            "lease_token": "lease_2",
            "expires_at": 1700000100.0,
        }
    }
    client, calls = make_client(routes)
    try:
        result = await tools.call_tool_by_name(
            client,
            "heartbeat_prompt_task",
            {
                "task_id": "pt_1",
                "lease_token": "lease_1",
                "idempotency_key": "hb-1",
            },
        )
    finally:
        await client.aclose()
    assert result["ok"] is True
    assert json.loads(calls[0].content) == {"lease_token": "lease_1"}
    assert calls[0].headers["idempotency-key"] == "hb-1"


# --------------------------------------------------------------- server / SDK

requires_sdk = pytest.mark.skipif(
    not server_mod.sdk_available(),
    reason="official mcp SDK is not installed (fallback server still tested)",
)
requires_sdk_v2 = pytest.mark.skipif(
    server_mod.sdk_flavor() != "mcpserver",
    reason="direct call_tool context injection tests target mcp 2.x MCPServer",
)


class FakeContext:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        if headers is not None:
            self.headers = headers


@requires_sdk
@pytest.mark.asyncio
async def test_sdk_registers_every_tool_with_strict_matching_schema():
    client, _calls = make_client()
    srv = server_mod.create_server(client)
    assert not isinstance(srv, FallbackMCPServer)
    registered = await srv.list_tools()
    assert [getattr(tool, "name", None) for tool in registered] == list(TOOL_NAMES)
    for tool in registered:
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
        assert isinstance(schema, dict)
        assert schema.get("additionalProperties") is False
        static = TOOL_SCHEMAS[tool.name]
        assert set(schema.get("properties", {})) == set(static["properties"]), tool.name
        assert set(schema.get("required") or []) == set(static["required"]), tool.name
        assert tool.description


@requires_sdk_v2
@pytest.mark.asyncio
async def test_sdk_direct_call_forwards_bearer_and_enforces_schema_on_expanded_tool():
    routes = {
        ("GET", "/api/v1/engines"): [{"id": "mock", "available": True}],
        ("POST", "/api/v1/shots/S1/render"): (202, {"job_id": "job_1"}),
    }
    client, calls = make_client(routes, token="base-token")
    srv = server_mod.create_server(client)
    listed = await srv.call_tool(
        "list_engines", {}, context=FakeContext({"authorization": "Bearer header-token"})
    )
    payload = json.loads(listed.content[0].text)
    assert payload["ok"] is True
    assert payload["data"]["items"] == [{"id": "mock", "available": True}]
    assert calls[0].headers["authorization"] == "Bearer header-token"
    assert "header-token" not in listed.content[0].text
    assert "base-token" not in listed.content[0].text

    extra = await srv.call_tool(
        "render_shot", {"shot_id": "S1", "bogus": 1, "idempotency_key": "k1"}
    )
    assert extra.is_error is True
    extra_payload = json.loads(extra.content[0].text)
    assert extra_payload["error"]["code"] == "invalid_input"
    assert extra_payload["error"]["details"]["fields"] == ["bogus"]

    with pytest.raises(Exception):
        await srv.call_tool("render_shot", {"shot_id": "S1"})

    rendered = await srv.call_tool(
        "render_shot",
        {
            "shot_id": "S1",
            "prompt": "scene",
            "idempotency_key": "k-render",
        },
    )
    rendered_payload = json.loads(rendered.content[0].text)
    assert rendered_payload["ok"] is True
    assert rendered_payload["status"] == "accepted"
    assert calls[-1].headers["idempotency-key"] == "k-render"


@requires_sdk_v2
@pytest.mark.asyncio
async def test_sdk_direct_call_get_model_routes_branch_and_validation():
    routes = {
        ("GET", "/api/v1/model-routes/script.generate"): {"task": "script.generate"}
    }
    client, calls = make_client(routes)
    srv = server_mod.create_server(client)
    result = await srv.call_tool(
        "get_model_routes", {"task": "script.generate"}, context=FakeContext()
    )
    payload = json.loads(result.content[0].text)
    assert payload["ok"] is True
    assert calls[0].url.path == "/api/v1/model-routes/script.generate"
    with pytest.raises(Exception):
        await srv.call_tool("get_model_routes", {"task": "Bad Task!"}, context=FakeContext())


@pytest.mark.asyncio
async def test_fallback_server_lists_all_tools_and_calls_expanded_tool():
    routes = {("GET", "/api/v1/engines"): [{"id": "mock"}]}
    client, calls = make_client(routes)
    fb = FallbackMCPServer(client)
    listed = await fb.list_tools()
    assert [t["name"] for t in listed] == list(TOOL_NAMES)
    assert {t["name"]: t["inputSchema"] for t in listed} == TOOL_SCHEMAS
    called = await fb.call_tool("list_engines", {})
    assert called["isError"] is False
    payload = json.loads(called["content"][0]["text"])
    assert payload["ok"] is True
    assert payload["data"]["items"] == [{"id": "mock"}]
    assert calls[0].headers["authorization"] == "Bearer tok-expand"
    await client.aclose()


# --------------------------------------------------- in-process integration e2e


@pytest.mark.asyncio
async def test_expanded_tools_e2e_against_inprocess_fastapi_app(tmp_path):
    """Drive real REST routers through MCP tools over an in-process ASGI app."""
    async with async_env(tmp_path) as env:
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
            json={"title": "Ep1", "target_sentences": ["Hello, Ollie!"]},
        )
        assert episode.status_code == 201, episode.text
        episode_doc = episode.json()
        episode_id = episode_doc["id"]
        shot_ids = [shot["id"] for shot in episode_doc["shots"]]
        script = storyboard_payload(shot_ids)

        def client_for(role: str) -> StudioApiClient:
            return StudioApiClient(
                http_client=env.http,
                base_url="http://tela.test/api/v1",
                token=env.tokens[role],
            )

        writer = client_for("writer")
        voice = client_for("voice")
        trainer = client_for("trainer")

        listed = await tools.call_tool_by_name(writer, "list_series", {})
        assert listed["ok"] is True
        assert listed["status"] == "ok"
        assert listed["data"]["count"] == 1
        assert listed["data"]["items"][0]["id"] == "s1"

        episodes = await tools.call_tool_by_name(
            writer, "list_episodes", {"series_id": "s1"}
        )
        assert episodes["ok"] is True and episodes["data"]["count"] == 1
        got_episode = await tools.call_tool_by_name(
            writer, "get_episode", {"episode_id": episode_id}
        )
        assert got_episode["ok"] is True
        assert got_episode["data"]["id"] == episode_id

        validated = await tools.call_tool_by_name(
            writer,
            "validate_script",
            {"episode_id": episode_id, "script": script},
        )
        assert validated["ok"] is True
        assert validated["data"]["valid"] is True

        written = await tools.call_tool_by_name(
            writer,
            "write_script",
            {
                "episode_id": episode_id,
                "expected_version": 0,
                "script": script,
                "idempotency_key": "e2e-write-1",
            },
        )
        assert written["ok"] is True, written
        assert written["data"]["version"] == 1

        stale = await tools.call_tool_by_name(
            writer,
            "write_script",
            {
                "episode_id": episode_id,
                "expected_version": 0,
                "script": script,
                "idempotency_key": "e2e-write-2",
            },
        )
        assert stale["ok"] is False
        assert stale["status"] == "conflict"
        assert stale["http_status"] == 409
        assert stale["error"]["code"] == "stale_version"

        current_script = await tools.call_tool_by_name(
            writer, "get_script", {"episode_id": episode_id}
        )
        assert current_script["ok"] is True
        assert current_script["data"]["version"] == 1

        tasks = await tools.call_tool_by_name(
            writer,
            "create_prompt_tasks",
            {"episode_id": episode_id, "idempotency_key": "e2e-tasks-1"},
        )
        assert tasks["ok"] is True, tasks
        assert tasks["data"]["count"] >= 1

        engines = await tools.call_tool_by_name(writer, "list_engines", {})
        assert engines["ok"] is True
        jobs = await tools.call_tool_by_name(writer, "list_jobs", {})
        assert jobs["ok"] is True
        usage = await tools.call_tool_by_name(writer, "get_usage", {})
        assert usage["ok"] is True

        empty_voices = await tools.call_tool_by_name(writer, "list_voices", {})
        assert empty_voices["ok"] is True
        assert empty_voices["status"] == "empty"
        created_voice = await tools.call_tool_by_name(
            voice,
            "create_voice",
            {"name": "Ollie", "language": "en", "idempotency_key": "e2e-voice-1"},
        )
        assert created_voice["ok"] is True, created_voice
        assert created_voice["status"] == "created"
        listed_voices = await tools.call_tool_by_name(writer, "list_voices", {})
        assert listed_voices["ok"] is True and listed_voices["data"]["count"] == 1

        policy = await tools.call_tool_by_name(
            writer,
            "set_audio_policy",
            {
                "series_id": "s1",
                "expected_version": 1,
                "audio_policy": "native_music_off",
                "idempotency_key": "e2e-policy-1",
            },
        )
        assert policy["ok"] is True, policy
        assert policy["data"]["audio_policy"] == "native_music_off"

        cuts = await tools.call_tool_by_name(
            writer, "list_cuts", {"episode_id": episode_id}
        )
        assert cuts["ok"] is True
        assert cuts["status"] == "empty"

        reviews = await tools.call_tool_by_name(writer, "list_reviews", {})
        assert reviews["ok"] is True

        dataset = await tools.call_tool_by_name(
            trainer,
            "create_dataset",
            {"name": "Ollie style", "kind": "style", "idempotency_key": "e2e-ds-1"},
        )
        assert dataset["ok"] is True, dataset
        assert dataset["status"] == "created"
        datasets = await tools.call_tool_by_name(trainer, "list_datasets", {})
        assert datasets["ok"] is True and datasets["data"]["count"] == 1

        approval = await tools.call_tool_by_name(
            writer,
            "create_approval",
            {
                "type": "voice_clone",
                "target": created_voice["data"]["id"],
                "payload": {"note": "e2e"},
                "idempotency_key": "e2e-approval-1",
            },
        )
        assert approval["ok"] is True, approval
        assert approval["status"] == "created"
        approvals = await tools.call_tool_by_name(
            writer, "list_approvals", {"status": "pending"}
        )
        assert approvals["ok"] is True and approvals["data"]["count"] == 1
