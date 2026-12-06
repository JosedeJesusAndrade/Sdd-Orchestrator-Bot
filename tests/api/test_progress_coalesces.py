"""Coalesced tail-only progress (task 2.3 / R-SSE-06, G3)."""

from __future__ import annotations

from api.sse import PROGRESS_EVENT_TYPE, ConversationEventSink


def test_progress_does_not_enter_the_ring() -> None:
    sink = ConversationEventSink("api:abc")
    for index in range(5):
        sink.update_progress({"text": f"step {index}"})
    assert sink.ring_size == 0
    assert sink.evicted_upto == 0


def test_latest_progress_supersedes_previous() -> None:
    sink = ConversationEventSink("api:abc")
    sink.update_progress({"text": "one"})
    sink.update_progress({"text": "two"})
    version = sink.update_progress({"text": "three"})
    assert version == 3
    assert sink.progress_version == 3
    assert sink.latest_progress is not None
    assert sink.latest_progress.payload == {"text": "three"}


def test_progress_emitted_only_when_sequence_changes() -> None:
    sink = ConversationEventSink("api:abc")
    sink.update_progress({"text": "first"})
    sink.update_progress({"text": "second"})

    seen: dict[str, int] = {}
    emitted = sink.take_progress(seen)
    assert len(emitted) == 1
    _turn_id, event = emitted[0]
    assert event.type == PROGRESS_EVENT_TYPE
    assert event.payload == {"text": "second"}
    assert event.event_id > 0

    assert sink.take_progress(seen) == []


def test_progress_ids_are_monotonic_across_emissions() -> None:
    sink = ConversationEventSink("api:abc")
    seen: dict[str, int] = {}
    sink.update_progress({"text": "a"})
    _turn, first = sink.take_progress(seen)[0]
    sink.update_progress({"text": "b"})
    _turn, second = sink.take_progress(seen)[0]
    assert second.event_id > first.event_id


def test_progress_is_tracked_per_turn_without_cross_overwrite() -> None:
    sink = ConversationEventSink("api:abc")
    sink.update_progress({"text": "a1"}, turn_id="A", session_name="chat-1")
    sink.update_progress({"text": "b1"}, turn_id="B", session_name="chat-2")
    sink.update_progress({"text": "a2"}, turn_id="A", session_name="chat-1")

    seen: dict[str, int] = {}
    emitted = dict(sink.take_progress(seen))
    assert emitted["A"].payload == {"text": "a2"}  # coalesced per turn
    assert emitted["B"].payload == {"text": "b1"}  # B untouched by A
    assert emitted["A"].session_name == "chat-1"
    assert emitted["B"].session_name == "chat-2"


def test_progress_is_never_replayed() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})
    sink.update_progress({"text": "working"})
    replay = sink.replay(0)
    assert replay.resync_reason is None
    assert [event.type for event in replay.events] == ["turn.started"]


# ── WARNING fix: progress slots are reclaimed when a turn ends ───────────


def test_completed_turns_release_their_progress_slots() -> None:
    """After N completed turns the per-turn progress map is empty (no leak)."""
    sink = ConversationEventSink("api:abc")
    for index in range(5):
        turn_id = f"T{index}"
        session = f"chat-{index}"
        sink.begin_turn(turn_id, session)
        sink.update_progress({"text": f"p{index}"}, turn_id=turn_id, session_name=session)
        sink.end_turn(turn_id, session)
    assert sink.progress_seen() == {}


def test_an_active_turn_keeps_its_progress() -> None:
    """Ending A reclaims only A's progress; B (still active) keeps its own."""
    sink = ConversationEventSink("api:abc")
    sink.begin_turn("A", "chat-1")
    sink.update_progress({"text": "a"}, turn_id="A", session_name="chat-1")
    sink.begin_turn("B", "chat-2")
    sink.update_progress({"text": "b"}, turn_id="B", session_name="chat-2")

    sink.end_turn("A", "chat-1")

    assert sink.progress_for("A") is None
    assert sink.progress_for("B") is not None
    assert set(sink.progress_seen()) == {"B"}

