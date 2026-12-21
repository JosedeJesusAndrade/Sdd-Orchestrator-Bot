"""Behavioral tests for the Flet SSE pump (R-FLET-03/05, verify W1).

The pump is driven with a FAKE async event iterator (no server, no Flet) and must:

* dispatch ``turn.*`` / ``permission.*`` to the matching callback;
* route ``resync`` to the re-synchronise callback (state + history);
* reconnect with capped exponential backoff after a transport drop instead of
  aborting the turn, resuming from ``Last-Event-ID``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any, cast

import pytest

from flet_app.data.event_pump import CursorWriteCoalescer, FletEventPump
from gateway.client import Event, GatewayClient


def _event(
    event_type: str,
    event_id: int,
    *,
    payload: dict[str, Any] | None = None,
) -> Event:
    return Event(
        v=1,
        type=event_type,
        event_id=event_id,
        conversation="api:client-1",
        turn_id="turn_1",
        session_id="ses_a",
        ts="2026-05-19T00:00:00Z",
        payload=dict(payload or {}),
        session_name="chat-1",
    )


class _FakeGateway:
    """A ``GatewayClient.events`` source that yields scripted connections.

    Each item in ``streams`` is one connection: a list of ``Event`` values and
    optional ``BaseException`` entries (raised mid-stream to simulate a drop).
    """

    def __init__(self, streams: list[list[Event | BaseException]]) -> None:
        self._streams = list(streams)
        self.calls: list[tuple[str | None, int | None]] = []

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        self.calls.append((session, last_event_id))
        stream = self._streams.pop(0) if self._streams else []

        async def _iterate() -> AsyncIterator[Event]:
            for item in stream:
                if isinstance(item, BaseException):
                    raise item
                yield item

        return _iterate()


def _collector() -> tuple[list[Event], Callable[[Event], Any]]:
    events: list[Event] = []

    async def _on(event: Event) -> None:
        events.append(event)

    return events, _on


async def test_dispatches_each_event_kind_to_its_handler() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 1),
                _event("turn.started", 2),
                _event("heartbeat", 0, payload={"comment": "hb 2"}),
                _event("turn.text", 3, payload={"text": "hola"}),
                _event("permission.asked", 4, payload={"id": "p1"}),
                _event("permission.resolved", 5, payload={"id": "p1", "reply": "once"}),
                _event("resync", 6, payload={"reason": "overflow"}),
                _event("turn.completed", 7),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    asked: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []

    async def on_permission_asked(payload: Mapping[str, Any]) -> None:
        asked.append(dict(payload))

    async def on_permission_resolved(payload: Mapping[str, Any]) -> None:
        resolved.append(dict(payload))

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=on_permission_asked,
        on_permission_resolved=on_permission_resolved,
        on_resync=on_resync,
        session="chat-1",
    )

    await pump.run(max_cycles=1)

    assert [event.type for event in turns] == [
        "turn.started",
        "turn.text",
        "turn.completed",
    ]
    assert asked == [{"id": "p1"}]
    assert resolved == [{"id": "p1", "reply": "once"}]
    assert [event.payload for event in resyncs] == [{"reason": "overflow"}]
    # ``hello`` is a handshake and heartbeat frames are keepalives; neither is
    # dispatched as a turn nor advances the resume cursor.
    assert all(event.type not in {"hello", "heartbeat"} for event in turns)
    assert pump.last_event_id == 7
    assert pump.reconnects == 0


async def test_control_frame_ids_do_not_drop_lower_id_live_events() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 5),
                _event("turn.text", 3, payload={"text": "respuesta"}),
                _event("resync", 9, payload={"reason": "overflow"}),
                _event("turn.completed", 4, payload={"text": "listo"}),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
    )

    await pump.run(max_cycles=1)

    assert [(event.type, event.event_id) for event in turns] == [
        ("turn.text", 3),
        ("turn.completed", 4),
    ]
    assert [event.payload for event in resyncs] == [{"reason": "overflow"}]
    assert pump.last_event_id == 4


async def test_reconnects_with_backoff_and_resumes_without_aborting() -> None:
    first_connection: list[Event | BaseException] = [
        _event("turn.started", 1),
        RuntimeError("connection dropped"),
    ]
    second_connection: list[Event | BaseException] = [_event("turn.completed", 2)]
    gateway = _FakeGateway([first_connection, second_connection])

    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        base_delay=0.5,
        max_delay=30.0,
        jitter=0.5,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    # One reconnect, one backoff wait (base * 2**0 with zero jitter).
    assert pump.reconnects == 1
    assert sleeps == [0.5]
    # The reconnect resumes from the highest id seen on the dropped connection.
    assert gateway.calls == [
        (None, None),
        (None, 1),
    ]
    # The turn survived the drop: both halves were dispatched, no abort.
    assert [event.type for event in turns] == ["turn.started", "turn.completed"]
    assert resyncs == []


async def test_backoff_grows_across_successive_disconnects() -> None:
    gateway = _FakeGateway(
        [
            [RuntimeError("drop 1")],
            [RuntimeError("drop 2")],
            [],
        ]
    )
    _turns, on_turn = _collector()
    _resyncs, on_resync = _collector()
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        base_delay=0.5,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=3)

    assert pump.reconnects == 2
    # Capped exponential backoff: 0.5 * 2**0, then 0.5 * 2**1.
    assert sleeps == [0.5, 1.0]


async def test_initial_last_event_id_is_used_on_first_connection() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("turn.started", 7),
                _event("turn.completed", 8),
            ]
        ]
    )
    turns, on_turn = _collector()
    _resyncs, on_resync = _collector()
    seen_ids: list[int] = []

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        initial_last_event_id=7,
        on_event_id=seen_ids.append,
    )

    await pump.run(max_cycles=1)

    # The replayed id 7 is deduped; only the newer event advances the cursor.
    assert gateway.calls == [(None, 7)]
    assert [event.event_id for event in turns] == [8]
    assert seen_ids == [8]
    assert pump.last_event_id == 8


async def test_cold_start_without_cursor_connects_live_and_tracks_ids() -> None:
    gateway = _FakeGateway([[_event("turn.started", 1), _event("turn.completed", 2)]])
    turns, on_turn = _collector()
    _resyncs, on_resync = _collector()
    seen_ids: list[int] = []

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        on_event_id=seen_ids.append,
    )

    await pump.run(max_cycles=1)

    assert gateway.calls == [(None, None)]
    assert [event.type for event in turns] == ["turn.started", "turn.completed"]
    assert seen_ids == [1, 2]


async def test_control_frames_do_not_move_cursor_or_callback() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 5),
                _event("turn.text", 3, payload={"text": "respuesta"}),
                _event("resync", 9, payload={"reason": "expired"}),
                _event("turn.completed", 4, payload={"text": "listo"}),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    seen_ids: list[int] = []

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        on_event_id=seen_ids.append,
    )

    await pump.run(max_cycles=1)

    assert [event.type for event in turns] == ["turn.text", "turn.completed"]
    assert [event.payload for event in resyncs] == [{"reason": "expired"}]
    assert seen_ids == [3, 4]
    assert pump.last_event_id == 4


@pytest.mark.parametrize("reason", ["expired", "unknown"])
async def test_resume_resync_reason_reaches_on_resync(reason: str) -> None:
    gateway = _FakeGateway(
        [
            [
                _event("resync", 0, payload={"reason": reason}),
                _event("turn.text", 6, payload={"text": "respuesta"}),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        initial_last_event_id=2,
    )

    await pump.run(max_cycles=1)

    assert gateway.calls == [(None, 2)]
    assert [event.payload.get("reason") for event in resyncs] == [reason]
    assert [event.type for event in turns] == ["turn.text"]
    assert pump.last_event_id == 6


async def test_resync_resets_stale_cursor_and_accepts_lower_durable_ids() -> None:
    """Live bug: persisted cursor 66 + resync(unknown) must not drop 5/47/48."""
    gateway = _FakeGateway(
        [
            [
                _event("resync", 0, payload={"reason": "unknown"}),
                _event("turn.started", 5),
                _event("turn.text", 47, payload={"text": "respuesta final"}),
                _event("turn.completed", 48, payload={"text": "listo"}),
                _event("turn.delta", 49, payload={"kind": "text", "delta": "!"}),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    seen_ids: list[int] = []
    resets: list[int] = []

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        initial_last_event_id=66,
        on_event_id=seen_ids.append,
        on_cursor_reset=lambda: resets.append(1),
    )

    await pump.run(max_cycles=1)

    assert gateway.calls == [(None, 66)]
    assert resets == [1]
    assert [event.payload for event in resyncs] == [{"reason": "unknown"}]
    assert [(event.type, event.event_id) for event in turns] == [
        ("turn.started", 5),
        ("turn.text", 47),
        ("turn.completed", 48),
        ("turn.delta", 49),
    ]
    # Ephemeral delta still does not advance/persist the durable cursor.
    assert seen_ids == [5, 47, 48]
    assert pump.last_event_id == 48


async def test_resync_reason_expired_backpressure_overflow_also_reset() -> None:
    def reset_recorder(target: list[str], value: str) -> Callable[[], None]:
        def _record() -> None:
            target.append(value)

        return _record

    for reason in ("expired", "overflow", "backpressure"):
        gateway = _FakeGateway(
            [
                [
                    _event("resync", 0, payload={"reason": reason}),
                    _event("turn.completed", 48, payload={"text": "listo"}),
                ]
            ]
        )
        turns, on_turn = _collector()
        _resyncs, on_resync = _collector()
        resets: list[str] = []

        async def noop(_: Mapping[str, Any]) -> None:
            return None

        pump = FletEventPump(
            cast(GatewayClient, gateway),
            on_turn=on_turn,
            on_permission_asked=noop,
            on_permission_resolved=noop,
            on_resync=on_resync,
            initial_last_event_id=66,
            on_cursor_reset=reset_recorder(resets, reason),
        )

        await pump.run(max_cycles=1)

        assert [event.event_id for event in turns] == [48]
        assert resets == [reason]
        assert pump.last_event_id == 48


async def test_stale_durable_drop_logs_one_warning_with_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    gateway = _FakeGateway(
        [
            [
                _event("turn.text", 47, payload={"text": "perdida"}),
                _event("turn.text", 47, payload={"text": "perdida"}),
            ]
        ]
    )
    turns, on_turn = _collector()
    _resyncs, on_resync = _collector()

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        initial_last_event_id=66,
    )

    with caplog.at_level(logging.WARNING, logger="flet_app.data.event_pump"):
        await pump.run(max_cycles=1)

    assert turns == []
    assert pump.last_event_id == 66
    warnings = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "flet_sse_durable_dropped"
    ]
    assert len(warnings) == 1
    dropped = cast(Any, warnings[0])
    assert dropped.event_id == 47
    assert dropped.last_event_id == 66
    assert dropped.type == "turn.text"


class _GatedGateway:
    """First stream blocks after one event until the pump drops it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str | None, int | None]] = []
        self._cycle = 0

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        self.calls.append((session, last_event_id))
        self._cycle += 1
        cycle = self._cycle

        async def _iterate() -> AsyncIterator[Event]:
            if cycle == 1:
                yield _event("turn.started", 1)
                await asyncio.Event().wait()
                return
            yield _event("turn.started", 1)
            yield _event("turn.completed", 2)

        return _iterate()


