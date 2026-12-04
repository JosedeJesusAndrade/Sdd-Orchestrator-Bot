"""Idempotent retry by ``client_msg_id`` (task 9.6 / R-TURN-04).

A retried ``POST /v1/prompts`` carrying the same ``client_msg_id`` returns the
SAME turn id and does NOT start a second turn. Uses the real ``PromptService``,
the real idempotency store and the real router; only the backend is fake and
blocked so the retry provably happens while the first turn is still running.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx

from api.app import create_app
from api.idempotency import IdempotencyStore
from api.keys import mint_conversation_key
from api.sse import EventBroker
from api.tokens import TokenStore
from services.ai_backend import AIBackendResult
from services.conversation import ConversationKey
from services.prompt_service import PromptService
from services.session_store import SessionInfo
from tests.api.support import auth, fake_core, make_settings

_SESSION = SessionInfo(
    name="chat-1",
    real_id="ses_1",
    title="Idempotent demo",
    created="2026-05-19T00:00:00+00:00",
    last_used=None,
    prompt_count=0,
    is_active=True,
)


async def _spin_until(predicate: Callable[[], bool], *, attempts: int = 5000) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was never met")


class FakeStore:
    async def get_model(self, conversation_id: ConversationKey) -> str:
        return "model-x"

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo:
        return _SESSION

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        return _SESSION if name == _SESSION.name else None

    async def get_chat_setting(
        self, conversation_id: ConversationKey, key: str, default: Any = None
    ) -> Any:
        return default

    async def increment_prompt_count(self, conversation_id: ConversationKey) -> int:
        return 0

    async def increment_prompt_count_for(
        self, conversation_id: ConversationKey, name: str
    ) -> int:
        return 0

    async def update_session_id(
        self, conversation_id: ConversationKey, real_id: str
    ) -> None:
        return None

    async def update_session_id_for(
        self, conversation_id: ConversationKey, name: str, real_id: str
    ) -> bool:
        return True


class BlockingBackend:
    supports_live_progress = False

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
    ) -> AIBackendResult:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return AIBackendResult(stdout="done", session_id="ses_1")

    def cancel(self) -> None:
        return None


class FakeFactory:
    def __init__(self, backend: BlockingBackend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> BlockingBackend:
        return self._backend


def _build(
    tmp_path: Path,
) -> tuple[Any, PromptService, BlockingBackend, IdempotencyStore, str, ConversationKey]:
    backend = BlockingBackend()
    session_store = FakeStore()
    service = PromptService(
        session_store=session_store,
        provider_factory=cast(Any, FakeFactory(backend)),
    )
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, client_id = store.issue()
    cid = mint_conversation_key(client_id)
    idempotency = IdempotencyStore(window=600.0)
    app = create_app(
        cast(Any, fake_core(prompt_service=service, session_store=session_store)),
        settings,
        broker=EventBroker(),
        token_store=store,
        idempotency=idempotency,
    )
    return app, service, backend, idempotency, token, cid


async def test_same_client_msg_id_returns_same_turn_without_second_prompt(
    tmp_path: Path,
) -> None:
    app, service, backend, idempotency, token, cid = _build(tmp_path)
    transport = httpx.ASGITransport(app=app)
    payload = {"text": "hello", "client_msg_id": "msg-1"}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/prompts", json=payload, headers=auth(token))
        assert first.status_code == 202
        assert backend.started.is_set() is False  # scheduled, not awaited

        await _spin_until(lambda: backend.started.is_set())

        second = await client.post("/v1/prompts", json=payload, headers=auth(token))

        assert second.status_code == 202
        assert second.json()["turn_id"] == first.json()["turn_id"]
        assert second.json()["status"] == first.json()["status"]
        # No second execution and exactly one remembered prompt.
        assert backend.calls == 1
        assert len(idempotency) == 1
        assert service.is_local_running(cid, "chat-1") is True

        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))


async def test_retry_after_completion_still_returns_the_same_turn(tmp_path: Path) -> None:
    app, service, backend, _idempotency, token, cid = _build(tmp_path)
    transport = httpx.ASGITransport(app=app)
    payload = {"text": "hello", "client_msg_id": "msg-2"}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/prompts", json=payload, headers=auth(token))
        assert first.status_code == 202
        await _spin_until(lambda: backend.started.is_set())

        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))

        retry = await client.post("/v1/prompts", json=payload, headers=auth(token))

        assert retry.status_code == 202
        assert retry.json()["turn_id"] == first.json()["turn_id"]
        assert backend.calls == 1  # the completed turn is not re-run
