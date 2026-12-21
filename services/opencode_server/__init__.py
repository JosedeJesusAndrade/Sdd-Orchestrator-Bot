"""OpenCode server lifecycle manager and HTTP client (v2 API)."""

from __future__ import annotations

from services.opencode_server.client import OpenCodeServerClient
from services.opencode_server.errors import (
    OpenCodeAuthError,
    OpenCodeBusyError,
    OpenCodeLocationNotFoundError,
    OpenCodePermissionNotFoundError,
    OpenCodeRequestError,
    OpenCodeServerConfigError,
    OpenCodeServerError,
    OpenCodeSessionNotFoundError,
    OpenCodeStreamError,
    OpenCodeUnavailableError,
    OpenCodeUnsupportedVersionError,
)
from services.opencode_server.manager import OpenCodeServerManager, ServerConfig

__all__ = [
    "OpenCodeAuthError",
    "OpenCodeBusyError",
    "OpenCodeLocationNotFoundError",
    "OpenCodePermissionNotFoundError",
    "OpenCodeRequestError",
    "OpenCodeServerClient",
    "OpenCodeServerConfigError",
    "OpenCodeServerError",
    "OpenCodeServerManager",
    "OpenCodeSessionNotFoundError",
    "OpenCodeStreamError",
    "OpenCodeUnavailableError",
    "OpenCodeUnsupportedVersionError",
    "ServerConfig",
]
