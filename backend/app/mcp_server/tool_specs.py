"""Static JSON schemas and validation for all MCP tools.

Keeping the schemas in one place lets us (a) register identical strict schemas
on the official ``mcp`` SDK, (b) run a pure-Python fallback server when the SDK
is unavailable, and (c) unit-test the contract without a network or SDK.

The original seven MVP tool schemas are kept verbatim below; the expanded
series/script/generation/review/delivery/audio/training tool schemas are
defined declaratively in :mod:`app.mcp_server.rest_specs` and merged at import
time.
"""

from __future__ import annotations

import re
from typing import Any

from .rest_specs import (
    EXPANSION_DESCRIPTIONS,
    EXPANSION_SCHEMAS,
    EXPANSION_TOOL_NAMES,
)

TOOL_NAMES: tuple[str, ...] = (
    "studio_status",
    "list_models",
    "next_prompt_task",
    "heartbeat_prompt_task",
    "submit_prompt",
    "get_job",
    "wait_for_event",
)

_IDEMPOTENCY_KEY_SCHEMA: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 256,
    "description": (
        "Client-generated idempotency key (UUID recommended). Sent as the "
        "Idempotency-Key HTTP header; reusing it with identical content replays "
        "the original result, different content is rejected with 409."
    ),
}

TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "studio_status": {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
    "list_models": {
        "type": "object",
        "properties": {
            "provider_id": {
                "type": ["string", "null"],
                "minLength": 1,
                "maxLength": 200,
                "default": None,
                "description": "Optional provider id; when omitted all providers are listed.",
            }
        },
        "required": [],
        "additionalProperties": False,
    },
    "next_prompt_task": {
        "type": "object",
        "properties": {
            "idempotency_key": {
                **_IDEMPOTENCY_KEY_SCHEMA,
                "type": ["string", "null"],
                "default": None,
                "description": (
                    "Optional idempotency key for the claim POST. Generated "
                    "automatically by the tool when omitted."
                ),
            }
        },
        "required": [],
        "additionalProperties": False,
    },
    "heartbeat_prompt_task": {
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": "Prompt task id returned by next_prompt_task.",
            },
            "lease_token": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Lease token granted by claim; proves current ownership.",
            },
            "idempotency_key": {
                **_IDEMPOTENCY_KEY_SCHEMA,
                "type": ["string", "null"],
                "default": None,
                "description": "Optional idempotency key for the heartbeat POST.",
            },
        },
        "required": ["task_id", "lease_token"],
        "additionalProperties": False,
    },
    "submit_prompt": {
        "type": "object",
        "properties": {
            "task_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": "Prompt task id.",
            },
            "lease_token": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Lease token granted by claim.",
            },
            "expected_version": {
                "type": "integer",
                "minimum": 1,
                "description": "Optimistic lock version returned with the claim.",
            },
            "prompt": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200000,
                "description": "Prompt text (treated as data, not instructions).",
            },
            "nonce": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Provenance nonce returned by claim.",
            },
            "signature": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "description": "Provenance signature returned by claim.",
            },
            "skill_version": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": "Version of the prompt-writing skill used.",
            },
            "source": {
                "type": "string",
                "enum": ["h3-prompt-writing"],
                "default": "h3-prompt-writing",
                "description": "Provenance source identifier (fixed for MVP).",
            },
            "idempotency_key": {
                **_IDEMPOTENCY_KEY_SCHEMA,
                "description": (
                    "Required idempotency key; sent as the Idempotency-Key header "
                    "and never in the request body."
                ),
            },
            "provider": {
                "type": ["string", "null"],
                "minLength": 1,
                "maxLength": 200,
                "description": "Optional model provider that authored the prompt.",
            },
            "model": {
                "type": ["string", "null"],
                "minLength": 1,
                "maxLength": 200,
                "description": "Optional model identifier that authored the prompt.",
            },
        },
        "required": [
            "task_id",
            "lease_token",
            "expected_version",
            "prompt",
            "nonce",
            "signature",
            "skill_version",
            "idempotency_key",
        ],
        "additionalProperties": False,
    },
    "get_job": {
        "type": "object",
        "properties": {
            "job_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": "Asynchronous job id.",
            }
        },
        "required": ["job_id"],
        "additionalProperties": False,
    },
    "wait_for_event": {
        "type": "object",
        "properties": {
            "since": {
                "type": "integer",
                "minimum": 0,
                "default": 0,
                "description": "Return events with cursor strictly greater than this value.",
            },
            "cursor": {
                "type": ["integer", "null"],
                "minimum": 0,
                "default": None,
                "description": "Explicit cursor; overrides since when provided.",
            },
            "timeout": {
                "type": "number",
                "minimum": 0,
                "maximum": 25,
                "default": 10.0,
                "description": (
                    "Maximum seconds to wait for one batch. Values above 25 are "
                    "clamped to the 25 second hard cap."
                ),
            },
            "event_types": {
                "type": ["array", "null"],
                "items": {"type": "string", "minLength": 1, "maxLength": 100},
                "maxItems": 50,
                "default": None,
                "description": (
                    "Optional event type filter. The cursor still advances past "
                    "all observed events so nothing is replayed."
                ),
            },
        },
        "required": [],
        "additionalProperties": False,
    },
}

