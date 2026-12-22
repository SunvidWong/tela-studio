"""Synchronous stdlib-only client for the Tela Studio REST API.

The client wraps a curated subset of the ``/api/v1`` OpenAPI surface used by
agents and operations tooling: health/status, series/episodes (read + create),
script read/write, render submit/poll/cancel, QA (review queue + episode audit
report), delivery + Resolve export, webhook outbox, GPU/system and ops runs,
system status/GPU history/C: scan history/OpenAPI summary, Resolve Bridge auto
runs, A/B blind review sessions and character similarity.

Design highlights:

- Bearer token only in the ``Authorization`` header, never in URLs, logs,
  ``repr()`` or error payloads (upstream payloads are defensively scrubbed).
- One error hierarchy (:class:`~tela_studio.errors.TelaStudioError`) carrying
  the API ``code`` / ``details`` / ``request_id`` / HTTP status.
- Bounded retries with exponential backoff and ``Retry-After`` support. Only
  ``GET``/``HEAD`` requests, or writes carrying an ``Idempotency-Key``, are
  retried so non-idempotent writes are never silently replayed.
- Offset/limit pagination helpers (:class:`Page`, :meth:`Client.iter_assets`)
  reading ``X-Total-Count`` / ``X-Next-Offset`` headers.
- Wrapped methods (``_json``) require JSON 2xx responses and surface
  malformed/non-JSON bodies as ``ApiError(invalid_response)``. The low-level
  :meth:`Client.request` defaults to ``expect_json=False`` and returns raw
  ``body`` / ``text`` / ``headers`` so binary content, SVG thumbnails and SSE
  endpoints remain reachable; pass ``expect_json=True`` for strict parsing.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from .errors import (
    ApiError,
    TelaStudioError,
    TransportError,
    WaitTimeoutError,
)
from .transport import (
    HttpResponse,
    HttpTransport,
    TransportSendError,
    UrllibTransport,
    normalize_headers,
)

DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1"
DEFAULT_TIMEOUT = 10.0
DEFAULT_RETRIES = 2
DEFAULT_RETRY_BACKOFF = 0.5
DEFAULT_RETRY_BACKOFF_MAX = 8.0
DEFAULT_RETRY_STATUSES = (408, 429, 502, 503, 504)
MAX_RETRY_AFTER_SECONDS = 30.0
DEFAULT_TERMINAL_JOB_STATES = frozenset(
    {"succeeded", "failed", "parked", "cancelled"}
)
DEFAULT_WAIT_TIMEOUT = 300.0
DEFAULT_POLL_INTERVAL = 1.0
USER_AGENT = "tela-studio-sdk/0.1.0"

_UNSET = object()
_SAFE_RETRY_METHODS = frozenset({"GET", "HEAD"})
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


def normalize_base_url(base_url: str | None) -> str:
    """Normalize a Studio base URL.

    A bare origin (``http://127.0.0.1:8000``) is completed with the ``/api/v1``
    prefix; an explicit path (``…/api/v1``) is kept with trailing slashes
    stripped. Query/fragment parts are discarded.
    """

    raw = (base_url or DEFAULT_BASE_URL).strip()
    if not raw:
        raw = DEFAULT_BASE_URL
    parsed = urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("base_url must be an absolute http(s) URL")
    path = parsed.path.rstrip("/")
    if not path:
        path = "/api/v1"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _scrub_text(text: str, token: str | None) -> str:
    if not isinstance(text, str):
        return text
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", text)
    if token:
        cleaned = cleaned.replace(token, "[REDACTED]")
    return cleaned


def _scrub_value(value: Any, token: str | None) -> Any:
    if not token:
        return value
    if isinstance(value, str):
        return _scrub_text(value, token)
    if isinstance(value, Mapping):
        return {key: _scrub_value(item, token) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_value(item, token) for item in value]
    return value


def _compact(params: Mapping[str, Any] | None) -> dict[str, Any]:
    if not params:
        return {}
    return {key: value for key, value in params.items() if value is not None}


def _encode_params(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    pairs: list[tuple[str, str]] = []
    for key, value in params.items():
        if value is None:
            continue
        values = list(value) if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if item is None:
                continue
            if isinstance(item, bool):
                pairs.append((str(key), "true" if item else "false"))
            else:
                pairs.append((str(key), str(item)))
    return urlencode(pairs)


def _parse_json(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _is_json_content_type(value: str | None) -> bool:
    if not value:
        return False
    media_type = value.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


def _int_header(headers: Mapping[str, str], name: str) -> int | None:
    raw = headers.get(name.lower())
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except ValueError:
        return None


def _require_segment(value: Any, field_name: str) -> str:
    if value is None or isinstance(value, bool):
        raise TelaStudioError(
            "invalid_input",
            f"{field_name} is required",
            details={"field": field_name},
        )
    text = str(value).strip()
    if not text:
        raise TelaStudioError(
            "invalid_input",
            f"{field_name} must be a non-empty string",
            details={"field": field_name},
        )
    return quote(text, safe="")


def _validate_idempotency_key(idempotency_key: str | None) -> str | None:
    if idempotency_key is None:
        return None
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise TelaStudioError(
            "invalid_input",
            "idempotency_key must be a non-empty string",
            details={"field": "idempotency_key"},
        )
    if len(idempotency_key) > 256:
        raise TelaStudioError(
            "invalid_input",
            "idempotency_key must be at most 256 characters",
            details={"field": "idempotency_key"},
        )
    return idempotency_key


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    value = raw.strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        seconds = (parsed - datetime.now(UTC)).total_seconds()
    if seconds != seconds or seconds < 0:
        return 0.0
    return min(seconds, MAX_RETRY_AFTER_SECONDS)


@dataclass
class ApiResponse:
    """Parsed HTTP response from the Studio API."""

    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    data: Any = None
    text: str = ""
    body: bytes = b""

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def content(self) -> bytes:
        """Alias for raw :attr:`body` bytes (useful for binary downloads)."""

        return self.body

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


@dataclass
class Page:
    """One page of an offset/limit list endpoint."""

    items: list[Any] = field(default_factory=list)
    total: int | None = None
    limit: int | None = None
    offset: int = 0
    next_offset: int | None = None

    @property
    def has_more(self) -> bool:
        return self.next_offset is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": list(self.items),
            "total": self.total,
            "limit": self.limit,
            "offset": self.offset,
            "next_offset": self.next_offset,
            "has_more": self.has_more,
        }


class Client:
    """Synchronous client for the Tela Studio REST API.

    Parameters
    ----------
    base_url:
        API root including ``/api/v1`` (a bare origin is completed with
        ``/api/v1``). Defaults to ``http://127.0.0.1:8000/api/v1``.
    token:
        API key sent as ``Authorization: Bearer <token>``. Never logged.
    timeout:
        Default per-request timeout in seconds.
    retries:
        Maximum retry attempts after the first try for retryable requests.
    retry_backoff / retry_backoff_max:
        Exponential backoff base and cap in seconds.
    retry_statuses:
        HTTP statuses eligible for retry (default 429/502/503/504).
    transport:
        Injected :class:`~tela_studio.transport.HttpTransport` (tests).
    sleep / clock:
        Injectable sleep/monotonic clock (tests avoid real waiting).
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        retry_backoff: float = DEFAULT_RETRY_BACKOFF,
        retry_backoff_max: float = DEFAULT_RETRY_BACKOFF_MAX,
        retry_statuses: tuple[int, ...] | list[int] = DEFAULT_RETRY_STATUSES,
        transport: HttpTransport | None = None,
        sleep: Callable[[float], Any] | None = None,
        clock: Callable[[], float] | None = None,
        user_agent: str = USER_AGENT,
    ) -> None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("timeout must be a positive number of seconds")
        if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
            raise ValueError("retries must be a non-negative integer")
        if retry_backoff < 0 or retry_backoff_max < 0:
            raise ValueError("retry backoff values must be non-negative")
        self.base_url = normalize_base_url(base_url)
        self._token: str | None = (
            token.strip() if isinstance(token, str) and token.strip() else None
        )
        self.timeout = float(timeout)
        self.retries = int(retries)
        self.retry_backoff = float(retry_backoff)
        self.retry_backoff_max = float(retry_backoff_max)
        self.retry_statuses = frozenset(int(status) for status in retry_statuses)
        self.user_agent = user_agent
        self._transport: HttpTransport = transport or UrllibTransport()
        self._sleep: Callable[[float], Any] = sleep or time.sleep
        self._clock: Callable[[], float] = clock or time.monotonic

    # ------------------------------------------------------------------ config
    @classmethod
    def from_env(cls, **overrides: Any) -> Client:
        """Build a client from environment variables.

        Reads ``TELA_STUDIO_URL`` (or ``TELA_STUDIO_API_URL`` /
        ``TELA_STUDIO_BASE_URL``), ``TELA_STUDIO_TOKEN``, optional
        ``TELA_STUDIO_TIMEOUT`` and ``TELA_STUDIO_RETRIES``. Keyword overrides
        (including ``None``) replace environment values.
        """

        base_url = (
            os.environ.get("TELA_STUDIO_URL")
            or os.environ.get("TELA_STUDIO_API_URL")
            or os.environ.get("TELA_STUDIO_BASE_URL")
            or DEFAULT_BASE_URL
        )
        token = os.environ.get("TELA_STUDIO_TOKEN") or None
        kwargs: dict[str, Any] = {"base_url": base_url, "token": token}
        raw_timeout = os.environ.get("TELA_STUDIO_TIMEOUT")
        if raw_timeout:
            try:
                parsed_timeout = float(raw_timeout)
            except ValueError:
                parsed_timeout = 0.0
            if parsed_timeout > 0:
                kwargs["timeout"] = parsed_timeout
        raw_retries = os.environ.get("TELA_STUDIO_RETRIES")
        if raw_retries is not None and raw_retries.strip():
            try:
                parsed_retries = int(raw_retries.strip())
            except ValueError:
                parsed_retries = -1
            if parsed_retries >= 0:
                kwargs["retries"] = parsed_retries
        for key, value in overrides.items():
            if value is not None:
                kwargs[key] = value
        return cls(**kwargs)

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    def __repr__(self) -> str:
        return (
            f"Client(base_url={self.base_url!r}, has_token={self.has_token}, "
            f"timeout={self.timeout}, retries={self.retries})"
        )

    __str__ = __repr__

    # ---------------------------------------------------------------- transport
    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def _headers(
        self,
        *,
        idempotency_key: str | None = None,
        has_json_body: bool = False,
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if has_json_body:
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _api_error(
        self, response: HttpResponse, *, method: str, path: str
    ) -> ApiError:
        headers = normalize_headers(response.headers)
        text = response.text
        data = _parse_json(text)
        code = f"http_{response.status_code}"
        message = f"Tela Studio API returned HTTP {response.status_code}"
        details: dict[str, Any] = {}
        request_id = headers.get("x-request-id")
        if isinstance(data, dict):
            raw_code = data.get("code")
            if isinstance(raw_code, str) and raw_code:
                code = raw_code
            raw_message = data.get("message") or data.get("detail")
            if isinstance(raw_message, str) and raw_message:
                message = raw_message
            elif raw_message is not None:
                details["detail"] = raw_message
            raw_details = data.get("details")
            if isinstance(raw_details, Mapping):
                details.update(raw_details)
            if isinstance(data.get("fields"), list):
                details.setdefault("fields", data["fields"])
            if isinstance(data.get("problems"), list):
                details.setdefault("problems", data["problems"])
            body_request_id = data.get("request_id")
            if isinstance(body_request_id, str) and body_request_id:
                request_id = body_request_id
        token = self._token
        if data is None and text.strip() and response.status_code >= 500:
            details.setdefault("body", _scrub_text(text, token)[:500])
        return ApiError(
            _scrub_text(code, token),
            _scrub_text(message, token),
            status_code=response.status_code,
            details=_scrub_value(details, token),
            request_id=_scrub_text(request_id, token) if request_id else None,
            method=method,
            path=path,
        )

    def _retry_delay(self, headers: Mapping[str, str], attempt: int) -> float:
        retry_after = _parse_retry_after(headers.get("retry-after"))
        if retry_after is not None:
            return min(retry_after, MAX_RETRY_AFTER_SECONDS)
        delay = self.retry_backoff * (2**attempt)
        return min(delay, self.retry_backoff_max)

    def _response(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = _UNSET,
        idempotency_key: str | None = None,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> ApiResponse:
        method_upper = method.upper()
        if not path.startswith("/"):
            raise TelaStudioError(
                "invalid_input",
                "path must be an absolute API path starting with '/'",
                details={"field": "path"},
                method=method_upper,
                path=path,
            )
        key = _validate_idempotency_key(idempotency_key)
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
                raise TelaStudioError(
                    "invalid_input",
                    "timeout must be a positive number of seconds",
                    details={"field": "timeout"},
                )
            request_timeout = float(timeout)
        else:
            request_timeout = self.timeout
        query = _encode_params(params)
        url = self._url(path)
        if query:
            url = f"{url}?{query}"
        has_body = json_body is not _UNSET
        body: bytes | None = None
        if has_body:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        headers = self._headers(idempotency_key=key, has_json_body=has_body)
        retryable = method_upper in _SAFE_RETRY_METHODS or key is not None
        max_attempts = (self.retries if retryable else 0) + 1
        endpoint = f"{method_upper} {path}"
        for attempt in range(max_attempts):
            last_attempt = attempt + 1 >= max_attempts
            try:
                raw_response = self._transport.send(
                    method_upper, url, headers, body, request_timeout
                )
            except (TransportSendError, TimeoutError, OSError) as exc:
                is_timeout = isinstance(exc, TimeoutError) or bool(
                    getattr(exc, "timeout", False)
                )
                if not last_attempt:
                    self._sleep(self._retry_delay({}, attempt))
                    continue
                code = "upstream_timeout" if is_timeout else "upstream_unreachable"
                message = (
                    "Tela Studio request timed out"
                    if is_timeout
                    else f"Tela Studio transport error ({type(exc).__name__})"
                )
                raise TransportError(
                    code,
                    message,
                    details={"endpoint": endpoint, "attempts": attempt + 1},
                    method=method_upper,
                    path=path,
                ) from None
            headers_norm = normalize_headers(raw_response.headers)
            if not (200 <= raw_response.status_code < 300):
                if (
                    not last_attempt
                    and raw_response.status_code in self.retry_statuses
                ):
                    self._sleep(self._retry_delay(headers_norm, attempt))
                    continue
                raise self._api_error(raw_response, method=method_upper, path=path)
            token = self._token
            raw_body = raw_response.body
            if token:
                token_bytes = token.encode("utf-8")
                if token_bytes and token_bytes in raw_body:
                    raw_body = raw_body.replace(token_bytes, b"[REDACTED]")
            if raw_response.status_code in (204, 205) or (
                method_upper == "HEAD" and not raw_body
            ):
                data: Any = None
                text = ""
                raw_body = b""
            else:
                text = raw_body.decode("utf-8", errors="replace")
                content_type = headers_norm.get("content-type")
                json_content_type = _is_json_content_type(content_type)
                if expect_json:
                    if not text.strip():
                        raise ApiError(
                            "invalid_response",
                            "Tela Studio API returned an empty response body",
                            status_code=raw_response.status_code,
                            details={"content_type": content_type},
                            method=method_upper,
                            path=path,
                        )
                    if content_type is not None and not json_content_type:
                        raise ApiError(
                            "invalid_response",
                            "Tela Studio API returned a non-JSON response"
                            + (f" ({content_type})" if content_type else ""),
                            status_code=raw_response.status_code,
                            details={"content_type": content_type},
                            method=method_upper,
                            path=path,
                        )
                    try:
                        data = json.loads(text)
                    except ValueError:
                        excerpt = _scrub_text(text, token)[:500]
                        raise ApiError(
                            "invalid_response",
                            "Tela Studio API returned invalid JSON",
                            status_code=raw_response.status_code,
                            details={
                                "content_type": content_type,
                                "body": excerpt,
                            },
                            method=method_upper,
                            path=path,
                        ) from None
                else:
                    # Low-level request(): keep raw bytes/text; opportunistically
                    # parse JSON when the content type says so, never raise.
                    data = None
                    if json_content_type and text.strip():
                        try:
                            data = json.loads(text)
                        except ValueError:
                            data = None
            if token:
                data = _scrub_value(data, token)
                if token in text or "bearer" in text.lower():
                    text = _scrub_text(text, token)
            return ApiResponse(
                status_code=raw_response.status_code,
                headers=headers_norm,
                data=data,
                text=text,
                body=raw_body,
            )
        raise AssertionError("unreachable retry loop exit")  # pragma: no cover

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = _UNSET,
        idempotency_key: str | None = None,
        timeout: float | None = None,
        expect_json: bool = False,
    ) -> ApiResponse:
        """Send one request and return a low-level :class:`ApiResponse`.

        Public escape hatch for endpoints not wrapped explicitly; non-2xx
        responses raise :class:`ApiError`. By default (``expect_json=False``)
        any 2xx body is accepted and exposed raw as ``response.body`` bytes,
        ``response.text`` and normalized ``response.headers`` (JSON bodies are
        still parsed into ``response.data`` when the content type is JSON) so
        SVG thumbnails, file downloads and SSE streams work. Pass
        ``expect_json=True`` to enforce the same strict JSON validation used
        by the wrapped methods (``invalid_response`` on non-JSON/empty/bad
        JSON bodies, with 204/205/empty HEAD exceptions).
        """

        return self._response(
            method,
            path,
            params=params,
            json_body=json_body,
            idempotency_key=idempotency_key,
            timeout=timeout,
            expect_json=expect_json,
        )

    def _json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any = _UNSET,
        idempotency_key: str | None = None,
        timeout: float | None = None,
    ) -> Any:
        response = self._response(
            method,
            path,
            params=params,
            json_body=json_body,
            idempotency_key=idempotency_key,
            timeout=timeout,
        )
        return response.data if response.data is not None else {}

    # ------------------------------------------------------------ system / ops
    def health(self) -> dict[str, Any]:
        """``GET /health`` (unauthenticated health probe)."""

        return self._json("GET", "/health")

    def status(self) -> dict[str, Any]:
        """Aggregate ``GET /health`` and ``GET /system/host``."""

        return {"health": self.health(), "host": self._json("GET", "/system/host")}

    def get_gpu(self) -> dict[str, Any]:
        """``GET /system/gpu`` read-only live GPU metrics (unknown if no GPU)."""

        return self._json("GET", "/system/gpu")

    def list_gpu_leases(
        self,
        *,
        state: str | None = None,
        job_type: str | None = None,
        active: bool | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """``GET /gpu/leases`` read-only GPU lease listing."""

        params = _compact(
            {
                "state": state,
                "job_type": job_type,
                "active": active,
                "limit": limit,
            }
        )
        return self._json("GET", "/gpu/leases", params=params)

    def list_ops_runs(
        self,
        *,
        kind: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """``GET /system/ops/runs`` recent c-scan/backup ops runs."""

        params = _compact({"kind": kind, "limit": limit})
        return self._json("GET", "/system/ops/runs", params=params)

    def get_ops_run(self, run_id: str) -> dict[str, Any]:
        """``GET /system/ops/runs/{run_id}`` single ops run receipt."""

        segment = _require_segment(run_id, "run_id")
        return self._json("GET", f"/system/ops/runs/{segment}")

    def get_system_status(self, *, recent_limit: int | None = None) -> dict[str, Any]:
        """``GET /system/status`` aggregate read-only system/ops snapshot."""

        params = _compact({"recent_limit": recent_limit})
        return self._json("GET", "/system/status", params=params)

    def get_system_disk(self) -> dict[str, Any]:
        """``GET /system/disk`` read-only data_root disk usage."""

        return self._json("GET", "/system/disk")

    def get_system_gpu(self) -> dict[str, Any]:
        """``GET /system/gpu`` read-only live GPU metrics (alias of ``get_gpu``)."""

        return self.get_gpu()

    def get_gpu_history(
        self,
        *,
        hours: float | None = None,
        limit: int | None = None,
        gpu_index: int | None = None,
    ) -> dict[str, Any]:
        """``GET /system/gpu/history`` stored GPU metrics time series."""

        params = _compact({"hours": hours, "limit": limit, "gpu_index": gpu_index})
        return self._json("GET", "/system/gpu/history", params=params)

    def get_c_scan_status(self) -> dict[str, Any]:
        """``GET /system/c-scan`` read-only C: scan baseline/allowlist summary."""

        return self._json("GET", "/system/c-scan")

    def get_c_scan_history(
        self,
        *,
        limit: int | None = None,
        include_findings: bool | None = None,
        alerts_only: bool | None = None,
    ) -> dict[str, Any]:
        """``GET /system/c-scan/history`` stored scan history, diff and alerts."""

        params = _compact(
            {
                "limit": limit,
                "include_findings": include_findings,
                "alerts_only": alerts_only,
            }
        )
        return self._json("GET", "/system/c-scan/history", params=params)

    def get_openapi_summary(self) -> dict[str, Any]:
        """``GET /system/openapi-summary`` path/operation counts and groups."""

        return self._json("GET", "/system/openapi-summary")

    def list_system_backups(self) -> dict[str, Any]:
        """``GET /system/backups`` backup receipt summary (``status=none`` if empty)."""

        return self._json("GET", "/system/backups")

    # --------------------------------------------------------- series / episodes
    def list_series(self) -> list[dict[str, Any]]:
        """``GET /series``."""

        return self._json("GET", "/series")

    def create_series(
        self,
        name: str,
        *,
        idempotency_key: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """``POST /series`` (201). Extra keyword fields map to ``SeriesCreate``."""

        body = {"name": name, **_compact(fields)}
        return self._json(
            "POST",
            "/series",
            json_body=body,
            idempotency_key=idempotency_key,
        )

    def get_series(self, series_id: str) -> dict[str, Any]:
        """``GET /series/{series_id}``."""

        segment = _require_segment(series_id, "series_id")
        return self._json("GET", f"/series/{segment}")

    def list_episodes(self, series_id: str) -> list[dict[str, Any]]:
        """``GET /series/{series_id}/episodes``."""

        segment = _require_segment(series_id, "series_id")
        return self._json("GET", f"/series/{segment}/episodes")

    def create_episode(
        self,
        series_id: str,
        *,
        idempotency_key: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """``POST /series/{series_id}/episodes`` (201)."""

        segment = _require_segment(series_id, "series_id")
        return self._json(
            "POST",
            f"/series/{segment}/episodes",
            json_body=_compact(fields),
            idempotency_key=idempotency_key,
        )

    def get_episode(self, episode_id: str) -> dict[str, Any]:
        """``GET /episodes/{episode_id}``."""

        segment = _require_segment(episode_id, "episode_id")
        return self._json("GET", f"/episodes/{segment}")

    def get_script(self, episode_id: str) -> dict[str, Any]:
        """``GET /episodes/{episode_id}/script`` current script/storyboard."""

        segment = _require_segment(episode_id, "episode_id")
        return self._json("GET", f"/episodes/{segment}/script")

    def put_script(
        self,
        episode_id: str,
        script: Mapping[str, Any],
        *,
        expected_version: int,
        source: str = "manual",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``PUT /episodes/{episode_id}/script`` optimistic-locked write."""

        segment = _require_segment(episode_id, "episode_id")
        body = {
            "expected_version": expected_version,
            "source": source,
            "script": dict(script),
        }
        return self._json(
            "PUT",
            f"/episodes/{segment}/script",
            json_body=body,
            idempotency_key=idempotency_key,
        )

    # ------------------------------------------------------------ render / jobs
    def submit_render(
        self,
        prompt: str,
        *,
        type: str = "video",
        idempotency_key: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """``POST /renders`` (202) free render; returns job + render metadata."""

        body = {"type": type, "prompt": prompt, **_compact(fields)}
        return self._json(
            "POST",
            "/renders",
            json_body=body,
            idempotency_key=idempotency_key,
        )

    def get_render(self, render_id: str) -> dict[str, Any]:
        """``GET /renders/{render_id}``."""

        segment = _require_segment(render_id, "render_id")
        return self._json("GET", f"/renders/{segment}")

    def get_job(self, job_id: str) -> dict[str, Any]:
        """``GET /jobs/{job_id}`` (job + render + events)."""

        segment = _require_segment(job_id, "job_id")
        return self._json("GET", f"/jobs/{segment}")

    def cancel_job(
        self,
        job_id: str,
        *,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """``POST /jobs/{job_id}/cancel`` (optional optimistic version)."""

        segment = _require_segment(job_id, "job_id")
        body = (
            {"expected_version": expected_version}
            if expected_version is not None
            else _UNSET
        )
        return self._json("POST", f"/jobs/{segment}/cancel", json_body=body)

    def wait_for_job(
        self,
        job_id: str,
        *,
        timeout: float = DEFAULT_WAIT_TIMEOUT,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        terminal_states: frozenset[str] = DEFAULT_TERMINAL_JOB_STATES,
    ) -> dict[str, Any]:
        """Poll ``GET /jobs/{job_id}`` until a terminal status or ``timeout``.

        Returns the final job document (including ``failed``/``cancelled``
        jobs); raises :class:`WaitTimeoutError` when the deadline passes first.
        """

        if timeout < 0:
            raise TelaStudioError(
                "invalid_input",
                "timeout must be >= 0",
                details={"field": "timeout"},
            )
        if poll_interval <= 0:
            raise TelaStudioError(
                "invalid_input",
                "poll_interval must be > 0",
                details={"field": "poll_interval"},
            )
        deadline = self._clock() + float(timeout)
        while True:
            job = self.get_job(job_id)
            status = str(job.get("status") or "").lower() if isinstance(job, dict) else ""
            if status in terminal_states:
                return job
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise WaitTimeoutError(
                    str(job_id), last_status=status or None, timeout=float(timeout)
                )
            self._sleep(min(float(poll_interval), remaining))

    # -------------------------------------------------------------------- QA
    def review_queue(
        self,
        *,
        subject_type: str | None = None,
        gate: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """``GET /reviews/queue`` filtered by subject/gate/status."""

        params = _compact(
            {"subject_type": subject_type, "gate": gate, "status": status}
        )
        return self._json("GET", "/reviews/queue", params=params)

    def get_audit_report(self, episode_id: str) -> dict[str, Any]:
        """``GET /episodes/{episode_id}/audit-report`` QA/gate summary."""

        segment = _require_segment(episode_id, "episode_id")
        return self._json("GET", f"/episodes/{segment}/audit-report")

    # --------------------------------------------------- blind review sessions
    def create_blind_review(
        self,
        pairs: list[Mapping[str, Any]],
        *,
        title: str | None = None,
        job_id: str | None = None,
        skill_id: str | None = None,
        series_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``POST /training/blind-reviews`` (201) organizer session creation.

        ``pairs`` entries map ``BlindReviewPairIn`` (``base_image`` and
        ``candidate_image`` data_root-relative paths, optional ``id``/``prompt``).
        The server generates the hidden A/B salt and never returns it.
        """

        body = {
            "pairs": [dict(pair) for pair in pairs],
            **_compact({"title": title, "job_id": job_id, "skill_id": skill_id, "series_id": series_id}),
        }
        return self._json(
            "POST",
            "/training/blind-reviews",
            json_body=body,
            idempotency_key=idempotency_key,
        )

    def get_blind_review(self, session_id: str) -> dict[str, Any]:
        """``GET /training/blind-reviews/{session_id}`` organizer view."""

        segment = _require_segment(session_id, "session_id")
        return self._json("GET", f"/training/blind-reviews/{segment}")

    def next_blind_review_item(self, session_id: str) -> dict[str, Any]:
        """``POST /training/blind-reviews/{session_id}/next`` next opaque A/B item."""

        segment = _require_segment(session_id, "session_id")
        return self._json("POST", f"/training/blind-reviews/{segment}/next")

    def get_blind_review_image(
        self,
        session_id: str,
        item_id: str,
        side: str,
    ) -> bytes:
        """``GET /training/blind-reviews/{s}/items/{i}/image/{side}`` raw image bytes."""

        session = _require_segment(session_id, "session_id")
        item = _require_segment(item_id, "item_id")
        side_segment = _require_segment(side, "side")
        response = self._response(
            "GET",
            f"/training/blind-reviews/{session}/items/{item}/image/{side_segment}",
            expect_json=False,
        )
        return response.body

    def submit_blind_review_vote(
        self,
        session_id: str,
        item_id: str,
        vote: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``POST /training/blind-reviews/{session_id}/votes`` one vote per item."""

        segment = _require_segment(session_id, "session_id")
        body = {"item_id": item_id, "vote": vote}
        return self._json(
            "POST",
            f"/training/blind-reviews/{segment}/votes",
            json_body=body,
            idempotency_key=idempotency_key,
        )

    def close_blind_review(
        self,
        session_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``POST /training/blind-reviews/{session_id}/close`` (idempotent)."""

        segment = _require_segment(session_id, "session_id")
        return self._json(
            "POST",
            f"/training/blind-reviews/{segment}/close",
            idempotency_key=idempotency_key,
        )

    def get_blind_review_aggregate(
        self,
        session_id: str,
        *,
        include_unblinded: bool | None = None,
    ) -> dict[str, Any]:
        """``GET /training/blind-reviews/{id}/aggregate`` provisional aggregate."""

        segment = _require_segment(session_id, "session_id")
        params = _compact({"include_unblinded": include_unblinded})
        return self._json(
            "GET",
            f"/training/blind-reviews/{segment}/aggregate",
            params=params,
        )

    # ------------------------------------------------------------ library cards
    def character_similarity(
        self,
        character_id: str,
        *,
        candidate_ids: list[str] | None = None,
        threshold: float | None = None,
        mode: str | None = None,
        include_details: bool | None = None,
    ) -> dict[str, Any]:
        """``POST /library/characters/{character_id}/similarity`` (produce|admin)."""

        segment = _require_segment(character_id, "character_id")
        body = _compact(
            {
                "candidate_ids": list(candidate_ids) if candidate_ids is not None else None,
                "threshold": threshold,
                "mode": mode,
                "include_details": include_details,
            }
        )
        return self._json(
            "POST",
            f"/library/characters/{segment}/similarity",
            json_body=body,
        )

    # -------------------------------------------------------- delivery / export
    def deliver(
        self,
        episode_id: str,
        *,
        idempotency_key: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """``POST /episodes/{episode_id}/deliver``.

        ``fields`` mirror ``DeliverRequest`` (``cut_id``, ``mode``,
        ``template``, ``fps``, ``fit``, ``burn_in``, ``include_stems``,
        ``force_reassemble``, ``note``); ``None`` values are omitted.
        """

        segment = _require_segment(episode_id, "episode_id")
        return self._json(
            "POST",
            f"/episodes/{segment}/deliver",
            json_body=_compact(fields),
            idempotency_key=idempotency_key,
        )

    def resolve_export(
        self,
        episode_id: str,
        *,
        format: str = "fcpxml",
        force: bool = False,
        cut_id: str | None = None,
    ) -> dict[str, Any]:
        """``GET /episodes/{episode_id}/resolve-export`` FCPXML/EDL export."""

        segment = _require_segment(episode_id, "episode_id")
        params = _compact(
            {
                "format": format,
                "force": True if force else None,
                "cut_id": cut_id,
            }
        )
        return self._json("GET", f"/episodes/{segment}/resolve-export", params=params)

    def get_resolve_bridge_auto(
        self,
        episode_id: str,
        *,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """``GET /episodes/{episode_id}/resolve-bridge/auto`` auto-run list."""

        segment = _require_segment(episode_id, "episode_id")
        params = _compact({"limit": limit})
        return self._json(
            "GET",
            f"/episodes/{segment}/resolve-bridge/auto",
            params=params,
        )

    def retry_resolve_bridge_auto(
        self,
        episode_id: str,
        run_id: str,
    ) -> dict[str, Any]:
        """``POST /episodes/{episode_id}/resolve-bridge/auto/{run_id}/retry`` (202)."""

        episode = _require_segment(episode_id, "episode_id")
        run = _require_segment(run_id, "run_id")
        return self._json(
            "POST",
            f"/episodes/{episode}/resolve-bridge/auto/{run}/retry",
        )

    # ----------------------------------------------------------------- webhooks
    def list_webhook_outbox(
        self,
        *,
        status: str | None = None,
        episode_id: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """``GET /webhooks/outbox`` failed/blocked delivery webhook attempts."""

        params = _compact(
            {"status": status, "episode_id": episode_id, "limit": limit}
        )
        return self._json("GET", "/webhooks/outbox", params=params)

    def resend_webhook(self, outbox_id: str) -> dict[str, Any]:
        """``POST /webhooks/outbox/{outbox_id}/resend``."""

        segment = _require_segment(outbox_id, "outbox_id")
        return self._json("POST", f"/webhooks/outbox/{segment}/resend")

    # -------------------------------------------------------------- pagination
    def list_assets(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        kind: str | None = None,
        episode_id: str | None = None,
        license_status: str | None = None,
        status: str | None = None,
        source: str | None = None,
    ) -> Page:
        """``GET /assets`` one offset/limit page with header metadata."""

        params = _compact(
            {
                "limit": limit,
                "offset": offset,
                "kind": kind,
                "episode_id": episode_id,
                "license_status": license_status,
                "status": status,
                "source": source,
            }
        )
        response = self._response("GET", "/assets", params=params)
        items = response.data if isinstance(response.data, list) else []
        total = _int_header(response.headers, "x-total-count")
        page_limit = _int_header(response.headers, "x-limit")
        page_offset = _int_header(response.headers, "x-offset")
        next_offset = _int_header(response.headers, "x-next-offset")
        if page_offset is None:
            page_offset = offset
        if next_offset is None and total is not None:
            candidate = page_offset + len(items)
            if items and candidate < total:
                next_offset = candidate
        return Page(
            items=items,
            total=total,
            limit=page_limit if page_limit is not None else limit,
            offset=page_offset,
            next_offset=next_offset,
        )

    def iter_assets(
        self,
        *,
        limit: int = 100,
        start_offset: int = 0,
        kind: str | None = None,
        episode_id: str | None = None,
        license_status: str | None = None,
        status: str | None = None,
        source: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Iterate every asset across pages using ``X-Next-Offset``."""

        offset = max(0, int(start_offset))
        while True:
            page = self.list_assets(
                limit=limit,
                offset=offset,
                kind=kind,
                episode_id=episode_id,
                license_status=license_status,
                status=status,
                source=source,
            )
            yield from page.items
            if not page.items or page.next_offset is None:
                return
            if page.next_offset <= offset:
                return
            offset = page.next_offset
