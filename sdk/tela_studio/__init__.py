"""Tela Studio Python SDK (stdlib-only REST client).

Example::

    from tela_studio import Client

    client = Client("http://127.0.0.1:8000/api/v1", token="...")
    print(client.status())
"""

from __future__ import annotations

from .client import (
    DEFAULT_BASE_URL,
    ApiResponse,
    Client,
    Page,
    normalize_base_url,
)
from .errors import (
    ApiError,
    TelaStudioError,
    TransportError,
    WaitTimeoutError,
)
from .transport import HttpResponse, HttpTransport, TransportSendError, UrllibTransport

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_BASE_URL",
    "ApiError",
    "ApiResponse",
    "Client",
    "HttpResponse",
    "HttpTransport",
    "Page",
    "TelaStudioError",
    "TransportError",
    "TransportSendError",
    "UrllibTransport",
    "WaitTimeoutError",
    "__version__",
    "normalize_base_url",
]
