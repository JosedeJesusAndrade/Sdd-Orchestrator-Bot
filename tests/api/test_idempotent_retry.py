"""Idempotent retry by ``client_msg_id`` (task 9.6 / R-TURN-04).

A retried ``POST /v1/prompts`` carrying the same ``client_msg_id`` returns the
SAME turn id and does NOT start a second turn. Uses the real ``PromptService``,
the real idempotency store and the real router; only the backend is fake and
blocked so the retry provably happens while the first turn is still running.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from api.app import create_app
from api.idempotency import (
    IdempotencyStore,
    PersistentIdempotencyStore,
)
from api.keys import mint_conversation_key
from api.sse import EventBroker
from api.state_db import SqliteStateStore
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


def _build_persistent(
    tmp_path: Path,
    *,
    token: str | None = None,
    cid: ConversationKey | None = None,
    state_db_path: str | None = None,
) -> tuple[Any, PromptService, BlockingBackend, TokenStore, str, ConversationKey]:
    backend = BlockingBackend()
    session_store = FakeStore()
    service = PromptService(
        session_store=session_store,
        provider_factory=cast(Any, FakeFactory(backend)),
    )
    settings = make_settings(tmp_path)
    if state_db_path is not None:
        settings = replace(settings, state_db_path=state_db_path)
    store = TokenStore(settings.tokens_path)
    if token is None:
        token, client_id = store.issue()
        cid = mint_conversation_key(client_id)
    assert cid is not None
    app = create_app(
        cast(Any, fake_core(prompt_service=service, session_store=session_store)),
        settings,
        broker=EventBroker(),
        token_store=store,
    )
    return app, service, backend, store, token, cid


async def _close_app(app: Any) -> None:
    state = getattr(app.state, "state_store", None)
    if state is not None:
        await state.aclose()


async def _wait_status(
    idempotency: Any, cid: ConversationKey, client_msg_id: str, status: str
) -> None:
    for _ in range(200):
        entry = await idempotency.aget(cid, client_msg_id)
        if entry is not None and entry.status == status:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"idempotency status never reached {status!r}")


async def test_concurrent_same_client_msg_id_submits_once(tmp_path: Path) -> None:
    app, service, backend, _store, token, cid = _build_persistent(tmp_path)
    transport = httpx.ASGITransport(app=app)
    payload = {"text": "hello", "client_msg_id": "msg-concurrent"}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first, second = await asyncio.gather(
            client.post("/v1/prompts", json=payload, headers=auth(token)),
            client.post("/v1/prompts", json=payload, headers=auth(token)),
        )
        assert first.status_code == 202
        assert second.status_code == 202
        assert first.json()["turn_id"] == second.json()["turn_id"]
        await _spin_until(lambda: backend.started.is_set())
        assert backend.calls == 1

        conn = sqlite3.connect(tmp_path / "api_state.db")
        try:
            count = conn.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0]
        finally:
            conn.close()
        assert count == 1

        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))
    await _close_app(app)


async def test_persistent_retry_after_completion_returns_completed_status(
    tmp_path: Path,
) -> None:
    app, service, backend, _store, token, cid = _build_persistent(tmp_path)
    transport = httpx.ASGITransport(app=app)
    payload = {"text": "hello", "client_msg_id": "msg-done"}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/v1/prompts", json=payload, headers=auth(token))
        assert first.status_code == 202
        await _spin_until(lambda: backend.started.is_set())
        backend.release.set()
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))
        await _wait_status(app.state.idempotency, cid, "msg-done", "completed")

        retry = await client.post("/v1/prompts", json=payload, headers=auth(token))
        assert retry.status_code == 202
        assert retry.json()["turn_id"] == first.json()["turn_id"]
        assert retry.json()["status"] == "completed"
        assert backend.calls == 1
    await _close_app(app)


async def test_retry_after_restart_returns_same_turn_without_submit(
    tmp_path: Path,
) -> None:
    app1, service1, backend1, _store1, token, cid = _build_persistent(tmp_path)
    transport1 = httpx.ASGITransport(app=app1)
    payload = {"text": "hello", "client_msg_id": "msg-restart"}

    async with httpx.AsyncClient(transport=transport1, base_url="http://test") as client:
        first = await client.post("/v1/prompts", json=payload, headers=auth(token))
        assert first.status_code == 202
        await _spin_until(lambda: backend1.started.is_set())
        backend1.release.set()
        await _spin_until(lambda: not service1.is_local_running(cid, "chat-1"))
        await _wait_status(app1.state.idempotency, cid, "msg-restart", "completed")
    await _close_app(app1)

    app2, service2, backend2, _store2, _token2, cid2 = _build_persistent(
        tmp_path, token=token, cid=cid
    )
    assert cid2 == cid
    transport2 = httpx.ASGITransport(app=app2)
    async with httpx.AsyncClient(transport=transport2, base_url="http://test") as client:
        retry = await client.post("/v1/prompts", json=payload, headers=auth(token))
        assert retry.status_code == 202
        assert retry.json()["turn_id"] == first.json()["turn_id"]
        assert retry.json()["status"] == "completed"
        assert backend2.calls == 0
        assert service2.is_local_running(cid, "chat-1") is False
    await _close_app(app2)


async def test_orphan_running_becomes_error_at_app_startup(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token, client_id = token_store.issue()
    cid = mint_conversation_key(client_id)
    prep_state = SqliteStateStore(settings.state_db_path)
    prep_store = PersistentIdempotencyStore(
        prep_state, window=settings.idempotency_window
    )
    reserved = await prep_store.areserve(cid, "msg-orphan", "turn_orphan")
    assert reserved.created is True
    await prep_state.aclose()

    backend = BlockingBackend()
    session_store = FakeStore()
    service = PromptService(
        session_store=session_store,
        provider_factory=cast(Any, FakeFactory(backend)),
    )
    app = create_app(
        cast(Any, fake_core(prompt_service=service, session_store=session_store)),
        settings,
        broker=EventBroker(),
        token_store=token_store,
    )
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        retry = await client.post(
            "/v1/prompts",
            json={"text": "hello", "client_msg_id": "msg-orphan"},
            headers=auth(token),
        )
        assert retry.status_code == 202
        assert retry.json()["turn_id"] == "turn_orphan"
        assert retry.json()["status"] == "error"
        assert backend.calls == 0


async def test_fail_open_persistent_idempotency_returns_202_without_5xx(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad_dir = tmp_path / "bad_state"
    bad_dir.mkdir()
    app, service, backend, _store, token, cid = _build_persistent(
        tmp_path, state_db_path=str(bad_dir)
    )
    transport = httpx.ASGITransport(app=app)
    payload = {"text": "hello", "client_msg_id": "msg-fail-open"}

    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            first = await client.post(
                "/v1/prompts", json=payload, headers=auth(token)
            )
            assert first.status_code == 202
            await _spin_until(lambda: backend.started.is_set())
            second = await client.post(
                "/v1/prompts", json=payload, headers=auth(token)
            )
            assert second.status_code == 202
            assert second.json()["turn_id"] == first.json()["turn_id"]
            assert backend.calls == 1
            backend.release.set()
            await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))

    events = [getattr(record, "event", None) for record in caplog.records]
    assert "idempotency_db_failed" in events
    await _close_app(app)
