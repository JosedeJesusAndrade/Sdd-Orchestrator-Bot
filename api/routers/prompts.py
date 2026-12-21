"""Prompt submission + turn lifecycle router (tasks 5.3 / 5.4 / 6.1).

The API submits through the SAME ``PromptService.submit`` the Flet frontend uses
(G2, R-CORE-01): reconcile → busy-guard runs before the ``202`` and ``execute``
continues as a background task that survives the HTTP connection (R-TURN-08).

Delivery goes through the real :class:`~api.chat_view.ApiChatView`, which writes
turn events to the conversation's durable sink (not the request). The SSE router
reads that sink, so a client disconnect never cancels the turn (O9).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from api.chat_view import ApiChatView
from api.config import ApiSettings
from api.deps import (
    ClientIdentity,
    get_broker,
    get_core,
    get_idempotency,
    get_metrics,
    get_session_conv_index,
    get_settings,
    require_client,
)
from api.errors import ApiError
from api.idempotency import IdempotencyPort
from api.metrics import MetricsRegistry
from api.permission_presenter import SessionConvIndex
from api.schemas import (
    PromptCancelRequest,
    PromptCancelResponse,
    PromptReconcileRequest,
    PromptStateResponse,
    PromptSubmitRequest,
    PromptSubmitResponse,
    ReconcileResultOut,
)
from api.sse import EventBroker
from core_config import DEFAULT_SESSION_NAME
from services.composition import CoreStack
from services.conversation import ConversationKey
from services.frontend_gate import AllowAllGate
from services.prompt_service import ReconcileResult, new_turn_id
from utils.logging import get_module_logger

logger = get_module_logger(__name__)

router = APIRouter()

#: Status returned for an accepted background turn.
_ACCEPTED_STATUS = "running"


def _reconcile_label(result: ReconcileResult) -> str:
    """Map a reconcile result to its ``reconcile_total{result}`` label."""
    if result.aborted_stale:
        return "aborted"
    if result.busy:
        return "busy"
    return "idle"


def _capacity(core: CoreStack, cid: ConversationKey) -> tuple[int, int]:
    """Return ``(active_turns, limit)`` for the rejection log (R-OBS-01/02).

    Reads the real ``PromptService`` when present and degrades to ``(0, 1)`` for
    fakes without the capacity surface, so logging never breaks the response.
    """
    service = getattr(core, "prompt_service", None)
    active_turns_fn = getattr(service, "active_turns", None)
    active = int(active_turns_fn(cid)) if callable(active_turns_fn) else 0
    limit = int(getattr(service, "max_concurrent_turns", 1))
    return active, limit


async def _resolve_session_name(
    core: CoreStack, conversation_id: ConversationKey, requested: str | None
) -> str:
    """Resolve the target session: explicit handle or the ACTIVE session (R-API-01).

    Compatibility path for clients that omit ``session``: they operate on the
    active session, exactly like the pre-P1 API. When no active session exists
    yet, ``ensure_active`` materializes ``default`` (SS-01); fakes without a
    store simply fall back to the default name.
    """
    if requested:
        return requested

    store = getattr(core, "session_store", None)
    if store is not None:
        try:
            active = await store.get_active_session(conversation_id)
        except Exception:
            active = None
        if active is not None:
            return str(active.name)

    service = getattr(core, "session_service", None)
    if service is not None:
        try:
            ensured = await service.ensure_active(conversation_id)
            return str(ensured.name)
        except Exception:
            pass
    return DEFAULT_SESSION_NAME


async def _session_real_id(
    core: CoreStack, conversation_id: ConversationKey, session_name: str
) -> str | None:
    """Look up the resolved session's ``real_id`` before submit (best effort)."""
    store = getattr(core, "session_store", None)
    if store is None:
        return None
    getter = getattr(store, "get_session", None)
    if callable(getter):
        try:
            info = await getter(conversation_id, session_name)
        except Exception:
            info = None
        real_id = getattr(info, "real_id", None)
        if isinstance(real_id, str) and real_id:
            return real_id
    active_getter = getattr(store, "get_active_session", None)
    if callable(active_getter):
        try:
            active = await active_getter(conversation_id)
        except Exception:
            return None
        real_id = getattr(active, "real_id", None)
        if isinstance(real_id, str) and real_id:
            return real_id
    return None


