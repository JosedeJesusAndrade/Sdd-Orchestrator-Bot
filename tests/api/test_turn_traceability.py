"""Turn traceability tests (task 8.6 / R-OBS-06).

The chat view logs a turn lifecycle line carrying ``request_id``, ``client_id``,
the masked conversation and ``session_id`` for both the start and the terminal
event.
"""

from __future__ import annotations

import logging
from typing import Any, cast

import pytest

from api.chat_view import ApiChatView
from api.sse import ConversationEventSink
from services.conversation import ConversationKey
from utils.logging import client_id_var, request_id_var

_LOGGER = "opencode_bot.api.chat_view"


async def test_turn_logs_include_trace_fields(caplog: pytest.LogCaptureFixture) -> None:
    sink = ConversationEventSink("api:abc123")
    request_token = request_id_var.set("req-123")
    client_token = client_id_var.set("dev-9")
    try:
        view = ApiChatView(
            ConversationKey("api:abc123"),
            "t-1",
            sink,
            session_id="ses_x",
            session_name="chat-1",
        )
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            handle = await view.start_progress()
            await handle.update("working")
            await handle.finish("done")
    finally:
        request_id_var.reset(request_token)
        client_id_var.reset(client_token)

    by_event = {
        getattr(record, "event", None): record
        for record in caplog.records
        if record.name == _LOGGER
    }
    started = cast(Any, by_event["turn_started"])
    assert started.request_id == "req-123"
    assert started.client_id == "dev-9"
    assert started.session_id == "ses_x"
    assert started.session_name == "chat-1"
    assert str(started.chat_id_masked).startswith("api:")
    assert "*" in started.chat_id_masked

    finished = cast(Any, by_event["turn_finished"])
    assert finished.request_id == "req-123"
    assert finished.client_id == "dev-9"
    assert finished.session_id == "ses_x"
    assert finished.session_name == "chat-1"
    assert finished.terminal_event == "turn.completed"
