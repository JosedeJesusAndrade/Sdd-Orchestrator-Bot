"""P1b: process-wide GLOBAL concurrency guard (R-LIMIT-01..06).

The guard's active set is the union ``_running ∪ _server_busy(true) ∪ _reserved``
across ALL sessions and clients. These tests pin the global semantics, the
optional per-client sub-cap (decorator), atomic reservation and the stale
``_server_busy`` cleanup. A final pair drives the real Telegram handler to prove
Telegram turns occupy and are limited by the same global slot.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast

from handlers.messages import handle_message
from locales import es
from services.ai_backend import AIBackendResult
from services.chat_view import ConversationKey, CoreStrings
from services.conversation import make_conversation_key
from services.prompt_service import PromptService, ReconcileResult
from services.session_store import SessionInfo
from tests.conversation_keys import conv
from tests.handler_fakes import CHAT_ID, FakeMessage, FakeSender, make_context, make_update

_TELEGRAM_KEY = make_conversation_key("telegram", str(CHAT_ID))
_STRINGS = CoreStrings(
    processing="processing",
    processing_elapsed="processing ({elapsed}s)",
    cancelled="cancelled",
    completed="completed",
    completed_no_output="no output",
    error="error: {error}",
    error_code="error code {code}",
    error_code_no_output="error code {code} no output",
    delivery_failed="delivery failed",
    permission_not_accepted="not accepted",
    permission_not_accepted_notice="notice",
    new_session="new {name}\n",
)


def _session(name: str, real_id: str | None = None) -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="",
        last_used=None,
        prompt_count=0,
    )


class _Store:
    def __init__(self, real_id: str | None = None) -> None:
        self._real_id = real_id

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo | None:
        return _session("default", self._real_id)

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        return _session(name, self._real_id)

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return "test/model"

    async def get_chat_setting(
        self, conversation_id: ConversationKey, key: str, default: Any = None
    ) -> Any:
        return default

    async def increment_prompt_count_for(
        self, conversation_id: ConversationKey, name: str
    ) -> int:
        return 1

    async def update_session_id_for(
        self, conversation_id: ConversationKey, name: str, real_id: str
    ) -> bool:
        return False


class _IdleClient:
    async def get_session_status(
        self, session_id: str, *, directory: Any = None
    ) -> str | None:
        return "idle"

    async def abort(self, session_id: str, *, directory: Any = None) -> bool:
        return True


class _BlockingBackend:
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
        return AIBackendResult(stdout="ok", returncode=0)

    def cancel(self) -> None:
        return None


class _Factory:
    def __init__(self, backend: Any) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> Any:
        return self._backend


class _View:
    source_label = "test"
    strings = _STRINGS

    async def send(self, text: str) -> bool:
        return True

    async def start_progress(self) -> Any:
        class _Handle:
            async def update(self, text: str) -> None:
                return None

            async def finish(self, text: str) -> None:
                return None

            async def error(self, text: str) -> None:
                return None

        return _Handle()


def _service(
    *,
    limit: int = 3,
    per_client_max_turns: int | None = None,
    backend: Any | None = None,
    store: Any | None = None,
    server_client: Any | None = None,
) -> PromptService:
    return PromptService(
        session_store=cast(Any, store or _Store()),
        provider_factory=cast(Any, _Factory(backend or object())),
        server_client=server_client,
        max_concurrent_turns=limit,
        parallel_enabled=True,
        per_client_max_turns=per_client_max_turns,
    )


async def _spin_until(predicate: Callable[[], bool], *, attempts: int = 2000) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was never met")


async def _finish_turns(service: PromptService, backend: _BlockingBackend) -> None:
    backend.release.set()
    await _spin_until(lambda: service.total_active_turns() == 0)


# ── Same session / global ceiling ─────────────────────────────────────


async def test_same_session_is_session_busy() -> None:
    backend = _BlockingBackend()
    service = _service(limit=2, backend=backend)
    first = await service.submit(conv(1), "chat-1", "a", cast(Any, _View()), background=True)
    assert first.accepted is True
    await _spin_until(backend.started.is_set)

    second = await service.submit(conv(1), "chat-1", "b", cast(Any, _View()), background=True)

    assert second.accepted is False
    assert second.reason == "session_busy"
    await _finish_turns(service, backend)


async def test_distinct_clients_share_the_global_ceiling() -> None:
    backend = _BlockingBackend()
    service = _service(limit=3, backend=backend)
    for conversation_id, name in (
        (conv("a"), "chat-1"),
        (conv("b"), "chat-2"),
        (conv("c"), "chat-3"),
    ):
        accepted = await service.submit(
            conversation_id, name, "p", cast(Any, _View()), background=True
        )
        assert accepted.accepted is True
    assert service.total_active_turns() == 3
    await _spin_until(lambda: backend.calls == 3)

    # A fourth DISTINCT session exceeds the shared ceiling.
    rejected = await service.submit(conv("d"), "chat-4", "p", cast(Any, _View()), background=True)
    assert rejected.accepted is False
    assert rejected.reason == "concurrency_limit"
    await _finish_turns(service, backend)


# ── Stale cleanup ─────────────────────────────────────────────────────


async def test_stale_server_busy_false_does_not_count_or_block() -> None:
    backend = _BlockingBackend()
    service = _service(
        limit=1,
        backend=backend,
        store=_Store("ses_1"),
        server_client=_IdleClient(),
    )
    stale = conv(1)

    # A stale idle server status does not count or block a new turn.
    result = await service.reconcile(stale, "default")
    assert result.busy is False
    assert service.is_running(stale, "default") is False
    assert service.total_active_turns() == 0

    accepted = await service.submit(conv(2), "chat-2", "a", cast(Any, _View()), background=True)
    assert accepted.accepted is True
    await _spin_until(backend.started.is_set)
    assert service.total_active_turns() == 1

    # A live turn does count and fills the single global slot.
    rejected = await service.submit(conv(2), "chat-3", "b", cast(Any, _View()), background=True)
    assert rejected.accepted is False
    assert rejected.reason == "concurrency_limit"
    await _finish_turns(service, backend)


# ── Optional per-client sub-cap (decorator) ───────────────────────────


async def test_sub_cap_off_only_the_global_limit_applies() -> None:
    backend = _BlockingBackend()
    service = _service(limit=5, per_client_max_turns=None, backend=backend)
    for index in range(1, 5):
        accepted = await service.submit(
            conv("a"), f"c{index}", "p", cast(Any, _View()), background=True
        )
        assert accepted.accepted is True
    assert service.active_turns(conv("a")) == 4

    # Same client, a fifth session: admitted (global still has one slot).
    fifth = await service.submit(conv("a"), "c5", "p", cast(Any, _View()), background=True)
    assert fifth.accepted is True
    await _spin_until(lambda: backend.calls == 5)
    await _finish_turns(service, backend)


async def test_sub_cap_on_limits_a_single_client() -> None:
    backend = _BlockingBackend()
    service = _service(limit=5, per_client_max_turns=2, backend=backend)
    for index in ("c1", "c2"):
        accepted = await service.submit(
            conv("a"), index, "p", cast(Any, _View()), background=True
        )
        assert accepted.accepted is True

    # Client A hit its sub-cap even though the global ceiling has room.
    rejected = await service.submit(conv("a"), "c3", "p", cast(Any, _View()), background=True)
    assert rejected.accepted is False
    assert rejected.reason == "concurrency_limit"

    # Another client still uses the remainder of the global budget.
    other = await service.submit(conv("b"), "c1", "p", cast(Any, _View()), background=True)
    assert other.accepted is True
    await _spin_until(lambda: backend.calls == 3)
    await _finish_turns(service, backend)


# ── Atomic guard + reservation ────────────────────────────────────────


async def test_two_concurrent_submits_cannot_double_claim_the_last_slot(
    monkeypatch,
) -> None:
    backend = _BlockingBackend()
    service = _service(limit=1, backend=backend)

    async def fake_reconcile(conversation_id: ConversationKey, session_name: str) -> ReconcileResult:
        await asyncio.sleep(0)
        return ReconcileResult(session_id="ses_x", server_status="idle")

    monkeypatch.setattr(service, "reconcile", fake_reconcile)

    first, second = await asyncio.gather(
        service.submit(conv(1), "chat-1", "a", cast(Any, _View()), background=True),
        service.submit(conv(1), "chat-2", "b", cast(Any, _View()), background=True),
    )

    results = (first, second)
    accepted = [r for r in results if r.accepted]
    rejected = [r for r in results if not r.accepted]
    assert len(accepted) == 1
    assert len(rejected) == 1
    assert rejected[0].reason == "concurrency_limit"

    await _finish_turns(service, backend)


# ── Telegram is subject to the same GLOBAL slot ───────────────────────


def _container(service: PromptService) -> Any:
    from types import SimpleNamespace

    from tests.handler_fakes import gateway_container

    return gateway_container(
        SimpleNamespace(prompt_service=service), message_sender=FakeSender()
    )


async def test_telegram_turn_occupies_a_global_slot() -> None:
    backend = _BlockingBackend()
    service = _service(limit=3, backend=backend)

    task = asyncio.create_task(
        handle_message(
            make_update(FakeMessage("hola")), make_context(_container(service))
        )
    )
    try:
        await _spin_until(backend.started.is_set)
        assert service.total_active_turns() == 1
        assert service.is_local_running(_TELEGRAM_KEY, "default") is True
    finally:
        backend.release.set()
        await task

    assert service.total_active_turns() == 0


async def test_telegram_is_rejected_when_the_global_slot_is_full() -> None:
    backend = _BlockingBackend()
    service = _service(limit=1, backend=backend)
    occupying = await service.submit(
        conv("someone-else"), "x", "a", cast(Any, _View()), background=True
    )
    assert occupying.accepted is True
    await _spin_until(backend.started.is_set)
    calls_before = backend.calls

    msg = FakeMessage("hola")
    await handle_message(make_update(msg), make_context(_container(service)))

    assert any(es.CONCURRENCY_LIMIT in text for text in msg.reply_texts)
    assert backend.calls == calls_before
    await _finish_turns(service, backend)
