"""F4 regression: the transport is a pure passthrough; fallback is centralized.

Before the fix, BOTH ``TelegramAdapter.send_message`` and
``MessageSender._send_mdv2_with_fallback`` implemented the MDV2→plain
fallback and both emitted ``event=mdv2_first_attempt_failed`` — a single
formatted-send failure could be logged twice.

Contract after the fix:
  - ``TelegramAdapter.send_message`` = transport only: one call, returns
    ``MessageInfo``, RAISES on failure (never silently rewrites/retries).
  - ``MessageSender`` = the single owner of the formatting fallback, and the
    single emitter of both fallback events.
"""

from __future__ import annotations

import logging
from typing import Any, cast

import pytest
from telegram import Bot
from telegram.error import BadRequest

from frontends.telegram.adapter import TelegramAdapter
from frontends.telegram.bot_port import MessageInfo
from frontends.telegram.message_sender import MessageSender
from frontends.telegram.turn_renderer import TelegramTurnRenderer
from gateway.client import Event
from telegram_config import TELEGRAM_MAX_MESSAGE_LENGTH

# ── Fake PTB bot ──────────────────────────────────────────────────────


class _FakeMessage:
    def __init__(self, message_id: int, text: str) -> None:
        self.message_id = message_id
        self.text = text


class _RecordingBot:
    """Minimal stand-in for telegram.Bot that records every send."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._error = error

    async def send_message(self, chat_id, text, parse_mode=None):
        self.calls.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode})
        if self._error is not None:
            raise self._error
        return _FakeMessage(message_id=len(self.calls), text=text)

    async def edit_message_text(self, chat_id, message_id, text):
        return _FakeMessage(message_id=message_id, text=text)

    async def delete_message(self, chat_id, message_id):
        return True

    async def get_me(self):
        return {"id": 1}


class _Probe(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


# ── TelegramAdapter.send_message: pure passthrough ────────────────────


async def test_adapter_send_message_is_a_single_passthrough_call() -> None:
    bot = _RecordingBot()
    adapter = TelegramAdapter(cast(Bot, bot))

    info = await adapter.send_message(5, "hello", parse_mode="MarkdownV2")

    assert isinstance(info, MessageInfo)
    assert info.chat_id == 5
    assert info.message_id == 1
    assert info.text == "hello"
    assert bot.calls == [{"chat_id": 5, "text": "hello", "parse_mode": "MarkdownV2"}]


async def test_adapter_send_message_raises_without_falling_back() -> None:
    """A failed formatted send must propagate — NOT be retried as plain.

    The old implementation caught the exception, stripped the markdown and
    sent a second (plain) message, so a caller could never observe the
    failure. The transport now raises and the caller (MessageSender) owns
    the retry.
    """
    bot = _RecordingBot(error=RuntimeError("MarkdownV2 rejected"))
    adapter = TelegramAdapter(cast(Bot, bot))

    with pytest.raises(RuntimeError, match="MarkdownV2 rejected"):
        await adapter.send_message(5, "*bad*", parse_mode="MarkdownV2")

    assert len(bot.calls) == 1, "transport must not attempt its own fallback"
    assert bot.calls[0]["parse_mode"] == "MarkdownV2"


# ── MessageSender: canonical formatted→plain fallback ─────────────────


class _FlakyBotPort:
    """Fails the first (MDV2) attempt, succeeds on the plain retry."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def send_message(
        self, chat_id: int, text: str, parse_mode: str | None = None
    ) -> MessageInfo:
        self.calls.append((text, parse_mode))
        if parse_mode == "MarkdownV2":
            raise RuntimeError("MarkdownV2 rejected")
        return MessageInfo(chat_id=chat_id, message_id=7, text=text)

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str
    ) -> MessageInfo | None:
        return None

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        return True

    async def get_me(self) -> dict[str, Any]:
        return {}


