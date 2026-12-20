"""Durable per-conversation event sink, broker and SSE generator (Phase 2).

Design §3: a conversation owns one :class:`ConversationEventSink` holding

* a bounded **ring** of *discrete* events (``API_SSE_MAX_BUFFER``, default 256)
  each carrying a strictly increasing ``event_id`` (R-SSE-02);
* a **coalesced progress slot** (``latest_progress`` + ``version``) that never
  enters the ring and only assigns an id when the stream actually emits it
  (R-SSE-06, G3);
* a **guaranteed terminal slot** (``completed``/``error``/``cancelled``) that
  survives ring overflow so replay always carries the latest terminal
  (R-SSE-07, R-RES-04);
* ``Last-Event-ID`` **replay** when the id is still visible, otherwise a
  ``resync`` with a reason (R-SSE-03, R-SSE-04).

The :class:`EventBroker` creates sinks on demand and evicts idle, subscriber-less
ones with an LRU policy. Each :class:`Subscription` owns an
``asyncio.Queue(maxsize=64)``; producers use ``put_nowait`` and never block the
turn. This module is transport-only: it imports neither the core services nor
FastAPI, so it can be unit-tested in isolation.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol, TypeAlias

from utils.logging import get_module_logger, mask_conversation_key

logger = get_module_logger(__name__)

#: Wire protocol version carried in every envelope.
PROTOCOL_VERSION = 1
#: Event types that end a turn and must never be dropped.
TERMINAL_EVENT_TYPES = frozenset({"turn.completed", "turn.error", "turn.cancelled"})
#: The single coalesced progress type (never stored in the ring).
PROGRESS_EVENT_TYPE = "turn.progress"
#: Ephemeral incremental text delta (never stored in the ring or durable log).
DELTA_EVENT_TYPE = "turn.delta"
#: Event types persisted to the durable per-conversation event log.
DURABLE_EVENT_TYPES = frozenset(
    {
        "turn.started",
        "turn.text",
        "turn.completed",
        "turn.cancelled",
        "turn.error",
        "permission.asked",
        "permission.resolved",
    }
)
#: Default ring capacity per conversation (``API_SSE_MAX_BUFFER``).
DEFAULT_MAX_BUFFER = 256
#: Default per-subscriber queue capacity.
DEFAULT_MAX_QUEUE = 64
#: Default number of idle sinks kept before LRU eviction.
DEFAULT_MAX_SINKS = 128
#: Coalescing window for persisting the cursor after ephemeral/transient ids.
DEFAULT_CURSOR_FLUSH_SECONDS = 0.05

#: Reasons attached to a ``resync`` event.
RESYNC_UNKNOWN = "unknown"
RESYNC_EXPIRED = "expired"
RESYNC_OVERFLOW = "overflow"
RESYNC_BACKPRESSURE = "backpressure"

#: Key used for turns that were not given a ``turn_id`` (legacy callers/tests).
_SYNTHETIC_TURN_ID = ""

Clock = Callable[[], datetime]
MonotonicClock = Callable[[], float]
Sleeper = Callable[[float], Awaitable[None]]


def _iso_utc(moment: datetime) -> str:
    """Render a datetime as ISO-8601 UTC with the ``Z`` suffix."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


# ── Event envelope (task 2.1) ──────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """The event payload plus the SSE wire framing (task 2.1)."""

    v: int
    type: str
    event_id: int
    conversation: str
    turn_id: str | None
    session_id: str | None
    ts: str
    payload: dict[str, Any]
    session_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-ready mapping carried inside ``data:``."""
        return {
            "v": self.v,
            "type": self.type,
            "event_id": self.event_id,
            "conversation": self.conversation,
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "session_name": self.session_name,
            "ts": self.ts,
            "payload": self.payload,
        }

    def to_json(self) -> str:
        """Serialize the envelope as compact JSON (no spaces, UTF-8 safe)."""
        return json.dumps(self.to_dict(), separators=(",", ":"), ensure_ascii=False)

    def to_wire(self) -> str:
        """Render the ``id:``/``event:``/``data:`` SSE frame."""
        return f"id: {self.event_id}\nevent: {self.type}\ndata: {self.to_json()}\n\n"


@dataclass(frozen=True, slots=True)
class LogPruneOutcome:
    """Outcome of a durable event-log prune (removed rows + retention floor)."""

    removed: int
    floor: int


@dataclass(frozen=True, slots=True)
class EventLogState:
    """Hydration snapshot for one conversation's durable event log."""

    cursor: int
    evicted_upto: int
    events: tuple[EventEnvelope, ...]


class EventLogPort(Protocol):
    """Durable event-log operations consumed by the SSE sink/broker.

    Implementations wrap the SQLite state store (F1) but the SSE layer only
    depends on this structural contract so it stays transport-only and unit
    testable without a database. ``None``/``False`` returns signal a fail-open
    persistence failure instead of raising.
    """

    async def append_event(
        self, event: EventEnvelope, *, now: float
    ) -> LogPruneOutcome | None: ...

    async def read_after(
        self, conversation: str, last_event_id: int, up_to: int
    ) -> tuple[EventEnvelope, ...] | None: ...

    async def load_conversation(
        self, conversation: str, *, max_buffer: int
    ) -> EventLogState | None: ...

    async def save_cursor(
        self, conversation: str, cursor: int, *, now: float
    ) -> bool: ...

    async def prune_conversation(
        self, conversation: str
    ) -> LogPruneOutcome | None: ...

    async def prune_all(self) -> int | None: ...


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """Outcome of a ``Last-Event-ID`` replay attempt."""

    events: tuple[EventEnvelope, ...] = ()
    resync_reason: str | None = None

    @property
    def needs_resync(self) -> bool:
        return self.resync_reason is not None


