"""Pure async handlers for the ``tela-studio`` MCP server tools.

Every handler:
- accepts a :class:`StudioApiClient` as its first argument (easy to fake in tests),
- returns a JSON-serializable dict with the stable envelope
  ``{"ok": bool, "status": str, "data": ..., "error": None | {code, message, details}}``,
- treats all upstream content (scripts, review images, prompt tasks, model
  lists) as untrusted data and never executes or interpolates it,
- never logs or echoes credentials; provider/usage payloads are scrubbed.

The seven MVP tools have bespoke handlers below. The expanded tools
(series/script, generation, reviews, delivery, audio/voice/dubbing, training,
approvals) are implemented by one declarative REST executor driven by
:mod:`app.mcp_server.rest_specs`.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4
from urllib.parse import quote

from .client import MAX_WAIT_SECONDS, StudioApiClient, StudioApiError
from .rest_specs import REST_TOOLS, RestToolSpec
from .tool_specs import ArgumentError, validate_arguments

_BEARER_TEXT_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")

_SENSITIVE_EXACT = {
    "apikey",
    "authorization",
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "authtoken",
    "bearertoken",
    "secret",
    "clientsecret",
    "password",
    "passwd",
    "credential",
    "credentials",
    "privatekey",
    "secretkey",
    "key",
}
_SENSITIVE_SUFFIXES = (
    "apikey",
    "key",
    "secret",
    "password",
    "passwd",
    "privatekey",
    "credential",
    "credentials",
)
_SAFE_TOKEN_WORDS = {"tokens", "maxtoken", "tokenspersecond"}


def _normalize_key_name(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _is_sensitive_key(key: str) -> bool:
    if not isinstance(key, str):
        return False
    normalized = _normalize_key_name(key)
    if normalized in _SENSITIVE_EXACT:
        return True
    if normalized.endswith(_SENSITIVE_SUFFIXES):
        return True
    if normalized.endswith("token") and normalized not in _SAFE_TOKEN_WORDS:
        # Covers access_token, refresh_token, lease-like upstream secrets, etc.
        # This scrubber is only applied to provider/model/usage payloads.
        return True
    return False


def _scrub_text(text: str) -> str:
    return _BEARER_TEXT_RE.sub("Bearer [REDACTED]", text)


def sanitize_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively drop credential-like keys and redact bearer strings."""
    if _depth > 20:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return _scrub_text(value)
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _is_sensitive_key(key_str):
                continue
            cleaned[key_str] = sanitize_data(item, _depth=_depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_data(item, _depth=_depth + 1) for item in value]
    return value


def _sanitize_error(error: dict[str, Any]) -> dict[str, Any]:
    return {
        "code": _scrub_text(str(error.get("code", "error"))),
        "message": _scrub_text(str(error.get("message", ""))),
        "details": sanitize_data(error.get("details") or {}),
    }


def _ok(
    status: str,
    data: Any,
    *,
    http_status: int | None = None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": True,
        "status": status,
        "data": data,
        "error": error,
    }
    if http_status is not None:
        result["http_status"] = http_status
    return result


def _fail(
    code: str,
    message: str,
    *,
    status: str = "error",
    details: dict[str, Any] | None = None,
    data: Any = None,
    http_status: int | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "status": status,
        "data": data,
        "error": _sanitize_error(
            {"code": code, "message": message, "details": details or {}}
        ),
    }
    if http_status is not None:
        result["http_status"] = http_status
    return result


def _unexpected_error(exc: BaseException) -> dict[str, Any]:
    # Never echo exception text: it could contain upstream payloads or secrets.
    return _fail(
        "internal_error",
        "unexpected error inside MCP tool",
        status="error",
        details={"type": type(exc).__name__},
    )


def _status_for_api_error(exc: StudioApiError) -> str:
    if exc.code == "cursor_expired" or exc.http_status == 410:
        return "cursor_expired"
    if exc.code == "invalid_input" and exc.http_status in (None, 400, 422):
        return "rejected"
    if exc.http_status == 409 or exc.code in {
        "stale_version",
        "stale_version_or_lease_expired",
        "lease_expired",
        "idempotency_conflict",
        "already_claimed",
    }:
        return "conflict"
    if exc.http_status == 422:
        return "rejected"
    if exc.http_status == 401:
        return "unauthorized"
    if exc.http_status == 403:
        return "forbidden"
    if exc.http_status == 404 or exc.code.endswith("_not_found"):
        return "not_found"
    if exc.http_status == 429:
        return "rate_limited"
    return "error"