async def test_trigger_reconnect_resumes_with_last_event_id_without_backoff() -> None:
    gateway = _GatedGateway()
    turns: list[Event] = []
    first_seen = asyncio.Event()
    resyncs: list[Event] = []
    sleeps: list[float] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)
        first_seen.set()

    async def on_resync(event: Event) -> None:
        resyncs.append(event)

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )
    task = asyncio.create_task(pump.run(max_cycles=2))
    await asyncio.wait_for(first_seen.wait(), timeout=1.0)

    await pump.trigger_reconnect()
    await asyncio.wait_for(task, timeout=1.0)

    # The reconnect resumes at Last-Event-ID=1; the replayed id is deduped.
    assert gateway.calls == [(None, None), (None, 1)]
    assert [event.type for event in turns] == ["turn.started", "turn.completed"]
    assert [event.event_id for event in turns] == [1, 2]
    assert resyncs == []
    assert sleeps == []
    assert pump.reconnects == 1


async def test_ephemeral_delta_and_progress_do_not_move_or_persist_cursor() -> None:
    first_connection: list[Event | BaseException] = [
        _event("turn.started", 1),
        _event("turn.delta", 2, payload={"kind": "text", "delta": "Hola"}),
        _event("turn.progress", 3, payload={"text": "procesando"}),
        _event("turn.text", 4, payload={"text": "Hola"}),
        _event("turn.delta", 5, payload={"kind": "text", "delta": " mundo"}),
        RuntimeError("connection dropped"),
    ]
    second_connection: list[Event | BaseException] = [
        _event("turn.text", 4, payload={"text": "Hola"}),
        _event("turn.completed", 6, payload={"text": "Hola mundo"}),
    ]
    gateway = _FakeGateway([first_connection, second_connection])
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    seen_ids: list[int] = []
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        on_event_id=seen_ids.append,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    # The reconnect resumes from the last DURABLE id (4), not the later delta 5.
    assert gateway.calls == [(None, None), (None, 4)]
    assert seen_ids == [1, 4, 6]
    assert pump.last_event_id == 6
    # Deltas/progress are still dispatched, and the duplicate durable replay 4
    # is skipped (no duplicate turn dispatch).
    assert [(event.type, event.event_id) for event in turns] == [
        ("turn.started", 1),
        ("turn.delta", 2),
        ("turn.progress", 3),
        ("turn.text", 4),
        ("turn.delta", 5),
        ("turn.completed", 6),
    ]
    assert resyncs == []
    assert sleeps == [0.5]


