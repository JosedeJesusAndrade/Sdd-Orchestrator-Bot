"""Telegram ↔ API isolation on one loop (task 7.6 / R-RES-01).

A slow, cooperative "Telegram-like" handler must not block an API request: both
are asyncio tasks on the SAME loop, so the API answers while the handler is
still busy. This is the default-mode analogue of the in-process server tests,
using ``httpx.ASGITransport`` (no port is bound).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx

from api.app import create_app
from api.tokens import TokenStore
from services.conversation import ConversationKey
from services.status_service import StatusSnapshot
from tests.api.support import auth, fake_core, make_settings


class FakeStatusService:
    async def snapshot(self, cid: ConversationKey) -> StatusSnapshot:
        await asyncio.sleep(0)
        return StatusSnapshot(
            session_name="chat-1",
            session_real_id="ses_a",
            model="deepseek/deepseek-flash",
            branch="main",
            workdir="C:/work",
            provider="opencode",
            session_count=4,
            created=datetime(2026, 5, 19, tzinfo=UTC),
            last_used=None,
            prompt_count=7,
            uptime_seconds=120,
        )


async def test_api_responds_while_telegram_handler_is_busy(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, _client_id = store.issue()
    app = create_app(
        cast(Any, fake_core(status_service=FakeStatusService())), settings, token_store=store
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        handler_started = asyncio.Event()
        release_handler = asyncio.Event()

        async def slow_telegram_handler() -> None:
            handler_started.set()
            await release_handler.wait()

        handler = asyncio.create_task(slow_telegram_handler())
        await handler_started.wait()

        response = await asyncio.wait_for(
            client.get("/v1/status", headers=auth(token)),
            timeout=1.0,
        )

        # The API answered while the PTB-like handler was still in progress.
        assert response.status_code == 200
        assert response.json()["session_name"] == "chat-1"
        assert handler.done() is False

        release_handler.set()
        await handler


async def test_concurrent_api_requests_do_not_serialize_on_the_handler(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, _client_id = store.issue()
    app = create_app(
        cast(Any, fake_core(status_service=FakeStatusService())), settings, token_store=store
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        release = asyncio.Event()

        async def busy() -> None:
            await release.wait()

        busy_task = asyncio.create_task(busy())

        responses = await asyncio.gather(
            *(client.get("/v1/status", headers=auth(token)) for _ in range(5))
        )

        assert [response.status_code for response in responses] == [200] * 5
        assert busy_task.done() is False

        release.set()
        await busy_task
