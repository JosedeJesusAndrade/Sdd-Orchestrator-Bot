"""SSE resume with ``Last-Event-ID`` (task 9.1 / R-SSE-03).

Integration over the REAL broker, sink and generator. A client that reconnects
with an id still inside the buffer receives the discrete events it missed and
then keeps receiving live events. Progress is coalesced and is never replayed.

These go beyond the Phase 2 unit tests: they drive the actual ``event_stream``
handshake and prove that an event emitted during the handshake window is
delivered exactly once (a regression guard for the replay snapshot wiring).
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any, cast

from api.sse import (
    ConversationEventSink,
    EventBroker,
    ReplayResult,
    Subscription,
    event_stream,
)


class FakeClock:
    """Deterministic monotonic clock; ``sleep`` advances time instantly."""

    def __init__(self) -> None:
        self.value = 0.0

    def time(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.value += delay


def _data(frame: str) -> dict[str, Any] | None:
    """Return the JSON envelope of a frame, or ``None`` for comments/framing."""
    for line in frame.splitlines():
        if line.startswith("data: "):
            return cast(dict[str, Any], json.loads(line[len("data: ") :]))
    return None


def _stream(
    sink: ConversationEventSink,
    subscription: Subscription,
    *,
    last_event_id: int | None,
    replay_result: ReplayResult | None = None,
    clock: FakeClock | None = None,
) -> AsyncGenerator[str, None]:
    """Build an ``event_stream`` driven by a fake clock."""
    tick = clock or FakeClock()
    return event_stream(
        sink,
        subscription,
        last_event_id=last_event_id,
        heartbeat=20.0,
        retry_ms=3000,
        clock=tick.time,
        sleep=tick.sleep,
        replay_result=replay_result,
    )


async def test_resume_replays_missed_then_continues_live() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})  # id 1
    sink.append("turn.text", {"i": 1})  # id 2 (missed while disconnected)
    subscription = sink.subscribe()
    # Snapshot at subscribe time, as EventBroker.subscribe would compute it.
    replay = sink.replay(1)
    assert [event.event_id for event in replay.events] == [2]

    agen = _stream(sink, subscription, last_event_id=1, replay_result=replay)
    try:
        assert await anext(agen) == "retry: 3000\n\n"
        hello = _data(await anext(agen))
        assert hello is not None
        assert hello["type"] == "hello"

        replayed = _data(await anext(agen))
        assert replayed is not None
        assert replayed["type"] == "turn.text"
        assert replayed["event_id"] == 2

        # A new event after the handshake must arrive live, with a greater id.
        terminal = sink.append("turn.completed", {})
        live = _data(await anext(agen))
        assert live is not None
        assert live["type"] == "turn.completed"
        assert live["event_id"] == terminal.event_id
        assert live["event_id"] > replayed["event_id"]
    finally:
        await agen.aclose()
        sink.unsubscribe(subscription)


async def test_resume_does_not_duplicate_event_emitted_during_handshake() -> None:
    """Regression: an event emitted between subscribe and the generator start.

    The broker snapshots the replay when the subscriber registers; the turn keeps
    emitting while the response is being set up. That event is already queued for
    the subscriber, so it must NOT also be replayed from the ring.
    """
    broker = EventBroker()
    sink = broker.sink_for("api:abc")
    sink.append("turn.started", {})  # id 1

    sink, subscription, replay = broker.subscribe("api:abc", last_event_id=1)
    assert replay.events == ()  # nothing buffered beyond id 1 yet

    # Emitted AFTER the snapshot but BEFORE the generator runs: queued only.
    sink.append("turn.text", {"i": 1})  # id 2

    agen = _stream(sink, subscription, last_event_id=1, replay_result=replay)
    seen_ids: list[int] = []
    try:
        await anext(agen)  # retry
        await anext(agen)  # hello
        for _ in range(6):
            envelope = _data(await anext(agen))
            if envelope is not None:
                seen_ids.append(envelope["event_id"])
    finally:
        await agen.aclose()
        broker.unsubscribe("api:abc", subscription)

    assert seen_ids.count(2) == 1, f"event 2 delivered more than once: {seen_ids}"


async def test_resume_after_disconnect_replays_events_missed_while_gone() -> None:
    broker = EventBroker()
    sink = broker.sink_for("api:abc")
    sink.append("turn.started", {})  # id 1

    _sink, subscription, _replay = broker.subscribe("api:abc")
    broker.unsubscribe("api:abc", subscription)  # client goes away

    sink.append("turn.text", {"i": 1})  # id 2 (missed)
    sink.append("turn.completed", {})  # id 3 (missed terminal)

    _sink2, subscription2, replay = broker.subscribe("api:abc", last_event_id=1)
    try:
        assert replay.resync_reason is None
        assert [event.type for event in replay.events] == ["turn.text", "turn.completed"]
        assert replay.events[-1].type == "turn.completed"
    finally:
        broker.unsubscribe("api:abc", subscription2)


async def test_resume_does_not_replay_stale_progress_but_delivers_new_progress() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})  # id 1
    sink.update_progress({"text": "stale"})  # version 1, never stored in the ring

    subscription = sink.subscribe()
    replay = sink.replay(sink.last_event_id)
    assert replay.events == ()

    agen = _stream(
        sink, subscription, last_event_id=sink.last_event_id, replay_result=replay
    )
    try:
        await anext(agen)  # retry
        await anext(agen)  # hello

        # Pre-existing progress is NOT replayed; a fresh update after the
        # handshake IS delivered (coalesced to the latest).
        sink.update_progress({"text": "fresh"})  # version 2
        progress = _data(await anext(agen))
        assert progress is not None
        assert progress["type"] == "turn.progress"
        assert progress["payload"]["text"] == "fresh"
    finally:
        await agen.aclose()
        sink.unsubscribe(subscription)
