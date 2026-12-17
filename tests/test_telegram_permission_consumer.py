"""Behavioral tests for ``TelegramPermissionConsumer`` (Phase 3B / R-TG-CLI-04)."""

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
    TelegramPermissionConsumer,
    format_permission_request,
    result_text_for_payload,
)


class _FakeMessage:
    def __init__(self, message_id: int, text: str) -> None:
        self.message_id = message_id
        self.text = text


class _RecordingBot:
    def __init__(
        self,
        *,
        fail_send: bool = False,
        fail_edit: bool = False,
        on_sent: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self._fail_send = fail_send
        self._fail_edit = fail_edit
        self._next_id = 100
        self.on_sent = on_sent

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = None,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> _FakeMessage:
        if self._fail_send:
            raise RuntimeError("chat unreachable")
        self._next_id += 1
        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "reply_markup": reply_markup,
            }
        )
        if self.on_sent is not None:
            await self.on_sent()
        return _FakeMessage(self._next_id, text)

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


def _consumer(bot: _RecordingBot, chat_id: int = 111) -> TelegramPermissionConsumer:
    return TelegramPermissionConsumer(cast(Bot, bot), chat_id)


def _asked_payload(
    request_id: str = "per_1",
    *,
    summary: str | None = 'git commit -m "x"',
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request_id": request_id,
        "permission": "bash",
        "patterns": ["git commit *"],
        "agent": "build",
        "metadata_summary": summary,
    }
    return payload


async def test_asked_sends_plain_text_with_keyboard_only_to_owning_chat() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot, 111)

    await consumer.handle_asked(_asked_payload())

    assert len(bot.sent) == 1
    call = bot.sent[0]
    assert call["chat_id"] == 111
    assert call["parse_mode"] is None
    assert call["text"] == (
        "🔐 Permiso requerido\n"
        "\n"
        "Acción: bash\n"
        "Patrón: git commit *\n"
        'Comando: git commit -m "x"'
    )
    keyboard = call["reply_markup"]
    assert isinstance(keyboard, InlineKeyboardMarkup)
    assert [
        button.callback_data for button in keyboard.inline_keyboard[0]
    ] == [
        "perm:per_1:once",
        "perm:per_1:always",
        "perm:per_1:reject",
    ]


async def test_two_chats_receive_only_their_own_permission_prompt() -> None:
    bot = _RecordingBot()
    chat_111 = _consumer(bot, 111)
    chat_222 = _consumer(bot, 222)

    await chat_111.handle_asked(_asked_payload("per_111"))

    assert [call["chat_id"] for call in bot.sent] == [111]
    await chat_222.handle_asked(_asked_payload("per_222"))
    assert [call["chat_id"] for call in bot.sent] == [111, 222]
    assert [call["text"].count("Acción: bash") for call in bot.sent] == [1, 1]


async def test_asked_with_full_metadata_and_always_uses_rich_copy() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot)
    payload = {
        "request_id": "per_rich",
        "permission": "bash",
        "patterns": ["git commit *", "git push *"],
        "metadata": {"command": "git commit -m y"},
        "always": ["git commit *"],
    }

    await consumer.handle_asked(payload)

    text = bot.sent[0]["text"]
    assert "Patrones:\n  • git commit *\n  • git push *" in text
    assert "Comando: git commit -m y" in text
    assert "Siempre: git commit *" in text


async def test_asked_payload_without_summary_omits_command_line() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot)

    await consumer.handle_asked(_asked_payload("per_plain", summary=None))

    assert "Comando:" not in bot.sent[0]["text"]


async def test_duplicate_asked_prompt_is_not_sent_twice() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot)

    await consumer.handle_asked(_asked_payload())
    await consumer.handle_asked(_asked_payload())

    assert len(bot.sent) == 1


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"request_id": "per_1", "reply": "once"}, RESULT_PERMITTED),
        ({"request_id": "per_1", "reply": "always"}, RESULT_PERMITTED_ALWAYS),
        ({"request_id": "per_1", "reply": "reject"}, RESULT_REJECTED),
        (
            {"request_id": "per_1", "reply": "reject", "timed_out": True},
            RESULT_TIMED_OUT,
        ),
        (
            {"request_id": "per_1", "reply": "reject", "via": "timeout"},
            RESULT_TIMED_OUT,
        ),
        (
            {"request_id": "per_1", "reply": "reject", "via": "cancel"},
            RESULT_CANCELLED,
        ),
        (
            {"request_id": "per_1", "reply": "reject", "via": "turn_ended"},
            RESULT_TURN_ENDED,
        ),
    ],
)
async def test_resolved_edits_message_and_maps_outcome_copy(
    payload: dict[str, Any], expected: str
) -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot, 111)
    await consumer.handle_asked(_asked_payload("per_1"))
    original = bot.sent[0]["text"]

    await consumer.handle_resolved(payload)

    assert len(bot.edits) == 1
    edit = bot.edits[0]
    assert edit["chat_id"] == 111
    assert edit["message_id"] == 101
    assert edit["text"] == f"{original}\n\n{expected}"
    assert isinstance(edit["reply_markup"], InlineKeyboardMarkup)
    assert len(edit["reply_markup"].inline_keyboard) == 0


