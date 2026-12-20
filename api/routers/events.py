"""SSE events router (tasks 2.8 + 3.4 auth).

A client opens ``GET /v1/events`` with ``Authorization: Bearer <token>`` and
receives ``retry:`` + ``hello`` + replay/resync + live events for the
conversation derived from its authenticated identity (``api:{client_id}``). The
query-string token is an OPT-IN browser fallback (``API_SSE_ALLOW_QUERY_TOKEN``),
off by default (ADR-4). Reconcile-on-connect is DESCOPED in v1: this stream is
transport-only, and a reconnecting client re-syncs via ``GET /v1/prompts/state``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import StreamingResponse

from api.config import ApiSettings
from api.deps import (
    ClientIdentity,
    get_broker,
    get_metrics,
    get_settings,
    require_client_sse,
)
from api.metrics import MetricsRegistry
from api.sse import EventBroker, event_stream

router = APIRouter()

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@router.get("/events")
async def stream_events(
    identity: Annotated[ClientIdentity, Depends(require_client_sse)],
    broker: Annotated[EventBroker, Depends(get_broker)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    metrics: Annotated[MetricsRegistry, Depends(get_metrics)],
    last_event_id: Annotated[int | None, Header(alias="Last-Event-ID")] = None,
    session: Annotated[str | None, Query()] = None,
) -> StreamingResponse:
    """Open the authenticated SSE stream (resumable via Last-Event-ID).

    ``?session=`` filters replay and live events to that session (handle or
    ``ses_`` id); ``hello``/``resync`` always pass (R-API-05).
    """
    conversation = str(identity.cid)
    sink, subscription, replay = await broker.asubscribe(
        conversation, last_event_id=last_event_id
    )

    async def frames() -> AsyncIterator[str]:
        metrics.sse_connections_total.inc()
        metrics.sse_connections_active.inc()
        if last_event_id is not None:
            metrics.sse_reconnects_total.inc()
        try:
            async for frame in event_stream(
                sink,
                subscription,
                last_event_id=last_event_id,
                heartbeat=settings.sse_heartbeat,
                retry_ms=settings.sse_retry_ms,
                client_id=identity.client_id,
                replay_result=replay,
                session_filter=session,
            ):
                yield frame
        finally:
            metrics.sse_connections_active.dec()
            broker.unsubscribe(conversation, subscription)

    return StreamingResponse(frames(), media_type="text/event-stream", headers=_SSE_HEADERS)
