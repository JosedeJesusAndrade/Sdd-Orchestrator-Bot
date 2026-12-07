"""Tracer: a Telegram text message drives ``InProcessGateway.submit``.

This is the P2 tracer bullet: the real ``handle_message`` handler, wired to an
``InProcessGateway`` over a fake core, submits through the gateway and the
conversation identity stays ``telegram:{chat_id}`` (R-TG-01 / R-TG-04). No bot,
no Telegram network.
"""

from __future__ import annotations

from types import SimpleNamespace

from frontends.telegram.chat_view import TelegramChatView
from frontends.telegram.keys import telegram_key
from handlers.messages import handle_message
from locales import get_strings
from services.prompt_service import SubmissionResult
from tests.handler_fakes import (
    CHAT_ID,
    FakeMessage,
    FakeSender,
    gateway_container,
    make_context,
    make_update,
)


class _RecordingPrompts:
    """``PromptService`` double recording the ``submit_active`` delegation."""

    def __init__(self, result: SubmissionResult | None = None) -> None:
        self.calls: list[tuple[object, str, object]] = []
        self._result = result or SubmissionResult(
            accepted=True, turn_id="t-1", session_id="ses_a"
        )

    async def submit_active(
        self,
        conversation_id: object,
        prompt_text: str,
        view: object,
        *,
        gate: object = None,
        handler: str = "submit_active",
        background: bool = False,
    ) -> SubmissionResult:
        self.calls.append((conversation_id, prompt_text, view))
        return self._result


async def test_text_message_travels_through_in_process_gateway() -> None:
    prompts = _RecordingPrompts()
    msg = FakeMessage("hola mundo")
    container = gateway_container(
        SimpleNamespace(prompt_service=prompts), message_sender=FakeSender()
    )

    await handle_message(make_update(msg), make_context(container))

    assert len(prompts.calls) == 1
    conversation_id, text, view = prompts.calls[0]
    assert conversation_id == telegram_key(CHAT_ID)
    assert text == "hola mundo"
    assert isinstance(view, TelegramChatView)


async def test_identity_is_preserved_across_submits() -> None:
    prompts = _RecordingPrompts()
    container = gateway_container(
        SimpleNamespace(prompt_service=prompts), message_sender=FakeSender()
    )
    context = make_context(container)

    await handle_message(make_update(FakeMessage("uno")), context)
    await handle_message(make_update(FakeMessage("dos")), context)

    assert [call[0] for call in prompts.calls] == [telegram_key(CHAT_ID)] * 2


async def test_busy_reason_renders_the_golden_copy() -> None:
    prompts = _RecordingPrompts(
        SubmissionResult(accepted=False, busy=True, reason="session_busy")
    )
    msg = FakeMessage("hola")
    container = gateway_container(
        SimpleNamespace(prompt_service=prompts), message_sender=FakeSender()
    )

    await handle_message(make_update(msg), make_context(container))

    assert msg.reply_texts == [get_strings().OPEN_BUSY]