async def test_message_sender_still_falls_back_end_to_end() -> None:
    bot = _FlakyBotPort()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)

    messages = await sender.send_formatted(3, "*hi*")

    assert len(messages) == 1
    assert messages[0].text == "hi"  # markdown stripped by the fallback
    # Formatted attempt FIRST, then the plain retry — both via the transport.
    assert bot.calls == [("*hi*", "MarkdownV2"), ("hi", None)]


async def test_mdv2_failure_event_is_emitted_exactly_once(monkeypatch) -> None:
    """One logical failure must produce one ``mdv2_first_attempt_failed``.

    Probes the whole swallowed namespace (both ``...frontends.telegram.message_sender``
    and ``...frontends.telegram.adapter`` propagate here), so the assertion
    fails if EITHER layer logs the event — i.e. it proves there is no
    duplicate.
    """
    bot = _FlakyBotPort()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)

    owner = logging.getLogger("opencode_bot.swallowed")
    original_level = owner.level
    owner.setLevel(logging.DEBUG)
    probe = _Probe()
    owner.addHandler(probe)
    try:
        await sender.send_formatted(3, "*hi*")
    finally:
        owner.removeHandler(probe)
        owner.setLevel(original_level)

    events = [
        r.__dict__.get("event")
        for r in probe.records
        if r.__dict__.get("event") == "mdv2_first_attempt_failed"
    ]
    assert events == ["mdv2_first_attempt_failed"], (
        "the fallback event must be emitted by exactly one layer"
    )


# ── Edit failures are non-destructive (R-CLI-02) ──────────────────────


class _EditFailureBot:
    def __init__(self, *, fail_edit: bool = True) -> None:
        self.deleted: list[int] = []
        self.edited: list[str] = []
        self._fail_edit = fail_edit

    async def send_message(
        self, chat_id: int, text: str, parse_mode: str | None = None
    ) -> MessageInfo:
        return MessageInfo(chat_id=chat_id, message_id=1, text=text)

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str
    ) -> MessageInfo | None:
        self.edited.append(text)
        if self._fail_edit:
            raise RuntimeError("transient edit failure")
        return MessageInfo(chat_id=chat_id, message_id=message_id, text=text)

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        self.deleted.append(message_id)
        return True

    async def get_me(self) -> dict[str, Any]:
        return {}


async def test_message_sender_edit_failure_keeps_bubble_and_logs() -> None:
    bot = _EditFailureBot()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)
    probe = _Probe()
    swallowed = logging.getLogger("opencode_bot.swallowed")
    original_level = swallowed.level
    swallowed.setLevel(logging.DEBUG)
    swallowed.addHandler(probe)
    try:
        result = await sender.edit_message(7, 42, "preview")
    finally:
        swallowed.removeHandler(probe)
        swallowed.setLevel(original_level)

    assert result is None
    assert bot.deleted == [], "a transient edit failure must never delete the bubble"
    assert any(record.__dict__.get("event") == "message_edit_failed" for record in probe.records)


async def test_message_sender_edit_truncates_long_preview() -> None:
    bot = _EditFailureBot(fail_edit=False)
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)

    await sender.edit_message(7, 42, "x" * (TELEGRAM_MAX_MESSAGE_LENGTH + 500))

    assert len(bot.edited) == 1
    assert len(bot.edited[0]) == TELEGRAM_MAX_MESSAGE_LENGTH


async def test_adapter_edit_failure_keeps_bubble_and_returns_none() -> None:
    bot = _EditFailureBot()
    adapter = TelegramAdapter(cast(Bot, bot))
    probe = _Probe()
    swallowed = logging.getLogger("opencode_bot.swallowed")
    original_level = swallowed.level
    swallowed.setLevel(logging.DEBUG)
    swallowed.addHandler(probe)
    try:
        result = await adapter.edit_message_text(7, 42, "preview")
    finally:
        swallowed.removeHandler(probe)
        swallowed.setLevel(original_level)

    assert result is None
    assert bot.deleted == []
    assert any(
        record.__dict__.get("event") == "edit_message_text_failed" for record in probe.records
    )


# ── MarkdownV2 escaping regressions ──────────────────────────────────


