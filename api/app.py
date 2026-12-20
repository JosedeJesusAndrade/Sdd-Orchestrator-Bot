"""``create_app`` — the FastAPI application factory (R-API-01 / R-API-05).

Builds the FastAPI app around an injected ``CoreStack``: a lifespan hook exposes
shared state on ``app.state``, the full error-handler set is installed, and the
Phase 3 auth plumbing (token store + pairing registry) is attached before the
routers are mounted. Importing this module never pulls in ``flet``/``telegram``.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from api.config import ApiSettings
from api.errors import install_exception_handlers
from api.event_log import SqliteEventLog
from api.idempotency import (
    IdempotencyPort,
    PersistentIdempotencyStore,
)
from api.metrics import MetricsRegistry
from api.middleware import RequestContextMiddleware
from api.pairing import PairingStore
from api.permission_presenter import ApiPermissionPresenter, SessionConvIndex
from api.routers.admin_tokens import router as admin_tokens_router
from api.routers.conversations import router as conversations_router
from api.routers.events import router as events_router
from api.routers.extras import router as extras_router
from api.routers.health import router as health_router
from api.routers.identity import router as identity_router
from api.routers.metrics import router as metrics_router
from api.routers.models import router as models_router
from api.routers.pairing import router as pairing_router
from api.routers.permissions import router as permissions_router
from api.routers.prompts import router as prompts_router
from api.routers.sessions import router as sessions_router
from api.routers.settings import router as settings_router
from api.routers.status import router as status_router
from api.routers.workdir import router as workdir_router
from api.sse import EventBroker
from api.state_db import SqliteStateStore
from api.tokens import TokenStore
from services.composition import CoreStack
from services.ports import ConcurrencyStatusSource
from utils.logging import get_module_logger

logger = get_module_logger(__name__)

API_TITLE = "SDD Orchestrator Bot API"
API_VERSION = "1"

#: FastAPI's default JSON media type omits the charset; R-API-05 requires it.
_JSON_MEDIA_TYPE = "application/json; charset=utf-8"


class _Utf8JSONResponse(JSONResponse):
    """JSON response carrying the exact ``application/json; charset=utf-8``."""

    media_type = _JSON_MEDIA_TYPE


#: Periodic durable event-log prune interval (seconds).
_PRUNE_INTERVAL_SECONDS = 60.0


async def _run_prune(store: SqliteStateStore, broker: EventBroker) -> None:
    """Prune expired/over-cap durable events (fail-open, never raises)."""
    try:
        await store.prune_all()
    except Exception as exc:
        logger.warning(
            "state db prune failed",
            extra={
                "event": "state_db_prune_failed",
                "error_type": type(exc).__name__,
            },
        )
    prune_live = getattr(broker, "aprune_live", None)
    if callable(prune_live):
        try:
            await prune_live()
        except Exception as exc:
            logger.warning(
                "live sink prune failed",
                extra={
                    "event": "state_db_prune_failed",
                    "error_type": type(exc).__name__,
                },
            )


async def _periodic_prune(store: SqliteStateStore, broker: EventBroker) -> None:
    while True:
        await asyncio.sleep(_PRUNE_INTERVAL_SECONDS)
        await _run_prune(store, broker)


async def _close_broker(broker: EventBroker) -> None:
    close_broker = getattr(broker, "aclose", None)
    if not callable(close_broker):
        return
    try:
        await close_broker()
    except Exception as exc:
        logger.warning(
            "event broker shutdown failed",
            extra={
                "event": "sse_broker_shutdown_failed",
                "error_type": type(exc).__name__,
            },
        )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Expose shared state to the dependency layer for the app's lifetime."""
    # ``create_app`` always installs a broker; keep this fallback so a manually
    # built app never trips ``get_broker`` with an AttributeError.
    if not hasattr(app.state, "broker"):
        app.state.broker = EventBroker()
    if not hasattr(app.state, "session_conv_index"):
        app.state.session_conv_index = SessionConvIndex()
    # Register the permission presenter once per app: the core router broadcasts
    # every request to it, and it routes to the SSE sink via the index (task 6.2).
    if getattr(app.state, "permission_presenter", None) is None:
        core = getattr(app.state, "core", None)
        permission_router = getattr(core, "permission_router", None)
        add_presenter = getattr(permission_router, "add_presenter", None)
        if callable(add_presenter):
            presenter = ApiPermissionPresenter(
                cast(EventBroker, app.state.broker),
                cast(SessionConvIndex, app.state.session_conv_index),
                metrics=cast(MetricsRegistry | None, getattr(app.state, "metrics", None)),
            )
            add_presenter(presenter)
            app.state.permission_presenter = presenter
    broker = cast(EventBroker, app.state.broker)
    state_store = cast(SqliteStateStore | None, getattr(app.state, "state_store", None))
    idempotency_store = cast(
        IdempotencyPort | None, getattr(app.state, "idempotency", None)
    )
    prune_task: asyncio.Task[None] | None = None
    try:
        initialized_by_idempotency = False
        init_idempotency = getattr(idempotency_store, "initialize", None)
        if callable(init_idempotency):
            try:
                await init_idempotency()
                initialized_by_idempotency = True
            except Exception as exc:
                logger.warning(
                    "idempotency store initialize failed",
                    extra={
                        "event": "state_db_startup_failed",
                        "error_type": type(exc).__name__,
                    },
                )
        if state_store is not None and not initialized_by_idempotency:
            try:
                await state_store.initialize()
            except Exception as exc:
                logger.warning(
                    "state store initialize failed",
                    extra={
                        "event": "state_db_startup_failed",
                        "error_type": type(exc).__name__,
                    },
                )
        if state_store is not None:
            await _run_prune(state_store, broker)
            prune_task = asyncio.create_task(_periodic_prune(state_store, broker))
        yield
    finally:
        if prune_task is not None:
            prune_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await prune_task
        await _close_broker(broker)
        try:
            close_idempotency = getattr(idempotency_store, "aclose", None)
            if callable(close_idempotency):
                await close_idempotency()
        except Exception as exc:
            logger.warning(
                "idempotency store shutdown failed",
                extra={
                    "event": "state_db_shutdown_failed",
                    "error_type": type(exc).__name__,
                },
            )
        if state_store is not None:
            try:
                await state_store.aclose()
            except Exception as exc:
                logger.warning(
                    "state store shutdown failed",
                    extra={
                        "event": "state_db_shutdown_failed",
                        "error_type": type(exc).__name__,
                    },
                )


