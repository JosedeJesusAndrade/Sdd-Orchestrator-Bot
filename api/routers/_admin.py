"""Shared loopback admin gate for operator-only endpoints."""

from __future__ import annotations

from fastapi import Request

from api.errors import ApiError

#: Hosts treated as the local operator console. ``testclient`` is included so the
#: admin endpoints are exercisable under ``TestClient`` without network exposure.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def require_admin(request: Request) -> None:
    """Reject admin calls that did not originate on the loopback host."""
    host = request.client.host if request.client is not None else None
    if host in _LOOPBACK_HOSTS:
        return
    raise ApiError(403, "forbidden", "auth", "admin endpoints require loopback")
