"""Backpressure keeps the terminal, drops/coalesces the rest (task 9.5).

R-SSE-07 + R-RES-04: a deterministically slow consumer (we simply never drain the
queue) can saturate the per-subscriber queue, but the terminal event must still be
delivered — when needed by clearing the queue, or by flagging a single ``resync``
that the client follows. Coalesced progress collapses to the latest update.

Everything is synchronous/queue-driven with a fake clock; there are no real sleeps.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

from api.sse import ConversationEventSink, Subscription, event_stream


class FakeClock:
    """Deterministic monotonic clock; ``sleep`` advances time instantly."""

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


async def _open_stream(
    sink: ConversationEventSink, subscription: Subscription
) -> tuple[Any, FakeClock]:
    clock = FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=None,
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
    )
    assert await anext(agen) == "retry: 3000\n\n"
    hello = _data(await anext(agen))
    assert hello is not None
    assert hello["type"] == "hello"
    return agen, clock


async def test_terminal_survives_a_saturated_queue() -> None:
    sink = ConversationEventSink("api:slow")
    subscription = sink.subscribe(max_queue=2)

    # The consumer never drains: the queue saturates with non-terminals from A.
    for index in range(6):
        sink.append("turn.text", {"i": index}, turn_id="A")  # ids 1..6
    assert subscription.queue.qsize() <= 2

    terminal = sink.append("turn.completed", {}, turn_id="B")  # id 7, other turn
    assert terminal.type == "turn.completed"

    # Inspect the queue, then re-queue everything for the generator to drain.
    queued: list[Any] = []
    while True:
        try:
            queued.append(subscription.queue.get_nowait())
        except asyncio.QueueEmpty:
            break
    assert terminal in queued  # a foreign turn's terminal is never dropped
    for item in queued:
        subscription.queue.put_nowait(item)

    agen, _clock = await _open_stream(sink, subscription)
    received: list[dict[str, Any]] = []
    try:
        for _ in range(len(queued)):
            envelope = _data(await anext(agen))
            if envelope is not None:
                received.append(envelope)
    finally:
        await agen.aclose()

    types = [event["type"] for event in received]
    assert "turn.completed" in types
    terminal_frames = [event for event in received if event["type"] == "turn.completed"]
    assert terminal_frames[0]["event_id"] == terminal.event_id
    assert terminal_frames[0]["turn_id"] == "B"


async def test_backpressure_flags_resync_and_still_delivers_terminal() -> None:
    sink = ConversationEventSink("api:slow")
    subscription = sink.subscribe(max_queue=1)

    terminal = sink.append("turn.completed", {})  # id 1 fills the queue
    assert subscription.queue.qsize() == 1

    # A new non-terminal cannot fit and nothing droppable remains -> one resync.
    sink.append("turn.text", {"late": True})  # id 2
    assert subscription.needs_resync is True
    assert subscription.resync_reason == "backpressure"

    agen, _clock = await _open_stream(sink, subscription)
    try:
        resync = _data(await anext(agen))
        delivered = _data(await anext(agen))
    finally:
        await agen.aclose()

    assert resync is not None
    assert resync["type"] == "resync"
    assert resync["payload"]["reason"] == "backpressure"
    assert delivered is not None
    assert delivered["type"] == "turn.completed"
    assert delivered["event_id"] == terminal.event_id
    assert subscription.needs_resync is False


async def test_slow_consumer_gets_only_the_latest_coalesced_progress() -> None:
    sink = ConversationEventSink("api:slow")
    subscription = sink.subscribe(max_queue=2)

    agen, _clock = await _open_stream(sink, subscription)
    try:
        for index in range(5):
            sink.update_progress({"text": f"p{index}"})

        progress = _data(await anext(agen))
        assert progress is not None
        assert progress["type"] == "turn.progress"
        assert progress["payload"]["text"] == "p4"  # latest supersedes the rest

        # Only ONE coalesced progress frame: the next frame is a heartbeat, not
        # another stale progress update.
        follow_up = await anext(agen)
        assert follow_up.startswith(": hb ")
    finally:
        await agen.aclose()
