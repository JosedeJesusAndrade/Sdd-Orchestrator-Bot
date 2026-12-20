"""Adapter connecting :class:`~api.state_db.SqliteStateStore` to the SSE layer.

``api/sse.py`` only knows the structural :class:`~api.sse.EventLogPort`; this
module is the single place that maps the F1 store rows/sentinels onto the SSE
envelopes and fail-open ``None``/``False`` results. It keeps the SSE layer free
of SQLite imports and the state store free of transport imports.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from api.sse import (
    PROTOCOL_VERSION,
    EventEnvelope,
    EventLogState,
    LogPruneOutcome,
)
from api.state_db import (
    SqliteStateStore,
    StateDbFailure,
    StoredEvent,
)


def _to_envelope(stored: StoredEvent) -> EventEnvelope:
    return EventEnvelope(
        v=PROTOCOL_VERSION,
        type=stored.type,
        event_id=stored.event_id,
        conversation=stored.conversation,
        turn_id=stored.turn_id,
        session_id=stored.session_id,
        ts=stored.ts,
        payload=dict(stored.payload),
        session_name=stored.session_name,
    )


class SqliteEventLog:
    """``EventLogPort`` implementation backed by :class:`SqliteStateStore`."""

    def __init__(
        self,
        store: SqliteStateStore,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._store = store
        self._clock: Callable[[], float] = clock or time.time

    @property
    def store(self) -> SqliteStateStore:
        return self._store

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    async def append_event(
        self, event: EventEnvelope, *, now: float
    ) -> LogPruneOutcome | None:
        result = await self._store.append_event(
            event.conversation,
            event.event_id,
            event.type,
            dict(event.payload),
            turn_id=event.turn_id,
            session_id=event.session_id,
            session_name=event.session_name,
            ts=event.ts,
            now=now,
        )
        if isinstance(result, StateDbFailure):
            return None
        return LogPruneOutcome(removed=result.removed, floor=result.floor)

    async def read_after(
        self, conversation: str, last_event_id: int, up_to: int
    ) -> tuple[EventEnvelope, ...] | None:
        result = await self._store.read_after(
            conversation, last_event_id, up_to
        )
        if isinstance(result, StateDbFailure):
            return None
        return tuple(_to_envelope(row) for row in result)

    async def load_conversation(
        self, conversation: str, *, max_buffer: int
    ) -> EventLogState | None:
        result = await self._store.load_conversation(
            conversation, max_buffer=max_buffer
        )
        if isinstance(result, StateDbFailure):
            return None
        return EventLogState(
            cursor=result.cursor,
            evicted_upto=result.evicted_upto,
            events=tuple(_to_envelope(row) for row in result.events),
        )

    async def save_cursor(
        self, conversation: str, cursor: int, *, now: float
    ) -> bool:
        return await self._store.save_cursor(conversation, cursor, now=now)

    async def prune_conversation(
        self, conversation: str
    ) -> LogPruneOutcome | None:
        result = await self._store.prune_conversation(conversation)
        if isinstance(result, StateDbFailure):
            return None
        return LogPruneOutcome(removed=result.removed, floor=result.floor)

    async def prune_all(self) -> int | None:
        result = await self._store.prune_all()
        if isinstance(result, StateDbFailure):
            return None
        return result
