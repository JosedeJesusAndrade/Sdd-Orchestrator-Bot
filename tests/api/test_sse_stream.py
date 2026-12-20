"""SSE generator framing, replay/resync and fake-clock heartbeat (task 2.8)."""

from __future__ import annotations

import json
import re
from typing import Any, cast

from api.sse import ConversationEventSink, Subscription, event_stream

_HB = re.compile(r"^: hb \d+\n\n$")


class FakeClock:
    """Deterministic monotonic clock; ``sleep`` advances time instantly."""

    def __init__(self) -> None:
        self.value = 0.0

    def time(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.value += delay


def _data(frame: str) -> dict[str, Any]:
    for line in frame.splitlines():
        if line.startswith("data: "):
            return cast(dict[str, Any], json.loads(line[len("data: ") :]))
    raise AssertionError(f"frame has no data line: {frame!r}")


async def _next(agen: Any) -> str:
    return await anext(agen)


async def test_stream_emits_retry_then_hello() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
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
    try:
        assert await _next(agen) == "retry: 3000\n\n"
        hello = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert hello["type"] == "hello"
    assert hello["v"] == 1
    assert hello["conversation"] == "api:abc"
    assert hello["payload"] == {
        "conversation": "api:abc",
        "heartbeat_s": 20.0,
        "retry_ms": 3000,
    }


async def test_stream_replays_events_after_last_event_id() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})
    sink.append("turn.text", {"i": 1})
    sink.append("turn.completed", {})
    subscription = sink.subscribe()
    clock = FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=1,
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
    )
    try:
        frames = [await _next(agen) for _ in range(4)]
    finally:
        await agen.aclose()

    assert frames[0] == "retry: 3000\n\n"
    assert _data(frames[1])["type"] == "hello"
    replayed = [_data(frame) for frame in frames[2:]]
    assert [event["event_id"] for event in replayed] == [2, 3]
    assert replayed[-1]["type"] == "turn.completed"


async def test_stream_emits_resync_for_unknown_id() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})
    subscription = sink.subscribe()
    clock = FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=999,
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
    )
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        resync = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert resync["type"] == "resync"
    assert resync["payload"] == {"reason": "unknown", "last_event_id": 999}


async def test_stream_emits_live_progress_once_per_version() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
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
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        sink.update_progress({"text": "working"})
        progress = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert progress["type"] == "turn.progress"
    assert progress["payload"] == {"text": "working"}


async def test_stream_emits_progress_per_turn() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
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
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        sink.update_progress({"t": "a"}, turn_id="A", session_name="chat-1")
        sink.update_progress({"t": "b"}, turn_id="B", session_name="chat-2")
        frames = [_data(await _next(agen)) for _ in range(2)]
    finally:
        await agen.aclose()

    by_turn = {frame["turn_id"]: frame for frame in frames}
    assert by_turn["A"]["payload"] == {"t": "a"}
    assert by_turn["B"]["payload"] == {"t": "b"}
    assert by_turn["A"]["session_name"] == "chat-1"


async def test_stream_resync_resumes_from_last_delivered_id() -> None:
    """Backpressure resync must carry the last id *delivered*, not the global one."""
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe(max_queue=4)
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
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        delivered = sink.append("turn.text", {"i": 1}, turn_id="A")
        frame = _data(await _next(agen))
        assert frame["event_id"] == delivered.event_id

        # A later event advances the global counter, but this subscriber has not
        # received it yet. The resync must resume from ``delivered``.
        sink.append("turn.text", {"i": 2}, turn_id="A")
        subscription.needs_resync = True
        subscription.resync_reason = "backpressure"

        resync = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert resync["type"] == "resync"
    assert resync["payload"]["last_event_id"] == delivered.event_id


async def test_stream_emits_heartbeat_on_fake_clock() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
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
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        heartbeat = await _next(agen)
    finally:
        await agen.aclose()

    assert _HB.match(heartbeat) is not None
    assert clock.value >= 20.0


async def test_stream_emits_backpressure_resync() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
    subscription.needs_resync = True
    subscription.resync_reason = "backpressure"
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
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        resync = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert resync["type"] == "resync"
    assert resync["payload"]["reason"] == "backpressure"
    assert subscription.needs_resync is False


async def test_stream_closes_subscription_on_exit() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = Subscription("api:abc")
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
    await _next(agen)
    await agen.aclose()
    assert subscription.closed is True