class _StrictPlainBot:
    """Mimics Telegram rejecting unescaped reserved chars in plain messages."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send_message(
        self, chat_id: int, text: str, parse_mode: str | None = None
    ) -> MessageInfo:
        self.calls.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode})
        if parse_mode == "MarkdownV2":
            for index, char in enumerate(text):
                if char in "()!.-" and (index == 0 or text[index - 1] != "\\"):
                    raise BadRequest(
                        f"Can't parse entities: character '{char}' is reserved "
                        "and must be escaped with the preceding '\\'"
                    )
        return MessageInfo(chat_id=chat_id, message_id=len(self.calls), text=text)

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str
    ) -> MessageInfo | None:
        return None

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        return True

    async def get_me(self) -> dict[str, Any]:
        return {}


class _BadRequestBot:
    """Rejects the MDV2 attempt with Telegram's BadRequest, accepts plain."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def send_message(
        self, chat_id: int, text: str, parse_mode: str | None = None
    ) -> MessageInfo:
        self.calls.append((text, parse_mode))
        if parse_mode == "MarkdownV2":
            raise BadRequest("Can't parse entities: malformed markup")
        return MessageInfo(chat_id=chat_id, message_id=1, text=text)

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str
    ) -> MessageInfo | None:
        return None

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        return True

    async def get_me(self) -> dict[str, Any]:
        return {}


async def test_plain_reserved_chars_are_escaped_on_first_mdv2_attempt() -> None:
    bot = _StrictPlainBot()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)

    messages = await sender.send_formatted(3, "Hola (equipo)! Listo. a-b")

    assert len(messages) == 1
    assert bot.calls == [
        {
            "chat_id": 3,
            "text": "Hola \\(equipo\\)\\! Listo\\. a\\-b",
            "parse_mode": "MarkdownV2",
        }
    ]


async def test_reconciled_plain_text_with_reserved_chars_does_not_fall_back() -> None:
    """Regression: event-pump reconciliation used to trigger MDV2 BadRequest."""
    bot = _StrictPlainBot()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)
    renderer = TelegramTurnRenderer(sender, 111)
    event = Event(
        v=1,
        type="turn.text",
        event_id=1,
        conversation="telegram:111",
        turn_id="t_1",
        session_id="ses_a",
        ts="2026-12-28T19:36:42Z",
        payload={"text": "Respuesta (importante)! Paso 1."},
        session_name="chat-1",
    )

    await renderer.handle_event(event)

    assert len(bot.calls) == 1
    assert bot.calls[0]["parse_mode"] == "MarkdownV2"
    assert bot.calls[0]["text"] == "Respuesta \\(importante\\)\\! Paso 1\\."


async def test_intentional_markdown_v2_formatting_is_preserved() -> None:
    bot = _RecordingBot()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)

    text = "*Listo* _nota_ `code` [doc](https://example.com) (ok)!"
    messages = await sender.send_formatted(3, text)

    assert len(messages) == 1
    assert bot.calls == [
        {
            "chat_id": 3,
            "text": "*Listo* _nota_ `code` [doc](https://example.com) \\(ok\\)\\!",
            "parse_mode": "MarkdownV2",
        }
    ]


async def test_bad_request_falls_back_to_plain_text_without_traceback() -> None:
    bot = _BadRequestBot()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)
    owner = logging.getLogger("opencode_bot.swallowed")
    original_level = owner.level
    owner.setLevel(logging.DEBUG)
    probe = _Probe()
    owner.addHandler(probe)
    try:
        messages = await sender.send_formatted(3, "Hola (mundo)!")
    finally:
        owner.removeHandler(probe)
        owner.setLevel(original_level)

    assert len(messages) == 1
    assert bot.calls == [
        ("Hola \\(mundo\\)\\!", "MarkdownV2"),
        ("Hola (mundo)!", None),
    ]
    failed = [
        record
        for record in probe.records
        if record.__dict__.get("event") == "mdv2_first_attempt_failed"
    ]
    assert len(failed) == 1
    assert failed[0].exc_info is None
    assert failed[0].__dict__["error_type"] == "BadRequest"