async def _resolve_submit_target(
    core: CoreStack, conversation_id: ConversationKey, requested: str | None
) -> tuple[str, str | None]:
    """Resolve the SUBMIT target through the single-owner service policy (F-P1).

    ``SessionService.resolve_or_active`` is the only place that decides
    handle vs ``ses_`` vs active. An unknown provided target raises a 404 and a
    blank one a 422 instead of silently running the turn on the active session.
    Returns the CANONICAL handle used for the view/202/SSE plus its known
    ``real_id`` so the permission index can be seeded BEFORE submit starts.
    """
    service = getattr(core, "session_service", None)
    resolver = getattr(service, "resolve_or_active", None)
    if resolver is not None:
        session = await resolver(conversation_id, requested)
        real_id = getattr(session, "real_id", None)
        return (
            str(session.name),
            real_id if isinstance(real_id, str) and real_id else None,
        )
    # Minimal fakes without a session service keep the compat behavior.
    name = await _resolve_session_name(core, conversation_id, requested)
    return name, await _session_real_id(core, conversation_id, name)


@router.post("/prompts", response_model=PromptSubmitResponse, status_code=202)
async def submit_prompt(
    body: PromptSubmitRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    idempotency: Annotated[IdempotencyPort, Depends(get_idempotency)],
    broker: Annotated[EventBroker, Depends(get_broker)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
    metrics: Annotated[MetricsRegistry, Depends(get_metrics)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> PromptSubmitResponse:
    """Accept a prompt as a background turn (``202``) or report ``409 busy``."""
    session_name, real_id = await _resolve_submit_target(core, identity.cid, body.session)
    # Seed ownership BEFORE submit so a permission emitted from the background
    # turn (execute starts inside submit) already routes to this conversation.
    if real_id is not None:
        index.register(real_id, identity.cid)

    # Seed the view with the core's turn-id format so the SSE events and the
    # ``202`` response agree even before ``submit`` reports the accepted id
    # (W2: one format, core-owned; no protocol-distinct ``t-`` prefix).
    turn_id = new_turn_id()
    reserved_turn_id: str | None = None
    if body.client_msg_id is not None:
        reservation = await idempotency.areserve(
            identity.cid,
            body.client_msg_id,
            turn_id,
            _ACCEPTED_STATUS,
        )
        if not reservation.created:
            return PromptSubmitResponse(
                turn_id=reservation.entry.turn_id,
                status=reservation.entry.status,
                session=session_name,
            )
        reserved_turn_id = turn_id

    # ``create_app`` always installs the broker (O14); there is no orphan sink.
    sink = await broker.asink_for(str(identity.cid))
    on_terminal: Callable[[str], Awaitable[None]] | None = None
    if body.client_msg_id is not None:
        message_id = body.client_msg_id

        async def _update_idempotency_status(status: str) -> None:
            await idempotency.aupdate_status(identity.cid, message_id, status)

        on_terminal = _update_idempotency_status
    def _register_session(session_id: str) -> None:
        # A draft session creates its ``ses_...`` inside the background turn;
        # register it the moment the core binds it so permissions route home.
        index.register(session_id, identity.cid)

    view = ApiChatView(
        identity.cid,
        turn_id,
        sink,
        session_name=session_name,
        metrics=metrics,
        source_label=body.source_label,
        strings=body.strings,
        on_terminal=on_terminal,
        on_session_id=_register_session,
        stream_delta_flush_ms=settings.stream_delta_flush_ms,
    )
    if reserved_turn_id is not None:
        result = await core.prompt_service.submit(
            identity.cid,
            session_name,
            body.text,
            view,
            gate=AllowAllGate(),
            handler="api_prompt",
            background=True,
            turn_id=reserved_turn_id,
        )
    else:
        result = await core.prompt_service.submit(
            identity.cid,
            session_name,
            body.text,
            view,
            gate=AllowAllGate(),
            handler="api_prompt",
            background=True,
        )
    # Adopt the core-generated id as the single source of truth. No ``await`` has
    # happened since ``submit`` returned, so the background turn has not emitted
    # an event yet: retagging the view here keeps SSE and the response identical.
    if result.turn_id:
        turn_id = result.turn_id
        view.turn_id = turn_id
    if result.reconcile is not None:
        metrics.record_reconcile(_reconcile_label(result.reconcile))
    if result.busy:
        if reserved_turn_id is not None and body.client_msg_id is not None:
            await idempotency.adelete_if_running(
                identity.cid, body.client_msg_id, reserved_turn_id
            )
        # Pure rejection: the same session already has a turn
        # (``session_busy``) or the distinct-session limit is reached
        # (``concurrency_limit``). Never enqueued (R-API-08 / R-CONC-02).
        reason = result.reason or "session_busy"
        active_turns, limit = _capacity(core, identity.cid)
        metrics.record_prompt_outcome("busy")
        metrics.record_turn_rejection(reason)
        logger.info(
            "Turn rejected by concurrency guard",
            extra={
                "event": "prompt_rejected",
                "reason": reason,
                "session_name": session_name,
                "active_turns": active_turns,
                "limit": limit,
            },
        )
        raise ApiError(
            409,
            "busy",
            "busy",
            "a turn is already running",
            headers={"Retry-After": "1"},
            extra={"reason": reason},
        )
    if not result.accepted:
        if reserved_turn_id is not None and body.client_msg_id is not None:
            await idempotency.adelete_if_running(
                identity.cid, body.client_msg_id, reserved_turn_id
            )
        raise ApiError(403, "forbidden", "auth", "prompt submission was denied")

    # ``submit`` reconciled the session id; record it so the permission presenter
    # can route ``permission.asked`` for this session back to this conversation.
    # Never clobber an id already bound mid-turn for a draft session (None).
    if result.session_id is not None:
        view.bind_session_id(result.session_id)
        index.register(result.session_id, identity.cid)

    return PromptSubmitResponse(
        turn_id=turn_id,
        status=_ACCEPTED_STATUS,
        session=session_name,
        session_id=result.session_id,
    )


@router.post("/prompts/cancel", response_model=PromptCancelResponse)
async def cancel_prompt(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    body: PromptCancelRequest | None = None,
) -> PromptCancelResponse:
    """Cancel the target (or active) session; repeating it is a no-op (R-API-03)."""
    session_name = await _resolve_session_name(
        core, identity.cid, body.session if body is not None else None
    )
    cancelled = core.prompt_service.cancel(identity.cid, session_name)
    aborted = await core.prompt_service.abort_session(identity.cid, session_name)
    return PromptCancelResponse(cancelled=cancelled or aborted)


@router.get("/prompts/state", response_model=PromptStateResponse)
async def prompt_state(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    metrics: Annotated[MetricsRegistry, Depends(get_metrics)],
    session: Annotated[str | None, Query()] = None,
) -> PromptStateResponse:
    """Return the SERVER-derived turn state for ``session`` (R-API-02).

    Without ``session`` it reconciles the active session and reports an
    aggregate boolean (compat with the previous single-session API).
    """
    session_name = await _resolve_session_name(core, identity.cid, session)
    result = await core.prompt_service.reconcile(identity.cid, session_name)
    metrics.record_reconcile(_reconcile_label(result))
    busy = result.busy
    if session is None:
        any_running = getattr(core.prompt_service, "any_running", None)
        if any_running is not None:
            busy = busy or bool(any_running(identity.cid))
    return PromptStateResponse(
        busy=busy,
        session_id=result.session_id,
        server_status=result.server_status,
        session=session_name,
    )


@router.post("/prompts/reconcile", response_model=ReconcileResultOut)
async def reconcile_prompt(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    metrics: Annotated[MetricsRegistry, Depends(get_metrics)],
    body: PromptReconcileRequest | None = None,
) -> ReconcileResultOut:
    """Run an explicit stale-turn cleanup for a session and report it (R-API-04)."""
    session_name = await _resolve_session_name(
        core, identity.cid, body.session if body is not None else None
    )
    result = await core.prompt_service.reconcile(identity.cid, session_name)
    metrics.record_reconcile(_reconcile_label(result))
    return ReconcileResultOut.from_core(result)