class _FakeTimer:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _FakeScheduler:
    def __init__(self) -> None:
        self.delays: list[float] = []
        self._jobs: list[tuple[Callable[[], None], _FakeTimer]] = []

    def __call__(self, delay: float, callback: Callable[[], None]) -> _FakeTimer:
        self.delays.append(delay)
        timer = _FakeTimer()
        self._jobs.append((callback, timer))
        return timer

    def fire(self) -> None:
        jobs = self._jobs
        self._jobs = []
        for callback, timer in jobs:
            if not timer.cancelled:
                callback()


def test_cursor_coalescer_batches_burst_into_one_trailing_write() -> None:
    written: list[int] = []
    scheduler = _FakeScheduler()
    coalescer = CursorWriteCoalescer(
        written.append,
        window=0.5,
        schedule=scheduler,
        cancel=lambda timer: timer.cancel(),
    )

    coalescer.record(1)
    coalescer.record(2)
    coalescer.record(3)
    assert written == []
    assert scheduler.delays == [0.5]
    assert coalescer.pending == 3

    scheduler.fire()
    assert written == [3]
    assert coalescer.pending is None

    coalescer.record(4)
    assert scheduler.delays == [0.5, 0.5]
    scheduler.fire()
    assert written == [3, 4]


async def test_resync_is_submitted_to_the_effect_scheduler_when_present() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("resync", 6, payload={"reason": "overflow"}),
                _event("turn.text", 7, payload={"text": "despues"}),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    submitted: list[tuple[str, object]] = []

    class _RecordingScheduler:
        def submit(self, key: str, effect: object) -> None:
            submitted.append((key, effect))

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        effect_scheduler=_RecordingScheduler(),
    )

    await pump.run(max_cycles=1)

    assert [key for key, _effect in submitted] == ["resync"]
    assert resyncs == []  # deferred to the scheduler, not awaited in the pump
    assert [event.event_id for event in turns] == [7]


