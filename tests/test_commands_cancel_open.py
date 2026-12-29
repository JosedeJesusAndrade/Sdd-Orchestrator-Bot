"""Handler-level tests for ``/cancel`` and ``/open`` (W1, W2 / R-PIPE-02).

These drive the REAL Telegram handlers with container fakes only — no PTB
network, no Flet/bot startup. They pin the two pipeline behaviors the verify
report flagged as untested:

* ``/cancel`` resolves the ACTIVE session from the store and calls
  ``cancel(cid, name)`` WITHOUT going through ``submit``.
* ``/open`` routes through ``submit_active`` and maps the result through the
  busy-copy registry.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from frontends.telegram.chat_view import TelegramChatView
from frontends.telegram.keys import telegram_key
from handlers.commands import cancel_command, new_command, open_command
from locales import get_strings
from services.prompt_service import SubmissionResult
from services.session_store import SessionInfo
from tests.handler_fakes import (
    CHAT_ID,
    FakeMessage,
    FakeSender,
    gateway_container,
    make_context,
    make_update,
)


def _session(name: str = "chat-2", real_id: str | None = "ses_2") -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="2026-05-19T00:00:00",
        last_used=None,
        prompt_count=0,
    )


class _Store:
    """SessionStore double recording the active-session lookup."""

    def __init__(self, active: SessionInfo | None) -> None:
        self._active = active
        self.calls: list[Any] = []

    async def get_active_session(self, conversation_id: Any) -> SessionInfo | None:
        self.calls.append(conversation_id)
        return self._active


class _CancelPromptService:
    """PromptService double: answers ``is_running``/``cancel`` and forbids submit."""

    def __init__(self, *, running: bool, cancelled: bool) -> None:
        self._running = running
        self._cancelled = cancelled
        self.is_running_calls: list[tuple[Any, str]] = []
        self.cancel_calls: list[tuple[Any, str]] = []

    def is_running(self, conversation_id: Any, session_name: str) -> bool:
        self.is_running_calls.append((conversation_id, session_name))
        return self._running

    def cancel(self, conversation_id: Any, session_name: str) -> bool:
        self.cancel_calls.append((conversation_id, session_name))
        return self._cancelled

    async def submit_active(self, *args: Any, **kwargs: Any) -> SubmissionResult:
        raise AssertionError("/cancel must NOT go through submit / submit_active")


class _OpenPromptService:
    """PromptService double recording the ``submit_active`` call."""

    def __init__(self, result: SubmissionResult) -> None:
        self._result = result
        self.calls: list[tuple[Any, str, Any]] = []

    async def submit_active(
        self, conversation_id: Any, prompt_text: str, view: Any
    ) -> SubmissionResult:
        self.calls.append((conversation_id, prompt_text, view))
        return self._result


def _container(**services: Any) -> SimpleNamespace:
    sender = services.pop("message_sender", None)
    return gateway_container(SimpleNamespace(**services), message_sender=sender)


async def test_cancel_resolves_active_session_and_cancels_without_submit() -> None:
    store = _Store(_session())
    prompt = _CancelPromptService(running=True, cancelled=True)
    context = make_context(_container(session_store=store, prompt_service=prompt))
    message = FakeMessage()

    await cancel_command(make_update(message), context)

    key = telegram_key(CHAT_ID)
    assert store.calls == [key]
    assert prompt.is_running_calls == [(key, "chat-2")]
    assert prompt.cancel_calls == [(key, "chat-2")]
    assert message.reply_texts == [get_strings().CANCEL_DONE]


async def test_cancel_when_not_running_reports_no_prompt() -> None:
    store = _Store(_session())
    prompt = _CancelPromptService(running=False, cancelled=False)
    context = make_context(_container(session_store=store, prompt_service=prompt))
    message = FakeMessage()

    await cancel_command(make_update(message), context)

    key = telegram_key(CHAT_ID)
    assert prompt.cancel_calls == []
    assert prompt.is_running_calls == [(key, "chat-2")]
    assert message.reply_texts == [get_strings().CANCEL_NO_PROMPT]


async def test_open_goes_through_submit_active_and_maps_busy_copy() -> None:
    prompt = _OpenPromptService(SubmissionResult(accepted=False, busy=True, reason="session_busy"))
    sender = FakeSender()
    context = make_context(
        _container(prompt_service=prompt, message_sender=sender),
        args=["hola", "mundo"],
    )
    message = FakeMessage()

    await open_command(make_update(message), context)

    key = telegram_key(CHAT_ID)
    assert len(prompt.calls) == 1
    cid, prompt_text, view = prompt.calls[0]
    assert cid == key
    assert prompt_text == "hola mundo"
    assert isinstance(view, TelegramChatView)
    # The registry maps ``session_busy`` to the golden busy copy (R-PIPE-03).
    assert message.reply_texts == [get_strings().OPEN_BUSY]


async def test_open_uses_the_container_turn_view_factory() -> None:
    view_sentinel = object()
    submitted: list[tuple[str, Any]] = []

    class _Gateway:
        async def submit(self, text: str, *, view: Any = None) -> Any:
            submitted.append((text, view))
            return SimpleNamespace(turn_id="t_1", status="running", session="default")

    container = SimpleNamespace(
        gateway_for=lambda _chat_id: _Gateway(),
        message_sender=FakeSender(),
        turn_view_for=lambda _chat_id: view_sentinel,
    )
    message = FakeMessage()
    context = make_context(container, args=["hola", "mundo"])

    await open_command(make_update(message), context)

    assert submitted == [("hola mundo", view_sentinel)]


async def test_new_command_replies_plain_with_punctuation_intact() -> None:
    """``/new`` punctuation (!, .) must deliver without MarkdownV2 parsing."""

    class _Extras:
        async def reset_active_session(self) -> str:
            return "Investigar!"

    container = SimpleNamespace(
        gateway_for=lambda _chat_id: _Extras(),
        message_sender=FakeSender(),
        turn_view_for=lambda _chat_id: None,
    )
    message = FakeMessage()
    context = make_context(container)

    await new_command(make_update(message), context)

    assert message.replies == [
        (
            "\U0001f504 Sesión 'Investigar!' reiniciada. El próximo mensaje comenzará desde cero.",
            {},
        )
    ]