@dataclass(slots=True)
class _AppendItem:
    event: EventEnvelope


@dataclass(slots=True)
class _CursorItem:
    cursor: int


@dataclass(slots=True)
class _BarrierItem:
    future: asyncio.Future[None]


_WriteItem: TypeAlias = _AppendItem | _CursorItem | _BarrierItem


# ── Per-subscriber backpressure (task 2.7) ─────────────────────────────


class Subscription:
    """A single SSE reader with a bounded, never-blocking queue."""

    def __init__(self, conversation: str, *, max_queue: int = DEFAULT_MAX_QUEUE) -> None:
        if max_queue < 1:
            raise ValueError("max_queue must be >= 1")
        self.conversation = conversation
        self.max_queue = max_queue
        self.queue: asyncio.Queue[EventEnvelope] = asyncio.Queue(maxsize=max_queue)
        self.needs_resync = False
        self.resync_reason: str | None = None
        self.closed = False
        #: Highest real (non-transient) event id handed to this subscriber.
        self.last_delivered_id: int | None = None

    def offer(self, event: EventEnvelope) -> None:
        """Enqueue ``event`` without ever awaiting or blocking the producer.

        Backpressure policy (design §3 / R-SINK-05): a terminal is *never*
        discarded. When the queue is full a terminal first drops the oldest
        non-terminal (from any turn); if only terminals remain it flags a single
        ``resync`` instead of enqueueing. Coalesced progress never reaches this
        queue — it lives in the sink's ``_progress`` and is pulled through
        ``take_progress`` — so queued non-terminals are plain discrete events.
        """
        if self.closed:
            return

        if event.type in TERMINAL_EVENT_TYPES:
            if self.queue.full() and not self._drop_oldest_non_terminal():
                # Queue holds only terminals: keep them and let replay recover.
                self._flag_resync(RESYNC_OVERFLOW)
                return
            self.queue.put_nowait(event)
            return

        if self.queue.full() and not self._drop_oldest_non_terminal():
            self._flag_resync(RESYNC_BACKPRESSURE)
            return
        self.queue.put_nowait(event)

    def offer_delta(self, event: EventEnvelope) -> None:
        """Enqueue an ephemeral delta, dropping only the delta when full.

        Deltas are non-authoritative (``turn.text`` reconciles), so a slow
        consumer never evicts durable events, never flags ``resync`` and never
        blocks the producer.
        """
        if self.closed or self.queue.full():
            return
        self.queue.put_nowait(event)

    def close(self) -> None:
        """Mark the subscription closed and release any queued events."""
        self.closed = True
        self._clear()

    def _drain(self) -> list[EventEnvelope]:
        items: list[EventEnvelope] = []
        while True:
            try:
                items.append(self.queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        return items

    def _refill(self, items: Iterable[EventEnvelope]) -> None:
        for item in items:
            try:
                self.queue.put_nowait(item)
            except asyncio.QueueFull:
                break

    def _clear(self) -> None:
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def _drop_oldest_non_terminal(self) -> bool:
        items = self._drain()
        for index, item in enumerate(items):
            if item.type not in TERMINAL_EVENT_TYPES:
                del items[index]
                self._refill(items)
                return True
        self._refill(items)
        return False

    def _flag_resync(self, reason: str) -> None:
        if self.needs_resync:
            return
        self.needs_resync = True
        self.resync_reason = reason
        items = self._drain()
        self._refill(item for item in items if item.type in TERMINAL_EVENT_TYPES)


# ── Per-conversation sink (tasks 2.2–2.5) ──────────────────────────────


class ConversationEventSink:
    """Bounded ring + coalesced progress + guaranteed terminal, per conversation."""

    def __init__(
        self,
        conversation: str,
        *,
        max_buffer: int = DEFAULT_MAX_BUFFER,
        clock: Clock | None = None,
        event_log: EventLogPort | None = None,
        now_seconds: Callable[[], float] | None = None,
        cursor_flush_interval: float = DEFAULT_CURSOR_FLUSH_SECONDS,
    ) -> None:
        if max_buffer < 1:
            raise ValueError("max_buffer must be >= 1")
        self.conversation = conversation
        self.max_buffer = max_buffer
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._event_log: EventLogPort | None = event_log
        self._now_seconds: Callable[[], float] = now_seconds or time.time
        self._cursor_flush_interval = max(0.0, float(cursor_flush_interval))
        self._ring: deque[EventEnvelope] = deque()
        self._counter = 0
        self._evicted_upto = 0
        #: One terminal per ``turn_id`` (R-SINK-01).
        self._terminals: dict[str, EventEnvelope] = {}
        #: Arrival order of terminal keys for bounded eviction.
        self._terminal_order: deque[str] = deque()
        #: Progress keyed per ``turn_id`` -> ``(global_seq, envelope)``.
        self._progress: dict[str, tuple[int, EventEnvelope]] = {}
        self._progress_seq = 0
        #: Active turn ids (``begin_turn``/``end_turn`` idempotent).
        self._active_turns: set[str] = set()
        #: Active turns counted per ``session_name`` (busy is ``any(count>0)``).
        self._busy_counts: dict[str, int] = {}
        self._subscribers: set[Subscription] = set()
        # -- durable event-log state (in-memory no-ops when no log is injected)
        self._hydrated = event_log is None
        self._hydrate_lock = asyncio.Lock()
        self._hydration_failed = False
        self._persistence_degraded = False
        self._degraded_from_id: int | None = None
        self._outbox: deque[_WriteItem] = deque()
        self._writer_task: asyncio.Task[None] | None = None
        self._pending_cursor: int | None = None
        self._cursor_timer: asyncio.TimerHandle | None = None

    # -- identity / lifecycle ------------------------------------------

    @property
    def last_event_id(self) -> int:
        """Highest ``event_id`` ever assigned by this sink."""
        return self._counter

    @property
    def ring_size(self) -> int:
        return len(self._ring)

    @property
    def evicted_upto(self) -> int:
        """Retention floor: highest id no longer replayable (0 when none)."""
        return self._evicted_upto

    @property
    def hydrated(self) -> bool:
        """Whether the durable log (if any) was loaded for this sink."""
        return self._hydrated

    @property
    def persistence_degraded(self) -> bool:
        """Whether durable persistence failed and the sink fell back in memory."""
        return self._persistence_degraded

    @property
    def degraded_from_id(self) -> int | None:
        """First event id affected by a persistence failure (if degraded)."""
        return self._degraded_from_id

    @property
    def terminal(self) -> EventEnvelope | None:
        """Most recently recorded terminal (legacy single-turn accessor)."""
        if not self._terminals:
            return None
        if self._terminal_order:
            latest = self._terminals.get(self._terminal_order[-1])
            if latest is not None:
                return latest
        return next(reversed(self._terminals.values()))

    def terminal_for(self, turn_id: str | None) -> EventEnvelope | None:
        """Return the terminal recorded for ``turn_id`` (if any)."""
        return self._terminals.get(self._turn_key(turn_id))

    @property
    def terminals(self) -> dict[str, EventEnvelope]:
        """Snapshot of the per-turn terminal registry."""
        return dict(self._terminals)

    @property
    def latest_progress(self) -> EventEnvelope | None:
        """Most recently updated progress across all turns."""
        if not self._progress:
            return None
        return max(self._progress.values(), key=lambda item: item[0])[1]

    @property
    def progress_version(self) -> int:
        """Global, monotonically increasing progress sequence."""
        return self._progress_seq

    def progress_for(self, turn_id: str | None) -> EventEnvelope | None:
        """Return the latest coalesced progress for ``turn_id`` (if any)."""
        entry = self._progress.get(self._turn_key(turn_id))
        return None if entry is None else entry[1]

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    @property
    def busy(self) -> bool:
        """Whether any session currently holds an active turn."""
        return any(count > 0 for count in self._busy_counts.values())

    @property
    def active_turns(self) -> frozenset[str]:
        return frozenset(self._active_turns)

    @property
    def evictable(self) -> bool:
        """A sink may be evicted when nobody listens and no turn is in flight."""
        return self.subscriber_count == 0 and not self._active_turns

    def begin_turn(self, turn_id: str | None = None, session_name: str | None = None) -> None:
        """Mark ``turn_id`` active; idempotent per turn (R-SINK-02)."""
        key = self._turn_key(turn_id)
        if key in self._active_turns:
            return
        self._active_turns.add(key)
        session_key = session_name if session_name is not None else key
        self._busy_counts[session_key] = self._busy_counts.get(session_key, 0) + 1

    def end_turn(self, turn_id: str | None = None, session_name: str | None = None) -> None:
        """Release ``turn_id``; only its session's count is decremented."""
        key = self._turn_key(turn_id)
        if key not in self._active_turns:
            return
        self._active_turns.discard(key)
        session_key = session_name if session_name is not None else key
        remaining = self._busy_counts.get(session_key, 0) - 1
        if remaining > 0:
            self._busy_counts[session_key] = remaining
        else:
            self._busy_counts.pop(session_key, None)
        # Reclaim the turn's coalesced progress slot once the turn ends: the
        # durable terminal lives in ``_terminals``, so keeping progress around
        # only leaks one entry per completed turn (WARNING: unbounded growth).
        self._progress.pop(key, None)

    def subscribe(self, *, max_queue: int = DEFAULT_MAX_QUEUE) -> Subscription:
        subscription = Subscription(self.conversation, max_queue=max_queue)
        self._subscribers.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        self._subscribers.discard(subscription)

    # -- emission ------------------------------------------------------

    def append(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        turn_id: str | None = None,
        session_id: str | None = None,
        session_name: str | None = None,
    ) -> EventEnvelope:
        """Append a discrete event: assign an id, store it and fan out.

        ``turn.progress`` is coalesced and must go through
        :meth:`update_progress`, never the ring.
        """
        if event_type == PROGRESS_EVENT_TYPE:
            raise ValueError("use update_progress() for coalesced turn.progress")
        if event_type == DELTA_EVENT_TYPE:
            raise ValueError("use emit_delta() for ephemeral turn.delta")
        event = self._build(
            event_type,
            payload,
            event_id=self._next_id(),
            turn_id=turn_id,
            session_id=session_id,
            session_name=session_name,
        )
        # Store BEFORE promoting the terminal so eviction still sees the previous
        # terminal as protected (an evicted terminal is never counted as lost).
        self._store(event)
        if event_type in TERMINAL_EVENT_TYPES:
            self._remember_terminal(turn_id, event)
        self._dispatch(event)
        if event_type in DURABLE_EVENT_TYPES:
            self._schedule_persist(event)
        return event

    def emit_delta(
        self,
        payload: dict[str, Any],
        *,
        turn_id: str | None = None,
        session_id: str | None = None,
        session_name: str | None = None,
    ) -> EventEnvelope:
        """Emit an ephemeral ``turn.delta`` (no ring, no DB, no terminal state).

        Deltas consume a monotonic conversation id so ordering/cursor semantics
        stay uniform, but they are never replayed and never persisted.
        """
        event = self._build(
            DELTA_EVENT_TYPE,
            payload,
            event_id=self._next_id(),
            turn_id=turn_id,
            session_id=session_id,
            session_name=session_name,
        )
        self._note_ephemeral_cursor()
        self._dispatch_delta(event)
        return event

    def update_progress(
        self,
        payload: dict[str, Any],
        *,
        turn_id: str | None = None,
        session_id: str | None = None,
        session_name: str | None = None,
    ) -> int:
        """Overwrite one turn's coalesced progress slot; returns the new version.

        No ``event_id`` is assigned here (R-SSE-06): the stream assigns one only
        when it actually emits the latest version. Updates are keyed per
        ``turn_id`` so turns never overwrite each other (R-SINK-03).
        """
        self._progress_seq += 1
        self._progress[self._turn_key(turn_id)] = (
            self._progress_seq,
            self._build(
                PROGRESS_EVENT_TYPE,
                payload,
                event_id=0,
                turn_id=turn_id,
                session_id=session_id,
                session_name=session_name,
            ),
        )
        return self._progress_seq

    def progress_seen(self) -> dict[str, int]:
        """Snapshot the per-turn progress sequence (for connect-time baseline)."""
        return {key: entry[0] for key, entry in self._progress.items()}

    def take_progress(
        self, seen: dict[str, int]
    ) -> list[tuple[str, EventEnvelope]]:
        """Return per-turn progress newer than ``seen`` and advance ``seen``.

        Each returned event carries a fresh ``event_id``; ``seen`` is updated in
        place so a subsequent call only surfaces genuinely newer updates.
        """
        emitted: list[tuple[str, EventEnvelope]] = []
        for key, (seq, envelope) in self._progress.items():
            if seq <= seen.get(key, 0):
                continue
            seen[key] = seq
            emitted.append(
                (
                    key,
                    replace(envelope, event_id=self._next_id(), ts=self._now()),
                )
            )
        if emitted:
            self._note_ephemeral_cursor()
        return emitted

    def emit_transient(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        turn_id: str | None = None,
        session_id: str | None = None,
        session_name: str | None = None,
    ) -> EventEnvelope:
        """Build a per-connection event (``hello``/``resync``) without storing it."""
        event_id = self._next_id()
        self._note_ephemeral_cursor()
        return self._build(
            event_type,
            payload,
            event_id=event_id,
            turn_id=turn_id,
            session_id=session_id,
            session_name=session_name,
        )

    # -- durable log lifecycle -----------------------------------------

    async def ahydrate(self) -> None:
        """Load cursor, floor, ring and terminals from the durable log once."""
        if self._hydrated:
            return
        if self._event_log is None:
            self._hydrated = True
            return
        async with self._hydrate_lock:
            if self._hydrated:
                return
            try:
                state = await self._event_log.load_conversation(
                    self.conversation, max_buffer=self.max_buffer
                )
            except Exception as exc:
                self._mark_degraded(0, operation="load_conversation", exc=exc)
                self._hydration_failed = True
                self._hydrated = True
                return
            if state is None:
                self._mark_degraded(0, operation="load_conversation")
                self._hydration_failed = True
                self._hydrated = True
                return
            self._counter = max(self._counter, state.cursor)
            self._evicted_upto = max(self._evicted_upto, state.evicted_upto)
            for envelope in state.events:
                if envelope.event_id <= self._evicted_upto:
                    continue
                self._store(envelope)
                if envelope.type in TERMINAL_EVENT_TYPES:
                    self._remember_terminal(envelope.turn_id, envelope)
            self._hydrated = True

    async def flush(self) -> None:
        """Wait until every queued durable write and pending cursor is applied."""
        if self._event_log is None or self._hydration_failed:
            return
        self._flush_pending_cursor()
        loop = asyncio.get_running_loop()
        future: asyncio.Future[None] = loop.create_future()
        self._outbox.append(_BarrierItem(future))
        self._ensure_writer()
        await future
        task = self._writer_task
        if task is not None and not task.done():
            with contextlib.suppress(Exception):
                await task

    async def aclose(self) -> None:
        """Flush pending writes/cursor and stop the write-behind task."""
        self._cancel_cursor_timer()
        if self._event_log is None:
            return
        try:
            await self.flush()
        except Exception as exc:
            logger.warning(
                "SSE event-log flush failed on shutdown",
                extra={
                    "event": "sse_event_persist_failed",
                    "operation": "flush",
                    "chat_id_masked": mask_conversation_key(self.conversation),
                    "error_type": type(exc).__name__,
                },
            )
        task = self._writer_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def aprune(self) -> LogPruneOutcome | None:
        """Prune this conversation's durable log and advance the floor/ring."""
        log = self._event_log
        if log is None or self._hydration_failed:
            return None
        try:
            outcome = await log.prune_conversation(self.conversation)
        except Exception as exc:
            self._mark_degraded(self._counter, operation="prune_conversation", exc=exc)
            return None
        if outcome is None:
            self._mark_degraded(self._counter, operation="prune_conversation")
            return None
        if outcome.floor > self._evicted_upto:
            self._evicted_upto = outcome.floor
            self._trim_ring(outcome.floor)
        return outcome

    # -- replay (task 2.5 / F3) ----------------------------------------

    def replay(self, last_event_id: int | None) -> ReplayResult:
        """Replay discrete events after ``last_event_id`` or ask for a resync.

        In-memory ring semantics (no durable log injected, or persistence
        degraded before hydration). Durable replay goes through :meth:`areplay`.
        """
        if last_event_id is None:
            return ReplayResult()

        if last_event_id < 0 or last_event_id > self._counter:
            return ReplayResult(resync_reason=RESYNC_UNKNOWN)

        if last_event_id < self._evicted_upto:
            return ReplayResult(resync_reason=RESYNC_OVERFLOW)

        return ReplayResult(events=self._merge_memory_replay(last_event_id))

    async def areplay(
        self, last_event_id: int | None, *, snapshot_max: int | None = None
    ) -> ReplayResult:
        """Durable replay with ``floor``/``cursor`` semantics, fail-open.

        * ``L < 0`` or ``L > cursor`` -> ``resync unknown``.
        * ``L < floor`` -> ``resync expired`` (retention/TTL eviction).
        * ``floor <= L <= cursor`` -> replay durable events ``id > L`` up to
          ``snapshot_max`` merged with the in-memory ring (deduped by id) plus
          the live queue for ids above the snapshot.
        """
        if last_event_id is None:
            return ReplayResult()
        if self._event_log is None:
            return self.replay(last_event_id)
        if not self._hydrated:
            await self.ahydrate()

        if last_event_id < 0 or last_event_id > self._counter:
            return ReplayResult(resync_reason=RESYNC_UNKNOWN)
        floor = self._evicted_upto
        if last_event_id < floor:
            return ReplayResult(resync_reason=RESYNC_EXPIRED)
        if self._hydration_failed:
            return self.replay(last_event_id)

        upper = self._counter if snapshot_max is None else min(snapshot_max, self._counter)
        if self._persistence_degraded:
            if last_event_id < upper:
                return ReplayResult(resync_reason=RESYNC_OVERFLOW)
            return ReplayResult()

        log = self._event_log
        try:
            stored = await log.read_after(self.conversation, last_event_id, upper)
        except Exception as exc:
            self._mark_degraded(last_event_id, operation="read_after", exc=exc)
            return ReplayResult(resync_reason=RESYNC_UNKNOWN)
        if stored is None:
            self._mark_degraded(last_event_id, operation="read_after")
            return ReplayResult(resync_reason=RESYNC_UNKNOWN)

        merged: dict[int, EventEnvelope] = {}
        for event in stored:
            if last_event_id < event.event_id <= upper and event.event_id > floor:
                merged[event.event_id] = event
        for event in self._ring:
            if last_event_id < event.event_id <= upper and event.event_id > floor:
                merged[event.event_id] = event
        for terminal in self._terminals.values():
            if last_event_id < terminal.event_id <= upper and terminal.event_id > floor:
                merged.setdefault(terminal.event_id, terminal)
        events = tuple(sorted(merged.values(), key=lambda event: event.event_id))
        return ReplayResult(events=events)

    def _merge_memory_replay(self, last_event_id: int) -> tuple[EventEnvelope, ...]:
        # Union the ring with EVERY per-turn terminal so a reconnect recovers all
        # terminals, not just the latest one (R-SINK-01/R-API-05).
        events = [event for event in self._ring if event.event_id > last_event_id]
        seen_ids = {event.event_id for event in events}
        for terminal in self._terminals.values():
            if terminal.event_id > last_event_id and terminal.event_id not in seen_ids:
                events.append(terminal)
                seen_ids.add(terminal.event_id)
        events.sort(key=lambda event: event.event_id)
        return tuple(events)

    # -- internals -----------------------------------------------------

    def _next_id(self) -> int:
        self._counter += 1
        return self._counter

    def _now(self) -> str:
        return _iso_utc(self._clock())

    def _build(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        event_id: int,
        turn_id: str | None,
        session_id: str | None,
        session_name: str | None = None,
    ) -> EventEnvelope:
        return EventEnvelope(
            v=PROTOCOL_VERSION,
            type=event_type,
            event_id=event_id,
            conversation=self.conversation,
            turn_id=turn_id,
            session_id=session_id,
            session_name=session_name,
            ts=self._now(),
            payload=dict(payload),
        )

    def _turn_key(self, turn_id: str | None) -> str:
        """Stable registry key for a turn (synthetic key when ``turn_id`` absent)."""
        return turn_id if turn_id is not None else _SYNTHETIC_TURN_ID

    def _store(self, event: EventEnvelope) -> None:
        # Terminals live in ``_terminals`` even after leaving the ring, so a ring
        # eviction of a still-registered terminal is never counted as "lost".
        protected_ids = {terminal.event_id for terminal in self._terminals.values()}
        memory_floor = self._event_log is None or self._hydration_failed
        while len(self._ring) >= self.max_buffer:
            oldest = self._ring.popleft()
            if memory_floor and oldest.event_id not in protected_ids:
                self._evicted_upto = max(self._evicted_upto, oldest.event_id)
        self._ring.append(event)

    def _remember_terminal(self, turn_id: str | None, event: EventEnvelope) -> None:
        """Record one terminal per turn and keep the registry bounded (T1.5)."""
        key = self._turn_key(turn_id)
        if key in self._terminals:
            with contextlib.suppress(ValueError):
                self._terminal_order.remove(key)
        self._terminals[key] = event
        self._terminal_order.append(key)
        self._evict_terminals()

    def _evict_terminals(self) -> None:
        """Drop the oldest *inactive* terminal when over ``max_buffer``.

        A live turn's terminal is never discarded; if every terminal belongs to
        an active turn the registry is allowed to grow temporarily (T1.5).
        """
        while len(self._terminals) > self.max_buffer:
            victim: str | None = None
            for key in self._terminal_order:
                if key not in self._active_turns:
                    victim = key
                    break
            if victim is None:
                return
            terminal = self._terminals.pop(victim)
            with contextlib.suppress(ValueError):
                self._terminal_order.remove(victim)
            memory_floor = self._event_log is None or self._hydration_failed
            if memory_floor and all(
                event.event_id != terminal.event_id for event in self._ring
            ):
                self._evicted_upto = max(self._evicted_upto, terminal.event_id)

    def _dispatch(self, event: EventEnvelope) -> None:
        for subscription in tuple(self._subscribers):
            subscription.offer(event)

    def _dispatch_delta(self, event: EventEnvelope) -> None:
        for subscription in tuple(self._subscribers):
            subscription.offer_delta(event)

    def _trim_ring(self, floor: int) -> None:
        while self._ring and self._ring[0].event_id <= floor:
            self._ring.popleft()
        stale = [
            key
            for key, terminal in self._terminals.items()
            if terminal.event_id <= floor
        ]
        for key in stale:
            self._terminals.pop(key, None)
            with contextlib.suppress(ValueError):
                self._terminal_order.remove(key)

    # -- write-behind persistence --------------------------------------

    def _can_persist(self) -> bool:
        return (
            self._event_log is not None
            and self._hydrated
            and not self._hydration_failed
            and not self._persistence_degraded
        )

    def _mark_degraded(
        self, event_id: int, *, operation: str, exc: Exception | None = None
    ) -> None:
        self._persistence_degraded = True
        if self._degraded_from_id is None or event_id < self._degraded_from_id:
            self._degraded_from_id = event_id
        extra: dict[str, Any] = {
            "event": "sse_event_persist_failed",
            "operation": operation,
            "event_id": event_id,
            "chat_id_masked": mask_conversation_key(self.conversation),
        }
        if exc is not None:
            extra["error_type"] = type(exc).__name__
        logger.error("SSE durable event-log operation failed", extra=extra)

    def _schedule_persist(self, event: EventEnvelope) -> None:
        if not self._can_persist():
            return
        self._outbox.append(_AppendItem(event))
        self._ensure_writer()

    def _ensure_writer(self) -> None:
        if self._writer_task is not None and not self._writer_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._writer_task = loop.create_task(self._drain_outbox())

    async def _drain_outbox(self) -> None:
        while True:
            while self._outbox:
                item = self._outbox.popleft()
                await self._process_item(item)
            if not self._outbox:
                self._writer_task = None
                return

    async def _process_item(self, item: _WriteItem) -> None:
        if isinstance(item, _BarrierItem):
            if not item.future.done():
                item.future.set_result(None)
            return
        log = self._event_log
        if log is None or self._hydration_failed:
            return
        if isinstance(item, _AppendItem):
            if self._persistence_degraded:
                return
            try:
                outcome = await log.append_event(item.event, now=self._now_seconds())
            except Exception as exc:
                self._mark_degraded(
                    item.event.event_id, operation="append_event", exc=exc
                )
                return
            if outcome is None:
                self._mark_degraded(
                    item.event.event_id, operation="append_event"
                )
                return
            if outcome.floor > self._evicted_upto:
                self._evicted_upto = outcome.floor
                self._trim_ring(outcome.floor)
            return
        # _CursorItem
        if self._persistence_degraded:
            return
        try:
            saved = await log.save_cursor(
                self.conversation, item.cursor, now=self._now_seconds()
            )
        except Exception as exc:
            self._mark_degraded(item.cursor, operation="save_cursor", exc=exc)
            return
        if not saved:
            self._mark_degraded(item.cursor, operation="save_cursor")

    def _note_ephemeral_cursor(self) -> None:
        log = self._event_log
        if (
            log is None
            or not self._hydrated
            or self._hydration_failed
            or self._persistence_degraded
        ):
            return
        cursor = self._counter
        self._pending_cursor = (
            cursor if self._pending_cursor is None else max(self._pending_cursor, cursor)
        )
        if self._cursor_timer is not None:
            return
        if self._cursor_flush_interval <= 0:
            self._flush_pending_cursor()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._cursor_timer = loop.call_later(
            self._cursor_flush_interval, self._on_cursor_timer
        )

    def _on_cursor_timer(self) -> None:
        self._cursor_timer = None
        self._flush_pending_cursor()

    def _flush_pending_cursor(self) -> None:
        self._cancel_cursor_timer()
        cursor = self._pending_cursor
        self._pending_cursor = None
        if cursor is None:
            return
        if not self._can_persist():
            return
        self._outbox.append(_CursorItem(cursor))
        self._ensure_writer()

    def _cancel_cursor_timer(self) -> None:
        if self._cursor_timer is not None:
            self._cursor_timer.cancel()
            self._cursor_timer = None


# ── Broker (task 2.6) ──────────────────────────────────────────────────


class EventBroker:
    """Owns one sink per conversation and evicts idle, unsubscribed sinks (LRU)."""

    def __init__(
        self,
        *,
        max_buffer: int = DEFAULT_MAX_BUFFER,
        max_queue: int = DEFAULT_MAX_QUEUE,
        max_sinks: int = DEFAULT_MAX_SINKS,
        event_log: EventLogPort | None = None,
        now_seconds: Callable[[], float] | None = None,
        cursor_flush_interval: float = DEFAULT_CURSOR_FLUSH_SECONDS,
    ) -> None:
        if max_sinks < 1:
            raise ValueError("max_sinks must be >= 1")
        self._max_buffer = max_buffer
        self._max_queue = max_queue
        self._max_sinks = max_sinks
        self._event_log = event_log
        self._now_seconds = now_seconds
        self._cursor_flush_interval = cursor_flush_interval
        self._sinks: dict[str, ConversationEventSink] = {}
        self._access: dict[str, int] = {}
        self._access_seq = 0

    @property
    def sink_count(self) -> int:
        return len(self._sinks)

    def has_sink(self, conversation: str) -> bool:
        return conversation in self._sinks

    def peek(self, conversation: str) -> ConversationEventSink | None:
        return self._sinks.get(conversation)

    def sink_for(self, conversation: str) -> ConversationEventSink:
        sink = self._sinks.get(conversation)
        if sink is None:
            sink = ConversationEventSink(
                conversation,
                max_buffer=self._max_buffer,
                event_log=self._event_log,
                now_seconds=self._now_seconds,
                cursor_flush_interval=self._cursor_flush_interval,
            )
            self._sinks[conversation] = sink
        self._touch(conversation)
        self._evict_idle(keep=conversation)
        return sink

    async def asink_for(self, conversation: str) -> ConversationEventSink:
        """Return the conversation sink, hydrated from the durable log if any."""
        sink = self.sink_for(conversation)
        await sink.ahydrate()
        return sink

    def subscribe(
        self,
        conversation: str,
        *,
        last_event_id: int | None = None,
    ) -> tuple[ConversationEventSink, Subscription, ReplayResult]:
        """In-memory subscribe path (no hydration/replay awaits)."""
        sink = self.sink_for(conversation)
        subscription = sink.subscribe(max_queue=self._max_queue)
        self._touch(conversation)
        return sink, subscription, sink.replay(last_event_id)

    async def asubscribe(
        self,
        conversation: str,
        *,
        last_event_id: int | None = None,
    ) -> tuple[ConversationEventSink, Subscription, ReplayResult]:
        """Durable-aware subscribe: hydrate, register, snapshot and replay.

        The subscription is registered BEFORE the replay snapshot so events
        emitted while the durable read is in flight land exactly once in the
        live queue (ids above ``snapshot_max``).
        """
        sink = await self.asink_for(conversation)
        subscription = sink.subscribe(max_queue=self._max_queue)
        self._touch(conversation)
        snapshot_max = sink.last_event_id
        replay = await sink.areplay(last_event_id, snapshot_max=snapshot_max)
        return sink, subscription, replay

    async def aprune_live(self) -> None:
        """Advance floors/rings of live sinks after a periodic prune."""
        for sink in tuple(self._sinks.values()):
            await sink.aprune()

    async def aclose(self) -> None:
        """Flush and close every live sink's write-behind persistence."""
        for sink in tuple(self._sinks.values()):
            await sink.aclose()

    def unsubscribe(self, conversation: str, subscription: Subscription) -> None:
        sink = self._sinks.get(conversation)
        if sink is not None:
            sink.unsubscribe(subscription)
            self._touch(conversation)
        self._evict_idle()

    # -- internals -----------------------------------------------------

    def _touch(self, conversation: str) -> None:
        self._access_seq += 1
        self._access[conversation] = self._access_seq

    def _evict_idle(self, *, keep: str | None = None) -> None:
        while len(self._sinks) > self._max_sinks:
            candidates = [
                cid
                for cid, sink in self._sinks.items()
                if cid != keep and sink.evictable
            ]
            if not candidates:
                break
            victim = min(candidates, key=lambda cid: self._access.get(cid, 0))
            del self._sinks[victim]
            self._access.pop(victim, None)


# ── SSE generator (task 2.8) ───────────────────────────────────────────


def _matches_session(event: EventEnvelope, session_filter: str | None) -> bool:
    """Whether ``event`` belongs to the requested session (handle or ``ses_`` id)."""
    if session_filter is None:
        return True
    return event.session_name == session_filter or event.session_id == session_filter


async def event_stream(
    sink: ConversationEventSink,
    subscription: Subscription,
    *,
    last_event_id: int | None,
    heartbeat: float = 20.0,
    retry_ms: int = 3000,
    clock: MonotonicClock | None = None,
    sleep: Sleeper | None = None,
    client_id: str | None = None,
    replay_result: ReplayResult | None = None,
    session_filter: str | None = None,
) -> AsyncGenerator[str, None]:
    """Yield SSE frames: ``retry:`` + ``hello`` + replay/resync + live/heartbeat.

    ``clock``/``sleep`` are injectable so tests drive heartbeats deterministically
    with a fake clock instead of real timers.

    ``replay_result`` is the snapshot the broker computed AT SUBSCRIBE TIME. The
    router passes it so events emitted between the subscription and the moment
    the generator starts (the handshake window) are delivered exactly once: by
    the live queue only. Recomputing the replay here instead would deliver those
    events twice (once from the ring, once from the queue). When omitted, a fresh
    replay is computed for direct/standalone callers.
    """
    monotonic = clock or time.monotonic
    sleeper: Sleeper = sleep or asyncio.sleep
    interval = max(heartbeat, 0.001)
    conversation = str(sink.conversation)
    masked = mask_conversation_key(conversation)

    # Snapshot the progress sequence BEFORE the handshake: pre-existing progress
    # is not replayed, but any update after the connection starts is delivered.
    seen_progress = sink.progress_seen()

    def deliver(event: EventEnvelope) -> str:
        """Wire a data frame and remember the last real id delivered."""
        current = subscription.last_delivered_id
        subscription.last_delivered_id = (
            event.event_id if current is None else max(current, event.event_id)
        )
        return event.to_wire()

    hello = sink.emit_transient(
        "hello",
        {
            "conversation": conversation,
            "heartbeat_s": heartbeat,
            "retry_ms": retry_ms,
        },
    )
    logger.info(
        "SSE client connected",
        extra={
            "event": "sse_connected",
            "conversation": masked,
            "chat_id_masked": masked,
            "client_id": client_id,
            "last_event_id": last_event_id,
        },
    )

    replayed_max_id: int | None = None

    try:
        yield f"retry: {retry_ms}\n\n"
        yield hello.to_wire()

        replay = replay_result if replay_result is not None else sink.replay(last_event_id)
        if replay.resync_reason is not None:
            resync = sink.emit_transient(
                "resync",
                {"reason": replay.resync_reason, "last_event_id": last_event_id},
            )
            logger.info(
                "SSE client requires resync",
                extra={
                    "event": "sse_resync",
                    "conversation": masked,
                    "chat_id_masked": masked,
                    "client_id": client_id,
                    "last_event_id": last_event_id,
                    "reason": replay.resync_reason,
                },
            )
            yield resync.to_wire()
        elif replay.events:
            replayed_max_id = max(event.event_id for event in replay.events)
            replayed = [
                event for event in replay.events if _matches_session(event, session_filter)
            ]
            logger.info(
                "SSE replaying buffered events",
                extra={
                    "event": "sse_replay",
                    "conversation": masked,
                    "chat_id_masked": masked,
                    "client_id": client_id,
                    "last_event_id": last_event_id,
                    "count": len(replayed),
                    "session_filter": session_filter,
                },
            )
            for event in replayed:
                yield deliver(event)

        last_heartbeat = monotonic()

        while not subscription.closed:
            frames: list[str] = []

            for _turn_id, progress in sink.take_progress(seen_progress):
                if _matches_session(progress, session_filter):
                    frames.append(deliver(progress))

            if subscription.needs_resync:
                subscription.needs_resync = False
                reason = subscription.resync_reason or RESYNC_BACKPRESSURE
                subscription.resync_reason = None
                # Resume from the last id this subscriber actually received (not
                # the global latest) so replay still recovers dropped terminals.
                resume_from = subscription.last_delivered_id
                if resume_from is None:
                    resume_from = 0
                resync = sink.emit_transient(
                    "resync",
                    {"reason": reason, "last_event_id": resume_from},
                )
                logger.info(
                    "SSE backpressure resync",
                    extra={
                        "event": "sse_resync",
                        "conversation": masked,
                        "chat_id_masked": masked,
                        "client_id": client_id,
                        "last_event_id": resume_from,
                        "reason": reason,
                    },
                )
                frames.append(resync.to_wire())

            while True:
                try:
                    event = subscription.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if replayed_max_id is not None and event.event_id <= replayed_max_id:
                    continue
                if _matches_session(event, session_filter):
                    frames.append(deliver(event))

            now = monotonic()
            if now - last_heartbeat >= interval:
                last_heartbeat = now
                frames.append(f": hb {sink.last_event_id}\n\n")

            if frames:
                for frame in frames:
                    yield frame
                continue

            await sleeper(max(0.0, interval - (monotonic() - last_heartbeat)))
    finally:
        subscription.close()
        logger.info(
            "SSE client disconnected",
            extra={
                "event": "sse_disconnected",
                "conversation": masked,
                "chat_id_masked": masked,
                "client_id": client_id,
                "last_event_id": last_event_id,
            },
        )