def test_cursor_coalescer_reset_cancels_pending_and_allows_lower_ids() -> None:
    written: list[int] = []
    scheduler = _FakeScheduler()
    timers: list[_FakeTimer] = []

    def schedule(delay: float, callback: Callable[[], None]) -> _FakeTimer:
        timer = scheduler(delay, callback)
        timers.append(timer)
        return timer

    coalescer = CursorWriteCoalescer(
        written.append,
        window=0.5,
        schedule=schedule,
        cancel=lambda timer: timer.cancel(),
    )

    coalescer.record(70)
    assert coalescer.pending == 70
    coalescer.reset()
    assert coalescer.pending is None
    assert timers[0].cancelled is True
    scheduler.fire()
    assert written == []

    # Lower id than the pre-reset cursor is accepted and persisted.
    coalescer.record(5)
    scheduler.fire()
    assert written == [5]

    coalescer.record(80)
    coalescer.flush()
    assert written == [5, 80]
    coalescer.reset()
    coalescer.record(4)
    coalescer.flush()
    assert written == [5, 80, 4]


def test_cursor_coalescer_flush_writes_pending_and_cancels_trailing_timer() -> None:
    written: list[int] = []
    scheduler = _FakeScheduler()
    coalescer = CursorWriteCoalescer(
        written.append,
        window=0.5,
        schedule=scheduler,
        cancel=lambda timer: timer.cancel(),
    )

    coalescer.record(5)
    coalescer.record(7)
    coalescer.flush()
    assert written == [7]
    assert coalescer.pending is None

    scheduler.fire()
    coalescer.record(6)
    coalescer.flush()
    assert written == [7]