async def test_stream_filters_replay_by_session() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.text", {"i": 1}, session_name="chat-1")
    sink.append("turn.text", {"i": 2}, session_name="chat-2")
    subscription = sink.subscribe()
    clock = FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=0,
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
        session_filter="chat-1",
    )
    try:
        await _next(agen)  # retry
        hello = _data(await _next(agen))
        replayed = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert hello["type"] == "hello"
    assert replayed["payload"] == {"i": 1}
    assert replayed["session_name"] == "chat-1"


async def test_stream_filters_live_by_session() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
    clock = FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=None,
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
        session_filter="chat-1",
    )
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        sink.append("turn.text", {"i": 2}, session_name="chat-2")
        sink.append("turn.text", {"i": 1}, session_name="chat-1")
        frame = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert frame["payload"] == {"i": 1}
    assert frame["session_name"] == "chat-1"


async def test_stream_emits_resync_even_with_session_filter() -> None:
    """``hello``/``resync`` are connection control frames: never filtered."""
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
    clock = FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=999,  # unknown id -> resync
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
        session_filter="chat-1",
    )
    try:
        await _next(agen)  # retry
        hello = _data(await _next(agen))
        resync = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert hello["type"] == "hello"
    assert resync["type"] == "resync"
    assert resync["payload"]["reason"] == "unknown"


async def test_stream_delivers_live_delta_and_old_client_completes_via_turn_text() -> None:
    sink = ConversationEventSink("api:abc")
    subscription = sink.subscribe()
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
    try:
        await _next(agen)  # retry
        await _next(agen)  # hello
        delta = sink.emit_delta(
            {"turn_id": "t-1", "seq": 1, "delta": "Hola", "kind": "text"},
            turn_id="t-1",
            session_name="chat-1",
        )
        delta_frame = _data(await _next(agen))
        sink.append("turn.text", {"text": "Hola mundo"}, turn_id="t-1", session_name="chat-1")
        sink.append("turn.completed", {"text": "done"}, turn_id="t-1", session_name="chat-1")
        text_frame = _data(await _next(agen))
        terminal_frame = _data(await _next(agen))
    finally:
        await agen.aclose()

    assert delta_frame["type"] == "turn.delta"
    assert delta_frame["v"] == 1
    assert delta_frame["event_id"] == delta.event_id
    assert delta_frame["payload"] == {
        "turn_id": "t-1",
        "seq": 1,
        "delta": "Hola",
        "kind": "text",
    }
    assert text_frame["type"] == "turn.text"
    assert text_frame["payload"] == {"text": "Hola mundo"}
    assert terminal_frame["type"] == "turn.completed"


async def test_delta_is_never_replayed_after_last_event_id() -> None:
    sink = ConversationEventSink("api:abc")
    started = sink.append("turn.started", {}, turn_id="t-1")
    delta = sink.emit_delta(
        {"turn_id": "t-1", "seq": 1, "delta": "x", "kind": "text"}, turn_id="t-1"
    )
    text = sink.append("turn.text", {"text": "x"}, turn_id="t-1")
    assert delta.event_id > started.event_id

    replay = sink.replay(started.event_id)
    assert [event.event_id for event in replay.events] == [text.event_id]
    assert all(event.type != "turn.delta" for event in replay.events)


def test_slow_consumer_drops_only_deltas_and_keeps_text_and_terminal() -> None:
    sink = ConversationEventSink("api:slow")
    subscription = sink.subscribe(max_queue=2)
    sink.append("turn.text", {"text": "old"}, turn_id="t-1")
    text = sink.append("turn.text", {"text": "final"}, turn_id="t-1")
    assert subscription.queue.qsize() == 2

    sink.emit_delta(
        {"turn_id": "t-1", "seq": 1, "delta": "x", "kind": "text"}, turn_id="t-1"
    )
    assert subscription.queue.qsize() == 2
    assert subscription.needs_resync is False

    terminal = sink.append("turn.completed", {}, turn_id="t-1")
    queued: list[Any] = []
    while not subscription.queue.empty():
        queued.append(subscription.queue.get_nowait())
    assert subscription.needs_resync is False
    assert terminal in queued
    assert text in queued
    assert all(item.type != "turn.delta" for item in queued)
    assert text.event_id < terminal.event_id