async def test_duplicate_or_unknown_resolved_is_a_noop() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot)
    await consumer.handle_asked(_asked_payload("per_1"))

    await consumer.handle_resolved({"request_id": "per_1", "reply": "once"})
    await consumer.handle_resolved({"request_id": "per_1", "reply": "reject"})
    await consumer.handle_resolved({"request_id": "unknown", "reply": "once"})

    assert len(bot.edits) == 1


async def test_asked_after_resolution_is_not_rendered_again() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot)
    await consumer.handle_asked(_asked_payload("per_once"))
    await consumer.handle_resolved({"request_id": "per_once", "reply": "once"})

    await consumer.handle_asked(_asked_payload("per_once"))

    assert len(bot.sent) == 1


async def test_click_racing_the_send_is_deferred_and_applied() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot, 111)

    async def click_inside_send() -> None:
        await consumer.handle_resolved({"request_id": "per_race", "reply": "reject"})

    bot.on_sent = click_inside_send

    await consumer.handle_asked(_asked_payload("per_race"))

    assert len(bot.edits) == 1
    assert bot.edits[0]["text"].endswith(RESULT_REJECTED)
    assert len(bot.edits[0]["reply_markup"].inline_keyboard) == 0


async def test_pending_permissions_are_rendered_and_deduplicated() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot, 111)

    class _Pending:
        id = "per_pending"
        permission = "bash"
        patterns = ("ls",)
        metadata = {"command": "ls"}
        always = ()

    await consumer.handle_pending([_Pending(), _Pending()])

    assert len(bot.sent) == 1
    assert bot.sent[0]["chat_id"] == 111
    assert "Acción: bash" in bot.sent[0]["text"]


async def test_reconcile_snapshot_renders_pending_permissions() -> None:
    bot = _RecordingBot()
    consumer = _consumer(bot, 111)

    class _Pending:
        id = "per_snap"
        permission = "bash"
        patterns = ("ls",)
        metadata = {"command": "ls"}
        always = ()

    class _Snapshot:
        permissions = (_Pending(),)

    await consumer.reconcile(_Snapshot())

    assert [call["chat_id"] for call in bot.sent] == [111]
    assert "per_snap:once" in bot.sent[0]["reply_markup"].inline_keyboard[0][0].callback_data


async def test_send_failure_is_logged_without_crashing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _RecordingBot(fail_send=True)
    consumer = _consumer(bot, 111)

    with caplog.at_level(logging.WARNING):
        await consumer.handle_asked(_asked_payload())

    assert bot.sent == []
    assert any(
        getattr(record, "event", "") == "permission_prompt_send_failed"
        for record in caplog.records
    )


async def test_edit_failure_is_swallowed_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _RecordingBot(fail_edit=True)
    consumer = _consumer(bot, 111)
    await consumer.handle_asked(_asked_payload("per_edit"))

    with caplog.at_level(logging.DEBUG):
        await consumer.handle_resolved({"request_id": "per_edit", "reply": "once"})

    assert any(
        getattr(record, "event", "") == "permission_prompt_edit_failed"
        for record in caplog.records
    )


def test_format_permission_request_handles_multiple_patterns() -> None:
    class _Req:
        permission = "bash"
        patterns = ("git commit *", "git push *")
        metadata: dict[str, Any] = {}
        always = ()

    text = format_permission_request(_Req())
    assert "Patrones:\n  • git commit *\n  • git push *" in text
    assert "Comando:" not in text
    assert "Siempre:" not in text


def test_result_text_for_payload_prioritizes_turn_ended_and_timeout() -> None:
    assert (
        result_text_for_payload(
            {"reply": "reject", "timed_out": True, "via": "turn_ended"}
        )
        == RESULT_TURN_ENDED
    )
    assert (
        result_text_for_payload(
            {"reply": "reject", "timed_out": True, "via": "cancel"}
        )
        == RESULT_TIMED_OUT
    )
    assert result_text_for_payload({"reply": "reject", "via": "cancel"}) == RESULT_CANCELLED
