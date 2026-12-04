"""Sink ring buffer, monotonic ids and lifecycle (task 2.2 / R-SSE-02)."""

from __future__ import annotations

from api.sse import ConversationEventSink


def test_ids_are_strictly_increasing() -> None:
    sink = ConversationEventSink("api:abc")
    ids = [sink.append("turn.started", {}).event_id for _ in range(5)]
    assert ids == [1, 2, 3, 4, 5]
    assert ids == sorted(set(ids))


def test_ring_is_bounded_and_keeps_newest() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=3)
    for index in range(6):
        sink.append("turn.text", {"index": index})
    assert sink.ring_size == 3
    retained = [event.event_id for event in sink.replay(3).events]
    assert retained == [4, 5, 6]


def test_eviction_tracks_highest_dropped_id() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=2)
    for index in range(4):
        sink.append("turn.text", {"index": index})
    assert sink.ring_size == 2
    assert sink.evicted_upto == 2


def test_conversation_and_terminal_properties() -> None:
    sink = ConversationEventSink("api:abc")
    assert sink.conversation == "api:abc"
    assert sink.terminal is None
    started = sink.append("turn.started", {})
    assert sink.terminal is None
    completed = sink.append("turn.completed", {})
    assert sink.terminal is completed
    assert started.event_id < completed.event_id


def test_subscribe_and_unsubscribe_track_subscribers() -> None:
    sink = ConversationEventSink("api:abc")
    assert sink.subscriber_count == 0
    subscription = sink.subscribe()
    assert sink.subscriber_count == 1
    sink.unsubscribe(subscription)
    assert sink.subscriber_count == 0


def test_evictable_requires_no_subscribers_and_idle() -> None:
    sink = ConversationEventSink("api:abc")
    assert sink.evictable is True
    subscription = sink.subscribe()
    assert sink.evictable is False
    sink.unsubscribe(subscription)
    sink.begin_turn()
    assert sink.evictable is False
    sink.end_turn()
    assert sink.evictable is True


def test_progress_must_use_update_progress() -> None:
    sink = ConversationEventSink("api:abc")
    try:
        sink.append("turn.progress", {"text": "x"})
    except ValueError as exc:
        assert "update_progress" in str(exc)
    else:  # pragma: no cover - guard against a regression
        raise AssertionError("append() must reject turn.progress")


def test_custom_clock_sets_timestamp() -> None:
    from datetime import UTC, datetime

    fixed = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    sink = ConversationEventSink("api:abc", clock=lambda: fixed)
    event = sink.append("turn.started", {})
    assert event.ts == "2026-12-01T12:00:00Z"

def test_append_carries_session_name() -> None:
    sink = ConversationEventSink("api:abc")
    event = sink.append(
        "turn.text", {"t": "x"}, session_id="ses_1", session_name="chat-1"
    )
    assert event.session_name == "chat-1"
    assert event.to_dict()["session_name"] == "chat-1"

    sink.update_progress({"t": "p"}, session_id="ses_1", session_name="chat-1")
    _version, progress = sink.take_progress(0)
    assert progress is not None
    assert progress.session_name == "chat-1"
