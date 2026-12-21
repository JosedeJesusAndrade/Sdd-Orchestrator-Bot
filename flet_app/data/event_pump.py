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
import contextlib
import inspect
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any, Protocol

from flet_app.data.effects import EffectScheduler
from gateway.client import Event, GatewayClient
from gateway.errors import GatewayAuthError
from gateway.sse import HELLO_EVENT, RESYNC_EVENT, backoff_delay

logger = logging.getLogger(__name__)

#: Ephemeral events consume a server sequence id but are never replayed or
#: persisted, so they must not advance/persist the durable resume cursor.
EPHEMERAL_EVENT_TYPES: frozenset[str] = frozenset({"turn.delta", "turn.progress"})
NON_DURABLE_EVENT_TYPES: frozenset[str] = EPHEMERAL_EVENT_TYPES | frozenset(
    {HELLO_EVENT, RESYNC_EVENT}
)

#: Default client-side cursor coalescing window (one trailing write per window).
DEFAULT_CURSOR_FLUSH_SECONDS = 0.5

TurnHandler = Callable[[Event], Awaitable[None]]
PayloadHandler = Callable[[Mapping[str, Any]], Awaitable[None]]
ResyncHandler = Callable[[Event], Awaitable[None]]
Sleeper = Callable[[float], Awaitable[None]]
EventIdHandler = Callable[[int], None]
CursorResetHandler = Callable[[], None]
AuthErrorHandler = Callable[[], Awaitable[None] | None]


class _Cancelable(Protocol):
    def cancel(self) -> None: ...


Scheduler = Callable[[float, Callable[[], None]], _Cancelable]
Canceler = Callable[[_Cancelable], None]


def _default_schedule(delay: float, callback: Callable[[], None]) -> _Cancelable:
    return asyncio.get_running_loop().call_later(delay, callback)


def _default_cancel(timer: _Cancelable) -> None:
    timer.cancel()


class CursorWriteCoalescer:
    """Coalesce client cursor persistence into one trailing disk write.

    ``record`` keeps the highest durable event id seen in the window and
    schedules a single trailing write after ``window`` seconds; later events in
    the same window only replace the pending id. ``flush`` performs any pending
    write immediately and cancels the timer (lifecycle pause/close/shutdown).
    """

    def __init__(
        self,
        writer: Callable[[int], None],
        *,
        window: float = DEFAULT_CURSOR_FLUSH_SECONDS,
        schedule: Scheduler | None = None,
        cancel: Canceler | None = None,
    ) -> None:
        self._writer = writer
        self._window = max(0.0, window)
        self._schedule = schedule if schedule is not None else _default_schedule
        self._cancel = cancel if cancel is not None else _default_cancel
        self._pending: int | None = None
        self._timer: _Cancelable | None = None
        self._last_written: int | None = None

    @property
    def pending(self) -> int | None:
        """Highest event id waiting to be written, if any."""
        return self._pending

    def record(self, event_id: int) -> None:
        """Queue ``event_id`` for the next trailing write (highest id wins)."""
        if event_id <= 0:
            return
        if self._last_written is not None and event_id <= self._last_written:
            return
        if self._pending is not None and event_id <= self._pending:
            return
        self._pending = event_id
        if self._window <= 0.0:
            self.flush()
            return
        if self._timer is None:
            self._timer = self._schedule(self._window, self._fire)

    def reset(self) -> None:
        """Forget the cursor and pending write after a resync.

        The server may assign a fresh sequence lower than the stale persisted
        cursor; resetting ``_last_written`` lets those durable ids be recorded
        and persisted again.
        """
        if self._timer is not None:
            self._cancel(self._timer)
            self._timer = None
        self._pending = None
        self._last_written = None

    def flush(self) -> None:
        """Write the pending cursor now (if any) and cancel the trailing timer."""
        if self._timer is not None:
            self._cancel(self._timer)
            self._timer = None
        event_id = self._pending
        self._pending = None
        if event_id is None:
            return
        if self._last_written is not None and event_id <= self._last_written:
            return
        self._writer(event_id)
        self._last_written = event_id

    def _fire(self) -> None:
        self._timer = None
        self.flush()


async def _next_event(iterator: AsyncIterator[Event]) -> Event:
    return await iterator.__anext__()


