"""``ApiChatView`` / ``ApiProgressHandle`` tests (task 6.1 / R-TURN-08)."""

from __future__ import annotations

from api.chat_view import API_STRINGS, ApiChatView
from api.sse import ConversationEventSink
from services.conversation import make_conversation_key

_CID = make_conversation_key("api", "dev1")


def _view(*, session_id: str | None = None) -> tuple[ConversationEventSink, ApiChatView]:
    sink = ConversationEventSink(str(_CID))
    return sink, ApiChatView(_CID, "t-1", sink, session_id=session_id)


def _types(sink: ConversationEventSink) -> list[str]:
    return [event.type for event in sink.replay(0).events]


def _payload(sink: ConversationEventSink, event_type: str) -> dict[str, object]:
    for event in sink.replay(0).events:
        if event.type == event_type:
            return event.payload
    raise AssertionError(f"missing event {event_type}: {_types(sink)}")


def test_source_label_and_strings_are_api_owned() -> None:
    _sink, view = _view()
    assert view.source_label == "API"
    assert view.strings is API_STRINGS
    assert view.strings.cancelled == "cancelled"


async def test_start_progress_emits_turn_started_and_marks_busy() -> None:
    sink, view = _view(session_id="ses_1")
    await view.start_progress()
    assert sink.busy is True
    assert _types(sink) == ["turn.started"]
    event = sink.replay(0).events[0]
    assert event.turn_id == "t-1"
    assert event.session_id == "ses_1"


async def test_progress_is_coalesced_and_does_not_enter_the_ring() -> None:
    sink, view = _view()
    handle = await view.start_progress()
    await handle.update("step 1")
    await handle.update("step 2")
    assert sink.progress_version == 2
    assert sink.latest_progress is not None
    assert sink.latest_progress.payload == {"text": "step 2", "coalesced": True}
    # Only ``turn.started`` is in the ring; progress is tail-only.
    assert _types(sink) == ["turn.started"]
    assert sink.ring_size == 1


async def test_send_buffers_turn_text_and_returns_true() -> None:
    sink, view = _view(session_id="ses_1")
    delivered = await view.send("final answer")
    assert delivered is True
    assert _payload(sink, "turn.text") == {"text": "final answer"}


async def test_finish_emits_terminal_completed_and_clears_busy() -> None:
    sink, view = _view()
    handle = await view.start_progress()
    await handle.finish("done")
    assert sink.busy is False
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.completed"
    assert sink.terminal.payload == {"text": "done"}


async def test_error_emits_turn_error_with_kind_and_detail() -> None:
    sink, view = _view()
    handle = await view.start_progress()
    await handle.error("boom")
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.error"
    assert sink.terminal.payload == {"kind": "turn_error", "detail": "boom"}


async def test_cancellation_copy_maps_to_turn_cancelled() -> None:
    sink, view = _view()
    handle = await view.start_progress()
    await handle.error(view.strings.cancelled)
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.cancelled"
    assert sink.busy is False


async def test_terminal_is_idempotent() -> None:
    sink, view = _view()
    handle = await view.start_progress()
    await handle.finish("done")
    await handle.finish("again")
    await handle.error("late error")
    terminals = [event for event in sink.replay(0).events if event.type.startswith("turn.") and event.type != "turn.started"]
    assert [event.type for event in terminals] == ["turn.completed"]
