"""G2 — ``PromptService.submit`` is the single shared send path.

Covers R-CORE-01: the order authorize → capture → reconcile → busy-guard →
execute, the foreground vs background execution modes, and that a genuinely
busy session (or a serial-P1 busy client) is rejected without running the turn.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

import services.prompt_service as prompt_service
from services.chat_view import ConversationKey
from services.frontend_gate import AllowAllGate
from services.frontend_gate import authorize_request as real_authorize
from services.prompt_service import PromptService, ReconcileResult, SessionTurnKey
from services.session_store import SessionInfo
from tests.conversation_keys import conv


class _Store:
    async def get_model(self, conversation_id: ConversationKey) -> str:
        return "test/model"

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo | None:
        return None

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        return SessionInfo(
            name=name,
            real_id=None,
            title=name,
            created="",
            last_used=None,
            prompt_count=0,
        )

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

    async def update_session_id(self, conversation_id: ConversationKey, real_id: str) -> None:
        return None

    async def update_session_id_for(
        self, conversation_id: ConversationKey, name: str, real_id: str
    ) -> bool:
        return False


class _Factory:
    def create(self, provider: str | None = None, **kwargs: Any) -> object:
        return object()


class _DenyGate:
    def is_allowed(self, conversation_id: ConversationKey) -> bool:
        return False


def _service() -> PromptService:
    return PromptService(session_store=_Store(), provider_factory=cast(Any, _Factory()))


async def test_submit_runs_authorize_capture_reconcile_then_execute(monkeypatch) -> None:
    order: list[str] = []
    cid = conv(1)
    service = _service()

    def spy_authorize(gate, conversation_id, handler):
        order.append("authorize")
        return real_authorize(gate, conversation_id, handler)

    async def spy_capture(conversation_id, session_name, turn_id=None):
        order.append("capture")
        return await _real_capture(conversation_id, session_name, turn_id)

    async def fake_reconcile(conversation_id, session_name) -> ReconcileResult:
        order.append("reconcile")
        return ReconcileResult(session_id="ses_1", server_status="idle")

    async def fake_execute(ctx, prompt_text, view):
        order.append("execute")
        return "ok"

    _real_capture = service._capture_turn_context
    monkeypatch.setattr(prompt_service, "authorize_request", spy_authorize)
    monkeypatch.setattr(service, "_capture_turn_context", spy_capture)
    monkeypatch.setattr(service, "reconcile", fake_reconcile)
    monkeypatch.setattr(service, "execute", fake_execute)

    result = await service.submit(
        cid, "default", "hola", cast(Any, object()), gate=AllowAllGate()
    )

    assert result.accepted is True
    assert order == ["authorize", "capture", "reconcile", "execute"]


async def test_submit_denied_gate_does_not_reconcile_or_execute(monkeypatch) -> None:
    order: list[str] = []
    service = _service()

    async def fake_reconcile(conversation_id, session_name) -> ReconcileResult:
        order.append("reconcile")
        return ReconcileResult()

    async def fake_execute(ctx, prompt_text, view):
        order.append("execute")
        return "ok"

    monkeypatch.setattr(service, "reconcile", fake_reconcile)
    monkeypatch.setattr(service, "execute", fake_execute)

    result = await service.submit(
        conv(2), "default", "hola", cast(Any, object()), gate=_DenyGate()
    )

    assert result.accepted is False
    assert result.busy is False
    assert result.reconcile is None
    assert order == []


async def test_submit_busy_returns_busy_and_does_not_execute(monkeypatch) -> None:
    cid = conv(3)
    service = _service()
    busy_result = ReconcileResult(
        session_id="ses_busy",
        server_status="busy",
        aborted_stale=True,
        busy=True,
    )
    called = {"execute": False}

    async def fake_reconcile(conversation_id, session_name) -> ReconcileResult:
        return busy_result

    async def fake_execute(ctx, prompt_text, view):
        called["execute"] = True
        return "ok"

    monkeypatch.setattr(service, "reconcile", fake_reconcile)
    monkeypatch.setattr(service, "execute", fake_execute)

    result = await service.submit(
        cid, "default", "hola", cast(Any, object()), gate=AllowAllGate()
    )

    assert result.accepted is False
    assert result.busy is True
    assert result.session_id == "ses_busy"
    assert result.server_status == "busy"
    assert result.aborted_stale is True
    assert result.reconcile is busy_result
    assert called["execute"] is False


async def test_submit_guard_rejects_a_second_session_at_the_limit(monkeypatch) -> None:
    cid = conv(3)
    service = _service()  # default effective limit is 1 (serial)
    # Another session is already running for this client.
    service._running[SessionTurnKey(cid, "chat-1")] = asyncio.current_task()  # type: ignore[assignment]
    called = {"execute": False}

    async def fake_reconcile(conversation_id, session_name) -> ReconcileResult:
        return ReconcileResult(session_id="ses_2", server_status="idle")

    async def fake_execute(ctx, prompt_text, view):
        called["execute"] = True
        return "ok"

    monkeypatch.setattr(service, "reconcile", fake_reconcile)
    monkeypatch.setattr(service, "execute", fake_execute)

    result = await service.submit(
        cid, "chat-2", "hola", cast(Any, object()), gate=AllowAllGate()
    )

    assert result.accepted is False
    assert result.busy is True
    assert result.reason == "concurrency_limit"
    assert called["execute"] is False


async def test_submit_guard_rejects_same_session_as_session_busy(monkeypatch) -> None:
    cid = conv(3)
    service = _service()
    service._running[SessionTurnKey(cid, "chat-1")] = asyncio.current_task()  # type: ignore[assignment]
    called = {"execute": False}

    async def fake_reconcile(conversation_id, session_name) -> ReconcileResult:
        return ReconcileResult(session_id="ses_1", server_status="idle")

    async def fake_execute(ctx, prompt_text, view):
        called["execute"] = True
        return "ok"

    monkeypatch.setattr(service, "reconcile", fake_reconcile)
    monkeypatch.setattr(service, "execute", fake_execute)

    result = await service.submit(
        cid, "chat-1", "hola", cast(Any, object()), gate=AllowAllGate()
    )

    assert result.accepted is False
    assert result.busy is True
    assert result.reason == "session_busy"
    assert called["execute"] is False


async def test_submit_background_schedules_and_returns_accepted(monkeypatch) -> None:
    cid = conv(4)
    service = _service()
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_reconcile(conversation_id, session_name) -> ReconcileResult:
        return ReconcileResult(session_id="ses_4", server_status="idle")

    async def fake_execute(ctx, prompt_text, view):
        started.set()
        await release.wait()
        return "ok"

    monkeypatch.setattr(service, "reconcile", fake_reconcile)
    monkeypatch.setattr(service, "execute", fake_execute)

    result = await service.submit(
        cid, "default", "hola", cast(Any, object()), gate=AllowAllGate(), background=True
    )

    assert result.accepted is True
    # Scheduled, not awaited: submit returned before the task body ran.
    assert started.is_set() is False
    key = SessionTurnKey(cid, "default")
    assert service.is_local_running(cid, "default") is True
    task = service._running[key]

    await asyncio.sleep(0)
    assert started.is_set() is True

    release.set()
    await task
    assert service.is_local_running(cid, "default") is False


async def test_submit_foreground_awaits_execute(monkeypatch) -> None:
    cid = conv(5)
    service = _service()
    completed = False

    async def fake_reconcile(conversation_id, session_name) -> ReconcileResult:
        return ReconcileResult(session_id="ses_5", server_status="idle")

    async def fake_execute(ctx, prompt_text, view):
        nonlocal completed
        await asyncio.sleep(0)
        completed = True
        return "ok"

    monkeypatch.setattr(service, "reconcile", fake_reconcile)
    monkeypatch.setattr(service, "execute", fake_execute)

    result = await service.submit(
        cid, "default", "hola", cast(Any, object()), gate=AllowAllGate(), background=False
    )

    assert result.accepted is True
    assert completed is True
    assert service.is_local_running(cid, "default") is False
