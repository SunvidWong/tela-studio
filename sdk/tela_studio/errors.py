"""Structured errors raised by the Tela Studio SDK.

Every failure (HTTP error response, transport failure, timeout, wait timeout)
derives from :class:`TelaStudioError`, carrying a stable snake_case ``code``,
human ``message``, structured ``details`` and optional ``request_id`` /
``status_code`` so callers and the CLI can report API error codes/details
consistently.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class TelaStudioError(Exception):
    """Base class for every SDK error."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        status_code: int | None = None,
        details: Mapping[str, Any] | None = None,
        request_id: str | None = None,
        method: str | None = None,
        path: str | None = None,
    ) -> None:
        self.code = str(code)
        self.message = message or self.code.replace("_", " ")
        self.status_code = status_code
        # Alias kept for parity with the MCP client's StudioApiError.
        self.http_status = status_code
        self.details: dict[str, Any] = dict(details or {})
        self.request_id = request_id
        self.method = method
        self.path = path
        super().__init__(self.message)

    @property
    def retryable(self) -> bool:
        return False

    def to_dict(self) -> dict[str, Any]:
        """Serializable error summary (never contains credentials)."""

        out: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
        }
        if self.status_code is not None:
            out["status_code"] = self.status_code
        if self.request_id:
            out["request_id"] = self.request_id
        if self.method:
            out["method"] = self.method
        if self.path:
            out["path"] = self.path
        return out

    def __repr__(self) -> str:  # pragma: no cover - defensive, no secrets
        return (
            f"{type(self).__name__}(code={self.code!r}, message={self.message!r}, "
            f"status_code={self.status_code!r}, request_id={self.request_id!r})"
        )


class ApiError(TelaStudioError):
    """Non-2xx response from the Tela Studio REST API."""

    @property
    def retryable(self) -> bool:
        return self.status_code in (408, 429, 502, 503, 504)


class TransportError(TelaStudioError):
    """Network failure or timeout before an HTTP response was received."""


class WaitTimeoutError(TelaStudioError):
    """``wait_for_job`` exceeded its polling deadline."""

    def __init__(
        self,
        job_id: str,
        *,
        last_status: str | None,
        timeout: float,
    ) -> None:
        super().__init__(
            "wait_timeout",
            f"timed out waiting for job {job_id} after {timeout:g}s",
            details={
                "job_id": job_id,
                "last_status": last_status,
                "timeout_seconds": timeout,
            },
        )
        self.job_id = job_id
        self.last_status = last_status
