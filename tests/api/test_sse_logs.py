"""SSE ``sse_*`` event log tests (task 8.3 / R-OBS-03).

``sse_connected`` / ``sse_disconnected`` / ``sse_replay`` / ``sse_resync`` must
carry ``conversation``, ``client_id`` and ``last_event_id``. The conversation is
masked (same privacy contract as the core).
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from api.sse import ConversationEventSink, event_stream

_LOGGER = "opencode_bot.api.sse"


class FakeClock:
    """Deterministic monotonic clock; ``sleep`` advances time instantly."""

    def __init__(self) -> None:
        self.value = 0.0

    def time(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.value += delay


def _records(caplog: pytest.LogCaptureFixture) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for record in caplog.records:
        if record.name != _LOGGER:
            continue
        event = getattr(record, "event", None)
        if isinstance(event, str):
            found[event] = record
    return found


async def test_connected_and_replay_logs_have_trace_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = ConversationEventSink("api:abc123")
    sink.append("turn.started", {})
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
        client_id="dev-1",
    )
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        try:
            frames: list[Any] = [await anext(agen) for _ in range(3)]
        finally:
            await agen.aclose()

    assert frames
    records = _records(caplog)
    connected = records["sse_connected"]
    assert connected.client_id == "dev-1"
    assert connected.last_event_id == 0
    assert str(connected.conversation).startswith("api:")
    assert "*" in connected.conversation

    replay = records["sse_replay"]
    assert replay.client_id == "dev-1"
    assert replay.last_event_id == 0


async def test_resync_log_has_trace_fields(caplog: pytest.LogCaptureFixture) -> None:
    sink = ConversationEventSink("api:abc123")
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
        client_id="dev-2",
    )
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        try:
            await anext(agen)  # retry
            await anext(agen)  # hello
            await anext(agen)  # resync
        finally:
            await agen.aclose()

    resync = _records(caplog)["sse_resync"]
    assert resync.client_id == "dev-2"
    assert resync.last_event_id == 999
    assert str(resync.conversation).startswith("api:")


async def test_disconnected_log_has_trace_fields(caplog: pytest.LogCaptureFixture) -> None:
    sink = ConversationEventSink("api:abc123")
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
        client_id="dev-3",
    )
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        try:
            await anext(agen)  # retry
            await anext(agen)  # hello
        finally:
            await agen.aclose()

    disconnected = _records(caplog)["sse_disconnected"]
    assert disconnected.client_id == "dev-3"
    assert disconnected.last_event_id is None
    assert str(disconnected.conversation).startswith("api:")
