"""``resync`` on unknown/gapped/restart ids (task 2.5 / R-SSE-04, R-RES-03)."""

from __future__ import annotations

from api.sse import RESYNC_OVERFLOW, RESYNC_UNKNOWN, ConversationEventSink


def test_unknown_future_id_requests_resync() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})
    replay = sink.replay(999)
    assert replay.needs_resync is True
    assert replay.resync_reason == RESYNC_UNKNOWN
    assert replay.events == ()


def test_negative_id_requests_resync() -> None:
    sink = ConversationEventSink("api:abc")
    assert sink.replay(-1).resync_reason == RESYNC_UNKNOWN


def test_gap_below_retained_buffer_requests_resync() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=2)
    for _ in range(4):
        sink.append("turn.text", {})
    # retained ids 3,4; evicted_upto == 2 -> id 0 misses evicted events.
    replay = sink.replay(0)
    assert replay.needs_resync is True
    assert replay.resync_reason == RESYNC_OVERFLOW


def test_restart_with_empty_sink_requests_resync() -> None:
    fresh = ConversationEventSink("api:abc")
    replay = fresh.replay(42)
    assert replay.resync_reason == RESYNC_UNKNOWN


def test_within_buffer_does_not_request_resync() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=4)
    for _ in range(4):
        sink.append("turn.text", {})
    replay = sink.replay(1)
    assert replay.resync_reason is None
    assert [event.event_id for event in replay.events] == [2, 3, 4]


def test_first_connection_never_resyncs() -> None:
    sink = ConversationEventSink("api:abc")
    assert sink.replay(None).needs_resync is False
