"""The frontends mint the opaque key at their boundary, not the core."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from frontends.telegram.keys import telegram_key
from handlers.messages import handle_message
from services.prompt_service import SubmissionResult
from tests.handler_fakes import (
    CHAT_ID,
    FakeMessage,
    FakeSender,
    gateway_container,
    make_context,
    make_update,
)


class _RecordingPromptService:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, str]] = []

    async def submit_active(
        self,
        conversation_id: Any,
        prompt_text: str,
        view: Any,
        *,
        gate: Any = None,
        handler: str = "submit_active",
        background: bool = False,
    ) -> Any:
        self.calls.append((conversation_id, prompt_text))
        return SubmissionResult(accepted=True)


async def test_telegram_text_handler_mints_the_namespaced_key() -> None:
    service = _RecordingPromptService()
    container = gateway_container(
        SimpleNamespace(prompt_service=service), message_sender=FakeSender()
    )

    await handle_message(make_update(FakeMessage("hola")), make_context(container))

    assert service.calls == [(telegram_key(CHAT_ID), "hola")]
