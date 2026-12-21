"""Tela Studio MCP server package (7 MVP tools + W3 REST expansion).

Public entry points:
- ``app.mcp_server.client.StudioApiClient``: REST client for ``/api/v1``.
- ``app.mcp_server.tools``: pure async tool handlers.
- ``app.mcp_server.server.create_server``: build the ``tela-studio`` MCP server.
- ``python -m app.mcp_server --transport stdio|http``: CLI entry point.
"""

from .client import (
    DEFAULT_BASE_URL,
    MAX_WAIT_SECONDS,
    ApiResponse,
    StudioApiClient,
    StudioApiError,
)

__all__ = [
    "DEFAULT_BASE_URL",
    "MAX_WAIT_SECONDS",
    "ApiResponse",
    "StudioApiClient",
    "StudioApiError",
]
__version__ = "0.3.0"
