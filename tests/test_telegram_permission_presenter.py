"""Tests for Telegram permission copy and the non-broadcast compatibility shim.

The per-chat SSE consumer is covered in
``tests/test_telegram_permission_consumer.py``. This file keeps the pure copy
helpers pinned and proves the legacy ``TelegramPermissionPresenter`` shim no
longer broadcasts to every allowed chat (R-TG-CLI-04).
"""

from __future__ import annotations

import logging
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
    result_text,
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
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self._next_id = 100

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> _FakeMessage:
        self._next_id += 1
        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "reply_markup": reply_markup,
            }
        )
        return _FakeMessage(self._next_id, text)

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> _FakeMessage:
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return _FakeMessage(message_id, text)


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
def test_result_text_maps_every_outcome(
    decision: PermissionDecision, expected: str
) -> None:
    assert result_text(decision) == expected


async def test_legacy_shim_delegates_for_a_single_chat() -> None:
    bot = _RecordingBot()
    presenter = TelegramPermissionPresenter(cast(Bot, bot), [7])
    request = _request()

    await presenter.show(request)
    await presenter.resolve(request.id, PermissionDecision(reply="once"))

    assert len(bot.sent) == 1
    assert bot.sent[0]["chat_id"] == 7
    assert bot.edits[0]["text"] == (
        f"{format_permission_request(request)}\n\n{RESULT_PERMITTED}"
    )


async def test_legacy_shim_never_broadcasts_to_multiple_chats(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _RecordingBot()
    with caplog.at_level(logging.WARNING):
        presenter = TelegramPermissionPresenter(cast(Bot, bot), [1, 2, 3])
        await presenter.show(_request())
        await presenter.resolve("per_1", PermissionDecision(reply="once"))

    assert bot.sent == []
    assert bot.edits == []
    assert any(
        getattr(record, "event", "") == "permission_presenter_broadcast_disabled"
        for record in caplog.records
    )
