"""Persistence-by-origin + prompt-count accounting (R-TURN-01/02, R-SESS-03).

The ``ses_`` captured during a turn must be written to the session that STARTED
the turn, never to whatever session happens to be active when the write lands.
The write is idempotent and de-duplicated so the early sink and the
pre-delivery write can both run harmlessly.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from services.ai_backend import AIBackendResult
from services.chat_view import ConversationKey
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.prompt_service import PromptService
from services.session_store import SessionStore
from tests.conversation_keys import conv

SID = "ses_origin1"
OTHER_SID = "ses_origin2"


class _Strings:
    """Minimal CoreStrings surface (avoids a frontend import in this layer)."""

    cancelled = "cancelled"
    error = "error: {error}"
    error_code = "error {code}"
    error_code_no_output = "error code {code}"
    completed = "completed"
    completed_no_output = "completed (no output)"
    permission_not_accepted = "permission not accepted"
    permission_not_accepted_notice = "the permission decision was not accepted"
    new_session = "New session {name}\n"
    processing_elapsed = "processing {elapsed}s"


class _Backend:
    supports_live_progress = False

    def __init__(self, result: AIBackendResult | Exception) -> None:
        self._result = result
        self.session_ids: list[str | None] = []
        self.workdirs: list[str | None] = []

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
        on_progress: Any = None,
        on_delta: Any = None,
    ) -> AIBackendResult:
        self.session_ids.append(session_id)
        self.workdirs.append(workdir)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result

    def cancel(self) -> None:
        return None


class _Factory:
    def __init__(self, backend: _Backend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> _Backend:
        return self._backend


class _Resolver:
    def __init__(self, by_session: dict[str, str]) -> None:
        self.by_session = dict(by_session)

    async def resolve_for(
        self, conversation_id: ConversationKey, session_name: str
    ) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path(self.by_session[session_name]),
            source=WorkdirSource.ACTIVE_SESSION,
            mismatch=False,
        )


class _Handle:
    async def update(self, text: str) -> None:
        return None

    async def finish(self, text: str) -> None:
        return None

    async def error(self, text: str) -> None:
        return None


class _View:
    source_label = "test"
    strings: Any = _Strings()

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> bool:
        self.sent.append(text)
        return True

    async def start_progress(self) -> _Handle:
        return _Handle()


def _service(
    store: SessionStore, backend: _Backend, resolver: _Resolver | None = None
) -> PromptService:
    return PromptService(
        session_store=store,
        provider_factory=_Factory(backend),
        effective_workdir=resolver,  # type: ignore[arg-type]
    )


async def _two_sessions(store: SessionStore, cid: ConversationKey) -> None:
    await store.create_session(cid, "chat-1")
    await store.create_session(cid, "chat-2")
    await store.switch_session(cid, "chat-1")


async def test_session_id_persists_to_origin_after_switch(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await _two_sessions(store, cid)
    backend = _Backend(AIBackendResult(stdout="ok\n", session_id=SID))
    service = _service(store, backend)

    ctx = await service._capture_turn_context(cid, "chat-1")
    # Simulate the user switching mid-turn.
    await store.switch_session(cid, "chat-2")
    await service.execute(ctx, "hola", _View())

    chat_1 = await store.get_session(cid, "chat-1")
    chat_2 = await store.get_session(cid, "chat-2")
    assert chat_1 is not None and chat_1.real_id == SID
    assert chat_2 is not None and chat_2.real_id is None


async def test_double_write_is_noop(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await store.create_session(cid, "chat-1")
    service = _service(store, _Backend(AIBackendResult()))

    with caplog.at_level(logging.INFO, logger="opencode_bot.services.prompt_service"):
        await service.persist_session_id(cid, "chat-1", SID, turn_id="t1")
        await service.persist_session_id(cid, "chat-1", SID, turn_id="t1")

    chat_1 = await store.get_session(cid, "chat-1")
    assert chat_1 is not None and chat_1.real_id == SID
    captured = [
        r for r in caplog.records if getattr(r, "event", "") == "session_id_captured"
    ]
    assert len(captured) == 1


async def test_two_sessions_never_share_a_real_id(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await _two_sessions(store, cid)
    service = _service(store, _Backend(AIBackendResult()))

    assert await service._store.update_session_id_for(cid, "chat-1", SID) is True
    # The same real id cannot be bound to a second session (dedupe).
    assert await service._store.update_session_id_for(cid, "chat-2", SID) is False

    chat_1 = await store.get_session(cid, "chat-1")
    chat_2 = await store.get_session(cid, "chat-2")
    assert chat_1 is not None and chat_1.real_id == SID
    assert chat_2 is not None and chat_2.real_id is None


async def test_first_binding_wins(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await store.create_session(cid, "chat-1")
    await store.update_session_id_for(cid, "chat-1", SID)

    # A late, mis-attributed write cannot overwrite the first binding.
    assert await store.update_session_id_for(cid, "chat-1", OTHER_SID) is False
    chat_1 = await store.get_session(cid, "chat-1")
    assert chat_1 is not None and chat_1.real_id == SID


async def test_prompt_count_incremented_once_on_failure(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await store.create_session(cid, "chat-1")
    backend = _Backend(RuntimeError("backend exploded"))
    service = _service(store, backend)

    ctx = await service._capture_turn_context(cid, "chat-1")
    with pytest.raises(RuntimeError):
        await service.execute(ctx, "hola", _View())

    chat_1 = await store.get_session(cid, "chat-1")
    assert chat_1 is not None and chat_1.prompt_count == 1


async def test_execute_uses_captured_context_after_switch(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await _two_sessions(store, cid)
    backend = _Backend(AIBackendResult(stdout="ok\n", session_id=SID))
    resolver = _Resolver({"chat-1": "C:/wA", "chat-2": "C:/wB"})
    service = _service(store, backend, resolver)

    ctx = await service._capture_turn_context(cid, "chat-1")
    # Switch the session AND change chat-1's resolved workdir mid-turn.
    await store.switch_session(cid, "chat-2")
    resolver.by_session["chat-1"] = "C:/wCHANGED"
    await service.execute(ctx, "hola", _View())

    assert backend.workdirs == [str(Path("C:/wA"))]
    assert backend.session_ids == [None]
    chat_1 = await store.get_session(cid, "chat-1")
    assert chat_1 is not None and chat_1.real_id == SID


async def test_persist_session_id_rejects_malformed_real_id(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await store.create_session(cid, "chat-1")
    service = _service(store, _Backend(AIBackendResult()))

    with caplog.at_level(logging.WARNING, logger="opencode_bot.services.prompt_service"):
        await service.persist_session_id(cid, "chat-1", "garbage-real-id", turn_id="t1")

    chat_1 = await store.get_session(cid, "chat-1")
    assert chat_1 is not None and chat_1.real_id is None
    events = [getattr(record, "event", "") for record in caplog.records]
    assert "session_id_captured" not in events
    assert "session_id_rejected" in events
