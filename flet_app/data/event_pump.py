"""Flet SSE event pump: consume ``GatewayClient.events`` and dispatch by kind.

The pump owns reconnection (capped exponential backoff + jitter) and the event
vocabulary routing; it NEVER aborts a turn. A dropped connection is a transport
event: the server-side turn survives and the pump resumes with ``Last-Event-ID``
(R-FLET-03/05). On ``resync`` the consumer re-synchronises state + history.

Dispatch (see ``api.chat_view``):
  * ``turn.*``            -> ``on_turn`` (render into the origin session column)
  * ``permission.asked``   -> ``on_permission_asked`` (payload)
  * ``permission.resolved``-> ``on_permission_resolved`` (payload)
  * ``resync``            -> ``on_resync`` (re-fetch state + messages)
  * ``hello``             -> ignored (handshake)

This module is UI-free and core-free: it imports only the gateway seam, the SSE
backoff helper and stdlib, so it is headless-testable.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from gateway.client import Event, GatewayClient
from gateway.sse import HELLO_EVENT, RESYNC_EVENT, backoff_delay

logger = logging.getLogger(__name__)

TurnHandler = Callable[[Event], Awaitable[None]]
PayloadHandler = Callable[[Mapping[str, Any]], Awaitable[None]]
ResyncHandler = Callable[[Event], Awaitable[None]]
Sleeper = Callable[[float], Awaitable[None]]


class FletEventPump:
    """Resilient SSE consumer that dispatches events to Flet callbacks."""

    def __init__(
        self,
        gateway: GatewayClient,
        *,
        on_turn: TurnHandler,
        on_permission_asked: PayloadHandler,
        on_permission_resolved: PayloadHandler,
        on_resync: ResyncHandler,
        session: str | None = None,
        base_delay: float = 0.5,
        max_delay: float = 30.0,
        jitter: float = 0.5,
        sleep: Sleeper = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self._gateway = gateway
        self._on_turn = on_turn
        self._on_permission_asked = on_permission_asked
        self._on_permission_resolved = on_permission_resolved
        self._on_resync = on_resync
        self._session = session
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._jitter = jitter
        self._sleep = sleep
        self._rand = rand
        self._last_event_id: int | None = None
        self._reconnects = 0

    @property
    def last_event_id(self) -> int | None:
        """Highest event id seen; used as ``Last-Event-ID`` on reconnect."""
        return self._last_event_id

    @property
    def reconnects(self) -> int:
        """Number of reconnection cycles performed (diagnostics/tests)."""
        return self._reconnects

    async def run(self, *, max_cycles: int | None = None) -> None:
        """Consume the stream forever (or ``max_cycles`` connections for tests)."""
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            cycles += 1
            try:
                async for event in self._gateway.events(
                    session=self._session, last_event_id=self._last_event_id
                ):
                    if not self._track(event):
                        continue
                    await self._dispatch(event)
            except asyncio.CancelledError:
                raise
            except Exception:
                # A transport/stream failure must NOT abort the turn; reconnect.
                logger.warning("SSE stream failed; reconnecting", exc_info=True)

            if max_cycles is not None and cycles >= max_cycles:
                return

            delay = backoff_delay(
                self._reconnects,
                base=self._base_delay,
                cap=self._max_delay,
                jitter=self._jitter,
                rand=self._rand,
            )
            self._reconnects += 1
            await self._sleep(delay)

    def _track(self, event: Event) -> bool:
        # ``hello``/``resync`` are per-connection control frames, not resumable
        # events. They consume a server sequence id but can be emitted after
        # live events queued in the handshake window, so counting their id
        # would drop those lower-id (real) events as duplicates.
        if event.type in (HELLO_EVENT, RESYNC_EVENT):
            return True
        event_id = event.event_id
        if event_id <= 0:
            return True
        if self._last_event_id is not None and event_id <= self._last_event_id:
            return False
        self._last_event_id = event_id
        return True

    async def _dispatch(self, event: Event) -> None:
        event_type = event.type
        if event_type.startswith("turn."):
            await self._on_turn(event)
        elif event_type == "permission.asked":
            await self._on_permission_asked(event.payload)
        elif event_type == "permission.resolved":
            await self._on_permission_resolved(event.payload)
        elif event_type == RESYNC_EVENT:
            await self._on_resync(event)
        # ``hello`` and unknown events are intentionally ignored.


__all__ = ["FletEventPump"]