def create_app(
    core: CoreStack,
    settings: ApiSettings | None = None,
    *,
    broker: EventBroker | None = None,
    token_store: TokenStore | None = None,
    pairing: PairingStore | None = None,
    idempotency: IdempotencyPort | None = None,
    state_store: SqliteStateStore | None = None,
    session_conv_index: SessionConvIndex | None = None,
    metrics: MetricsRegistry | None = None,
) -> FastAPI:
    """Build the FastAPI app around an existing core graph.

    ``settings`` defaults to the values parsed by :mod:`core_config`. ``broker``,
    ``token_store``, ``pairing`` and ``session_conv_index`` are injectable so tests
    can supply deterministic collaborators; by default the token store is created
    lazily (no disk access at construction) at ``settings.tokens_path`` and the
    pairing registry is sized from ``settings.pairing_ttl``.
    """
    resolved = settings if settings is not None else ApiSettings.from_config()
    store = token_store if token_store is not None else TokenStore(resolved.tokens_path)
    pairing_store = (
        pairing if pairing is not None else PairingStore(store, ttl=resolved.pairing_ttl)
    )
    registry = metrics if metrics is not None else MetricsRegistry()
    # Expose the EFFECTIVE concurrency limit as a gauge (R-OBS-01). The value is
    # read through the narrow ``ConcurrencyStatusSource`` port (satisfied
    # structurally by ``CoreStack``) instead of duck-typing with ``getattr``.
    capacity: ConcurrencyStatusSource = core
    registry.set_concurrency_limit(capacity.max_concurrent_turns)
    app = FastAPI(
        title=API_TITLE,
        version=API_VERSION,
        lifespan=_lifespan,
        default_response_class=_Utf8JSONResponse,
    )
    state = (
        state_store
        if state_store is not None
        else SqliteStateStore(
            resolved.state_db_path,
            max_events=resolved.event_log_max_events,
            ttl=float(resolved.event_log_ttl_seconds),
        )
    )
    app.state.core = core
    app.state.settings = resolved
    app.state.metrics = registry
    app.state.broker = (
        broker
        if broker is not None
        else EventBroker(
            max_buffer=resolved.sse_max_buffer,
            event_log=SqliteEventLog(state),
        )
    )
    app.state.token_store = store
    app.state.pairing = pairing_store
    app.state.state_store = state
    app.state.idempotency = (
        idempotency
        if idempotency is not None
        else PersistentIdempotencyStore(state, window=resolved.idempotency_window)
    )
    app.state.session_conv_index = (
        session_conv_index if session_conv_index is not None else SessionConvIndex()
    )
    app.state.permission_presenter = None
    install_exception_handlers(app)
    app.add_middleware(RequestContextMiddleware, metrics=registry)
    app.include_router(pairing_router, prefix="/v1")
    app.include_router(admin_tokens_router, prefix="/v1")
    app.include_router(extras_router, prefix="/v1")
    app.include_router(events_router, prefix="/v1")
    app.include_router(health_router, prefix="/v1")
    app.include_router(conversations_router, prefix="/v1")
    app.include_router(sessions_router, prefix="/v1")
    app.include_router(prompts_router, prefix="/v1")
    app.include_router(permissions_router, prefix="/v1")
    app.include_router(models_router, prefix="/v1")
    app.include_router(status_router, prefix="/v1")
    app.include_router(workdir_router, prefix="/v1")
    app.include_router(settings_router, prefix="/v1")
    app.include_router(identity_router, prefix="/v1")
    app.include_router(metrics_router)
    return app
