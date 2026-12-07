"""Gateway seam: the ``GatewayClient`` contract shared by every frontend.

The package import stays light (no ``api``/``fastapi`` pulled in) so importing a
handler that only needs the typed errors never drags the transport stack. The
contract symbols (``GatewayClient``, ``Event``, ...) are resolved lazily via
:pep:`562` ``__getattr__``; the concrete adapters (``HttpGateway`` for Flet,
``InProcessGateway`` for Telegram) are imported directly from their modules by
the composition roots that assemble them.
"""

from __future__ import annotations

from gateway.errors import (
    GatewayAuthError,
    GatewayConflictError,
    GatewayError,
    GatewayForbiddenError,
    GatewayNotFoundError,
    GatewayTransportError,
    GatewayUnavailableError,
    GatewayUnsupportedError,
    GatewayValidationError,
    from_core_exception,
    from_http,
)

_CLIENT_SYMBOLS = frozenset(
    {"Event", "GatewayClient", "ProgressHandle", "TurnStrings", "TurnView"}
)

__all__ = [
    "Event",
    "GatewayAuthError",
    "GatewayClient",
    "GatewayConflictError",
    "GatewayError",
    "GatewayForbiddenError",
    "GatewayNotFoundError",
    "GatewayTransportError",
    "GatewayUnavailableError",
    "GatewayUnsupportedError",
    "GatewayValidationError",
    "ProgressHandle",
    "TurnStrings",
    "TurnView",
    "from_core_exception",
    "from_http",
]


def __getattr__(name: str) -> object:
    """Resolve ``gateway.client`` symbols lazily (keeps the base import light)."""
    if name in _CLIENT_SYMBOLS:
        from gateway import client

        return getattr(client, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
