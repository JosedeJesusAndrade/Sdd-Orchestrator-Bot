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


def test_progress_emitted_only_when_version_changes() -> None:
    sink = ConversationEventSink("api:abc")
    sink.update_progress({"text": "first"})
    sink.update_progress({"text": "second"})

    version, event = sink.take_progress(0)
    assert version == 2
    assert event is not None
    assert event.type == PROGRESS_EVENT_TYPE
    assert event.payload == {"text": "second"}
    assert event.event_id > 0

    again_version, again_event = sink.take_progress(version)
    assert again_version == version
    assert again_event is None


def test_progress_ids_are_monotonic_across_emissions() -> None:
    sink = ConversationEventSink("api:abc")
    sink.update_progress({"text": "a"})
    _, first = sink.take_progress(0)
    sink.update_progress({"text": "b"})
    _, second = sink.take_progress(1)
    assert first is not None and second is not None
    assert second.event_id > first.event_id


def test_progress_is_never_replayed() -> None:
    sink = ConversationEventSink("api:abc")
    sink.append("turn.started", {})
    sink.update_progress({"text": "working"})
    replay = sink.replay(0)
    assert replay.resync_reason is None
    assert [event.type for event in replay.events] == ["turn.started"]
