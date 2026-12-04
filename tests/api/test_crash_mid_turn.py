"""Crash mid-turn + stale orphan cleanup (task 9.4 / R-TURN-02/07, R-RES-03).

After a restart the local task memory is gone but the engine can still report the
session as ``busy``. ``reconcile`` must detect that orphan (busy server, no local
task), FORCE it idle via ``_hard_cleanup_stale_turn`` (abort + re-check, bounded
retries) and let a NEW prompt through instead of freezing behind a dead turn.

The ``PromptService`` is real; only the engine client, store and backend are fakes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx

from api.app import create_app
from api.chat_view import ApiChatView
from api.keys import mint_conversation_key
from api.sse import ConversationEventSink, EventBroker
from api.tokens import TokenStore
from services.ai_backend import AIBackendResult
from services.conversation import ConversationKey, make_conversation_key
from services.prompt_service import PromptService
from services.session_store import SessionInfo
from tests.api.support import auth, fake_core, make_settings

_CID: ConversationKey = make_conversation_key("api", "crashdev")
_SESSION = SessionInfo(
    name="chat-1",
    real_id="ses_1",
    title="Crash demo",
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
    """Minimal ``SessionStorePort`` with a fixed active session."""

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


class FakeServerClient:
    """An engine that reports ``busy`` (the orphan) and optionally clears on abort."""

    def __init__(self, *, go_idle_on_abort: bool) -> None:
        self.status = "busy"
        self.aborts = 0
        self._go_idle = go_idle_on_abort

    async def get_session_status(
        self, session_id: str, *, directory: Any = None
    ) -> str:
        return self.status

    async def abort(self, session_id: str, *, directory: Any = None) -> bool:
        self.aborts += 1
        if self._go_idle:
            self.status = "idle"
        return True


class ImmediateBackend:
    """Backend that completes a turn immediately with a real answer."""

    supports_live_progress = False

    def __init__(self) -> None:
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
        return AIBackendResult(stdout="fresh answer", session_id="ses_1")

    def cancel(self) -> None:
        self.cancelled = True


class FakeFactory:
    def __init__(self, backend: ImmediateBackend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> ImmediateBackend:
        return self._backend


def _service(
    server: FakeServerClient,
    backend: ImmediateBackend,
    *,
    attempts: int = 3,
) -> PromptService:
    return PromptService(
        session_store=FakeStore(),
        provider_factory=cast(Any, FakeFactory(backend)),
        server_client=server,  # type: ignore[arg-type]
        stale_abort_attempts=attempts,
        stale_abort_backoff_s=0.0,
    )


async def test_reconcile_hard_cleanup_aborts_orphan_turn() -> None:
    server = FakeServerClient(go_idle_on_abort=True)
    backend = ImmediateBackend()
    service = _service(server, backend)

    result = await service.reconcile(_CID, "chat-1")

    assert result.session_id == "ses_1"
    assert result.aborted_stale is True
    assert result.busy is False
    assert server.aborts >= 1
    assert server.status == "idle"
    assert service.is_running(_CID, "chat-1") is False


async def test_new_prompt_accepted_after_stale_abort() -> None:
    server = FakeServerClient(go_idle_on_abort=True)
    backend = ImmediateBackend()
    service = _service(server, backend)
    sink = ConversationEventSink(str(_CID))
    view = ApiChatView(_CID, "t-new", sink)

    result = await service.submit(_CID, "chat-1", "after crash", view, background=False)

    assert result.accepted is True
    assert result.aborted_stale is True
    assert server.aborts >= 1
    assert backend.calls == 1
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.completed"


async def test_stale_cleanup_resets_local_even_when_abort_never_confirms_idle() -> None:
    # The engine ignores the abort and keeps reporting busy. The UI must NOT stay
    # stuck: the local flag is reset anyway (documented behavior).
    server = FakeServerClient(go_idle_on_abort=False)
    service = _service(server, ImmediateBackend(), attempts=2)

    result = await service.reconcile(_CID, "chat-1")

    assert result.aborted_stale is True
    assert result.busy is False
    assert server.aborts == 2
    assert service.is_running(_CID, "chat-1") is False


async def test_restart_prompt_returns_202_after_stale_abort(tmp_path: Path) -> None:
    server = FakeServerClient(go_idle_on_abort=True)
    backend = ImmediateBackend()
    service = _service(server, backend)

    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, client_id = store.issue()
    cid = mint_conversation_key(client_id)
    broker = EventBroker()
    app = create_app(
        cast(Any, fake_core(prompt_service=service, session_store=FakeStore())),
        settings,
        broker=broker,
        token_store=store,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/prompts", json={"text": "after crash"}, headers=auth(token)
        )
        assert response.status_code == 202
        await _spin_until(lambda: not service.is_local_running(cid, "chat-1"))

    assert server.aborts >= 1
    assert backend.calls == 1
