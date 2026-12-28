"""bot.py HTTP-client lifecycle: readiness wait, runtime wiring and /update."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

import bot
from frontends.telegram.token_store import ChatTokenCredentials, ChatTokenStore
from frontends.telegram.turn_renderer import TelegramTurnView
from gateway.errors import GatewayAuthError
from gateway.http import HttpGateway


class _Response:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class _FakeClient:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.paths: list[str] = []

    async def get(self, path: str) -> _Response:
        self.paths.append(path)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return cast(_Response, outcome)


class _FakeClock:
    def __init__(self) -> None:
        self.sleeps: list[float] = []

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)


class _FakePort:
    async def get_me(self) -> dict[str, Any]:
        return {"username": "bot"}


class _FakeBot:
    async def get_me(self) -> dict[str, Any]:
        return {"username": "bot"}


class _FakeSender:
    async def send_plain(self, chat_id: int, text: str) -> Any:
        del chat_id, text
        return SimpleNamespace(message_id=1)

    async def send_formatted(self, chat_id: int, text: str) -> list[Any]:
        del chat_id, text
        return [SimpleNamespace(message_id=1)]

    async def edit_message(self, chat_id: int, message_id: int, text: str) -> Any:
        del chat_id, text
        return SimpleNamespace(message_id=message_id)


def _creds(chat_id: int, token: str = "secret-token") -> ChatTokenCredentials:
    return ChatTokenCredentials(
        token=token,
        client_id=f"client-{chat_id}",
        identity=f"telegram:{chat_id}",
    )


async def test_wait_for_api_returns_on_first_healthy_response() -> None:
    client = _FakeClient([_Response(200)])
    clock = _FakeClock()

    await bot.wait_for_api(
        cast(httpx.AsyncClient, client),
        sleep=clock.sleep,
        rand=lambda: 0.0,
    )

    assert client.paths == ["/v1/health"]
    assert clock.sleeps == []


async def test_wait_for_api_retries_with_backoff_until_api_recovers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _FakeClient([RuntimeError("connection refused"), _Response(503), _Response(200)])
    clock = _FakeClock()

    with caplog.at_level(logging.INFO, logger="opencode_bot.bot"):
        await bot.wait_for_api(
            cast(httpx.AsyncClient, client),
            max_attempts=5,
            base_delay=1.0,
            max_delay=2.0,
            sleep=clock.sleep,
            rand=lambda: 0.0,
        )

    assert client.paths == ["/v1/health", "/v1/health", "/v1/health"]
    assert clock.sleeps == [1.0, 2.0]
    events = [getattr(record, "event", "") for record in caplog.records]
    assert events.count("api_unavailable") == 2
    assert "api_ready" in events


async def test_wait_for_api_fails_fast_after_bounded_attempts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _FakeClient([RuntimeError("down"), _Response(503), _Response(503)])
    clock = _FakeClock()

    with (
        caplog.at_level(logging.CRITICAL, logger="opencode_bot.bot"),
        pytest.raises(bot.ApiUnavailableError),
    ):
        await bot.wait_for_api(
            cast(httpx.AsyncClient, client),
            max_attempts=3,
            base_delay=1.0,
            max_delay=2.0,
            sleep=clock.sleep,
            rand=lambda: 0.0,
        )

    assert len(client.paths) == 3
    assert clock.sleeps == [1.0, 2.0]
    events = [getattr(record, "event", "") for record in caplog.records]
    assert "api_startup_failed" in events


def test_request_restart_only_signals_exit_code_42_and_stop_event() -> None:
    stop_event = asyncio.Event()
    bot_data: dict[str, Any] = {"exit_code": [0], "stop_event": stop_event}

    bot.request_restart(bot_data)

    assert bot_data["exit_code"][0] == 42
    assert stop_event.is_set() is True


async def test_build_bot_runtime_wires_http_gateways_and_chat_pipelines(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    token = "chat-111-token"
    token_store = ChatTokenStore(tmp_path / "telegram_tokens.json")
    token_store.save({111: _creds(111, token=token)})

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    ) as client:
        with caplog.at_level(logging.WARNING, logger="opencode_bot.bot"):
            container, pipelines = bot.build_bot_runtime(
                client=client,
                app=cast(Any, SimpleNamespace(bot=_FakeBot())),
                message_sender=cast(Any, _FakeSender()),
                bot_port=cast(Any, _FakePort()),
                token_store=token_store,
                request_restart=lambda: None,
                allowed_chat_ids=[111, 222],
                start_time=123.0,
            )

        assert list(pipelines) == [111]
        gateway = container.gateway_for(111)
        assert isinstance(gateway, HttpGateway)
        assert container.gateway_for(111) is gateway
        assert isinstance(container.gateway_for(222), HttpGateway)
        assert container.start_time == 123.0
        assert container.allowed_chat_ids == [111, 222]
        assert container.pump_for is not None
        assert container.pump_for(111) is pipelines[111].pump
        assert container.renderer_for is not None
        assert container.renderer_for(111) is pipelines[111].renderer
        assert container.permission_consumer_for is not None
        assert container.permission_consumer_for(111) is pipelines[111].permissions
        assert container.turn_view_for is not None
        assert isinstance(container.turn_view_for(111), TelegramTurnView)
        assert container.token_provider_for is not None
        assert container.token_provider_for(111)() == token
        with pytest.raises(GatewayAuthError):
            container.token_provider_for(222)()

    events = [getattr(record, "event", "") for record in caplog.records]
    assert "telegram_token_missing" in events


async def test_build_bot_runtime_without_tokens_logs_hint_and_skips_pipelines(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    token_store = ChatTokenStore(tmp_path / "missing_tokens.json")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
        base_url="http://test",
    ) as client:
        with caplog.at_level(logging.WARNING, logger="opencode_bot.bot"):
            container, pipelines = bot.build_bot_runtime(
                client=client,
                app=cast(Any, SimpleNamespace(bot=_FakeBot())),
                message_sender=cast(Any, _FakeSender()),
                bot_port=cast(Any, _FakePort()),
                token_store=token_store,
                request_restart=lambda: None,
                allowed_chat_ids=[222],
                start_time=42.0,
            )

    assert pipelines == {}
    assert container.start_time == 42.0
    assert container.token_provider_for is not None
    with pytest.raises(GatewayAuthError):
        container.token_provider_for(222)()
    missing = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "telegram_token_missing"
    ]
    assert len(missing) == 1
    assert "provision_chat_token.py issue" in missing[0].getMessage()
