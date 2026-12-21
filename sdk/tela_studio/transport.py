"""Stdlib HTTP transport for the Tela Studio SDK.

The default :class:`UrllibTransport` deliberately disables ambient HTTP(S)
proxies (``ProxyHandler({})``) and redirect following so the bearer token is
only ever sent to the configured Studio API origin. Tests and alternate
runtimes can inject any object implementing :class:`HttpTransport`.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol


def normalize_headers(headers: Mapping[str, Any] | None) -> dict[str, str]:
    if not headers:
        return {}
    return {str(key).lower(): str(value) for key, value in headers.items()}


@dataclass
class HttpResponse:
    """Raw HTTP response returned by a transport."""

    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def __post_init__(self) -> None:
        self.headers = normalize_headers(self.headers)
        if isinstance(self.body, str):  # pragma: no cover - defensive for fakes
            self.body = self.body.encode("utf-8")

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


class TransportSendError(Exception):
    """Transport-level failure raised by a :class:`HttpTransport`."""

    def __init__(self, message: str, *, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = bool(timeout)


class HttpTransport(Protocol):
    def send(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> HttpResponse: ...


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class UrllibTransport:
    """Pure-stdlib transport built on :mod:`urllib.request`."""

    def __init__(self, *, use_proxy: bool = False) -> None:
        handlers: list[urllib.request.BaseHandler] = [_NoRedirectHandler()]
        if not use_proxy:
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def send(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> HttpResponse:
        request = urllib.request.Request(url, data=body, method=method.upper())
        for key, value in headers.items():
            request.add_header(key, value)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw_headers = dict(response.headers.items()) if response.headers else {}
                return HttpResponse(
                    int(response.status),
                    normalize_headers(raw_headers),
                    response.read(),
                )
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            except Exception:  # pragma: no cover - defensive
                raw = b""
            finally:
                try:
                    exc.close()
                except Exception:  # pragma: no cover - defensive
                    pass
            raw_headers = dict(exc.headers.items()) if exc.headers else {}
            return HttpResponse(int(exc.code), normalize_headers(raw_headers), raw)
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                raise TransportSendError("request timed out", timeout=True) from exc
            raise TransportSendError(
                f"transport error ({type(exc).__name__})"
            ) from exc
        except TimeoutError as exc:
            raise TransportSendError("request timed out", timeout=True) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise TransportSendError(
                f"transport error ({type(exc).__name__})"
            ) from exc
