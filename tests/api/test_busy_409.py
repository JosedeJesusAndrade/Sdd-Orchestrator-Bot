"""Genuinely busy -> ``409`` without queueing (task 9.6 / R-TURN-03).

The real ``PromptService.submit`` is exercised through the HTTP router: a first
turn is held open by a blocked backend, so a second prompt hits the busy-guard
AFTER reconcile and is rejected with ``409`` — it is never enqueued and never
starts a second execution. Complementary to the Phase 5 fake-service test.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx

from api.app import create_app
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
    title="Busy demo",
    created="2026-05-19T00:00:00+00:00",
    last_used=None,
    prompt_count=0,
    is_active=True,
)
_SESSION_2 = SessionInfo(
    name="chat-2",
    real_id="ses_2",
    title="Other demo",
    created="2026-05-19T00:00:00+00:00",
    last_used=None,
    prompt_count=0,
    is_active=False,
)
_SESSIONS = {"chat-1": _SESSION, "chat-2": _SESSION_2}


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
        return _SESSIONS.get(name)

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
    """Holds the first turn open until the test releases it."""

    supports_live_progress = False

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.cancelled = False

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
        self.cancelled = True


class FakeFactory:
    def __init__(self, backend: BlockingBackend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> BlockingBackend:
        return self._backend


def _build(
    tmp_path: Path,
) -> tuple[Any, PromptService, BlockingBackend, str, ConversationKey]:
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
    app = create_app(
        cast(Any, fake_core(prompt_service=service, session_store=session_store)),
        settings,
        broker=EventBroker(),
        token_store=store,
    )
    return app, service, backend, token, cid


async def test_genuine_busy_returns_409_without_enqueuing(tmp_path: Path) -> None:
    app, service, backend, token, cid = _build(tmp_path)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/v1/prompts", json={"text": "first"}, headers=auth(token)
        )
        assert first.status_code == 202

        await _spin_until(lambda: backend.started.is_set())
        assert service.is_local_running(cid, "chat-1") is True

        second = await client.post(
            "/v1/prompts", json={"text": "second"}, headers=auth(token)
        )
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "busy"
        # The rejected prompt was NOT enqueued: only the first turn ever ran.
        assert backend.calls == 1

        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))


async def test_busy_with_new_client_msg_id_is_409_and_creates_no_turn(
    tmp_path: Path,
) -> None:
    app, service, backend, token, cid = _build(tmp_path)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/v1/prompts",
            json={"text": "first", "client_msg_id": "m-1"},
            headers=auth(token),
        )
        assert first.status_code == 202
        first_turn = first.json()["turn_id"]

        await _spin_until(lambda: backend.started.is_set())

        second = await client.post(
            "/v1/prompts",
            json={"text": "second", "client_msg_id": "m-2"},
            headers=auth(token),
        )
        assert second.status_code == 409
        assert "turn_id" not in second.json()
        # Still only one turn: no extra execution, no second idempotency record.
        assert backend.calls == 1
        assert first_turn.startswith("t-")

        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))

async def test_second_prompt_same_session_returns_409(tmp_path: Path) -> None:
    app, service, backend, token, cid = _build(tmp_path)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/v1/prompts", json={"text": "first", "session": "chat-1"}, headers=auth(token)
        )
        assert first.status_code == 202
        assert first.json()["session"] == "chat-1"

        await _spin_until(lambda: backend.started.is_set())

        second = await client.post(
            "/v1/prompts", json={"text": "second", "session": "chat-1"}, headers=auth(token)
        )
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "busy"
        assert backend.calls == 1

        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))


async def test_second_prompt_different_session_returns_409(tmp_path: Path) -> None:
    app, service, backend, token, cid = _build(tmp_path)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/v1/prompts", json={"text": "first", "session": "chat-1"}, headers=auth(token)
        )
        assert first.status_code == 202

        await _spin_until(lambda: backend.started.is_set())

        # P1 is serial: a prompt in ANOTHER session is rejected while chat-1 runs.
        second = await client.post(
            "/v1/prompts", json={"text": "second", "session": "chat-2"}, headers=auth(token)
        )
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "busy"
        assert backend.calls == 1

        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))
