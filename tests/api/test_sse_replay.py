"""``Last-Event-ID`` replay within the buffer (task 2.5 / R-SSE-03)."""

from __future__ import annotations

from api.sse import ConversationEventSink


def _sink() -> ConversationEventSink:
    sink = ConversationEventSink("api:abc", max_buffer=8)
    sink.append("turn.started", {})
    sink.append("turn.text", {"i": 1})
    sink.append("turn.text", {"i": 2})
    sink.append("turn.completed", {})
    return sink


def test_replay_returns_events_after_last_id() -> None:
    sink = _sink()
    replay = sink.replay(2)
    assert replay.resync_reason is None
    assert [event.event_id for event in replay.events] == [3, 4]


def test_replay_without_last_id_is_empty() -> None:
    sink = _sink()
    replay = sink.replay(None)
    assert replay.resync_reason is None
    assert replay.events == ()


def test_replay_from_current_id_is_empty() -> None:
    sink = _sink()
    replay = sink.replay(sink.last_event_id)
    assert replay.resync_reason is None
    assert replay.events == ()


def test_replay_orders_by_event_id() -> None:
    sink = _sink()
    replay = sink.replay(0)
    ids = [event.event_id for event in replay.events]
    assert ids == [1, 2, 3, 4]
    assert ids == sorted(ids)


def test_replay_returns_terminals_for_multiple_turns() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=8)
    sink.append("turn.started", {}, turn_id="A")
    sink.append("turn.started", {}, turn_id="B")
    sink.append("turn.completed", {"n": "A"}, turn_id="A")
    sink.append("turn.completed", {"n": "B"}, turn_id="B")

    replay = sink.replay(0)
    terminals = [event for event in replay.events if event.type == "turn.completed"]
    assert [event.turn_id for event in terminals] == ["A", "B"]
    ids = [event.event_id for event in replay.events]
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))


def test_replay_after_first_terminal_still_returns_the_second() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=8)
    terminal_a = sink.append("turn.completed", {}, turn_id="A")
    terminal_b = sink.append("turn.completed", {}, turn_id="B")

    replay = sink.replay(terminal_a.event_id)
    assert replay.resync_reason is None
    assert [event.event_id for event in replay.events] == [terminal_b.event_id]


def test_replay_at_eviction_boundary_is_safe() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=2)
    for _ in range(4):
        sink.append("turn.text", {})
    # ids 1..4 retained 3,4; evicted_upto == 2.
    assert sink.evicted_upto == 2
    replay = sink.replay(2)
    assert replay.resync_reason is None
    assert [event.event_id for event in replay.events] == [3, 4]
