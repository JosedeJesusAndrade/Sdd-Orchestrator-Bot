"""Guaranteed terminal slot survives overflow (task 2.4 / R-SSE-07, R-RES-04)."""

from __future__ import annotations

from api.sse import ConversationEventSink


def test_terminal_is_appended_with_an_id() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})
    terminal = sink.append("turn.completed", {"stdout_len": 10})
    assert terminal.event_id == 2
    assert sink.terminal is terminal
    assert terminal.type == "turn.completed"


def test_replay_includes_terminal_within_window() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=2)
    sink.append("turn.started", {})  # id 1
    sink.append("turn.text", {})  # id 2
    sink.append("turn.text", {})  # id 3 evicts id 1
    terminal = sink.append("turn.completed", {})  # id 4 evicts id 2

    replay = sink.replay(2)
    assert replay.resync_reason is None
    assert [event.event_id for event in replay.events] == [3, 4]
    assert replay.events[-1] is terminal


def test_terminal_survives_being_evicted_from_the_ring() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=1)
    terminal = sink.append("turn.completed", {})  # id 1
    sink.append("status.changed", {"busy": False})  # id 2, pushes terminal out

    replay = sink.replay(0)
    assert replay.resync_reason is None
    ids = [event.event_id for event in replay.events]
    assert terminal.event_id in ids
    assert ids == sorted(ids)


def test_terminal_kept_when_more_events_flood_after_it() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=2)
    terminal = sink.append("turn.cancelled", {})  # id 1
    sink.append("status.changed", {"busy": False})  # id 2
    sink.append("status.changed", {"busy": False})  # id 3 evicts terminal from ring

    replay = sink.replay(0)
    assert replay.resync_reason is None
    assert terminal.event_id in {event.event_id for event in replay.events}


def test_same_turn_replaces_its_own_terminal() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=1)
    sink.append("turn.cancelled", {}, turn_id="A")  # id 1
    latest = sink.append("turn.completed", {}, turn_id="A")  # id 2
    assert sink.terminal_for("A") is latest
    assert sink.terminal_for("B") is None
    replay = sink.replay(0)
    assert replay.events[-1] is latest


def test_terminal_of_another_turn_does_not_replace() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=4)
    terminal_a = sink.append("turn.cancelled", {}, turn_id="A")
    terminal_b = sink.append("turn.completed", {}, turn_id="B")
    assert sink.terminal_for("A") is terminal_a
    assert sink.terminal_for("B") is terminal_b
    turn_ids = {
        event.turn_id
        for event in sink.replay(0).events
        if event.type in {"turn.cancelled", "turn.completed"}
    }
    assert turn_ids == {"A", "B"}


def test_terminal_not_replayed_when_client_already_saw_it() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=4)
    terminal = sink.append("turn.completed", {})  # id 1
    replay = sink.replay(terminal.event_id)
    assert replay.resync_reason is None
    assert replay.events == ()
