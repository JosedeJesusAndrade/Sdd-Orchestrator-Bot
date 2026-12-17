"""Dependency providers, including bearer-token auth (tasks 1.6 + 3.4).

The core graph, settings, token store and pairing registry live on ``app.state``;
these callables read them per request. Because they are ordinary FastAPI
dependencies, tests can swap them out with ``app.dependency_overrides`` to inject
fakes.

``require_client`` is a per-route dependency (NOT global middleware) so open
liveness routes stay reachable: it resolves ``Authorization: Bearer <token>`` to a
:class:`ClientIdentity` and raises ``ApiError(401, "unauthorized", "auth")`` for a
missing, malformed, unknown or revoked token (R-AUTH-04). ``require_client_sse``
extends it with the OPT-IN ``?access_token=`` fallback used only by the SSE
endpoint when ``API_SSE_ALLOW_QUERY_TOKEN`` is enabled (ADR-4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from api.config import ApiSettings
from api.errors import ApiError
from api.idempotency import IdempotencyStore
from api.keys import mint_conversation_key
from api.metrics import MetricsRegistry
from api.pairing import PairingStore
from api.permission_presenter import SessionConvIndex
from api.sse import EventBroker
from api.tokens import TokenStore, is_valid_identity
from services.composition import CoreStack
from services.conversation import ConversationKey
from utils.logging import client_id_var

_UNAUTHORIZED_DETAIL = "missing or invalid bearer token"


@dataclass(frozen=True)
class ClientIdentity:
    """The authenticated device: its opaque id plus its conversation key."""

    client_id: str
    cid: ConversationKey


def get_settings(request: Request) -> ApiSettings:
    """Return the :class:`ApiSettings` attached by ``create_app``."""
    return cast(ApiSettings, request.app.state.settings)


def get_core(request: Request) -> CoreStack:
    """Return the shared :class:`CoreStack` attached by ``create_app``."""
    return cast(CoreStack, request.app.state.core)


def get_broker(request: Request) -> EventBroker:
    """Return the event broker attached by ``create_app`` (always installed)."""
    return cast(EventBroker, request.app.state.broker)


def get_idempotency(request: Request) -> IdempotencyStore:
    """Return the prompt-idempotency map attached by ``create_app``."""
    return cast(IdempotencyStore, request.app.state.idempotency)


def get_session_conv_index(request: Request) -> SessionConvIndex:
    """Return the ``session_id -> conversation`` index attached by ``create_app``.

    ``create_app`` always installs one; keeping the dependency non-optional
    removes the silent orphan-sink fallback (O14).
    """
    return cast(SessionConvIndex, request.app.state.session_conv_index)


def get_metrics(request: Request) -> MetricsRegistry:
    """Return the metrics registry attached by ``create_app``."""
    return cast(MetricsRegistry, request.app.state.metrics)


def get_token_store(request: Request) -> TokenStore:
    """Return the device-token store attached by ``create_app``."""
    return cast(TokenStore, request.app.state.token_store)


def get_pairing(request: Request) -> PairingStore:
    """Return the pairing registry attached by ``create_app``."""
    return cast(PairingStore, request.app.state.pairing)


def bearer_token(header: str | None) -> str | None:
    """Extract the token from an ``Authorization: Bearer <token>`` header."""
    if not header:
        return None
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


async def _resolve_identity(request: Request, *, allow_query_token: bool) -> ClientIdentity:
    token = bearer_token(request.headers.get("Authorization"))
    if token is None and allow_query_token and get_settings(request).sse_allow_query_token:
        token = request.query_params.get("access_token") or None
    if token is None:
        raise ApiError(401, "unauthorized", "auth", _UNAUTHORIZED_DETAIL)

    store = get_token_store(request)
    record = await run_in_threadpool(store.lookup, token)
    if record is None:
        raise ApiError(401, "unauthorized", "auth", _UNAUTHORIZED_DETAIL)

    cid = (
        ConversationKey(record.identity)
        if record.identity is not None and is_valid_identity(record.identity)
        else mint_conversation_key(record.client_id)
    )
    identity = ClientIdentity(client_id=record.client_id, cid=cid)
    client_id_var.set(record.client_id)
    await run_in_threadpool(store.touch, record.client_id)
    return identity


async def require_client(request: Request) -> ClientIdentity:
    """Authenticate via the Bearer header only (primary mechanism).

    O16 (deliberate decision): routers keep the per-route
    ``Depends(require_client)`` / ``Depends(get_core)`` boilerplate on purpose.
    It is idiomatic FastAPI, makes each route's identity/core consumption
    explicit and keeps the open-route exception obvious; a composite
    ``ClientContext`` dependency would only hide that without removing the
    per-route wiring, so we do NOT over-abstract it.
    """
    return await _resolve_identity(request, allow_query_token=False)


async def require_client_sse(request: Request) -> ClientIdentity:
    """Authenticate SSE, allowing the opt-in ``?access_token=`` fallback."""
    return await _resolve_identity(request, allow_query_token=True)
