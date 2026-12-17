"""Tests for ``TelegramPermissionPresenter`` — no live Telegram, no server.

Covers the plain-text render (patterns/command/always), the three-button
keyboard payload, fan-out to every configured chat, message-id bookkeeping,
the resolve edit (outcome + keyboard removal), and graceful edit failures.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest
from telegram import Bot, InlineKeyboardMarkup

from frontends.telegram.permission_presenter import (
    RESULT_CANCELLED,
    RESULT_PERMITTED,
    RESULT_PERMITTED_ALWAYS,
    RESULT_REJECTED,
    RESULT_TIMED_OUT,
    RESULT_TURN_ENDED,
    TelegramPermissionPresenter,
    build_keyboard,
    format_permission_request,
)
from services.permissions import PermissionDecision, PermissionRequest


def _request(
    request_id: str = "per_1",
    *,
    patterns: tuple[str, ...] = ("git commit *",),
    metadata: dict[str, Any] | None = None,
    always: tuple[str, ...] = ("git commit *",),
) -> PermissionRequest:
    return PermissionRequest(
        id=request_id,
        session_id="ses_presenter_test",
        permission="bash",
        patterns=patterns,
        metadata=metadata if metadata is not None else {"command": 'git commit -m "x"'},
        always=always,
        message_id="msg_1",
        call_id="call_1",
    )


class _FakeMessage:
    def __init__(self, message_id: int, text: str) -> None:
        self.message_id = message_id
        self.text = text


class _RecordingBot:
    """Minimal PTB Bot double: records sends/edits, can fail selected chats."""

    def __init__(self, *, fail_chats: set[int] | None = None, fail_edit: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self._fail_chats = fail_chats or set()
        self._fail_edit = fail_edit
        self._next_id = 100
        #: Optional hook invoked INSIDE ``send_message`` (before it returns) to
        #: simulate a permission callback that wins the fast-click race.
        self.on_sent: Callable[[], Awaitable[None]] | None = None

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> _FakeMessage:
        if chat_id in self._fail_chats:
            raise RuntimeError(f"chat {chat_id} unreachable")
        self._next_id += 1
        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "reply_markup": reply_markup,
            }
        )
        message = _FakeMessage(self._next_id, text)
        if self.on_sent is not None:
            await self.on_sent()
        return message

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> _FakeMessage:
        if self._fail_edit:
            raise RuntimeError("message not found")
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return _FakeMessage(message_id, text)


def _presenter(
    bot: _RecordingBot, chat_ids: list[int] | None = None
) -> TelegramPermissionPresenter:
    return TelegramPermissionPresenter(cast(Bot, bot), chat_ids or [7])


# ── Text rendering ────────────────────────────────────────────────────────


def test_format_includes_action_pattern_command_and_always() -> None:
    text = format_permission_request(_request())

    assert text == (
        "🔐 Permiso requerido\n"
        "\n"
        "Acción: bash\n"
        "Patrón: git commit *\n"
        'Comando: git commit -m "x"\n'
        "Siempre: git commit *"
    )


def test_format_lists_multiple_patterns_and_omits_missing_fields() -> None:
    text = format_permission_request(
        _request(patterns=("git commit *", "git push *"), metadata={}, always=())
    )

    assert "Patrones:\n  • git commit *\n  • git push *" in text
    assert "Comando:" not in text
    assert "Siempre:" not in text


def test_keyboard_has_the_three_callback_payloads() -> None:
    keyboard = build_keyboard("per_42")

    assert len(keyboard.inline_keyboard) == 1
    row = keyboard.inline_keyboard[0]
    assert [button.text for button in row] == ["✅ Permitir", "🔁 Siempre", "❌ Rechazar"]
    assert [button.callback_data for button in row] == [
        "perm:per_42:once",
        "perm:per_42:always",
        "perm:per_42:reject",
    ]


# ── show() ────────────────────────────────────────────────────────────────


async def test_show_sends_plain_text_with_keyboard() -> None:
    bot = _RecordingBot()
    presenter = _presenter(bot)
    request = _request()

    await presenter.show(request)

    assert len(bot.sent) == 1
    call = bot.sent[0]
    assert call["chat_id"] == 7
    assert call["text"] == format_permission_request(request)
    # Plain text on purpose: shell patterns would break MarkdownV2.
    assert call["parse_mode"] is None
    assert isinstance(call["reply_markup"], InlineKeyboardMarkup)
    assert [button.callback_data for button in call["reply_markup"].inline_keyboard[0]] == [
        "perm:per_1:once",
        "perm:per_1:always",
        "perm:per_1:reject",
    ]


async def test_show_fans_out_and_stores_every_message_id() -> None:
    bot = _RecordingBot()
    presenter = _presenter(bot, [1, 2, 3])
    request = _request()

    await presenter.show(request)
    assert [call["chat_id"] for call in bot.sent] == [1, 2, 3]

    # Every sent message id is remembered: resolve edits all three messages.
    await presenter.resolve(request.id, PermissionDecision(reply="once"))

    original = format_permission_request(request)
    assert [(edit["chat_id"], edit["message_id"]) for edit in bot.edits] == [
        (1, 101),
        (2, 102),
        (3, 103),
    ]
    assert all(edit["text"] == f"{original}\n\n{RESULT_PERMITTED}" for edit in bot.edits)


async def test_show_continues_when_one_chat_fails(caplog: pytest.LogCaptureFixture) -> None:
    bot = _RecordingBot(fail_chats={2})
    presenter = _presenter(bot, [1, 2, 3])

    with caplog.at_level(logging.WARNING):
        await presenter.show(_request())

    assert [call["chat_id"] for call in bot.sent] == [1, 3]
    assert any(
        getattr(record, "event", "") == "permission_prompt_send_failed" for record in caplog.records
    )


async def test_show_logs_the_presenter_show_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _RecordingBot()
    presenter = _presenter(bot)
    request = _request()

    with caplog.at_level(
        logging.INFO, logger="opencode_bot.frontends.telegram.permission_presenter"
    ):
        await presenter.show(request)

    shown = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "permission_presenter_show"
    ]
    assert len(shown) == 1
    assert getattr(shown[0], "presenter", None) == "telegram"
    assert getattr(shown[0], "request_id", None) == request.id
    assert getattr(shown[0], "chats", None) == 1
    assert getattr(shown[0], "configured_chats", None) == 1


# ── Fast-click race (#9) ──────────────────────────────────────────────────


async def test_click_racing_the_send_still_edits_the_message() -> None:
    """A callback can fire BEFORE ``send_message`` returns (#9).

    The old code published ``_sent`` only after the whole loop, so ``resolve``
    found nothing and the message kept its live buttons. The resolution is now
    deferred and applied once the message id is known.
    """
    bot = _RecordingBot()
    presenter = _presenter(bot, [1])
    request = _request()
    clicked: list[str] = []

    async def click_inside_send() -> None:
        clicked.append("yes")
        await presenter.resolve(request.id, PermissionDecision(reply="once"))

    bot.on_sent = click_inside_send

    await presenter.show(request)

    assert clicked == ["yes"]
    assert len(bot.edits) == 1
    edit = bot.edits[0]
    assert edit["chat_id"] == 1
    assert edit["message_id"] == 101
    assert edit["text"] == f"{format_permission_request(request)}\n\n{RESULT_PERMITTED}"
    assert isinstance(edit["reply_markup"], InlineKeyboardMarkup)
    assert len(edit["reply_markup"].inline_keyboard) == 0

    # Consumed: resolving again is a no-op.
    await presenter.resolve(request.id, PermissionDecision(reply="reject"))
    assert len(bot.edits) == 1


async def test_click_during_the_first_send_resolves_every_later_message() -> None:
    """A deferred click must close ALL fan-out messages, not only the first."""
    bot = _RecordingBot()
    presenter = _presenter(bot, [1, 2, 3])
    request = _request()
    sends = 0

    async def click_once() -> None:
        nonlocal sends
        sends += 1
        if sends == 1:
            await presenter.resolve(request.id, PermissionDecision(reply="reject"))

    bot.on_sent = click_once

    await presenter.show(request)

    assert len(bot.edits) == 3
    assert [edit["message_id"] for edit in bot.edits] == [101, 102, 103]
    assert all(edit["text"].endswith(RESULT_REJECTED) for edit in bot.edits)
    assert all(len(edit["reply_markup"].inline_keyboard) == 0 for edit in bot.edits)

    # Consumed and no stale deferred decision leaks into a reused request id.
    await presenter.resolve(request.id, PermissionDecision(reply="once"))
    assert len(bot.edits) == 3
    sent_before = len(bot.sent)
    await presenter.show(request)
    assert len(bot.sent) == sent_before + 3
    assert len(bot.edits) == 3
    await presenter.resolve(request.id, PermissionDecision(reply="once"))
    assert len(bot.edits) == 6


# ── resolve() ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        (PermissionDecision(reply="once"), RESULT_PERMITTED),
        (PermissionDecision(reply="always"), RESULT_PERMITTED_ALWAYS),
        (PermissionDecision(reply="reject"), RESULT_REJECTED),
        (
            PermissionDecision(reply="reject", message="timeout", timed_out=True),
            RESULT_TIMED_OUT,
        ),
        (
            PermissionDecision(reply="reject", message="cancelled", cancelled=True),
            RESULT_CANCELLED,
        ),
        (
            PermissionDecision(reply="reject", cancelled=True, turn_ended=True),
            RESULT_TURN_ENDED,
        ),
        (
            PermissionDecision(reply="reject", message="expired", timed_out=True, cancelled=True),
            RESULT_TIMED_OUT,
        ),
    ],
)
async def test_resolve_edits_message_and_removes_keyboard(
    decision: PermissionDecision, expected: str
) -> None:
    bot = _RecordingBot()
    presenter = _presenter(bot, [1, 2])
    request = _request()

    await presenter.show(request)
    original_text = format_permission_request(request)
    await presenter.resolve(request.id, decision)

    assert len(bot.edits) == 2
    for edit, chat_id in zip(bot.edits, (1, 2), strict=True):
        assert edit["chat_id"] == chat_id
        assert edit["text"] == f"{original_text}\n\n{expected}"
        assert isinstance(edit["reply_markup"], InlineKeyboardMarkup)
        assert len(edit["reply_markup"].inline_keyboard) == 0

    # Consumed: a second resolve (e.g. timeout after a click) is a no-op.
    edits_before = len(bot.edits)
    await presenter.resolve(request.id, PermissionDecision(reply="once"))
    assert len(bot.edits) == edits_before


async def test_resolve_unknown_request_is_a_noop() -> None:
    bot = _RecordingBot()
    presenter = _presenter(bot)

    await presenter.resolve("per_unknown", PermissionDecision(reply="once"))

    assert bot.edits == []


async def test_edit_failure_is_swallowed_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    bot = _RecordingBot(fail_edit=True)
    presenter = _presenter(bot)
    request = _request()

    await presenter.show(request)
    with caplog.at_level(logging.DEBUG):
        await presenter.resolve(request.id, PermissionDecision(reply="once"))

    assert any(
        getattr(record, "event", "") == "permission_prompt_edit_failed" for record in caplog.records
    )


async def test_resolve_logs_the_presenter_resolve_event(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _RecordingBot()
    presenter = _presenter(bot)
    request = _request()

    await presenter.show(request)
    with caplog.at_level(
        logging.INFO, logger="opencode_bot.frontends.telegram.permission_presenter"
    ):
        await presenter.resolve(request.id, PermissionDecision(reply="once"))

    resolved = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "permission_presenter_resolve"
    ]
    assert len(resolved) == 1
    assert getattr(resolved[0], "presenter", None) == "telegram"
    assert getattr(resolved[0], "request_id", None) == request.id
    assert getattr(resolved[0], "reply", None) == "once"
    assert getattr(resolved[0], "sent_messages", None) == 1
