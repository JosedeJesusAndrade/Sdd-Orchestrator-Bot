"""Prompt submission + turn lifecycle router (tasks 5.3 / 5.4 / 6.1).

The API submits through the SAME ``PromptService.submit`` the Flet frontend uses
(G2, R-CORE-01): reconcile → busy-guard runs before the ``202`` and ``execute``
continues as a background task that survives the HTTP connection (R-TURN-08).

Delivery goes through the real :class:`~api.chat_view.ApiChatView`, which writes
turn events to the conversation's durable sink (not the request). The SSE router
reads that sink, so a client disconnect never cancels the turn (O9).
"""

from __future__ import annotations

from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends

from api.chat_view import ApiChatView
from api.deps import (
    ClientIdentity,
    get_broker,
    get_core,
    get_idempotency,
    get_metrics,
    get_session_conv_index,
    require_client,
)
from api.errors import ApiError
from api.idempotency import IdempotencyStore
from api.metrics import MetricsRegistry
from api.permission_presenter import SessionConvIndex
from api.schemas import (
    PromptCancelResponse,
    PromptStateResponse,
    PromptSubmitRequest,
    PromptSubmitResponse,
    ReconcileResultOut,
)
from api.sse import EventBroker
from services.composition import CoreStack
from services.frontend_gate import AllowAllGate
from services.prompt_service import ReconcileResult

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


@router.post("/prompts", response_model=PromptSubmitResponse, status_code=202)
async def submit_prompt(
    body: PromptSubmitRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    idempotency: Annotated[IdempotencyStore, Depends(get_idempotency)],
    broker: Annotated[EventBroker, Depends(get_broker)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
    metrics: Annotated[MetricsRegistry, Depends(get_metrics)],
) -> PromptSubmitResponse:
    """Accept a prompt as a background turn (``202``) or report ``409 busy``."""
    if body.client_msg_id is not None:
        cached = idempotency.get(identity.cid, body.client_msg_id)
        if cached is not None:
            return PromptSubmitResponse(turn_id=cached.turn_id, status=cached.status)

    turn_id = f"t-{uuid4().hex[:12]}"
    # ``create_app`` always installs the broker (O14); there is no orphan sink.
    sink = broker.sink_for(str(identity.cid))
    view = ApiChatView(identity.cid, turn_id, sink, metrics=metrics)
    result = await core.prompt_service.submit(
        identity.cid,
        body.text,
        view,
        gate=AllowAllGate(),
        handler="api_prompt",
        background=True,
    )
    if result.reconcile is not None:
        metrics.record_reconcile(_reconcile_label(result.reconcile))
    if result.busy:
        metrics.record_prompt_outcome("busy")
        raise ApiError(409, "busy", "busy", "a turn is already running")
    if not result.accepted:
        raise ApiError(403, "forbidden", "auth", "prompt submission was denied")

    # ``submit`` reconciled the session id; record it so the permission presenter
    # can route ``permission.asked`` for this session back to this conversation.
    view.session_id = result.session_id
    if result.session_id is not None:
        index.register(result.session_id, identity.cid)

    if body.client_msg_id is not None:
        idempotency.put(identity.cid, body.client_msg_id, turn_id, _ACCEPTED_STATUS)
    return PromptSubmitResponse(turn_id=turn_id, status=_ACCEPTED_STATUS)



@router.post("/prompts/cancel", response_model=PromptCancelResponse)
async def cancel_prompt(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> PromptCancelResponse:
    """Cancel the active turn; repeating it is a harmless no-op (R-TURN-05)."""
    cancelled = core.prompt_service.cancel(identity.cid)
    aborted = await core.prompt_service.abort_active(identity.cid)
    return PromptCancelResponse(cancelled=cancelled or aborted)


@router.get("/prompts/state", response_model=PromptStateResponse)
async def prompt_state(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    metrics: Annotated[MetricsRegistry, Depends(get_metrics)],
) -> PromptStateResponse:
    """Return the SERVER-derived turn state (fresh reconcile, R-TURN-06)."""
    result = await core.prompt_service.reconcile(identity.cid)
    metrics.record_reconcile(_reconcile_label(result))
    return PromptStateResponse(
        busy=result.busy,
        session_id=result.session_id,
        server_status=result.server_status,
    )


@router.post("/prompts/reconcile", response_model=ReconcileResultOut)
async def reconcile_prompt(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    metrics: Annotated[MetricsRegistry, Depends(get_metrics)],
) -> ReconcileResultOut:
    """Run an explicit stale-turn cleanup and report the outcome (R-TURN-07)."""
    result = await core.prompt_service.reconcile(identity.cid)
    metrics.record_reconcile(_reconcile_label(result))
    return ReconcileResultOut.from_core(result)
