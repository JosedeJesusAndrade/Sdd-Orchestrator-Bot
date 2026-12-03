"""Pairing router: issue / exchange / revoke device tokens (task 3.5).

``POST /v1/pairing/code`` and ``POST /v1/pairing/revoke`` are admin operations and
are gated to loopback (the operator runs them on the host). ``POST
/v1/pairing/exchange`` is intentionally unauthenticated — it is the bootstrap step
that turns a one-time code into a bearer token (R-AUTH-01/02/03).
"""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from api.deps import get_pairing, get_token_store
from api.errors import ApiError
from api.pairing import PairingError, PairingStore
from api.schemas import (
    PairingCodeResponse,
    PairingExchangeRequest,
    PairingExchangeResponse,
    PairingRevokeRequest,
    RevokeResponse,
)
from api.tokens import TokenStore

router = APIRouter()

#: Hosts treated as the local operator console. ``testclient`` is included so the
#: admin endpoints are exercisable under ``TestClient`` without network exposure.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})

#: A pairing code is 6 hex chars (``secrets.token_hex(3)``). A malformed code is
#: answered exactly like an unknown one so nothing is leaked and no token issued.
_PAIRING_CODE_PATTERN = re.compile(r"^[0-9a-fA-F]{6}$")


def _require_admin(request: Request) -> None:
    """Reject pairing admin calls that did not originate on the loopback host."""
    host = request.client.host if request.client is not None else None
    if host in _LOOPBACK_HOSTS:
        return
    raise ApiError(403, "forbidden", "auth", "pairing admin endpoints require loopback")


@router.post("/pairing/code", response_model=PairingCodeResponse)
async def create_pairing_code(
    request: Request,
    pairing: Annotated[PairingStore, Depends(get_pairing)],
) -> PairingCodeResponse:
    """Issue a single-use pairing code (delivered to the caller / bot log)."""
    _require_admin(request)
    code = pairing.issue()
    return PairingCodeResponse(code=code, expires_in=pairing.ttl)


@router.post("/pairing/exchange", response_model=PairingExchangeResponse)
async def exchange_pairing_code(
    body: PairingExchangeRequest,
    pairing: Annotated[PairingStore, Depends(get_pairing)],
) -> PairingExchangeResponse:
    """Exchange a valid pairing code for a durable bearer token + client_id."""
    if _PAIRING_CODE_PATTERN.fullmatch(body.code) is None:
        # Same envelope as an unknown code: no token, no hint about well-formedness.
        raise ApiError(401, "unauthorized", "auth", "pairing code unknown")
    try:
        token, client_id = pairing.exchange(body.code)
    except PairingError as exc:
        raise ApiError(401, "unauthorized", "auth", f"pairing code {exc.reason}") from exc
    return PairingExchangeResponse(token=token, client_id=client_id)


@router.post("/pairing/revoke", response_model=RevokeResponse)
async def revoke_client(
    body: PairingRevokeRequest,
    request: Request,
    store: Annotated[TokenStore, Depends(get_token_store)],
) -> RevokeResponse:
    """Revoke a device token; subsequent requests with it return ``401``."""
    _require_admin(request)
    revoked = store.revoke(body.client_id)
    return RevokeResponse(revoked=revoked)
