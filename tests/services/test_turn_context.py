"""Turn model: ``SessionTurnKey`` / ``TurnContext`` (R-TURN-01/03/04).

Pins the two core invariants of P1:
  - a turn is identified by (conversation, session_name), not the client alone;
  - the context captured at submit is an immutable snapshot of the ORIGIN
    session, its workdir and the client-level settings.
"""

from __future__ import annotations

import asyncio
import dataclasses
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from services.chat_view import ConversationKey
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.prompt_service import (
    PromptService,
    SessionTurnKey,
    SubmissionResult,
    TurnContext,
)
from services.session_store import SessionInfo, SessionNotFoundError
from tests.conversation_keys import conv


def _session(name: str, real_id: str | None = None) -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="2026-05-19T00:00:00+00:00",
        last_used=None,
        prompt_count=0,
    )


class _Store:
    def __init__(
        self,
        sessions: list[SessionInfo] | None = None,
        *,
        settings: dict[str, Any] | None = None,
        model: str = "test/model",
    ) -> None:
        self.sessions = {s.name: s for s in (sessions or [])}
        self.settings = dict(settings or {})
        self.model = model

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        return self.sessions.get(name)

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo | None:
        return next(iter(self.sessions.values()), None)

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return self.model

    async def get_chat_setting(
        self, conversation_id: ConversationKey, key: str, default: Any = None
    ) -> Any:
        return self.settings.get(key, default)

    async def increment_prompt_count_for(
        self, conversation_id: ConversationKey, name: str
    ) -> int:
        return 1

    async def increment_prompt_count(self, conversation_id: ConversationKey) -> int:
        return 1

    async def update_session_id(
        self, conversation_id: ConversationKey, real_id: str
    ) -> None:
        return None

    async def update_session_id_for(
        self, conversation_id: ConversationKey, name: str, real_id: str
    ) -> bool:
        return False


class _Resolver:
    """``EffectiveWorkdir`` double returning a fixed path per session."""

    def __init__(self, by_session: dict[str, str]) -> None:
        self._by_session = by_session
        self.calls: list[str] = []

    async def resolve_for(
        self, conversation_id: ConversationKey, session_name: str
    ) -> WorkdirResolution:
        self.calls.append(session_name)
        return WorkdirResolution(
            path=Path(self._by_session[session_name]),
            source=WorkdirSource.ACTIVE_SESSION,
            mismatch=False,
        )


def _service(store: _Store, resolver: _Resolver | None = None) -> PromptService:
    return PromptService(
        session_store=store,
        provider_factory=object(),  # type: ignore[arg-type]
        effective_workdir=resolver,  # type: ignore[arg-type]
    )


async def test_turn_context_is_frozen_and_snapshots_settings() -> None:
    store = _Store(
        [_session("chat-1", "ses_1")],
        settings={"provider": "prov", "agent": "ag", "timeout": "99"},
        model="model-A",
    )
    resolver = _Resolver({"chat-1": "C:/wA"})
    service = _service(store, resolver)

    ctx = await service._capture_turn_context(conv(1), "chat-1")

    assert isinstance(ctx, TurnContext)
    assert ctx.session_name == "chat-1"
    assert ctx.real_id == "ses_1"
    assert ctx.workdir == str(Path("C:/wA"))
    assert ctx.model == "model-A"
    assert ctx.provider == "prov"
    assert ctx.agent == "ag"
    assert ctx.timeout == "99"
    assert ctx.turn_id is not None

    # A later settings/model change must NOT mutate the in-flight snapshot.
    store.model = "model-B"
    store.settings["provider"] = "other"
    assert ctx.model == "model-A"
    assert ctx.provider == "prov"

    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.__setattr__("model", "hacked")


async def test_capture_resolves_origin_workdir_and_settings() -> None:
    store = _Store([_session("chat-2", "ses_2")], settings={"provider": "p"})
    resolver = _Resolver({"chat-2": "C:/wB"})
    service = _service(store, resolver)

    ctx = await service._capture_turn_context(conv(7), "chat-2")

    assert resolver.calls == ["chat-2"]
    assert ctx.workdir == str(Path("C:/wB"))
    assert ctx.real_id == "ses_2"


async def test_capture_allows_a_null_real_id_draft() -> None:
    store = _Store([_session("chat-3", None)])
    service = _service(store)

    ctx = await service._capture_turn_context(conv(1), "chat-3")

    assert ctx.real_id is None
    assert ctx.session_name == "chat-3"


async def test_capture_preserves_an_explicit_turn_id() -> None:
    store = _Store([_session("chat-1", None)])
    service = _service(store)

    ctx = await service._capture_turn_context(conv(1), "chat-1", turn_id="turn_fixed")

    assert ctx.turn_id == "turn_fixed"


