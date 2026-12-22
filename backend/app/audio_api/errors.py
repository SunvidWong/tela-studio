"""Structured errors for configurable real audio adapters.

The deterministic fake adapters keep raising ``providers.base.ProviderError``
so their existing API behaviour is unchanged.  The HTTP/command adapters use
these subclasses to carry a stable machine-readable ``code`` and an HTTP status
mapping so routes never pretend a missing backend succeeded.
"""

from __future__ import annotations

from ..providers.base import ProviderError


class AdapterError(ProviderError):
    """Base error for real audio adapter failures."""

    code = "adapter_error"
    status = 502
    fatal = False

    def __init__(self, code: str | None = None, detail: str = "", *, status: int | None = None):
        if code:
            self.code = code
        if status is not None:
            self.status = status
        self.detail = detail[:500]
        super().__init__(f"{self.code}: {self.detail}" if self.detail else self.code)


class AdapterNotConfigured(AdapterError):
    code = "adapter_not_configured"
    status = 503
    fatal = True


class AdapterEgressBlocked(AdapterError):
    code = "adapter_egress_blocked"
    status = 403
    fatal = True


class AdapterTimeout(AdapterError):
    code = "provider_timeout"
    status = 504


class AdapterOutputTooLarge(AdapterError):
    code = "adapter_output_too_large"
    status = 413


class AdapterBadOutput(AdapterError):
    code = "adapter_invalid_output"
    status = 502


class AdapterCancelled(AdapterError):
    code = "adapter_cancelled"
    status = 409


class AdapterInputTooLarge(AdapterError):
    code = "payload_too_large"
    status = 413
    fatal = True


__all__ = [
    "AdapterBadOutput",
    "AdapterCancelled",
    "AdapterEgressBlocked",
    "AdapterError",
    "AdapterInputTooLarge",
    "AdapterNotConfigured",
    "AdapterOutputTooLarge",
    "AdapterTimeout",
]
