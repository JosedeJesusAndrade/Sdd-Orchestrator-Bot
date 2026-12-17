"""Tracer: a Telegram text message drives ``HttpGateway.submit`` over ``/v1``.

The real ``handle_message`` handler is wired to an ``HttpGateway`` backed by the
real FastAPI app over ``httpx.ASGITransport`` and a fake core. The chat-pinned
token resolves the conversation identity to ``telegram:{chat_id}`` and the
Telegram copy metadata travels through the additive prompt fields
(R-TG-01 / R-TG-04 / R-TG-CLI-03). No bot, no Telegram network.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from api.app import create_app
from api.tokens import TokenStore
from frontends.telegram.turn_renderer import (
    TELEGRAM_SOURCE_LABEL,
    TelegramTurnView,
)
from gateway.auth import static_token_provider
from gateway.errors import GatewayAuthError
from gateway.http import HttpGateway
from handlers.messages import handle_message
from locales import get_strings
from services.prompt_service import SubmissionResult
from tests.api.support import fake_core, make_settings
from tests.handler_fakes import (
    CHAT_ID,
    FakeMessage,
    FakeSender,
    make_context,
    make_update,
)


class _RecordingPrompts:
    """``PromptService`` double recording the HTTP submit delegation."""

    def __init__(self, result: SubmissionResult | None = None) -> None:
        self.calls: list[tuple[object, str, object]] = []
        self._result = result or SubmissionResult(
            accepted=True, turn_id="turn_0123456789abcdef", session_id="ses_a"
        )

    async def submit(
        self,
        cid: object,
        session_name: str,
        text: str,
        view: object,
        *,
        gate: object = None,
        handler: str = "submit",
        background: bool = False,
    ) -> SubmissionResult:
        del session_name, gate, handler, background
        self.calls.append((cid, text, view))
        return self._result


def _build(tmp_path: Path, prompts: _RecordingPrompts) -> tuple[httpx.AsyncClient, Any]:
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, _client_id = store.issue(identity=f"telegram:{CHAT_ID}")
    core = fake_core(prompt_service=prompts)
    app = create_app(cast(Any, core), settings, token_store=store)
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    gateway = HttpGateway(http, static_token_provider(token))
    container = SimpleNamespace(
        gateway_for=lambda _chat_id: gateway,
        message_sender=FakeSender(),
        turn_view_for=lambda _chat_id: TelegramTurnView(),
    )
    return http, container


async def test_text_message_travels_through_http_gateway(tmp_path: Path) -> None:
    prompts = _RecordingPrompts()
    http, container = _build(tmp_path, prompts)
    msg = FakeMessage("hola mundo")
    try:
        await handle_message(make_update(msg), make_context(container))
    finally:
        await http.aclose()

    assert len(prompts.calls) == 1
    conversation_id, text, view = prompts.calls[0]
    assert str(conversation_id) == f"telegram:{CHAT_ID}"
    assert text == "hola mundo"
    assert cast(Any, view).source_label == TELEGRAM_SOURCE_LABEL


async def test_identity_is_preserved_across_submits(tmp_path: Path) -> None:
    prompts = _RecordingPrompts()
    http, container = _build(tmp_path, prompts)
    context = make_context(container)
    try:
        await handle_message(make_update(FakeMessage("uno")), context)
        await handle_message(make_update(FakeMessage("dos")), context)
    finally:
        await http.aclose()

    assert [str(call[0]) for call in prompts.calls] == [
        f"telegram:{CHAT_ID}",
        f"telegram:{CHAT_ID}",
    ]


async def test_chat_token_identity_is_pinned_and_legacy_token_keeps_api_key(
    tmp_path: Path,
) -> None:
    prompts = _RecordingPrompts()
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    legacy_token, legacy_client = store.issue(label="flet")
    chat_token, chat_client = store.issue(identity=f"telegram:{CHAT_ID}")
    core = fake_core(prompt_service=prompts)
    app = create_app(
        cast(Any, core), settings, token_store=store
    )
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    try:
        legacy = HttpGateway(http, static_token_provider(legacy_token))
        chat = HttpGateway(http, static_token_provider(chat_token))
        await legacy.submit("desde flet")
        await chat.submit("desde telegram")
        assert [str(call[0]) for call in prompts.calls] == [
            f"api:{legacy_client}",
            f"telegram:{CHAT_ID}",
        ]

        store.revoke(chat_client)
        with pytest.raises(GatewayAuthError):
            await chat.submit("revocado")
        await legacy.submit("sigue vivo")
        assert str(prompts.calls[-1][0]) == f"api:{legacy_client}"
    finally:
        await http.aclose()


async def test_busy_reason_renders_the_golden_copy(tmp_path: Path) -> None:
    prompts = _RecordingPrompts(
        SubmissionResult(accepted=False, busy=True, reason="session_busy")
    )
    msg = FakeMessage("hola")
    http, container = _build(tmp_path, prompts)
    try:
        await handle_message(make_update(msg), make_context(container))
    finally:
        await http.aclose()

    assert msg.reply_texts == [get_strings().OPEN_BUSY]