async def test_maps_are_keyed_per_session() -> None:
    cid = conv(1)
    service = _service(_Store())

    service._running[SessionTurnKey(cid, "chat-1")] = asyncio.current_task()  # type: ignore[assignment]

    assert service.is_local_running(cid, "chat-1") is True
    assert service.is_local_running(cid, "chat-2") is False
    assert service.is_running(cid, "chat-1") is True
    assert service.is_running(cid, "chat-2") is False


async def test_running_sessions_isolates_per_session() -> None:
    cid = conv(1)
    service = _service(_Store())

    service._running[SessionTurnKey(cid, "chat-1")] = asyncio.current_task()  # type: ignore[assignment]
    service._running[SessionTurnKey(cid, "chat-3")] = asyncio.current_task()  # type: ignore[assignment]
    service._running[SessionTurnKey(conv(2), "chat-1")] = asyncio.current_task()  # type: ignore[assignment]

    assert service.running_sessions(cid) == frozenset({"chat-1", "chat-3"})
    assert service.any_running(cid) is True
    assert service.any_running(conv(2)) is True
    assert service.any_running(conv(3)) is False


async def test_concurrency_guard_is_global_and_per_session() -> None:
    cid = conv(1)
    service = _service(_Store())  # default limit is 1 (serial)
    service._running[SessionTurnKey(cid, "chat-1")] = asyncio.current_task()  # type: ignore[assignment]

    # Same session is always ``session_busy``; a DISTINCT session at the limit
    # (default 1) is ``concurrency_limit``. The ceiling is GLOBAL, so a session
    # of ANOTHER client is also limited now (P1b / R-LIMIT-01).
    assert (
        service._concurrency_guard(cid, SessionTurnKey(cid, "chat-1"))
        == "session_busy"
    )
    assert (
        service._concurrency_guard(cid, SessionTurnKey(cid, "chat-2"))
        == "concurrency_limit"
    )
    assert (
        service._concurrency_guard(conv(2), SessionTurnKey(conv(2), "chat-1"))
        == "concurrency_limit"
    )
    # The per-client VIEWS stay scoped to their own conversation.
    assert service.active_turns(cid) == 1
    assert service.active_keys(cid) == {SessionTurnKey(cid, "chat-1")}
    assert service.active_keys(conv(2)) == set()


async def test_concurrency_guard_admits_distinct_sessions_under_limit() -> None:
    cid = conv(1)
    service = PromptService(
        session_store=_Store(),
        provider_factory=object(),  # type: ignore[arg-type]
        max_concurrent_turns=3,
        parallel_enabled=True,
    )
    service._server_busy[SessionTurnKey(cid, "chat-1")] = True
    service._reserved.add(SessionTurnKey(cid, "chat-2"))

    # Two slots in use (one server-busy, one reserved) out of three.
    assert service.active_turns(cid) == 2
    assert service.max_concurrent_turns == 3
    assert service.parallel_enabled is True
    assert service._concurrency_guard(cid, SessionTurnKey(cid, "chat-3")) is None
    # The reserved key itself is busy; reserving another distinct one hits 3.
    assert (
        service._concurrency_guard(cid, SessionTurnKey(cid, "chat-2"))
        == "session_busy"
    )
    service._running[SessionTurnKey(cid, "chat-3")] = asyncio.current_task()  # type: ignore[assignment]
    assert (
        service._concurrency_guard(cid, SessionTurnKey(cid, "chat-4"))
        == "concurrency_limit"
    )


async def test_active_session_names_includes_reserved_and_server_busy() -> None:
    cid = conv(1)
    service = PromptService(
        session_store=_Store(),
        provider_factory=object(),  # type: ignore[arg-type]
        max_concurrent_turns=3,
        parallel_enabled=True,
    )
    service._running[SessionTurnKey(cid, "chat-1")] = asyncio.current_task()  # type: ignore[assignment]
    service._server_busy[SessionTurnKey(cid, "chat-2")] = True
    service._reserved.add(SessionTurnKey(cid, "chat-3"))

    assert service.active_session_names(cid) == {"chat-1", "chat-2", "chat-3"}
    assert service.active_session_names(conv(2)) == frozenset()


async def test_total_active_turns_unions_every_conversation() -> None:
    service = PromptService(
        session_store=_Store(),
        provider_factory=object(),  # type: ignore[arg-type]
        max_concurrent_turns=3,
        parallel_enabled=True,
    )
    service._running[SessionTurnKey(conv(1), "chat-1")] = asyncio.current_task()  # type: ignore[assignment]
    service._server_busy[SessionTurnKey(conv(2), "chat-2")] = True
    service._reserved.add(SessionTurnKey(conv(3), "chat-3"))
    service._server_busy[SessionTurnKey(conv(4), "chat-4")] = False

    assert service.total_active_turns() == 3
    assert service.active_turns(conv(1)) == 1


