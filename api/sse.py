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
from typing import Any

from utils.logging import get_module_logger, mask_conversation_key

logger = get_module_logger(__name__)

#: Wire protocol version carried in every envelope.
PROTOCOL_VERSION = 1
#: Event types that end a turn and must never be dropped.
TERMINAL_EVENT_TYPES = frozenset({"turn.completed", "turn.error", "turn.cancelled"})
#: The single coalesced progress type (never stored in the ring).
PROGRESS_EVENT_TYPE = "turn.progress"
#: Default ring capacity per conversation (``API_SSE_MAX_BUFFER``).
DEFAULT_MAX_BUFFER = 256
#: Default per-subscriber queue capacity.
DEFAULT_MAX_QUEUE = 64
#: Default number of idle sinks kept before LRU eviction.
DEFAULT_MAX_SINKS = 128

#: Reasons attached to a ``resync`` event.
RESYNC_UNKNOWN = "unknown"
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
class ReplayResult:
    """Outcome of a ``Last-Event-ID`` replay attempt."""

    events: tuple[EventEnvelope, ...] = ()
    resync_reason: str | None = None

    @property
    def needs_resync(self) -> bool:
        return self.resync_reason is not None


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
    ) -> None:
        if max_buffer < 1:
            raise ValueError("max_buffer must be >= 1")
        self.conversation = conversation
        self.max_buffer = max_buffer
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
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
        """Highest discrete id evicted from the ring (0 when none)."""
        return self._evicted_upto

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
        return self._build(
            event_type,
            payload,
            event_id=self._next_id(),
            turn_id=turn_id,
            session_id=session_id,
            session_name=session_name,
        )

    # -- replay (task 2.5) ---------------------------------------------

    def replay(self, last_event_id: int | None) -> ReplayResult:
        """Replay discrete events after ``last_event_id`` or ask for a resync."""
        if last_event_id is None:
            return ReplayResult()

        if last_event_id < 0 or last_event_id > self._counter:
            return ReplayResult(resync_reason=RESYNC_UNKNOWN)

        if last_event_id < self._evicted_upto:
            return ReplayResult(resync_reason=RESYNC_OVERFLOW)

        # Union the ring with EVERY per-turn terminal so a reconnect recovers all
        # terminals, not just the latest one (R-SINK-01/R-API-05).
        events = [event for event in self._ring if event.event_id > last_event_id]
        seen_ids = {event.event_id for event in events}
        for terminal in self._terminals.values():
            if terminal.event_id > last_event_id and terminal.event_id not in seen_ids:
                events.append(terminal)
                seen_ids.add(terminal.event_id)
        events.sort(key=lambda event: event.event_id)
        return ReplayResult(events=tuple(events))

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
        while len(self._ring) >= self.max_buffer:
            oldest = self._ring.popleft()
            if oldest.event_id not in protected_ids:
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
            if all(event.event_id != terminal.event_id for event in self._ring):
                self._evicted_upto = max(self._evicted_upto, terminal.event_id)

    def _dispatch(self, event: EventEnvelope) -> None:
        for subscription in tuple(self._subscribers):
            subscription.offer(event)


# ── Broker (task 2.6) ──────────────────────────────────────────────────


class EventBroker:
    """Owns one sink per conversation and evicts idle, unsubscribed sinks (LRU)."""

    def __init__(
        self,
        *,
        max_buffer: int = DEFAULT_MAX_BUFFER,
        max_queue: int = DEFAULT_MAX_QUEUE,
        max_sinks: int = DEFAULT_MAX_SINKS,
    ) -> None:
        if max_sinks < 1:
            raise ValueError("max_sinks must be >= 1")
        self._max_buffer = max_buffer
        self._max_queue = max_queue
        self._max_sinks = max_sinks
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
            sink = ConversationEventSink(conversation, max_buffer=self._max_buffer)
            self._sinks[conversation] = sink
        self._touch(conversation)
        self._evict_idle(keep=conversation)
        return sink

    def subscribe(
        self,
        conversation: str,
        *,
        last_event_id: int | None = None,
    ) -> tuple[ConversationEventSink, Subscription, ReplayResult]:
        sink = self.sink_for(conversation)
        subscription = sink.subscribe(max_queue=self._max_queue)
        self._touch(conversation)
        return sink, subscription, sink.replay(last_event_id)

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