async def _close_iterator(iterator: AsyncIterator[Event]) -> None:
    close = getattr(iterator, "aclose", None)
    if close is None:
        return
    with contextlib.suppress(Exception):
        await close()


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
        initial_last_event_id: int | None = None,
        on_event_id: EventIdHandler | None = None,
        on_cursor_reset: CursorResetHandler | None = None,
        base_delay: float = 0.5,
        max_delay: float = 30.0,
        jitter: float = 0.5,
        sleep: Sleeper = asyncio.sleep,
        rand: Callable[[], float] = random.random,
        effect_scheduler: EffectScheduler | None = None,
        on_auth_error: AuthErrorHandler | None = None,
    ) -> None:
        self._gateway = gateway
        self._on_turn = on_turn
        self._on_permission_asked = on_permission_asked
        self._on_permission_resolved = on_permission_resolved
        self._on_resync = on_resync
        self._session = session
        self._on_event_id = on_event_id
        self._on_cursor_reset = on_cursor_reset
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._jitter = jitter
        self._sleep = sleep
        self._rand = rand
        self._last_event_id: int | None = initial_last_event_id
        self._stale_drops_logged: set[tuple[str, int]] = set()
        self._reconnects = 0
        self._reconnect_requested = asyncio.Event()
        self._effect_scheduler = effect_scheduler
        self._on_auth_error = on_auth_error
        self._paused = False
        self._pause_requested = asyncio.Event()
        self._resume_event = asyncio.Event()
        self._auth_stopped = False

    @property
    def last_event_id(self) -> int | None:
        """Highest event id seen; used as ``Last-Event-ID`` on reconnect."""
        return self._last_event_id

    @property
    def reconnects(self) -> int:
        """Number of reconnection cycles performed (diagnostics/tests)."""
        return self._reconnects

    async def trigger_reconnect(self) -> None:
        """Drop the current stream and resume from ``Last-Event-ID``.

        Used on device resume/network change (APK lifecycle): the running loop
        reconnects immediately without aborting the in-flight turn, so the
        server can replay durable events or emit ``resync`` when expired.
        """
        self._reconnect_requested.set()

    async def pause(self) -> None:
        """Close the active stream and sleep the loop (background lifecycle).

        Idempotent: while paused no connection is opened and no backoff/network
        traffic happens. State (``Last-Event-ID``) is preserved for ``resume``.
        """
        self._paused = True
        self._pause_requested.set()
        self._resume_event.clear()

    async def resume(self) -> None:
        """Wake from pause and reconnect from ``Last-Event-ID`` (idempotent).

        Equivalent to :meth:`trigger_reconnect`: the foreground loop reconnects
        immediately without aborting an in-flight turn.
        """
        self._paused = False
        self._pause_requested.clear()
        self._resume_event.set()
        self._reconnect_requested.set()

    async def run(self, *, max_cycles: int | None = None) -> None:
        """Consume the stream forever (or ``max_cycles`` connections for tests)."""
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            if self._paused:
                self._reconnect_requested.clear()
                await self._resume_event.wait()
                self._resume_event.clear()
                if self._paused:
                    continue
                self._reconnects += 1
            cycles += 1
            self._reconnect_requested.clear()
            self._auth_stopped = False
            try:
                await self._consume_connection()
            except asyncio.CancelledError:
                raise
            except Exception:
                # A transport/stream failure must NOT abort the turn; reconnect.
                logger.warning("SSE stream failed; reconnecting", exc_info=True)

            if self._auth_stopped:
                return
            if max_cycles is not None and cycles >= max_cycles:
                return

            if self._paused:
                continue

            if self._reconnect_requested.is_set():
                self._reconnect_requested.clear()
                self._reconnects += 1
                logger.info(
                    "SSE reconnect requested; resuming",
                    extra={
                        "event": "flet_sse_reconnect_requested",
                        "last_event_id": self._last_event_id,
                    },
                )
                continue

            delay = backoff_delay(
                self._reconnects,
                base=self._base_delay,
                cap=self._max_delay,
                jitter=self._jitter,
                rand=self._rand,
            )
            self._reconnects += 1
            await self._sleep_with_pause(delay)

    async def _await_sleep(self, delay: float) -> None:
        await self._sleep(delay)

    async def _sleep_with_pause(self, delay: float) -> None:
        """Backoff sleep that wakes immediately when the app is paused."""
        if self._paused:
            return
        sleep_task: asyncio.Task[None] = asyncio.create_task(self._await_sleep(delay))
        pause_task: asyncio.Task[bool] = asyncio.create_task(
            self._pause_requested.wait()
        )
        try:
            await asyncio.wait(
                {sleep_task, pause_task}, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for task in (sleep_task, pause_task):
                if not task.done():
                    task.cancel()
            for task in (sleep_task, pause_task):
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def _consume_connection(self) -> None:
        iterator = self._gateway.events(
            session=self._session, last_event_id=self._last_event_id
        ).__aiter__()
        reconnect_task = asyncio.create_task(self._reconnect_requested.wait())
        pause_task = asyncio.create_task(self._pause_requested.wait())
        next_task: asyncio.Task[Event] | None = None
        try:
            try:
                while True:
                    next_task = asyncio.create_task(_next_event(iterator))
                    done, _pending = await asyncio.wait(
                        {next_task, reconnect_task, pause_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if reconnect_task in done or pause_task in done:
                        if next_task in done and not next_task.cancelled():
                            with contextlib.suppress(StopAsyncIteration):
                                event = next_task.result()
                                if self._track(event):
                                    await self._dispatch(event)
                        else:
                            next_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await next_task
                        next_task = None
                        return
                    try:
                        event = next_task.result()
                    except StopAsyncIteration:
                        return
                    next_task = None
                    if not self._track(event):
                        continue
                    await self._dispatch(event)
            except GatewayAuthError:
                await self._notify_auth_error()
                self._auth_stopped = True
                return
        finally:
            reconnect_task.cancel()
            pause_task.cancel()
            for task in (reconnect_task, pause_task):
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if next_task is not None and not next_task.done():
                next_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await next_task
            await _close_iterator(iterator)

    async def _notify_auth_error(self) -> None:
        """Invoke the injected 401 handler once (fail-open if it raises)."""
        handler = self._on_auth_error
        if handler is None:
            logger.warning(
                "SSE auth error without handler; stopping pump",
                extra={"event": "flet_sse_auth_error_unhandled"},
            )
            return
        try:
            outcome = handler()
            if inspect.isawaitable(outcome):
                await outcome
        except Exception:
            logger.warning(
                "SSE auth error handler failed",
                extra={"event": "flet_sse_auth_handler_failed"},
                exc_info=True,
            )

    def _reset_cursor(self) -> None:
        """Clear the stale resume cursor after a resync control frame.

        After a ``resync`` the consumer reconciles state via REST, so the next
        durable events may carry ids LOWER than the old cursor (e.g. server
        sequence restarted or the persisted cursor came from another stream).
        Accepting them is required to avoid dropping the final answer forever.
        """
        had_cursor = self._last_event_id is not None
        self._last_event_id = None
        logger.info(
            "SSE resync: cursor reset",
            extra={
                "event": "flet_sse_cursor_reset",
                "had_cursor": had_cursor,
            },
        )
        handler = self._on_cursor_reset
        if handler is not None:
            try:
                handler()
            except Exception:
                logger.warning(
                    "SSE cursor reset callback failed",
                    extra={"event": "flet_sse_cursor_reset_failed"},
                    exc_info=True,
                )

    def _log_stale_drop(self, event: Event) -> None:
        """Warn once per unique durable event dropped by a stale cursor."""
        key = (event.type, event.event_id)
        if key in self._stale_drops_logged:
            return
        if len(self._stale_drops_logged) >= 256:
            self._stale_drops_logged.clear()
        self._stale_drops_logged.add(key)
        logger.warning(
            "SSE durable event dropped by stale cursor",
            extra={
                "event": "flet_sse_durable_dropped",
                "event_id": event.event_id,
                "last_event_id": self._last_event_id,
                "type": event.type,
            },
        )

    def _track(self, event: Event) -> bool:
        # A ``resync`` frame means REST reconciliation must replace any cursor
        # state: reset the client cursor (and notify the owner to clear its
        # coalescer/persisted state) BEFORE the resync effect runs asynchronously.
        if event.type == RESYNC_EVENT:
            self._reset_cursor()
            return True
        # ``hello`` is a per-connection control frame and
        # ``turn.delta``/``turn.progress`` are ephemeral; none are replayable.
        # They consume a server sequence id but must not advance the durable
        # resume cursor or trigger cursor persistence. Control frames can also
        # be emitted after live events queued in the handshake window, so they
        # must not drop those lower-id (real) events as duplicates.
        if event.type in NON_DURABLE_EVENT_TYPES:
            return True
        event_id = event.event_id
        if event_id <= 0:
            return True
        if self._last_event_id is not None and event_id <= self._last_event_id:
            self._log_stale_drop(event)
            return False
        self._last_event_id = event_id
        if self._on_event_id is not None:
            try:
                self._on_event_id(event_id)
            except Exception:
                logger.warning("SSE cursor callback failed", exc_info=True)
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
            scheduler = self._effect_scheduler
            if scheduler is not None:
                scheduler.submit("resync", lambda: self._on_resync(event))
            else:
                await self._on_resync(event)
        # ``hello`` and unknown events are intentionally ignored.


__all__ = ["CursorWriteCoalescer", "FletEventPump"]
