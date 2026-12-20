"""``ApiChatView`` / ``ApiProgressHandle`` tests (task 6.1 / R-TURN-08)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping

import pytest

from api.chat_view import API_STRINGS, ApiChatView
from api.sse import ConversationEventSink
from services.chat_view import CoreStrings
from services.conversation import make_conversation_key

_CID = make_conversation_key("api", "dev1")


def _view(
    *,
    session_id: str | None = None,
    session_name: str | None = None,
    turn_id: str = "t-1",
    sink: ConversationEventSink | None = None,
    source_label: str | None = None,
    strings: CoreStrings | Mapping[str, str] | None = None,
    on_terminal: Callable[[str], Awaitable[None]] | None = None,
) -> tuple[ConversationEventSink, ApiChatView]:
    resolved = sink if sink is not None else ConversationEventSink(str(_CID))
    return resolved, ApiChatView(
        _CID,
        turn_id,
        resolved,
        session_id=session_id,
        session_name=session_name,
        source_label=source_label,
        strings=strings,
        on_terminal=on_terminal,
    )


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


async def test_two_turns_keep_busy_per_session_until_both_finish() -> None:
    sink = ConversationEventSink(str(_CID))
    _sink_a, view_a = _view(
        sink=sink, turn_id="t-A", session_name="chat-1", session_id="ses_a"
    )
    _sink_b, view_b = _view(
        sink=sink, turn_id="t-B", session_name="chat-2", session_id="ses_b"
    )

    handle_a = await view_a.start_progress()
    handle_b = await view_b.start_progress()
    assert sink.busy is True

    await handle_a.finish("A done")
    # Finishing A leaves B busy and keeps both terminals.
    assert sink.busy is True
    assert sink.terminal_for("t-A") is not None
    assert sink.terminal_for("t-B") is None

    await handle_b.finish("B done")
    assert sink.busy is False
    assert sink.terminal_for("t-B") is not None

    terminals = {
        event.turn_id
        for event in sink.replay(0).events
        if event.type == "turn.completed"
    }
    assert terminals == {"t-A", "t-B"}


async def test_double_finish_does_not_recount_busy() -> None:
    sink, view = _view(session_name="chat-1")
    handle = await view.start_progress()
    await handle.finish("done")
    await handle.finish("again")
    assert sink.busy is False
    completed = [event for event in sink.replay(0).events if event.type == "turn.completed"]
    assert len(completed) == 1


async def test_started_event_carries_turn_and_session() -> None:
    sink, view = _view(turn_id="t-9", session_name="chat-9", session_id="ses_9")
    await view.start_progress()
    started = next(event for event in sink.replay(0).events if event.type == "turn.started")
    assert started.turn_id == "t-9"
    assert started.session_name == "chat-9"
    assert started.session_id == "ses_9"


def test_source_label_and_strings_default_to_neutral_api_copy() -> None:
    _sink, view = _view()
    assert view.source_label == "API"
    assert view.strings is API_STRINGS


def test_optional_source_label_and_string_overrides_are_applied() -> None:
    _sink, view = _view(
        source_label="\U0001f4f1 Telegram",
        strings={"cancelled": "cancelado", "new_session": "nueva sesi\u00f3n {name}"},
    )
    assert view.source_label == "\U0001f4f1 Telegram"
    assert view.strings.cancelled == "cancelado"
    assert view.strings.new_session == "nueva sesi\u00f3n {name}"
    # Missing keys fall back to the neutral API copy.
    assert view.strings.processing == API_STRINGS.processing
    assert view.strings is not API_STRINGS


async def test_overridden_cancelled_copy_still_maps_to_turn_cancelled() -> None:
    sink, view = _view(strings={"cancelled": "cancelado"})
    handle = await view.start_progress()
    await handle.error("cancelado")
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.cancelled"


def test_explicit_core_strings_bundle_is_preserved() -> None:
    custom = CoreStrings(
        processing="p",
        processing_elapsed="p {elapsed}",
        cancelled="c",
        completed="ok",
        completed_no_output="ok",
        error="e {error}",
        error_code="ec {code}",
        error_code_no_output="ec {code}",
        delivery_failed="df",
        permission_not_accepted="pna",
        permission_not_accepted_notice="pnan",
        new_session="ns {name}",
    )
    _sink, view = _view(strings=custom)
    assert view.strings is custom


async def test_terminal_callback_receives_mapped_statuses() -> None:
    observed: list[str] = []

    async def on_terminal(status: str) -> None:
        observed.append(status)

    sink = ConversationEventSink(str(_CID))
    completed_view = ApiChatView(
        _CID, "t-ok", sink, session_name="chat-1", on_terminal=on_terminal
    )
    handle = await completed_view.start_progress()
    await handle.finish("done")
    for _ in range(100):
        if observed:
            break
        await asyncio.sleep(0)

    error_sink = ConversationEventSink(str(_CID))
    error_view = ApiChatView(
        _CID, "t-err", error_sink, session_name="chat-2", on_terminal=on_terminal
    )
    error_handle = await error_view.start_progress()
    await error_handle.error("boom")
    for _ in range(100):
        if len(observed) == 2:
            break
        await asyncio.sleep(0)

    cancelled_sink = ConversationEventSink(str(_CID))
    cancelled_view = ApiChatView(
        _CID, "t-cancel", cancelled_sink, session_name="chat-3", on_terminal=on_terminal
    )
    cancelled_handle = await cancelled_view.start_progress()
    await cancelled_handle.error(cancelled_view.strings.cancelled)
    for _ in range(100):
        if len(observed) == 3:
            break
        await asyncio.sleep(0)

    assert observed == ["completed", "error", "cancelled"]


async def test_terminal_callback_failure_is_fail_open(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def on_terminal(_status: str) -> None:
        raise RuntimeError("persistence down")

    sink, view = _view(on_terminal=on_terminal)
    handle = await view.start_progress()
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        await handle.finish("done")
        await asyncio.sleep(0)

    assert sink.terminal is not None
    assert sink.terminal.type == "turn.completed"
    events = [getattr(record, "event", None) for record in caplog.records]
    assert "terminal_callback_failed" in events
