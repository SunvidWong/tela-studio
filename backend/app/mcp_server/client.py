"""HTTP client for the Tela Studio REST API.

The MCP server is intentionally self-contained: it talks to the backend only
through ``/api/v1`` over HTTP and never imports backend internals or touches
the database directly.

Security notes:
- The bearer token is passed in the ``Authorization`` header only.
- The token is never logged, never included in error messages/details and is
  hidden from ``repr()``.
- The base URL defaults to ``http://127.0.0.1:8000/api/v1``, matching
  ``Settings.port`` (overridable with ``TELA_STUDIO_API_URL``).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_WAIT_SECONDS = 25.0
MAX_PAGE_LIMIT = 100

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


def _scrub_text(text: str, token: str | None) -> str:
    """Remove anything that looks like a credential from free text."""
    if not isinstance(text, str):
        return text
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", text)
    if token:
        cleaned = cleaned.replace(token, "[REDACTED]")
    return cleaned


def _scrub_value(value: Any, token: str | None) -> Any:
    if isinstance(value, str):
        return _scrub_text(value, token)
    if isinstance(value, dict):
        return {k: _scrub_value(v, token) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_value(v, token) for v in value]
    return value


class StudioApiError(Exception):
    """Structured error raised by :class:`StudioApiClient`.

    ``tool_error()`` returns the stable ``{code, message, details}`` shape used
    by every MCP tool.
    """

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        http_status: int | None = None,
        details: Mapping[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        self.code = str(code)
        self.message = message or self.code.replace("_", " ")
        self.http_status = http_status
        self.details: dict[str, Any] = dict(details or {})
        self.request_id = request_id
        super().__init__(self.message)

    def tool_error(self) -> dict[str, Any]:
        details = dict(self.details)
        if self.http_status is not None:
            details.setdefault("http_status", self.http_status)
        if self.request_id:
            details.setdefault("request_id", self.request_id)
        return {"code": self.code, "message": self.message, "details": details}

    def __repr__(self) -> str:  # pragma: no cover - defensive, no secrets
        return (
            f"StudioApiError(code={self.code!r}, http_status={self.http_status!r}, "
            f"details={self.details!r})"
        )


@dataclass
class ApiResponse:
    """Parsed HTTP response from the Studio API."""

    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    data: Any = None
    text: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


def _normalize_headers(headers: Mapping[str, str] | httpx.Headers | None) -> dict[str, str]:
    if not headers:
        return {}
    return {str(k).lower(): str(v) for k, v in headers.items()}


def _parse_sse_events(text: str) -> list[dict[str, Any]]:
    """Parse a bounded ``text/event-stream`` body into event dicts."""
    events: list[dict[str, Any]] = []

    def flush(lines: list[str]) -> None:
        if not lines:
            return
        data_lines: list[str] = []
        event_id: str | None = None
        event_type: str | None = None
        for line in lines:
            if not line or line.startswith(":"):
                continue
            field_name, sep, value = line.partition(":")
            if not sep:
                field_name, value = line, ""
            elif value.startswith(" "):
                value = value[1:]
            if field_name == "data":
                data_lines.append(value)
            elif field_name == "id":
                event_id = value
            elif field_name == "event":
                event_type = value
        if not data_lines:
            return
        raw = "\n".join(data_lines)
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            payload = {"raw": raw}
        if not isinstance(payload, dict):
            payload = {"data": payload}
        if event_id is not None and "cursor" not in payload:
            try:
                payload["cursor"] = int(event_id)
            except (ValueError, TypeError):
                payload.setdefault("id", event_id)
        if event_type and "type" not in payload:
            payload["type"] = event_type
        events.append(payload)

    current: list[str] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for line in normalized.split("\n"):
        if line == "":
            flush(current)
            current = []
        else:
            current.append(line)
    flush(current)
    return events


def _coerce_cursor(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        try:
            return int(value.strip())
        except ValueError:  # pragma: no cover - isdigit guard
            return None
    return None


def _normalize_event(event: Any, fallback_cursor: int | None) -> dict[str, Any] | None:
    """Normalize one event to a JSON object with a monotonic cursor when known."""
    if not isinstance(event, dict):
        return None
    item = dict(event)
    payload = item.get("payload")
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except (ValueError, TypeError):
            parsed = payload
        item["payload"] = parsed
    cursor = _coerce_cursor(item.get("cursor"))
    if cursor is None and fallback_cursor is not None:
        cursor = fallback_cursor
    if cursor is not None:
        item["cursor"] = cursor
    return item


class StudioApiClient:
    """Async client for the Tela Studio REST API.

    Parameters
    ----------
    base_url:
        API root including ``/api/v1``.
    token:
        Bearer token (does not contain the ``Bearer `` prefix).
    http_client:
        Optional injected ``httpx.AsyncClient`` (for tests / shared transports).
        The caller owns it; ``aclose()`` will not close an injected client.
    transport:
        Optional ``httpx`` transport (e.g. ``httpx.MockTransport``), only used
        when a fresh internal ``httpx.AsyncClient`` is created.
    sleep / clock:
        Injectable async sleep and monotonic clock used by ``wait_for_events``
        so bounded waiting is testable without real delays.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: str | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_wait_seconds: float = MAX_WAIT_SECONDS,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._token: str | None = token.strip() if isinstance(token, str) and token.strip() else None
        self.timeout = float(timeout) if timeout and timeout > 0 else DEFAULT_TIMEOUT_SECONDS
        self.max_wait_seconds = max(0.0, min(float(max_wait_seconds), MAX_WAIT_SECONDS))
        self._sleep: Callable[[float], Awaitable[Any]] = sleep or asyncio.sleep
        self._clock: Callable[[], float] = clock or time.monotonic
        if http_client is not None:
            self._http = http_client
            self._owns_http = False
        else:
            # trust_env=False: never route local Studio API traffic (and its bearer
            # token) through ambient HTTP(S)_PROXY settings, and avoid proxy-env
            # parsing quirks.
            kwargs: dict[str, Any] = {
                "timeout": self.timeout,
                "follow_redirects": False,
                "trust_env": False,
            }
            if transport is not None:
                kwargs["transport"] = transport
            self._http = httpx.AsyncClient(**kwargs)
            self._owns_http = True

    # ------------------------------------------------------------------ config
    @classmethod
    def from_env(cls, **kwargs: Any) -> StudioApiClient:
        """Build a client from environment variables.

        ``TELA_STUDIO_API_URL`` (or ``TELA_STUDIO_BASE_URL``) and
        ``TELA_STUDIO_TOKEN`` are read. Values are never logged.
        """
        base_url = (
            os.environ.get("TELA_STUDIO_API_URL")
            or os.environ.get("TELA_STUDIO_BASE_URL")
            or DEFAULT_BASE_URL
        )
        token = os.environ.get("TELA_STUDIO_TOKEN") or None
        timeout_raw = os.environ.get("TELA_STUDIO_TIMEOUT")
        timeout = DEFAULT_TIMEOUT_SECONDS
        if timeout_raw:
            try:
                timeout = float(timeout_raw)
            except ValueError:
                timeout = DEFAULT_TIMEOUT_SECONDS
        kwargs.setdefault("base_url", base_url)
        kwargs.setdefault("token", token)
        kwargs.setdefault("timeout", timeout)
        return cls(**kwargs)

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    @property
    def http(self) -> httpx.AsyncClient:
        return self._http

    def with_token(self, token: str | None) -> StudioApiClient:
        """Return a lightweight clone bound to ``token`` sharing the HTTP pool."""
        clone = object.__new__(StudioApiClient)
        clone.base_url = self.base_url
        clone._token = token.strip() if isinstance(token, str) and token.strip() else None
        clone.timeout = self.timeout
        clone.max_wait_seconds = self.max_wait_seconds
        clone._sleep = self._sleep
        clone._clock = self._clock
        clone._http = self._http
        clone._owns_http = False
        return clone

    def __repr__(self) -> str:
        return (
            f"StudioApiClient(base_url={self.base_url!r}, has_token={self.has_token}, "
            f"timeout={self.timeout})"
        )

    __str__ = __repr__

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()
            self._owns_http = False

    async def __aenter__(self) -> StudioApiClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ---------------------------------------------------------------- transport
    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def _headers(self, *, token: str | None, accept: str = "application/json") -> dict[str, str]:
        headers = {"Accept": accept}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def _validate_idempotency_key(idempotency_key: str | None, *, required: bool) -> str | None:
        if idempotency_key is None:
            if required:
                raise StudioApiError(
                    "invalid_input",
                    "idempotency_key is required for this write operation",
                    details={"field": "idempotency_key"},
                )
            return None
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise StudioApiError(
                "invalid_input",
                "idempotency_key must be a non-empty string",
                details={"field": "idempotency_key"},
            )
        if len(idempotency_key) > 256:
            raise StudioApiError(
                "invalid_input",
                "idempotency_key must be at most 256 characters",
                details={"field": "idempotency_key"},
            )
        return idempotency_key

    def _timeout_for_wait(self, wait_seconds: float) -> httpx.Timeout:
        read = max(self.timeout, wait_seconds + 5.0)
        connect = min(self.timeout, 5.0)
        return httpx.Timeout(connect=connect, read=read, write=self.timeout, pool=self.timeout)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any | None = None,
        idempotency_key: str | None = None,
        require_idempotency_key: bool = False,
        timeout: Any = None,
        accept: str = "application/json",
        token: str | None = None,
    ) -> ApiResponse:
        key = self._validate_idempotency_key(idempotency_key, required=require_idempotency_key)
        headers = self._headers(token=token if token is not None else self._token, accept=accept)
        if key is not None:
            headers["Idempotency-Key"] = key
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        endpoint = f"{method.upper()} {path.split('?', 1)[0]}"
        try:
            response = await self._http.request(
                method.upper(),
                self._url(path),
                params=dict(params) if params else None,
                json=json_body,
                headers=headers,
                timeout=timeout if timeout is not None else self.timeout,
            )
        except httpx.TimeoutException:
            raise StudioApiError(
                "upstream_timeout",
                "Studio API request timed out",
                details={"endpoint": endpoint},
            ) from None
        except httpx.HTTPError as exc:
            raise StudioApiError(
                "upstream_unreachable",
                f"Studio API transport error ({type(exc).__name__})",
                details={"endpoint": endpoint},
            ) from None
        return self._to_api_response(response, endpoint=endpoint)

    def _to_api_response(self, response: httpx.Response, *, endpoint: str) -> ApiResponse:
        headers = _normalize_headers(response.headers)
        try:
            raw_text = response.text
        except Exception:  # pragma: no cover - defensive
            raw_text = ""
        content_type = headers.get("content-type", "").lower()
        data: Any = None
        if "text/event-stream" not in content_type and raw_text:
            try:
                data = response.json()
            except Exception:
                try:
                    data = json.loads(raw_text)
                except Exception:
                    data = None
        # Defensive scrub: upstream payloads must never carry our credential.
        data = _scrub_value(data, self._token) if data is not None else None
        raw_text = _scrub_text(raw_text, self._token) if raw_text else raw_text
        return ApiResponse(status_code=response.status_code, headers=headers, data=data, text=raw_text)

    def error_from_response(self, response: ApiResponse, *, default_code: str = "upstream_error") -> StudioApiError:
        """Build a :class:`StudioApiError` from a non-2xx response without leaking secrets."""
        data = response.data
        code = default_code
        message = f"Studio API returned HTTP {response.status_code}"
        details: dict[str, Any] = {}
        request_id = response.header("x-request-id")
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, str) and err:
                code = err
                message = str(data.get("message") or data.get("detail") or message)
            elif isinstance(data.get("code"), str) and data["code"]:
                code = data["code"]
                message = str(data.get("message") or message)
                raw_details = data.get("details")
                if isinstance(raw_details, dict):
                    details.update(raw_details)
                if isinstance(data.get("problems"), list):
                    details.setdefault("problems", data["problems"])
            elif isinstance(err, dict):
                code = str(err.get("code") or code)
                message = str(err.get("message") or message)
                raw_details = err.get("details")
                if isinstance(raw_details, dict):
                    details.update(raw_details)
            # Accept the alternate FastAPI / legacy shapes as well:
            #   {"detail": "..."} (HTTPException), {"status": "rejected",
            #   "problems": [...]} (prompt submission examples), and top-level
            #   "fields"/"problems" arrays mirroring ApiError.details.
            if isinstance(data.get("problems"), list):
                details.setdefault("problems", data["problems"])
            if isinstance(data.get("fields"), list):
                details.setdefault("fields", data["fields"])
            detail = data.get("detail")
            if isinstance(detail, str) and detail and (
                message.startswith("Studio API returned HTTP")
                or message == code.replace("_", " ")
            ):
                message = detail
            elif detail is not None:
                details.setdefault("detail", detail)
            if isinstance(data.get("status"), str) and data["status"]:
                details.setdefault("backend_status", data["status"])
            if request_id is None and isinstance(data.get("request_id"), str):
                request_id = data["request_id"]
        details = _scrub_value(details, self._token)
        message = _scrub_text(message, self._token)
        return StudioApiError(
            code,
            message,
            http_status=response.status_code,
            details=details,
            request_id=request_id,
        )

    async def call_api(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any | None = None,
        idempotency_key: str | None = None,
        require_idempotency_key: bool = False,
    ) -> ApiResponse:
        """Send one ``/api/v1`` request and return the parsed :class:`ApiResponse`.

        Used by the expanded MCP tools so every REST endpoint shares a single
        transport path: bearer token in the ``Authorization`` header only,
        optional ``Idempotency-Key`` header, injected ``httpx`` transport in
        tests, and uniform scrubbing of upstream payloads.
        """
        if not isinstance(method, str) or not method.strip():
            raise StudioApiError(
                "invalid_input",
                "method must be a non-empty string",
                details={"field": "method"},
            )
        if not isinstance(path, str) or not path.startswith("/"):
            raise StudioApiError(
                "invalid_input",
                "path must be an absolute API path starting with '/'",
                details={"field": "path"},
            )
        return await self._request(
            method.upper(),
            path,
            params=params,
            json_body=json_body,
            idempotency_key=idempotency_key,
            require_idempotency_key=require_idempotency_key,
            token=self._token,
        )

    def _ensure_ok(
        self,
        response: ApiResponse,
        *,
        default_code: str = "upstream_error",
        not_found_code: str | None = None,
    ) -> Any:
        if response.ok:
            return response.data if response.data is not None else {}
        if response.status_code == 404 and not_found_code:
            err = self.error_from_response(response, default_code="not_found")
            raise StudioApiError(
                not_found_code,
                f"resource not found ({err.code})",
                http_status=404,
                details={"backend_code": err.code, **err.details},
                request_id=err.request_id,
            )
        raise self.error_from_response(response, default_code=default_code)

    # --------------------------------------------------------------- system
    async def health(self) -> Any:
        response = await self._request("GET", "/health", token=self._token)
        return self._ensure_ok(response, default_code="health_unavailable")

    async def system_host(self) -> Any:
        response = await self._request("GET", "/system/host", token=self._token)
        return self._ensure_ok(response, default_code="host_unavailable")

    async def system_disk(self) -> Any:
        response = await self._request("GET", "/system/disk", token=self._token)
        return self._ensure_ok(response, default_code="disk_unavailable")

    async def system_gpu(self) -> Any:
        response = await self._request("GET", "/system/gpu", token=self._token)
        return self._ensure_ok(response, default_code="gpu_unavailable")

    async def gpu_history(
        self,
        *,
        hours: float | None = None,
        limit: int | None = None,
        gpu_index: int | None = None,
    ) -> Any:
        params: dict[str, Any] = {}
        if hours is not None:
            params["hours"] = hours
        if limit is not None:
            params["limit"] = limit
        if gpu_index is not None:
            params["gpu_index"] = gpu_index
        response = await self._request(
            "GET", "/system/gpu/history", params=params or None, token=self._token
        )
        return self._ensure_ok(response, default_code="gpu_history_unavailable")

    async def system_c_scan(self) -> Any:
        response = await self._request("GET", "/system/c-scan", token=self._token)
        return self._ensure_ok(response, default_code="c_scan_unavailable")

    async def c_scan_history(
        self,
        *,
        limit: int | None = None,
        include_findings: bool | None = None,
        alerts_only: bool | None = None,
    ) -> Any:
        params: dict[str, Any] = {}
        if limit is not None:
            params["limit"] = limit
        if include_findings is not None:
            params["include_findings"] = "true" if include_findings else "false"
        if alerts_only is not None:
            params["alerts_only"] = "true" if alerts_only else "false"
        response = await self._request(
            "GET", "/system/c-scan/history", params=params or None, token=self._token
        )
        return self._ensure_ok(response, default_code="c_scan_history_unavailable")

    async def system_backups(self) -> Any:
        response = await self._request("GET", "/system/backups", token=self._token)
        return self._ensure_ok(response, default_code="backups_unavailable")

    async def openapi_summary(self) -> Any:
        response = await self._request("GET", "/system/openapi-summary", token=self._token)
        return self._ensure_ok(response, default_code="openapi_summary_unavailable")

    async def get_usage(self, *, params: Mapping[str, Any] | None = None) -> Any:
        response = await self._request("GET", "/usage", params=params, token=self._token)
        return self._ensure_ok(response, default_code="usage_unavailable")

    # ------------------------------------------------------------ providers/models
    async def get_providers(self) -> Any:
        response = await self._request("GET", "/providers", token=self._token)
        return self._ensure_ok(response, default_code="providers_unavailable")

    async def get_provider_models(self, provider_id: str) -> Any:
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise StudioApiError(
                "invalid_input",
                "provider_id must be a non-empty string",
                details={"field": "provider_id"},
            )
        safe = quote(provider_id, safe="")
        response = await self._request("GET", f"/providers/{safe}/models", token=self._token)
        return self._ensure_ok(response, default_code="models_unavailable")

    # ------------------------------------------------------------ prompt-tasks
    async def list_prompt_tasks(self, *, status: str = "open", limit: int | None = None) -> Any:
        params: dict[str, Any] = {"status": status}
        if limit is not None:
            params["limit"] = limit
        response = await self._request("GET", "/prompt-tasks", params=params, token=self._token)
        return self._ensure_ok(response, default_code="prompt_tasks_unavailable")

    async def get_prompt_task(self, task_id: str) -> Any:
        if not isinstance(task_id, str) or not task_id.strip():
            raise StudioApiError(
                "invalid_input",
                "task_id must be a non-empty string",
                details={"field": "task_id"},
            )
        safe = quote(task_id, safe="")
        response = await self._request("GET", f"/prompt-tasks/{safe}", token=self._token)
        return self._ensure_ok(response, default_code="task_not_found", not_found_code="task_not_found")

    async def claim_prompt_task(
        self, task_id: str, *, idempotency_key: str | None = None
    ) -> Any:
        if not isinstance(task_id, str) or not task_id.strip():
            raise StudioApiError(
                "invalid_input",
                "task_id must be a non-empty string",
                details={"field": "task_id"},
            )
        safe = quote(task_id, safe="")
        response = await self._request(
            "POST",
            f"/prompt-tasks/{safe}/claim",
            idempotency_key=idempotency_key,
            token=self._token,
        )
        return self._ensure_ok(response, default_code="claim_failed")

    async def heartbeat_prompt_task(
        self,
        task_id: str,
        lease_token: str,
        *,
        idempotency_key: str | None = None,
    ) -> Any:
        if not isinstance(task_id, str) or not task_id.strip():
            raise StudioApiError(
                "invalid_input",
                "task_id must be a non-empty string",
                details={"field": "task_id"},
            )
        if not isinstance(lease_token, str) or not lease_token.strip():
            raise StudioApiError(
                "invalid_input",
                "lease_token must be a non-empty string",
                details={"field": "lease_token"},
            )
        safe = quote(task_id, safe="")
        response = await self._request(
            "POST",
            f"/prompt-tasks/{safe}/heartbeat",
            json_body={"lease_token": lease_token},
            idempotency_key=idempotency_key,
            token=self._token,
        )
        return self._ensure_ok(response, default_code="heartbeat_failed")

    async def submit_prompt(
        self,
        task_id: str,
        payload: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> ApiResponse:
        """PUT a prompt submission.

        Returns the raw :class:`ApiResponse` for 200/422/409 so callers can
        surface the backend result verbatim; transport failures still raise.
        """
        if not isinstance(task_id, str) or not task_id.strip():
            raise StudioApiError(
                "invalid_input",
                "task_id must be a non-empty string",
                details={"field": "task_id"},
            )
        safe = quote(task_id, safe="")
        return await self._request(
            "PUT",
            f"/prompt-tasks/{safe}",
            json_body=dict(payload),
            idempotency_key=idempotency_key,
            require_idempotency_key=True,
            token=self._token,
        )

    # -------------------------------------------------------------------- jobs
    async def list_jobs(self, *, status: str | None = None) -> Any:
        params: dict[str, Any] = {}
        if status:
            params["status"] = status
        response = await self._request("GET", "/jobs", params=params or None, token=self._token)
        return self._ensure_ok(response, default_code="jobs_unavailable")

    async def get_job(self, job_id: str) -> Any:
        if not isinstance(job_id, str) or not job_id.strip():
            raise StudioApiError(
                "invalid_input",
                "job_id must be a non-empty string",
                details={"field": "job_id"},
            )
        safe = quote(job_id, safe="")
        response = await self._request("GET", f"/jobs/{safe}", token=self._token)
        return self._ensure_ok(response, default_code="job_unavailable", not_found_code="job_not_found")

    # ------------------------------------------------------------------ events
    async def events_since(self, since: int = 0, *, timeout: float = 0.0) -> dict[str, Any]:
        """Fetch one bounded batch of events with ``cursor > since``.

        Uses ``GET /events?since=<cursor>&timeout=<seconds>`` (SSE or JSON).
        Never waits more than :data:`MAX_WAIT_SECONDS` on the server side.
        """
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise StudioApiError(
                "invalid_input",
                "since must be a non-negative integer cursor",
                details={"field": "since"},
            )
        wait = float(timeout) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) else 0.0
        wait = max(0.0, min(wait, self.max_wait_seconds))
        response = await self._request(
            "GET",
            "/events",
            params={"since": since, "timeout": wait},
            accept="text/event-stream",
            timeout=self._timeout_for_wait(wait),
            token=self._token,
        )
        if response.status_code == 410:
            err = self.error_from_response(response, default_code="cursor_expired")
            raise StudioApiError(
                "cursor_expired",
                "event cursor has expired; refetch a snapshot before continuing",
                http_status=410,
                details={"since": since, "recovery": "refetch_snapshot", "backend_code": err.code},
                request_id=err.request_id,
            )
        if not response.ok:
            raise self.error_from_response(response, default_code="events_unavailable")
        return self._parse_event_batch(response, since=since, requested_timeout=wait)

    def _parse_event_batch(
        self, response: ApiResponse, *, since: int, requested_timeout: float
    ) -> dict[str, Any]:
        content_type = response.header("content-type") or ""
        raw_events: list[Any] = []
        batch_cursor: int | None = None
        if "text/event-stream" in content_type.lower():
            raw_events = _parse_sse_events(response.text or "")
        elif response.data is not None:
            data = response.data
            if isinstance(data, dict):
                if isinstance(data.get("events"), list):
                    raw_events = data["events"]
                    batch_cursor = _coerce_cursor(data.get("cursor"))
                elif data.get("type") or data.get("cursor") is not None:
                    raw_events = [data]
                else:
                    raw_events = []
            elif isinstance(data, list):
                raw_events = data
        events: list[dict[str, Any]] = []
        next_cursor = since
        if batch_cursor is not None and batch_cursor > next_cursor:
            next_cursor = batch_cursor
        for raw in raw_events:
            event = _normalize_event(raw, None)
            if event is None:
                continue
            cursor = _coerce_cursor(event.get("cursor"))
            if cursor is not None:
                if cursor <= since:
                    continue
                next_cursor = max(next_cursor, cursor)
            events.append(event)
        events.sort(key=lambda e: _coerce_cursor(e.get("cursor")) or 0)
        return {
            "since": since,
            "cursor": next_cursor,
            "events": events,
            "timed_out": not events,
            "timeout_seconds": requested_timeout,
        }

    async def wait_for_events(
        self,
        *,
        since: int = 0,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        event_types: list[str] | None = None,
        max_polls: int = MAX_PAGE_LIMIT,
    ) -> dict[str, Any]:
        """Bounded long-poll for events.

        Total waiting never exceeds ``min(timeout, 25)`` seconds and the loop is
        additionally capped at ``max_polls`` so a misbehaving backend can never
        block an agent indefinitely. Returns events plus the next cursor
        (``since`` unchanged when nothing arrived).
        """
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise StudioApiError(
                "invalid_input",
                "since must be a non-negative integer cursor",
                details={"field": "since"},
            )
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise StudioApiError(
                "invalid_input",
                "timeout must be a number of seconds",
                details={"field": "timeout"},
            )
        timeout = float(timeout)
        if timeout < 0:
            raise StudioApiError(
                "invalid_input",
                "timeout must be >= 0",
                details={"field": "timeout"},
            )
        allowed = self.max_wait_seconds
        effective_timeout = min(timeout, allowed)
        clamped = timeout > allowed
        wanted = set(event_types) if event_types else None
        deadline = self._clock() + effective_timeout
        cursor = since
        collected: list[dict[str, Any]] = []
        polls = 0
        timed_out = False
        while True:
            remaining = deadline - self._clock()
            if polls > 0 and remaining <= 0:
                timed_out = True
                break
            per_request = max(0.0, min(remaining, effective_timeout)) if polls > 0 else effective_timeout
            batch = await self.events_since(cursor, timeout=per_request)
            polls += 1
            batch_events = batch["events"]
            cursor = max(cursor, int(batch["cursor"]))
            if batch_events:
                for event in batch_events:
                    if wanted is None or str(event.get("type", "")) in wanted:
                        collected.append(event)
                timed_out = False
                break
            remaining = deadline - self._clock()
            if remaining <= 0 or polls >= max_polls:
                timed_out = True
                break
            await self._sleep(min(0.25, max(0.0, remaining)))
        return {
            "since": since,
            "cursor": cursor,
            "events": collected,
            "timed_out": timed_out,
            "timeout_seconds": effective_timeout,
            "timeout_clamped": clamped,
            "polls": polls,
        }