async def test_server_busy_is_tracked_per_session() -> None:
    cid = conv(1)
    service = _service(_Store())

    service._server_busy[SessionTurnKey(cid, "chat-2")] = True

    assert service.is_running(cid, "chat-2") is True
    assert service.is_running(cid, "chat-1") is False
    assert service.running_sessions(cid) == frozenset({"chat-2"})


def test_turn_context_replaces_fields_independently() -> None:
    ctx = TurnContext(
        conversation_id=conv(1),
        session_name="chat-1",
        real_id=None,
        workdir=None,
        model="m",
        provider="p",
        agent="a",
        timeout=1,
        turn_id="t",
    )

    other = replace(ctx, session_name="chat-2")

    assert other.session_name == "chat-2"
    assert ctx.session_name == "chat-1"


def test_session_turn_key_rejects_blank_session_name() -> None:
    with pytest.raises(ValueError):
        SessionTurnKey(conv(1), "   ")


def test_turn_context_rejects_blank_session_name() -> None:
    with pytest.raises(ValueError):
        TurnContext(
            conversation_id=conv(1),
            session_name="  ",
            real_id=None,
            workdir=None,
            model="m",
            provider="p",
            agent="a",
            timeout=1,
        )


def test_turn_context_rejects_empty_model() -> None:
    with pytest.raises(ValueError):
        TurnContext(
            conversation_id=conv(1),
            session_name="chat-1",
            real_id=None,
            workdir=None,
            model="",
            provider="p",
            agent="a",
            timeout=1,
        )


@pytest.mark.parametrize("timeout", [0, -5])
def test_turn_context_rejects_non_positive_timeout(timeout: int) -> None:
    with pytest.raises(ValueError):
        TurnContext(
            conversation_id=conv(1),
            session_name="chat-1",
            real_id=None,
            workdir=None,
            model="m",
            provider="p",
            agent="a",
            timeout=timeout,
        )


async def test_capture_sanitizes_empty_model_and_non_positive_timeout() -> None:
    from core_config import DEFAULT_MODEL, OPENCODE_TIMEOUT

    store = _Store(
        [_session("chat-1", None)],
        settings={"timeout": -5},
        model="",
    )
    service = _service(store)

    ctx = await service._capture_turn_context(conv(1), "chat-1")

    assert ctx.model == DEFAULT_MODEL
    assert ctx.timeout == OPENCODE_TIMEOUT


async def test_capture_rejects_an_unknown_explicit_session_name() -> None:
    """F-P1 defense in depth: an explicit unknown handle never runs on active."""
    store = _Store([_session("chat-1", "ses_1")])
    service = _service(store)

    with pytest.raises(SessionNotFoundError):
        await service._capture_turn_context(conv(1), "ghost")


async def test_capture_blank_name_falls_back_to_active() -> None:
    """Only a blank/None name resolves the active session (no silent fallback)."""
    store = _Store([_session("chat-1", "ses_1")])
    service = _service(store)

    ctx = await service._capture_turn_context(conv(1), "")

    assert ctx.session_name == "chat-1"
    assert ctx.real_id == "ses_1"


async def test_submit_active_resolves_the_active_session_and_delegates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Telegram seam: the ACTIVE handle is resolved and passed to ``submit``."""
    store = _Store([_session("chat-2", "ses_2")])
    service = _service(store)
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
            conversation_id=conversation_id,
            session_name=session_name,
            prompt_text=prompt_text,
            view=view,
            handler=handler,
        )
        return SubmissionResult(accepted=True)

    monkeypatch.setattr(service, "submit", fake_submit)
    view = object()

    result = await service.submit_active(conv(1), "hola", view)  # type: ignore[arg-type]

    assert result.accepted is True
    assert captured["session_name"] == "chat-2"
    assert captured["prompt_text"] == "hola"
    assert captured["view"] is view
    assert captured["handler"] == "submit_active"


async def test_submit_active_passes_blank_name_without_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No active session -> blank name, which ``submit`` bootstraps to default."""
    store = _Store([])
    service = _service(store)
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
        captured["session_name"] = session_name
        return SubmissionResult(accepted=True)

    monkeypatch.setattr(service, "submit", fake_submit)

    await service.submit_active(conv(1), "hola", object())  # type: ignore[arg-type]

    assert captured["session_name"] == ""
