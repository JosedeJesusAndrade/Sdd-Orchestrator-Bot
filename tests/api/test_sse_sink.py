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
    events = sink.take_progress({})
    assert len(events) == 1
    _turn_id, progress = events[0]
    assert progress.session_name == "chat-1"


# ── T1.1 tracer bullet: one terminal per turn, replay returns both ───────


def test_two_turns_keep_a_terminal_each_and_replay_returns_both() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {}, turn_id="A", session_name="chat-1")
    sink.append("turn.started", {}, turn_id="B", session_name="chat-2")
    terminal_a = sink.append(
        "turn.completed", {"n": "A"}, turn_id="A", session_name="chat-1"
    )
    terminal_b = sink.append(
        "turn.completed", {"n": "B"}, turn_id="B", session_name="chat-2"
    )

    assert sink.terminal_for("A") is terminal_a
    assert sink.terminal_for("B") is terminal_b
    assert terminal_a is not terminal_b

    replay = sink.replay(0)
    assert replay.resync_reason is None
    ids = [event.event_id for event in replay.events]
    assert ids == sorted(ids)
    terminals = [event for event in replay.events if event.type == "turn.completed"]
    assert [event.turn_id for event in terminals] == ["A", "B"]


def test_replay_deduplicates_a_terminal_present_in_ring_and_registry() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=8)
    terminal = sink.append("turn.completed", {}, turn_id="A")
    replay = sink.replay(0)
    ids = [event.event_id for event in replay.events]
    assert ids.count(terminal.event_id) == 1


# ── T1.4 busiest per session/turn (not a single flag) ────────────────────


def test_begin_turn_is_idempotent_per_turn() -> None:
    sink = ConversationEventSink("api:abc")
    sink.begin_turn("A", "chat-1")
    sink.begin_turn("A", "chat-1")  # second begin must not re-count
    assert sink.busy is True
    sink.end_turn("A", "chat-1")  # a single end clears it
    assert sink.busy is False


def test_end_turn_a_leaves_b_busy() -> None:
    sink = ConversationEventSink("api:abc")
    sink.begin_turn("A", "chat-1")
    sink.begin_turn("B", "chat-2")

    sink.end_turn("A", "chat-1")

    assert sink.busy is True
    assert sink.active_turns == frozenset({"B"})
    sink.end_turn("B", "chat-2")
    assert sink.busy is False


def test_end_turn_is_idempotent() -> None:
    sink = ConversationEventSink("api:abc")
    sink.begin_turn("A", "chat-1")
    sink.end_turn("A", "chat-1")
    sink.end_turn("A", "chat-1")  # second end is a no-op
    assert sink.busy is False


# ── T1.5 bounded terminal registry (evict only inactive turns) ───────────


def test_bounded_registry_evicts_the_oldest_inactive_terminal() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=1)
    sink.append("turn.completed", {}, turn_id="A")
    sink.append("turn.completed", {}, turn_id="B")
    assert sink.terminal_for("A") is None  # oldest inactive evicted
    assert sink.terminal_for("B") is not None


def test_active_turn_terminal_is_never_evicted() -> None:
    sink = ConversationEventSink("api:abc", max_buffer=1)
    sink.begin_turn("A", "chat-1")
    sink.append("turn.completed", {}, turn_id="A")
    sink.append("turn.completed", {}, turn_id="B")  # inactive, over the cap

    assert sink.terminal_for("A") is not None  # live turn protected
    assert sink.terminal_for("B") is None


# ── F3 task 3.1: ephemeral turn.delta ────────────────────────────────────


def test_emit_delta_is_monotonic_and_never_enters_ring_or_replay() -> None:
    from api.sse import DELTA_EVENT_TYPE

    sink = ConversationEventSink("api:abc")
    started = sink.append("turn.started", {}, turn_id="t")
    first = sink.emit_delta(
        {"turn_id": "t", "seq": 1, "delta": "a", "kind": "text"}, turn_id="t"
    )
    second = sink.emit_delta(
        {"turn_id": "t", "seq": 2, "delta": "b", "kind": "text"}, turn_id="t"
    )
    assert first.event_id == started.event_id + 1
    assert second.event_id == first.event_id + 1
    assert first.type == DELTA_EVENT_TYPE
    assert sink.ring_size == 1
    assert sink.terminal is None
    replay = sink.replay(0)
    assert [event.event_id for event in replay.events] == [started.event_id]
    assert all(event.type != DELTA_EVENT_TYPE for event in replay.events)


def test_append_rejects_delta_event_type() -> None:
    sink = ConversationEventSink("api:abc")
    try:
        sink.append("turn.delta", {"kind": "text"})
    except ValueError as exc:
        assert "emit_delta" in str(exc)
    else:  # pragma: no cover - guard against a regression
        raise AssertionError("append() must reject turn.delta")