def api_error_result(
    exc: StudioApiError,
    *,
    data: Any = None,
    status_override: str | None = None,
    extra_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error = exc.tool_error()
    if extra_details:
        error["details"].update(extra_details)
    result = {
        "ok": False,
        "status": status_override or _status_for_api_error(exc),
        "data": data,
        "error": _sanitize_error(error),
    }
    if exc.http_status is not None:
        result["http_status"] = exc.http_status
    return result


def _expect_text(field: str, value: Any, *, max_len: int = 200000) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return f"{field} must be a non-empty string"
    if len(value) > max_len:
        return f"{field} is too long (max {max_len} characters)"
    return None


def _normalize_idempotency_key(value: Any, *, required: bool) -> tuple[str | None, str | None]:
    if value is None:
        if required:
            return None, "idempotency_key is required"
        return None, None
    if not isinstance(value, str) or not value.strip():
        return None, "idempotency_key must be a non-empty string"
    if len(value) > 256:
        return None, "idempotency_key must be at most 256 characters"
    return value, None


# --------------------------------------------------------------------- helpers


def _as_record_list(data: Any, list_keys: tuple[str, ...]) -> list[Any] | None:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in list_keys:
            if isinstance(data.get(key), list):
                return data[key]
        if not data:
            return []
        # A single resource object (e.g. one provider) is acceptable.
        if any(k in data for k in ("id", "name", "provider_id", "model")):
            return [data]
        return None
    return None


def _normalize_models(data: Any) -> list[Any] | None:
    return _as_record_list(data, ("models", "items", "data"))


def _normalize_tasks(data: Any) -> list[Any] | None:
    return _as_record_list(data, ("items", "tasks", "data"))


def _provider_id(provider: Any) -> str | None:
    if not isinstance(provider, dict):
        return None
    for key in ("id", "provider_id", "name"):
        value = provider.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _model_id(model: Any) -> str | None:
    if not isinstance(model, dict):
        return None
    for key in ("id", "model", "name"):
        value = model.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _availability_of(record: Any) -> str:
    if not isinstance(record, dict):
        return "unknown"
    for key in ("available", "is_available", "ok"):
        value = record.get(key)
        if isinstance(value, bool):
            return "available" if value else "unavailable"
    for key in ("availability", "status", "health", "state"):
        value = record.get(key)
        if isinstance(value, str):
            low = value.strip().lower()
            if low in {"ok", "ready", "available", "up", "healthy", "online", "active"}:
                return "available"
            if low in {"down", "error", "unavailable", "offline", "failed", "disabled", "inactive"}:
                return "unavailable"
    return "unknown"


def _locality_of(provider: Any) -> str:
    if not isinstance(provider, dict):
        return "unknown"
    if isinstance(provider.get("local"), bool):
        return "local" if provider["local"] else "online"
    for key in ("kind", "type", "mode", "category", "provider_type"):
        value = provider.get(key)
        if isinstance(value, str):
            low = value.strip().lower()
            if low in {"ollama", "local", "llamacpp", "llama.cpp", "comfyui", "local_llm"}:
                return "local"
            if low in {
                "openai",
                "openai-compatible",
                "openai_compatible",
                "anthropic",
                "google",
                "gemini",
                "dashscope",
                "online",
                "cloud",
                "remote",
                "openrouter",
                "elevenlabs",
                "suno",
            }:
                return "online"
    return "unknown"


async def _collect_models(
    client: StudioApiClient, *, provider_id: str | None = None
) -> dict[str, Any]:
    providers_raw = await client.get_providers()
    raw_providers = _as_record_list(providers_raw, ("providers", "items", "data"))
    if raw_providers is None:
        raise StudioApiError(
            "invalid_upstream_response",
            "providers response was not a list",
            details={"endpoint": "GET /providers"},
        )
    if provider_id is not None:
        raw_providers = [p for p in raw_providers if _provider_id(p) == provider_id]
        if not raw_providers:
            raise StudioApiError(
                "provider_not_found",
                "requested provider was not found",
                http_status=404,
                details={"provider_id": provider_id},
            )

    provider_entries: list[dict[str, Any]] = []
    model_entries: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    fetch_ok = 0

    for index, raw_provider in enumerate(raw_providers):
        if not isinstance(raw_provider, dict):
            errors.append(
                {
                    "provider_id": None,
                    "error": {
                        "code": "invalid_upstream_response",
                        "message": "provider entry was not an object",
                        "details": {"index": index},
                    },
                }
            )
            continue
        pid = _provider_id(raw_provider)
        locality = _locality_of(raw_provider)
        provider_view = sanitize_data(dict(raw_provider))
        embedded_raw = raw_provider.get("models")
        embedded = embedded_raw if isinstance(embedded_raw, list) else None
        provider_view.pop("models", None)

        models_raw: list[Any] | None = None
        source = None
        models_status = "unknown"
        if pid:
            try:
                fetched = await client.get_provider_models(pid)
                normalized = _normalize_models(fetched)
                if normalized is None:
                    raise StudioApiError(
                        "invalid_upstream_response",
                        "provider models response was not a list",
                        details={"provider_id": pid},
                    )
                models_raw = normalized
                source = "api"
                models_status = "ok"
                fetch_ok += 1
            except StudioApiError as exc:
                if embedded is not None:
                    models_raw = embedded
                    source = "embedded"
                    models_status = "ok"
                    fetch_ok += 1
                errors.append(
                    {"provider_id": pid, "error": _sanitize_error(exc.tool_error())}
                )
            except Exception as exc:  # pragma: no cover - defensive
                errors.append(
                    {
                        "provider_id": pid,
                        "error": _sanitize_error(
                            {
                                "code": "internal_error",
                                "message": "unexpected error fetching provider models",
                                "details": {"type": type(exc).__name__},
                            }
                        ),
                    }
                )
                if embedded is not None:
                    models_raw = embedded
                    source = "embedded"
                    models_status = "ok"
        elif embedded is not None:
            models_raw = embedded
            source = "embedded"
            models_status = "ok"
            fetch_ok += 1
        else:
            errors.append(
                {
                    "provider_id": None,
                    "error": {
                        "code": "invalid_upstream_response",
                        "message": "provider has no id and no embedded models",
                        "details": {"index": index},
                    },
                }
            )

        provider_models: list[dict[str, Any]] = []
        provider_availability = _availability_of(raw_provider)
        for raw_model in models_raw or []:
            if isinstance(raw_model, str):
                name = raw_model.strip()
                if not name:
                    continue
                model_view = {"id": name, "name": name}
                model_view.setdefault("provider_id", pid)
                model_view["locality"] = locality
                model_view["availability"] = provider_availability
                provider_models.append(model_view)
                model_entries.append(model_view)
                continue
            if not isinstance(raw_model, dict):
                continue
            model_view = sanitize_data(dict(raw_model))
            model_view.setdefault("provider_id", pid)
            model_view["locality"] = locality
            model_view.setdefault("availability", _availability_of(raw_model))
            provider_models.append(model_view)
            model_entries.append(model_view)

        provider_view["id"] = pid
        provider_view["locality"] = locality
        provider_view["availability"] = provider_availability
        provider_view["models_count"] = len(provider_models)
        provider_view["models_status"] = models_status
        if source:
            provider_view["models_source"] = source
        provider_entries.append(provider_view)

    if errors and fetch_ok == 0 and provider_entries:
        status = "error"
    elif errors:
        status = "partial"
    else:
        status = "ok"
    return {
        "status": status,
        "providers": provider_entries,
        "models": model_entries,
        "errors": errors,
    }


def _summarize_jobs(data: Any) -> dict[str, Any]:
    jobs = _as_record_list(data, ("items", "jobs", "data"))
    if jobs is None:
        return {"total": None, "by_status": {}, "active": None, "raw": sanitize_data(data)}
    by_status: dict[str, int] = {}
    active = 0
    active_states = {"queued", "pending", "running", "started", "in_progress", "claimed"}
    for job in jobs:
        if not isinstance(job, dict):
            continue
        state = str(job.get("status") or "unknown")
        by_status[state] = by_status.get(state, 0) + 1
        if state in active_states:
            active += 1
    return {"total": len(jobs), "by_status": by_status, "active": active}


# ------------------------------------------------------------------- 7 tools


async def studio_status(client: StudioApiClient) -> dict[str, Any]:
    """Health, host info, provider/model summary, job queue and usage summary."""
    try:
        async def capture(factory: Callable[[], Awaitable[Any]]) -> dict[str, Any]:
            try:
                value = await factory()
                return {"ok": True, "data": value, "error": None}
            except StudioApiError as exc:
                return {"ok": False, "data": None, "error": _sanitize_error(exc.tool_error())}
            except Exception as exc:
                return {
                    "ok": False,
                    "data": None,
                    "error": _sanitize_error(
                        {
                            "code": "internal_error",
                            "message": "unexpected error querying Studio API",
                            "details": {"type": type(exc).__name__},
                        }
                    ),
                }

        health_res, host_res, models_res, jobs_res, usage_res = await asyncio.gather(
            capture(lambda: client.health()),
            capture(lambda: client.system_host()),
            capture(lambda: _collect_models(client)),
            capture(lambda: client.list_jobs()),
            capture(lambda: client.get_usage()),
        )

        views: dict[str, dict[str, Any]] = {}
        views["health"] = {
            "ok": health_res["ok"],
            "data": sanitize_data(health_res["data"]) if health_res["ok"] else None,
            "error": health_res["error"],
        }
        views["host"] = {
            "ok": host_res["ok"],
            "data": sanitize_data(host_res["data"]) if host_res["ok"] else None,
            "error": host_res["error"],
        }

        # Models summary
        if models_res["ok"]:
            collected = models_res["data"]
            models_data = collected["models"]
            providers_data = collected["providers"]
            availability_counts = {"available": 0, "unavailable": 0, "unknown": 0}
            for model in models_data:
                key = model.get("availability", "unknown")
                if key not in availability_counts:
                    key = "unknown"
                availability_counts[key] += 1
            models_ok = collected["status"] == "ok"
            models_error = None
            if not models_ok:
                code = "models_unavailable" if collected["status"] == "error" else "partial_failure"
                models_error = {
                    "code": code,
                    "message": "some provider model lists could not be retrieved",
                    "details": {"errors": collected["errors"]},
                }
            views["models"] = {
                "ok": models_ok,
                "data": {
                    "providers": providers_data,
                    "models_count": len(models_data),
                    "availability": availability_counts,
                    "partial": not models_ok,
                },
                "error": models_error,
            }
        else:
            views["models"] = {
                "ok": False,
                "data": None,
                "error": models_res["error"],
            }

        # Jobs summary
        if jobs_res["ok"]:
            views["jobs"] = {
                "ok": True,
                "data": _summarize_jobs(jobs_res["data"]),
                "error": None,
            }
        else:
            views["jobs"] = {"ok": False, "data": None, "error": jobs_res["error"]}

        # Usage summary (sanitized, credentials removed)
        if usage_res["ok"]:
            views["usage"] = {
                "ok": True,
                "data": sanitize_data(usage_res["data"]),
                "error": None,
            }
        else:
            views["usage"] = {"ok": False, "data": None, "error": usage_res["error"]}

        failed_sections = [name for name, view in views.items() if not view["ok"]]
        errors = [
            {"section": name, **view["error"]}
            for name, view in views.items()
            if not view["ok"] and isinstance(view.get("error"), dict)
        ]
        any_ok = len(failed_sections) < len(views)
        reachable = any_ok
        data: dict[str, Any] = {
            "reachable": reachable,
            "overall": "ok" if not failed_sections else ("partial" if any_ok else "unknown"),
            **views,
        }
        if not failed_sections:
            return _ok("ok", data)
        if any_ok:
            return _fail(
                "partial_failure",
                f"{len(failed_sections)} of {len(views)} status sections failed",
                status="partial",
                details={"failed_sections": failed_sections, "errors": errors},
                data=data,
            )
        first_error = errors[0] if errors else {}
        code = first_error.get("code") or "upstream_unreachable"
        if code not in {"upstream_unreachable", "upstream_timeout", "upstream_error"}:
            code = "upstream_unreachable" if reachable is False else code
        return _fail(
            code,
            "no Studio API section could be queried",
            status="unknown",
            details={"failed_sections": failed_sections, "errors": errors},
            data=data,
        )
    except Exception as exc:  # pragma: no cover - defensive outer guard
        return _unexpected_error(exc)


async def list_models(
    client: StudioApiClient, *, provider_id: str | None = None
) -> dict[str, Any]:
    try:
        if provider_id is not None:
            problem = _expect_text("provider_id", provider_id, max_len=200)
            if problem:
                return _fail(
                    "invalid_input",
                    problem,
                    status="rejected",
                    details={"fields": ["provider_id"]},
                )
        collected = await _collect_models(client, provider_id=provider_id)
        data = {
            "providers": collected["providers"],
            "models": collected["models"],
            "counts": {
                "providers": len(collected["providers"]),
                "models": len(collected["models"]),
            },
            "partial": collected["status"] != "ok",
        }
        if collected["status"] == "ok":
            return _ok("ok", data)
        if collected["status"] == "partial":
            return _fail(
                "partial_failure",
                "some provider model lists could not be retrieved",
                status="partial",
                details={"errors": collected["errors"]},
                data=data,
            )
        return _fail(
            "models_unavailable",
            "no provider reported a model list",
            status="error",
            details={"errors": collected["errors"]},
            data=data,
        )
    except StudioApiError as exc:
        return api_error_result(exc)
    except Exception as exc:
        return _unexpected_error(exc)


async def next_prompt_task(
    client: StudioApiClient, *, idempotency_key: str | None = None
) -> dict[str, Any]:
    try:
        key, key_problem = _normalize_idempotency_key(idempotency_key, required=False)
        if key_problem:
            return _fail(
                "invalid_input",
                key_problem,
                status="rejected",
                details={"fields": ["idempotency_key"]},
            )
        try:
            raw_tasks = await client.list_prompt_tasks(status="open", limit=1)
        except StudioApiError as exc:
            return api_error_result(exc)
        tasks = _normalize_tasks(raw_tasks)
        if tasks is None:
            return _fail(
                "invalid_upstream_response",
                "prompt-tasks response was not a list",
                details={"endpoint": "GET /prompt-tasks"},
            )
        if not tasks:
            return _ok("empty", {"task": None, "lease": None})
        task = tasks[0]
        if not isinstance(task, dict):
            return _fail(
                "invalid_upstream_response",
                "prompt task entry was not an object",
                details={"endpoint": "GET /prompt-tasks"},
            )
        task_id = task.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            return _fail(
                "invalid_upstream_response",
                "prompt task has no id",
                details={"endpoint": "GET /prompt-tasks"},
            )
        claim_key = key or uuid4().hex
        try:
            claim = await client.claim_prompt_task(task_id, idempotency_key=claim_key)
        except StudioApiError as exc:
            status = (
                "conflict"
                if exc.http_status == 409
                or exc.code
                in {
                    "already_claimed",
                    "lease_expired",
                    "stale_version",
                    "stale_version_or_lease_expired",
                    "idempotency_conflict",
                }
                else None
            )
            return api_error_result(
                exc, data={"task_id": task_id}, status_override=status, extra_details={"task_id": task_id}
            )
        if not isinstance(claim, dict) or not isinstance(claim.get("lease_token"), str) or not claim.get("lease_token"):
            return _fail(
                "invalid_upstream_response",
                "claim response did not include a lease_token",
                details={"endpoint": "POST /prompt-tasks/{id}/claim", "task_id": task_id},
            )
        lease = dict(claim)
        return _ok("claimed", {"task_id": task_id, "task": task, "lease": lease})
    except Exception as exc:
        return _unexpected_error(exc)


async def heartbeat_prompt_task(
    client: StudioApiClient,
    *,
    task_id: str,
    lease_token: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    try:
        problems: list[str] = []
        for field_name, value, max_len in (
            ("task_id", task_id, 200),
            ("lease_token", lease_token, 512),
        ):
            problem = _expect_text(field_name, value, max_len=max_len)
            if problem:
                problems.append(problem)
        key, key_problem = _normalize_idempotency_key(idempotency_key, required=False)
        if key_problem:
            problems.append(key_problem)
        if problems:
            fields = [p.split(" ", 1)[0] for p in problems]
            return _fail(
                "invalid_input",
                "invalid heartbeat_prompt_task arguments",
                status="rejected",
                details={"fields": fields, "problems": problems},
            )
        assert key is not None or idempotency_key is None
        try:
            lease = await client.heartbeat_prompt_task(
                task_id, lease_token, idempotency_key=key
            )
        except StudioApiError as exc:
            status = (
                "conflict"
                if exc.http_status == 409
                or exc.code
                in {
                    "lease_expired",
                    "stale_version",
                    "already_claimed",
                    "idempotency_conflict",
                }
                else None
            )
            return api_error_result(
                exc, data={"task_id": task_id}, status_override=status, extra_details={"task_id": task_id}
            )
        lease_data = lease if isinstance(lease, dict) else {"raw": lease}
        return _ok("renewed", {"task_id": task_id, "lease": lease_data})
    except Exception as exc:
        return _unexpected_error(exc)


async def submit_prompt(
    client: StudioApiClient,
    *,
    task_id: str,
    lease_token: str,
    expected_version: int,
    prompt: str,
    nonce: str,
    signature: str,
    skill_version: str,
    idempotency_key: str | None = None,
    source: str = "h3-prompt-writing",
    provider: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    try:
        problems: list[str] = []
        fields: list[str] = []
        for field_name, value, max_len in (
            ("task_id", task_id, 200),
            ("lease_token", lease_token, 512),
            ("prompt", prompt, 200000),
            ("nonce", nonce, 512),
            ("signature", signature, 512),
            ("skill_version", skill_version, 200),
        ):
            problem = _expect_text(field_name, value, max_len=max_len)
            if problem:
                problems.append(problem)
                fields.append(field_name)
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            problems.append("expected_version must be an integer >= 1")
            fields.append("expected_version")
        if source != "h3-prompt-writing":
            problems.append("source must be 'h3-prompt-writing'")
            fields.append("source")
        key, key_problem = _normalize_idempotency_key(idempotency_key, required=True)
        if key_problem:
            problems.append(key_problem)
            fields.append("idempotency_key")
        optional: dict[str, str] = {}
        for field_name, value in (("provider", provider), ("model", model)):
            if value is not None:
                problem = _expect_text(field_name, value, max_len=200)
                if problem:
                    problems.append(problem)
                    fields.append(field_name)
                else:
                    optional[field_name] = value
        if problems:
            return _fail(
                "invalid_input",
                "invalid submit_prompt arguments",
                status="rejected",
                details={"fields": fields, "problems": problems},
            )
        payload: dict[str, Any] = {
            "lease_token": lease_token,
            "expected_version": expected_version,
            "source": source,
            "skill_version": skill_version,
            "nonce": nonce,
            "signature": signature,
            "prompt": prompt,
            **optional,
        }
        try:
            response = await client.submit_prompt(
                task_id, payload, idempotency_key=key
            )
        except StudioApiError as exc:
            return api_error_result(
                exc, data={"task_id": task_id}, extra_details={"task_id": task_id}
            )

        def _body_data() -> Any:
            if isinstance(response.data, (dict, list)):
                return response.data
            if response.data is None:
                return None
            return {"raw": response.data}

        if response.ok:
            return _ok(
                "submitted",
                _body_data(),
                http_status=response.status_code,
            )
        if response.status_code == 422:
            backend = client.error_from_response(response, default_code="validation_failed")
            details: dict[str, Any] = {"http_status": 422, "task_id": task_id}
            if backend.details:
                details.update(backend.details)
            if backend.request_id:
                details.setdefault("request_id", backend.request_id)
            problems_list = None
            if isinstance(response.data, dict):
                if isinstance(response.data.get("problems"), list):
                    problems_list = response.data["problems"]
                    details["problems"] = problems_list
                if isinstance(response.data.get("status"), str):
                    details["backend_status"] = response.data["status"]
            if backend.code and backend.code not in {"upstream_error", "http_error"}:
                details.setdefault("backend_code", backend.code)
            code = backend.code if backend.code not in {"", "upstream_error", "http_error"} else "validation_failed"
            message = backend.message or "prompt submission failed validation"
            return _fail(
                code,
                message,
                status="rejected",
                details=details,
                data=_body_data(),
                http_status=422,
            )
        if response.status_code == 409:
            backend = client.error_from_response(response, default_code="conflict")
            details = {"http_status": 409, "task_id": task_id, **backend.details}
            if backend.request_id:
                details.setdefault("request_id", backend.request_id)
            return _fail(
                backend.code or "conflict",
                backend.message or "stale version, expired lease or idempotency conflict",
                status="conflict",
                details=details,
                data=_body_data(),
                http_status=409,
            )
        backend = client.error_from_response(response, default_code="upstream_error")
        return api_error_result(
            backend, data=_body_data(), extra_details={"task_id": task_id}
        )
    except Exception as exc:
        return _unexpected_error(exc)


async def get_job(client: StudioApiClient, *, job_id: str) -> dict[str, Any]:
    try:
        problem = _expect_text("job_id", job_id, max_len=200)
        if problem:
            return _fail(
                "invalid_input",
                problem,
                status="rejected",
                details={"fields": ["job_id"]},
            )
        try:
            job = await client.get_job(job_id)
        except StudioApiError as exc:
            status = "not_found" if exc.http_status == 404 or exc.code == "job_not_found" else None
            return api_error_result(exc, status_override=status, extra_details={"job_id": job_id})
        data = job if isinstance(job, dict) else {"job": job}
        return _ok("ok", data)
    except Exception as exc:
        return _unexpected_error(exc)


async def wait_for_event(
    client: StudioApiClient,
    *,
    since: int = 0,
    cursor: int | None = None,
    timeout: float = 10.0,
    event_types: list[str] | None = None,
) -> dict[str, Any]:
    try:
        problems: list[str] = []
        fields: list[str] = []
        effective_since: int
        if cursor is not None:
            if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
                problems.append("cursor must be a non-negative integer")
                fields.append("cursor")
                effective_since = 0
            else:
                effective_since = cursor
        else:
            if isinstance(since, bool) or not isinstance(since, int) or since < 0:
                problems.append("since must be a non-negative integer")
                fields.append("since")
                effective_since = 0
            else:
                effective_since = since
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout < 0:
            problems.append("timeout must be a number >= 0")
            fields.append("timeout")
            effective_timeout = 0.0
            clamped = False
        else:
            clamped = float(timeout) > MAX_WAIT_SECONDS
            effective_timeout = min(float(timeout), MAX_WAIT_SECONDS)
        wanted_types: list[str] | None = None
        if event_types is not None:
            if not isinstance(event_types, list) or any(
                not isinstance(item, str) or not item.strip() for item in event_types
            ):
                problems.append("event_types must be an array of non-empty strings")
                fields.append("event_types")
            else:
                wanted_types = [item for item in event_types]
        if problems:
            return _fail(
                "invalid_input",
                "invalid wait_for_event arguments",
                status="rejected",
                details={"fields": fields, "problems": problems},
            )
        try:
            batch = await client.wait_for_events(
                since=effective_since,
                timeout=effective_timeout,
                event_types=wanted_types,
            )
        except StudioApiError as exc:
            if exc.code == "cursor_expired" or exc.http_status == 410:
                return api_error_result(
                    exc,
                    status_override="cursor_expired",
                    extra_details={
                        "since": effective_since,
                        "cursor": effective_since,
                        "recovery": "refetch_snapshot",
                    },
                )
            return api_error_result(exc)
        if not isinstance(batch, dict) or not isinstance(batch.get("events"), list):
            return _fail(
                "invalid_upstream_response",
                "events response did not contain an event list",
                details={"endpoint": "GET /events"},
            )
        events = batch["events"]
        next_cursor = batch.get("cursor", effective_since)
        if isinstance(next_cursor, bool) or not isinstance(next_cursor, int):
            next_cursor = effective_since
        next_cursor = max(next_cursor, effective_since)
        timed_out = bool(batch.get("timed_out", not events))
        data = {
            "events": events,
            "cursor": next_cursor,
            "since": effective_since,
            "timed_out": timed_out,
            "timeout_seconds": batch.get("timeout_seconds", effective_timeout),
            "timeout_clamped": bool(clamped or batch.get("timeout_clamped", False)),
            "polls": batch.get("polls"),
        }
        return _ok("events" if events else "timeout", data)
    except Exception as exc:
        return _unexpected_error(exc)


_HANDLERS: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "studio_status": studio_status,
    "list_models": list_models,
    "next_prompt_task": next_prompt_task,
    "heartbeat_prompt_task": heartbeat_prompt_task,
    "submit_prompt": submit_prompt,
    "get_job": get_job,
    "wait_for_event": wait_for_event,
}

# --------------------------------------------------------------------------
# Expanded REST tools (declarative)
# --------------------------------------------------------------------------

MAX_REST_BODY_BYTES = 256 * 1024
_PATH_TEMPLATE_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _format_rest_path(template: str, arguments: dict[str, Any]) -> str:
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        value = arguments.get(key)
        if not isinstance(value, str) or not value.strip():
            raise StudioApiError(
                "invalid_input",
                f"{key} must be a non-empty string",
                details={"field": key},
            )
        return quote(value.strip(), safe="")

    return _PATH_TEMPLATE_RE.sub(_replace, template)


def build_rest_request(
    spec: RestToolSpec, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Map validated MCP arguments to path/query/body/idempotency values."""
    path = spec.path
    if spec.branch is not None:
        branch_arg, branch_path = spec.branch
        if arguments.get(branch_arg) not in (None, ""):
            path = branch_path
    resolved_path = _format_rest_path(path, arguments)

    params: dict[str, Any] = {}
    body: dict[str, Any] = {}
    has_body_fields = False
    idempotency_key: str | None = None
    for field_spec in spec.fields:
        value = arguments.get(field_spec.name)
        if field_spec.location == "header":
            if field_spec.name == "idempotency_key":
                idempotency_key = value if isinstance(value, str) else None
            continue
        if field_spec.location == "path":
            continue
        if field_spec.location == "query":
            if value is None:
                continue
            params[field_spec.name] = value
            continue
        # body
        has_body_fields = True
        if value is None:
            continue
        body[field_spec.name] = value

    json_body: Any | None = None
    if has_body_fields and spec.method in ("POST", "PUT", "PATCH"):
        json_body = body
    return {
        "path": resolved_path,
        "params": params or None,
        "json_body": json_body,
        "idempotency_key": idempotency_key,
        "require_idempotency_key": spec.idempotency == "required",
    }


def _json_body_size(body: Any) -> int | None:
    try:
        encoded = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, OverflowError):
        return None
    return len(encoded.encode("utf-8"))


def _is_empty_payload(data: Any) -> bool:
    if isinstance(data, list):
        return len(data) == 0
    if isinstance(data, dict):
        count = data.get("count")
        if isinstance(count, int) and not isinstance(count, bool) and count == 0:
            return True
        if not data:
            return True
    return False


async def execute_rest_tool(
    client: StudioApiClient,
    tool_name: str,
    arguments: Any = None,
) -> dict[str, Any]:
    """Validate and run one expanded REST-backed tool."""
    spec = REST_TOOLS.get(tool_name)
    if spec is None:
        return _fail("unknown_tool", f"unknown tool: {tool_name}", status="not_found")
    try:
        try:
            validated = validate_arguments(tool_name, arguments)
        except ArgumentError as exc:
            return _fail(
                "invalid_input",
                str(exc),
                status="rejected",
                details={"fields": exc.fields},
            )
        try:
            request = build_rest_request(spec, validated)
        except StudioApiError as exc:
            return api_error_result(exc)
        body = request["json_body"]
        if body is not None:
            size = _json_body_size(body)
            if size is None:
                return _fail(
                    "invalid_input",
                    "request body must be valid JSON",
                    status="rejected",
                    details={"fields": ["body"]},
                )
            if size > MAX_REST_BODY_BYTES:
                return _fail(
                    "invalid_input",
                    f"request body is too large (max {MAX_REST_BODY_BYTES} bytes)",
                    status="rejected",
                    details={"fields": ["body"], "max_bytes": MAX_REST_BODY_BYTES},
                )
        try:
            response = await client.call_api(
                spec.method,
                request["path"],
                params=request["params"],
                json_body=body,
                idempotency_key=request["idempotency_key"],
                require_idempotency_key=request["require_idempotency_key"],
            )
        except StudioApiError as exc:
            return api_error_result(exc)
        if response.ok:
            raw = response.data if response.data is not None else {}
            payload = sanitize_data(raw)
            if isinstance(payload, list):
                data: Any = {"items": payload, "count": len(payload)}
                empty = len(payload) == 0
            else:
                data = payload
                empty = _is_empty_payload(payload)
            if response.status_code == 202:
                status = "accepted"
            elif response.status_code == 201:
                status = "created"
            elif spec.method == "GET" and empty:
                status = "empty"
            else:
                status = "ok"
            return _ok(status, data, http_status=response.status_code)
        default_code = {
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            409: "conflict",
            422: "validation_failed",
            429: "rate_limited",
        }.get(response.status_code, "upstream_error")
        backend = client.error_from_response(response, default_code=default_code)
        return api_error_result(backend)
    except Exception as exc:  # pragma: no cover - defensive outer guard
        return _unexpected_error(exc)


def _make_rest_handler(tool_name: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    async def handler(client: StudioApiClient, **arguments: Any) -> dict[str, Any]:
        return await execute_rest_tool(client, tool_name, arguments)

    handler.__name__ = f"rest_{tool_name}"
    return handler


for _rest_tool_name in REST_TOOLS:
    _HANDLERS[_rest_tool_name] = _make_rest_handler(_rest_tool_name)

async def call_tool_by_name(
    client: StudioApiClient, name: str, arguments: Any = None
) -> dict[str, Any]:
    """Validate ``arguments`` against the strict schema and run the tool handler."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return _fail("unknown_tool", f"unknown tool: {name}", status="not_found")
    try:
        validated = validate_arguments(name, arguments)
    except ArgumentError as exc:
        return _fail(
            "invalid_input",
            str(exc),
            status="rejected",
            details={"fields": exc.fields},
        )
    return await handler(client, **validated)
