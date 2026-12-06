"""P1a: ``PromptService.submit_active`` resolves the active session and delegates.

``submit_active`` is the convenience seam Telegram uses (text/voice/open). It must
ONLY resolve the active handle and delegate to :meth:`PromptService.submit`, so
the whole capture -> reconcile -> guard -> execute sequence stays in ONE place
(R-PIPE-01 / R-PIPE-05).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

from services.ai_backend import AIBackendResult
from services.chat_view import ConversationKey, CoreStrings
from services.prompt_service import PromptService, SessionTurnKey, SubmissionResult
from services.session_service import SessionService
from services.session_store import SessionInfo, SessionStore
from tests.conversation_keys import conv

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
    def __init__(self, sessions: list[SessionInfo] | None = None) -> None:
        self.sessions = {s.name: s for s in (sessions or [])}
        self.active: str | None = next(iter(self.sessions), None)

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo | None:
        if self.active is None:
            return None
        return self.sessions.get(self.active)

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        return self.sessions.get(name)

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


class _View:
    source_label = "test"
    strings = _STRINGS

    async def send(self, text: str) -> bool:
        return True

    async def start_progress(self) -> Any:
        return _Handle()


class _Handle:
    async def update(self, text: str) -> None:
        return None

    async def finish(self, text: str) -> None:
        return None

    async def error(self, text: str) -> None:
        return None


class _Backend:
    def __init__(self, result: AIBackendResult | None = None) -> None:
        self._result = result or AIBackendResult(stdout="ok", returncode=0)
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
        return self._result

    def cancel(self) -> None:
        return None


class _Factory:
    def __init__(self, backend: _Backend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> _Backend:
        return self._backend


def _service(
    store: _Store | SessionStore,
    *,
    backend: _Backend | None = None,
    session_service: SessionService | None = None,
    max_concurrent_turns: int = 1,
) -> tuple[PromptService, _Backend]:
    resolved_backend = backend or _Backend()
    service = PromptService(
        session_store=cast(Any, store),
        provider_factory=cast(Any, _Factory(resolved_backend)),
        session_service=session_service,
        max_concurrent_turns=max_concurrent_turns,
        parallel_enabled=True,
    )
    return service, resolved_backend


async def test_submit_active_runs_the_active_session_through_submit() -> None:
    store = _Store([_session("chat-2", "ses_2")])
    service, backend = _service(store)

    result = await service.submit_active(conv(1), "hola", cast(Any, _View()))

    assert isinstance(result, SubmissionResult)
    assert result.accepted is True
    assert backend.calls == 1
    assert service.is_local_running(conv(1), "chat-2") is False


async def test_submit_active_delegates_to_submit_with_the_active_name(monkeypatch) -> None:
    store = _Store([_session("chat-2", "ses_2")])
    service, _ = _service(store)
    captured: dict[str, Any] = {}

    async def fake_submit(
        conversation_id: ConversationKey,
        session_name: str,
        prompt_text: str,
        view: Any,
        *,
        gate: Any = None,
        handler: str = "submit",
        background: bool = False,
        turn_id: str | None = None,
    ) -> SubmissionResult:
        captured.update(
            session_name=session_name,
            prompt_text=prompt_text,
            handler=handler,
            background=background,
        )
        return SubmissionResult(accepted=True)

    monkeypatch.setattr(service, "submit", fake_submit)

    await service.submit_active(conv(1), "hola", cast(Any, _View()))

    assert captured == {
        "session_name": "chat-2",
        "prompt_text": "hola",
        "handler": "submit_active",
        "background": False,
    }


async def test_submit_active_blank_bootstraps_the_default_session(tmp_path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    session_service = SessionService(store)
    service, backend = _service(
        store, session_service=session_service, max_concurrent_turns=1
    )

    result = await service.submit_active(conv(1), "hola", cast(Any, _View()))

    assert result.accepted is True
    assert backend.calls == 1
    active = await store.get_active_session(conv(1))
    assert active is not None and active.name == "default"


async def test_submit_active_same_session_is_session_busy() -> None:
    store = _Store([_session("chat-2", "ses_2")])
    service, backend = _service(store)
    service._reserved.add(SessionTurnKey(conv(1), "chat-2"))

    result = await service.submit_active(conv(1), "hola", cast(Any, _View()))

    assert result.accepted is False
    assert result.busy is True
    assert result.reason == "session_busy"
    assert backend.calls == 0


async def test_submit_active_exceeding_global_limit_is_concurrency_limit() -> None:
    store = _Store([_session("chat-2", "ses_2")])
    service, backend = _service(store, max_concurrent_turns=1)
    service._running[SessionTurnKey(conv("other"), "x")] = cast(
        Any, asyncio.current_task()
    )

    result = await service.submit_active(conv(1), "hola", cast(Any, _View()))

    assert result.accepted is False
    assert result.busy is True
    assert result.reason == "concurrency_limit"
    assert backend.calls == 0