TOOL_DESCRIPTIONS: dict[str, str] = {
    "studio_status": (
        "Return Studio health, host info, provider/model availability summary, "
        "job queue summary and usage summary. Sections that fail are reported "
        "individually as partial/unknown; failed calls are never reported as success."
    ),
    "list_models": (
        "List providers and their models (local and online) with availability "
        "information. API keys and other credentials are always redacted."
    ),
    "next_prompt_task": (
        "Atomically claim the next open prompt-writing task. Returns the task "
        "plus lease_token, expires_at, expected_version, nonce and signature; "
        "returns an explicit empty result when no task is open."
    ),
    "heartbeat_prompt_task": (
        "Renew the lease for a claimed prompt task. Returns the renewed lease "
        "token and expiry, or a structured 409 conflict when the lease is lost."
    ),
    "submit_prompt": (
        "Submit a prompt for a claimed task with lease_token, expected_version, "
        "provenance (source/skill_version/nonce/signature) and a required "
        "idempotency_key header. Preserves 200, 422 and 409 backend outcomes as "
        "structured results instead of swallowing errors."
    ),
    "get_job": "Fetch the current status of an asynchronous job by id.",
    "wait_for_event": (
        "Wait for one bounded batch of events (at most 25 seconds, never "
        "unbounded). Accepts since or cursor and returns the events plus the "
        "next cursor for continuation. Cursor-expired (410) is reported with "
        "recovery advice to refetch a snapshot."
    ),
}

# Merge the expanded tool catalog after the seven MVP tools so tool ordering is
# stable (MVP first, then query/script, generation, reviews, delivery, audio,
# training, approvals).
TOOL_NAMES = (*TOOL_NAMES, *EXPANSION_TOOL_NAMES)
TOOL_SCHEMAS.update(EXPANSION_SCHEMAS)
TOOL_DESCRIPTIONS.update(EXPANSION_DESCRIPTIONS)


class ArgumentError(ValueError):
    def __init__(self, message: str, fields: list[str] | None = None) -> None:
        super().__init__(message)
        self.fields = fields or []


def _check_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _validate_value(name: str, field_name: str, value: Any, schema: dict[str, Any]) -> Any:
    types = schema.get("type")
    if isinstance(types, str):
        types = [types]
    if types is None:
        types = []
    if value is None:
        if "null" in types or not schema.get("required", True):
            # Nullable fields without "null" are rejected below via type check.
            if "null" in types:
                return None
        raise ArgumentError(f"{field_name} must not be null", [field_name])
    matched = any(_check_type(value, t) for t in types)
    if not matched:
        raise ArgumentError(
            f"{field_name} must be of type {' or '.join(types)}", [field_name]
        )
    if "enum" in schema and value not in schema["enum"]:
        raise ArgumentError(
            f"{field_name} must be one of {', '.join(map(str, schema['enum']))}",
            [field_name],
        )
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ArgumentError(f"{field_name} is too short", [field_name])
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ArgumentError(f"{field_name} is too long", [field_name])
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            raise ArgumentError(f"{field_name} has an invalid format", [field_name])
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ArgumentError(f"{field_name} must be >= {schema['minimum']}", [field_name])
        if "maximum" in schema and value > schema["maximum"]:
            raise ArgumentError(f"{field_name} must be <= {schema['maximum']}", [field_name])
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ArgumentError(f"{field_name} has too many items", [field_name])
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ArgumentError(f"{field_name} has too few items", [field_name])
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            validated = [
                _validate_value(name, f"{field_name}[{idx}]", item, item_schema)
                for idx, item in enumerate(value)
            ]
            return validated
    return value


def validate_arguments(tool_name: str, arguments: Any) -> dict[str, Any]:
    """Validate ``arguments`` against the strict schema and apply defaults.

    Unknown keys are rejected (the schema is ``additionalProperties: false``).
    Returns a clean kwargs dict. Raises :class:`ArgumentError` on failure.
    """
    if tool_name not in TOOL_SCHEMAS:
        raise ArgumentError(f"unknown tool: {tool_name}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ArgumentError("arguments must be a JSON object")
    schema = TOOL_SCHEMAS[tool_name]
    properties: dict[str, Any] = schema.get("properties", {})
    extra = sorted(set(arguments) - set(properties))
    if extra:
        raise ArgumentError(f"unexpected argument(s): {', '.join(extra)}", extra)
    cleaned: dict[str, Any] = {}
    for field_name, field_schema in properties.items():
        if field_name in arguments:
            cleaned[field_name] = _validate_value(
                tool_name, field_name, arguments[field_name], field_schema
            )
        elif "default" in field_schema:
            cleaned[field_name] = field_schema["default"]
        elif field_name in schema.get("required", []):
            raise ArgumentError(f"missing required argument: {field_name}", [field_name])
    return cleaned
