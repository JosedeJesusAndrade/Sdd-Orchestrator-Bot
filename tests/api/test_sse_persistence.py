"""Durable SSE event-log, hydration, replay and fail-open tests (F3).

Covers the durable per-conversation event log wired through ``EventLogPort``:
durable-only persistence, cursor/floor hydration across restarts, monotonic id
restoration, retention/TTL ``expired`` and ``unknown`` resync reasons, ephemeral
ids never causing false ``unknown``, terminal reconstruction, write-behind
fail-open degradation and unchanged incremental delta backpressure.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest

from api.event_log import SqliteEventLog
from api.sse import (
    DELTA_EVENT_TYPE,
    DURABLE_EVENT_TYPES,
    PROGRESS_EVENT_TYPE,
    RESYNC_EXPIRED,
    RESYNC_OVERFLOW,
    RESYNC_UNKNOWN,
    TERMINAL_EVENT_TYPES,
    ConversationEventSink,
    EventBroker,
    EventEnvelope,
    EventLogState,
    LogPruneOutcome,
    Subscription,
    event_stream,
)
from api.state_db import SqliteStateStore

_CONV = "api:persist"


class FakeTime:
    """Deterministic wall clock shared by the store and the sink."""

    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, delta: float) -> None:
        self.value += delta


class FakeMonotonicClock:
    """Deterministic monotonic clock for the SSE generator."""

    def __init__(self) -> None:
        self.value = 0.0

    def time(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.value += delay


def _data(frame: str) -> dict[str, Any] | None:
    for line in frame.splitlines():
        if line.startswith("data: "):
            return cast(dict[str, Any], json.loads(line[len("data: ") :]))
    return None


def _store(
    tmp_path: Path,
    *,
    name: str = "events.db",
    max_events: int = 512,
    ttl: float = 86400.0,
    clock: FakeTime | None = None,
) -> tuple[SqliteStateStore, SqliteEventLog]:
    store = SqliteStateStore(
        str(tmp_path / name),
        max_events=max_events,
        ttl=ttl,
        clock=clock,
    )
    return store, SqliteEventLog(store, clock=clock)


async def _hydrated_sink(
    tmp_path: Path,
    *,
    conversation: str = _CONV,
    max_buffer: int = 8,
    max_events: int = 512,
    ttl: float = 86400.0,
    clock: FakeTime | None = None,
    name: str = "events.db",
) -> tuple[ConversationEventSink, SqliteStateStore, SqliteEventLog]:
    store, log = _store(
        tmp_path, name=name, max_events=max_events, ttl=ttl, clock=clock
    )
    await store.initialize()
    sink = ConversationEventSink(
        conversation,
        max_buffer=max_buffer,
        event_log=log,
        now_seconds=clock,
    )
    await sink.ahydrate()
    return sink, store, log


def _db_rows(tmp_path: Path, conversation: str = _CONV) -> list[tuple[int, str]]:
    conn = sqlite3.connect(tmp_path / "events.db")
    try:
        rows = conn.execute(
            "SELECT event_id, type FROM sse_events WHERE conversation = ? "
            "ORDER BY event_id ASC",
            (conversation,),
        ).fetchall()
        return [(int(row[0]), str(row[1])) for row in rows]
    finally:
        conn.close()


# ── durable-only persistence ────────────────────────────────────────────


async def test_only_durable_events_are_persisted(tmp_path: Path) -> None:
    clock = FakeTime()
    sink, store, _log = await _hydrated_sink(tmp_path, clock=clock)
    try:
        sink.begin_turn("t1", "chat-1")
        started = sink.append("turn.started", {}, turn_id="t1", session_name="chat-1")
        delta = sink.emit_delta(
            {"turn_id": "t1", "seq": 1, "delta": "Hola", "kind": "text"},
            turn_id="t1",
            session_name="chat-1",
        )
        sink.update_progress({"text": "working"}, turn_id="t1", session_name="chat-1")
        progress = sink.take_progress({})[0][1]
        hello = sink.emit_transient("hello", {"conversation": _CONV})
        asked = sink.append(
            "permission.asked", {"request_id": "p1"}, turn_id="t1", session_id="ses_1"
        )
        text = sink.append("turn.text", {"text": "Hola mundo"}, turn_id="t1")
        terminal = sink.append("turn.completed", {"text": "Hola mundo"}, turn_id="t1")
        sink.end_turn("t1", "chat-1")
        await sink.flush()

        rows = _db_rows(tmp_path)
        persisted_types = {event_type for _event_id, event_type in rows}
        persisted_ids = [event_id for event_id, _event_type in rows]
        assert persisted_types <= DURABLE_EVENT_TYPES
        assert persisted_ids == [
            started.event_id,
            asked.event_id,
            text.event_id,
            terminal.event_id,
        ]
        for ephemeral_id in (
            delta.event_id,
            progress.event_id,
            hello.event_id,
        ):
            assert ephemeral_id not in persisted_ids
        assert delta.type == DELTA_EVENT_TYPE
        assert progress.type == PROGRESS_EVENT_TYPE
        assert delta.event_id < hello.event_id < terminal.event_id
    finally:
        await sink.aclose()
        await store.aclose()


# ── replay across restart + monotonic ids restored ──────────────────────


async def test_replay_across_restart_and_monotonic_ids_restored(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.db"
    clock = FakeTime()

    store1 = SqliteStateStore(str(path), clock=clock)
    await store1.initialize()
    broker1 = EventBroker(event_log=SqliteEventLog(store1, clock=clock), now_seconds=clock)
    try:
        sink1 = await broker1.asink_for(_CONV)
        sink1.append("turn.started", {}, turn_id="t1", session_name="chat-1")
        sink1.append("turn.text", {"text": "part"}, turn_id="t1", session_name="chat-1")
        terminal = sink1.append(
            "turn.completed", {"text": "full"}, turn_id="t1", session_name="chat-1"
        )
        await sink1.flush()
    finally:
        await broker1.aclose()
        await store1.aclose()

    store2 = SqliteStateStore(str(path), clock=clock)
    await store2.initialize()
    broker2 = EventBroker(event_log=SqliteEventLog(store2, clock=clock), now_seconds=clock)
    try:
        sink2, subscription, replay = await broker2.asubscribe(
            _CONV, last_event_id=1
        )
        assert replay.resync_reason is None
        assert [event.event_id for event in replay.events] == [2, 3]
        assert replay.events[-1].type == "turn.completed"
        assert sink2.last_event_id == terminal.event_id == 3

        # Terminal state reconstructed during hydration.
        reconstructed = sink2.terminal_for("t1")
        assert reconstructed is not None
        assert reconstructed.event_id == terminal.event_id
        assert reconstructed.payload == {"text": "full"}

        # New durable ids continue strictly above the restored cursor.
        nxt = sink2.append("turn.started", {}, turn_id="t2")
        assert nxt.event_id == 4
        await sink2.flush()
        broker2.unsubscribe(_CONV, subscription)
    finally:
        await broker2.aclose()
        await store2.aclose()


async def test_asubscribe_replay_and_live_delivery_do_not_duplicate(
    tmp_path: Path,
) -> None:
    clock = FakeTime()
    store, log = _store(tmp_path, clock=clock)
    await store.initialize()
    broker = EventBroker(event_log=log, now_seconds=clock)
    try:
        sink = await broker.asink_for(_CONV)
        sink.append("turn.started", {}, turn_id="t1")
        sink.append("turn.text", {"i": 1}, turn_id="t1")
        await sink.flush()

        sink2, subscription, replay = await broker.asubscribe(
            _CONV, last_event_id=1
        )
        assert [event.event_id for event in replay.events] == [2]
        live = sink2.append("turn.text", {"i": 2}, turn_id="t1")
        await sink2.flush()

        mono = FakeMonotonicClock()
        agen = event_stream(
            sink2,
            subscription,
            last_event_id=1,
            heartbeat=20.0,
            retry_ms=3000,
            clock=mono.time,
            sleep=mono.sleep,
            replay_result=replay,
        )
        try:
            assert await anext(agen) == "retry: 3000\n\n"
            hello = _data(await anext(agen))
            assert hello is not None and hello["type"] == "hello"
            delivered = [_data(await anext(agen)) for _ in range(2)]
        finally:
            await agen.aclose()
            broker.unsubscribe(_CONV, subscription)

        ids = [cast(dict[str, Any], event)["event_id"] for event in delivered]
        assert ids == [2, live.event_id]
        assert len(ids) == len(set(ids))
    finally:
        await broker.aclose()
        await store.aclose()


# ── hydration (cursor/floor/ring/terminals) ─────────────────────────────


async def test_hydration_restores_cursor_floor_ring_and_terminals(
    tmp_path: Path,
) -> None:
    clock = FakeTime()
    store, log = _store(tmp_path, max_events=4, clock=clock)
    await store.initialize()
    rows = [
        (1, "turn.started", "tA"),
        (2, "turn.text", "tA"),
        (3, "turn.completed", "tA"),
        (4, "turn.started", "tB"),
        (5, "turn.completed", "tB"),
    ]
    for event_id, event_type, turn_id in rows:
        await store.append_event(
            _CONV,
            event_id,
            event_type,
            {"n": event_id},
            turn_id=turn_id,
            ts="2026-01-01T00:00:00Z",
            now=clock(),
        )
    await store.aclose()

    replay_store = SqliteStateStore(
        str(tmp_path / "events.db"), max_events=4, clock=clock
    )
    await replay_store.initialize()
    sink = ConversationEventSink(
        _CONV,
        max_buffer=3,
        event_log=SqliteEventLog(replay_store, clock=clock),
        now_seconds=clock,
    )
    try:
        await sink.ahydrate()
        assert sink.last_event_id == 5
        assert sink.evicted_upto == 1  # id 1 pruned by max_events=4
        assert sink.ring_size == 3  # last max_buffer retained rows (3,4,5)
        terminal_a = sink.terminal_for("tA")
        terminal_b = sink.terminal_for("tB")
        assert terminal_a is not None
        assert terminal_a.event_id == 3
        assert terminal_b is not None
        assert terminal_b.event_id == 5

        expired = await sink.areplay(0)
        assert expired.resync_reason == RESYNC_EXPIRED
        replayed = await sink.areplay(1)
        assert replayed.resync_reason is None
        assert [event.event_id for event in replayed.events] == [2, 3, 4, 5]
    finally:
        await sink.aclose()
        await replay_store.aclose()


# ── retention/expiry -> expired, boundaries -> unknown ──────────────────


async def test_max_events_retention_advances_floor_and_resync_expired(
    tmp_path: Path,
) -> None:
    clock = FakeTime()
    sink, store, _log = await _hydrated_sink(
        tmp_path, max_events=2, clock=clock
    )
    try:
        for index in range(4):
            sink.append("turn.text", {"i": index}, turn_id="t1")
        await sink.flush()

        assert sink.evicted_upto == 2
        assert [event_id for event_id, _ in _db_rows(tmp_path)] == [3, 4]

        expired = await sink.areplay(0)
        assert expired.resync_reason == RESYNC_EXPIRED
        assert expired.events == ()

        # floor is inclusive: L == floor replays only ids strictly greater.
        replay = await sink.areplay(2)
        assert replay.resync_reason is None
        assert [event.event_id for event in replay.events] == [3, 4]

        unknown = await sink.areplay(99)
        assert unknown.resync_reason == RESYNC_UNKNOWN
        assert (await sink.areplay(-1)).resync_reason == RESYNC_UNKNOWN
    finally:
        await sink.aclose()
        await store.aclose()


async def test_ttl_expiry_prune_emits_expired(tmp_path: Path) -> None:
    clock = FakeTime()
    sink, store, _log = await _hydrated_sink(
        tmp_path, ttl=100.0, clock=clock
    )
    try:
        last = sink.append("turn.started", {}, turn_id="t1")
        sink.append("turn.completed", {"text": "done"}, turn_id="t1")
        await sink.flush()

        clock.advance(101.0)
        outcome = await sink.aprune()
        assert outcome is not None
        assert outcome.removed == 2
        assert outcome.floor == last.event_id + 1
        assert sink.evicted_upto == outcome.floor
        assert _db_rows(tmp_path) == []

        replay = await sink.areplay(0)
        assert replay.resync_reason == RESYNC_EXPIRED
        assert replay.events == ()
    finally:
        await sink.aclose()
        await store.aclose()


# ── ephemeral/transient ids: no false unknown, cursor persisted ─────────


async def test_ephemeral_ids_within_window_do_not_trigger_false_unknown(
    tmp_path: Path,
) -> None:
    clock = FakeTime()
    sink, store, _log = await _hydrated_sink(tmp_path, clock=clock)
    try:
        started = sink.append("turn.started", {}, turn_id="t1")
        delta = sink.emit_delta(
            {"turn_id": "t1", "seq": 1, "delta": "x", "kind": "text"},
            turn_id="t1",
        )
        sink.update_progress({"text": "p"}, turn_id="t1")
        progress = sink.take_progress({})[0][1]
        hello = sink.emit_transient("hello", {"conversation": _CONV})
        terminal = sink.append("turn.completed", {"text": "done"}, turn_id="t1")
        await sink.flush()

        assert started.event_id == 1
        assert delta.event_id < progress.event_id < hello.event_id < terminal.event_id
        for ephemeral in (delta, progress, hello):
            replay = await sink.areplay(ephemeral.event_id)
            assert replay.resync_reason is None, ephemeral.type
            assert [event.event_id for event in replay.events] == [terminal.event_id]

        at_current = await sink.areplay(terminal.event_id)
        assert at_current.resync_reason is None
        assert at_current.events == ()
    finally:
        await sink.aclose()
        await store.aclose()


async def test_ephemeral_cursor_is_flushed_and_restored_after_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.db"
    clock = FakeTime()
    store1 = SqliteStateStore(str(path), clock=clock)
    await store1.initialize()
    sink1 = ConversationEventSink(
        _CONV, event_log=SqliteEventLog(store1, clock=clock), now_seconds=clock
    )
    await sink1.ahydrate()
    sink1.append("turn.started", {}, turn_id="t1")
    delta = sink1.emit_delta(
        {"turn_id": "t1", "seq": 1, "delta": "x", "kind": "text"}, turn_id="t1"
    )
    hello = sink1.emit_transient("hello", {"conversation": _CONV})
    assert delta.event_id == 2
    assert hello.event_id == 3
    await sink1.flush()
    await sink1.aclose()
    await store1.aclose()

    store2 = SqliteStateStore(str(path), clock=clock)
    await store2.initialize()
    sink2 = ConversationEventSink(
        _CONV, event_log=SqliteEventLog(store2, clock=clock), now_seconds=clock
    )
    try:
        await sink2.ahydrate()
        assert sink2.last_event_id == 3
        replay = await sink2.areplay(2)
        assert replay.resync_reason is None
        assert replay.events == ()
    finally:
        await sink2.aclose()
        await store2.aclose()


# ── fail-open / degraded ────────────────────────────────────────────────


class FailingAppendLog:
    """Port double whose durable writes fail (returns None)."""

    def __init__(self) -> None:
        self.appends = 0
        self.reads = 0

    async def append_event(
        self, event: EventEnvelope, *, now: float
    ) -> LogPruneOutcome | None:
        self.appends += 1
        return None

    async def read_after(
        self, conversation: str, last_event_id: int, up_to: int
    ) -> tuple[EventEnvelope, ...] | None:
        self.reads += 1
        return None

    async def load_conversation(
        self, conversation: str, *, max_buffer: int
    ) -> EventLogState | None:
        return EventLogState(cursor=0, evicted_upto=0, events=())

    async def save_cursor(
        self, conversation: str, cursor: int, *, now: float
    ) -> bool:
        return False

    async def prune_conversation(self, conversation: str) -> LogPruneOutcome | None:
        return None

    async def prune_all(self) -> int | None:
        return None


async def test_append_failure_degrades_fail_open_and_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    log = FailingAppendLog()
    sink = ConversationEventSink("api:degraded", event_log=log)
    await sink.ahydrate()
    subscription = sink.subscribe()
    try:
        with caplog.at_level(logging.ERROR, logger="opencode_bot"):
            first = sink.append("turn.started", {}, turn_id="t1")
            second = sink.append("turn.text", {"text": "hi"}, turn_id="t1")
            await sink.flush()

        assert sink.persistence_degraded is True
        assert sink.degraded_from_id == first.event_id
        assert log.appends == 1  # degraded sink stops retrying durable writes
        events = [getattr(record, "event", None) for record in caplog.records]
        assert "sse_event_persist_failed" in events

        # Events are still dispatched live despite the persistence failure.
        queued = [subscription.queue.get_nowait(), subscription.queue.get_nowait()]
        assert [event.event_id for event in queued] == [
            first.event_id,
            second.event_id,
        ]

        # A client behind the degraded window gets a resync instead of a lie.
        replay = await sink.areplay(0)
        assert replay.resync_reason == RESYNC_OVERFLOW
        at_current = await sink.areplay(sink.last_event_id)
        assert at_current.resync_reason is None
        assert at_current.events == ()
        assert log.reads == 0
    finally:
        await sink.aclose()


async def test_append_exception_degrades_without_raising(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class RaisingLog(FailingAppendLog):
        async def append_event(
            self, event: EventEnvelope, *, now: float
        ) -> LogPruneOutcome | None:
            raise RuntimeError("db down")

    sink = ConversationEventSink("api:degraded", event_log=RaisingLog())
    await sink.ahydrate()
    try:
        with caplog.at_level(logging.ERROR, logger="opencode_bot"):
            event = sink.append("turn.started", {}, turn_id="t1")
            await sink.flush()
        assert sink.persistence_degraded is True
        assert sink.degraded_from_id == event.event_id
        events = [getattr(record, "event", None) for record in caplog.records]
        assert "sse_event_persist_failed" in events
    finally:
        await sink.aclose()


async def test_replay_read_failure_emits_unknown_resync(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class ReadFailLog(FailingAppendLog):
        async def append_event(
            self, event: EventEnvelope, *, now: float
        ) -> LogPruneOutcome | None:
            return LogPruneOutcome(removed=0, floor=0)

    sink = ConversationEventSink("api:readfail", event_log=ReadFailLog())
    await sink.ahydrate()
    try:
        sink.append("turn.started", {}, turn_id="t1")
        await sink.flush()
        with caplog.at_level(logging.ERROR, logger="opencode_bot"):
            replay = await sink.areplay(0)
        assert replay.resync_reason == RESYNC_UNKNOWN
        assert sink.persistence_degraded is True
        events = [getattr(record, "event", None) for record in caplog.records]
        assert "sse_event_persist_failed" in events
    finally:
        await sink.aclose()


async def test_hydration_failure_falls_back_to_in_memory(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class LoadFailLog(FailingAppendLog):
        async def load_conversation(
            self, conversation: str, *, max_buffer: int
        ) -> EventLogState | None:
            return None

    sink = ConversationEventSink("api:loadfail", event_log=LoadFailLog())
    with caplog.at_level(logging.ERROR, logger="opencode_bot"):
        await sink.ahydrate()
    try:
        assert sink.persistence_degraded is True
        events = [getattr(record, "event", None) for record in caplog.records]
        assert "sse_event_persist_failed" in events

        sunk = sink.append("turn.started", {}, turn_id="t1")
        await sink.flush()
        replay = await sink.areplay(0)
        assert replay.resync_reason is None
        assert [event.event_id for event in replay.events] == [sunk.event_id]
        assert (await sink.areplay(99)).resync_reason == RESYNC_UNKNOWN
    finally:
        await sink.aclose()


# ── delta ephemerality and backpressure ─────────────────────────────────


async def test_delta_is_ephemeral_and_backpressure_unchanged(
    tmp_path: Path,
) -> None:
    clock = FakeTime()
    sink, store, _log = await _hydrated_sink(tmp_path, clock=clock)
    subscription = sink.subscribe(max_queue=2)
    try:
        started = sink.append("turn.started", {}, turn_id="t1")
        text = sink.append("turn.text", {"text": "final"}, turn_id="t1")
        assert subscription.queue.qsize() == 2

        delta_ids: list[int] = []
        for seq in range(5):
            delta = sink.emit_delta(
                {"turn_id": "t1", "seq": seq, "delta": "x", "kind": "text"},
                turn_id="t1",
                session_name="chat-1",
            )
            delta_ids.append(delta.event_id)
        # Full queue drops only the deltas: durables stay and no resync is flagged.
        assert subscription.needs_resync is False
        assert subscription.queue.qsize() == 2
        assert delta_ids == sorted(delta_ids)

        terminal = sink.append("turn.completed", {"text": "final"}, turn_id="t1")
        queued = [subscription.queue.get_nowait(), subscription.queue.get_nowait()]
        assert terminal in queued
        assert text in queued
        assert all(queued_event.type != DELTA_EVENT_TYPE for queued_event in queued)

        await sink.flush()
        persisted_ids = [event_id for event_id, _ in _db_rows(tmp_path)]
        assert persisted_ids == [started.event_id, text.event_id, terminal.event_id]
        assert all(delta_id not in persisted_ids for delta_id in delta_ids)
        persisted_types = {event_type for _, event_type in _db_rows(tmp_path)}
        assert persisted_types & set(TERMINAL_EVENT_TYPES) == {"turn.completed"}

        # Deltas never enter the ring/terminal registry/replay.
        replayed = await sink.areplay(0)
        assert replayed.resync_reason is None
        assert [event.event_id for event in replayed.events] == [
            started.event_id,
            text.event_id,
            terminal.event_id,
        ]
        assert sink.ring_size == 3
        assert sink.terminal is terminal
    finally:
        await sink.aclose()
        await store.aclose()


async def test_subscription_offer_delta_drops_only_delta_when_full() -> None:
    subscription = Subscription("api:a", max_queue=1)
    durable = EventEnvelope(
        v=1,
        type="turn.text",
        event_id=1,
        conversation="api:a",
        turn_id="t1",
        session_id=None,
        session_name=None,
        ts="2026-12-01T00:00:00Z",
        payload={},
    )
    delta = EventEnvelope(
        v=1,
        type=DELTA_EVENT_TYPE,
        event_id=2,
        conversation="api:a",
        turn_id="t1",
        session_id=None,
        session_name=None,
        ts="2026-12-01T00:00:00Z",
        payload={},
    )
    subscription.offer(durable)
    subscription.offer_delta(delta)
    assert subscription.needs_resync is False
    assert subscription.resync_reason is None
    queued = subscription.queue.get_nowait()
    assert queued is durable
