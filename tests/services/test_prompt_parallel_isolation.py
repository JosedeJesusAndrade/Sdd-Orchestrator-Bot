"""Core isolation at N: cancel/reconcile one session never touches another.

R-CANCEL-01/R-CANCEL-02/R-RES-01: the per-session identity (``SessionTurnKey``)
and per-session backend must keep concurrent turns independent. Before this,
cancel/reconcile routing was covered at the API layer only; this pins the CORE
behavior with two sessions running under the SAME conversation.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

from services.chat_view import CoreStrings
from services.prompt_service import PromptService, SessionTurnKey
from services.session_store import SessionInfo
from tests.conversation_keys import conv

_STRINGS = CoreStrings(
    processing="processing",
    processing_elapsed="processing ({elapsed}s)",
    cancelled="cancelled",
    completed="completed",
    completed_no_output="completed",
    error="error: {error}",
    error_code="error ({code})",
    error_code_no_output="error ({code})",
    delivery_failed="delivery failed",
    permission_not_accepted="permission not accepted",
    permission_not_accepted_notice="permission not accepted",
    new_session="new session {name}",
)


def _session(name: str, real_id: str | None) -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="",
        last_used=None,
        prompt_count=0,
    )


class _Store:
    def __init__(self, sessions: dict[str, SessionInfo]) -> None:
        self._sessions = sessions

    async def get_session(self, cid: Any, name: str) -> SessionInfo | None:
        return self._sessions.get(name)

    async def get_active_session(self, cid: Any) -> SessionInfo | None:
        return None

    async def get_model(self, cid: Any) -> str:
        return "test/model"

    async def get_chat_setting(self, cid: Any, key: str, default: Any = None) -> Any:
        return default

    async def increment_prompt_count_for(self, cid: Any, name: str) -> int:
        return 0

    async def update_session_id_for(self, cid: Any, name: str, real_id: str) -> bool:
        return False


class _BlockingBackend:
    """A per-session backend that blocks until released or cancelled."""

    supports_live_progress = True

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False

    async def execute(self, **kwargs: Any) -> SimpleNamespace:
        self.started.set()
        await self.release.wait()
        return SimpleNamespace(
            stdout="ok",
            stderr="",
            returncode=0,
            cancelled=self.cancelled,
            session_id=None,
            permission_reply_not_accepted=False,
        )

    def cancel(self) -> None:
        self.cancelled = True
        self.release.set()


class _BlockingFactory:
    def __init__(self) -> None:
        self.instances: list[_BlockingBackend] = []

    def create(self, provider: str | None = None, **kwargs: Any) -> _BlockingBackend:
        backend = _BlockingBackend()
        self.instances.append(backend)
        return backend


class _ServerClient:
    def __init__(self, statuses: dict[str, str] | None = None) -> None:
        self.statuses = dict(statuses or {})
        self.aborted: list[str] = []

    async def get_session_status(self, session_id: str, *, directory: Any = None) -> str | None:
        return self.statuses.get(session_id, "idle")

    async def abort(self, session_id: str, *, directory: Any = None) -> bool:
        self.aborted.append(session_id)
        self.statuses[session_id] = "idle"
        return True


class _Handle:
    def __init__(self, view: _View) -> None:
        self._view = view

    async def update(self, text: str) -> None:
        return None

    async def finish(self, text: str) -> None:
        self._view.finished.append(text)

    async def error(self, text: str) -> None:
        self._view.errors.append(text)


class _View:
    source_label = "test"
    strings = _STRINGS

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.finished: list[str] = []
        self.errors: list[str] = []

    async def start_progress(self) -> _Handle:
        return _Handle(self)

    async def send(self, text: str) -> bool:
        self.sent.append(text)
        return True


async def _wait_for(predicate: Callable[[], bool], *, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


async def test_cancel_b_leaves_a_running() -> None:
    cid = conv(1)
    store = _Store({"chat-1": _session("chat-1", "ses_a"), "chat-2": _session("chat-2", "ses_b")})
    factory = _BlockingFactory()
    service = PromptService(
        store,  # type: ignore[arg-type]
        factory,  # type: ignore[arg-type]
        max_concurrent_turns=3,
        parallel_enabled=True,
    )
    view_a, view_b = _View(), _View()
    res_a = await service.submit(cid, "chat-1", "alpha", view_a, background=True)
    res_b = await service.submit(cid, "chat-2", "beta", view_b, background=True)
    assert res_a.accepted is True and res_b.accepted is True

    key_a = SessionTurnKey(cid, "chat-1")
    key_b = SessionTurnKey(cid, "chat-2")
    task_a = service._running[key_a]
    task_b = service._running[key_b]
    await _wait_for(
        lambda: (
            key_a in service._backends
            and key_b in service._backends
            and cast(_BlockingBackend, service._backends[key_a]).started.is_set()
            and cast(_BlockingBackend, service._backends[key_b]).started.is_set()
        )
    )
    backend_a = cast(_BlockingBackend, service._backends[key_a])
    backend_b = cast(_BlockingBackend, service._backends[key_b])
    assert backend_a is not backend_b

    assert service.cancel(cid, "chat-2") is True

    assert backend_b.cancelled is True
    assert backend_a.cancelled is False
    await _wait_for(lambda: not service.is_local_running(cid, "chat-2"))
    assert service.is_local_running(cid, "chat-1") is True
    assert task_a.done() is False

    backend_a.release.set()
    await asyncio.gather(task_a, task_b)

    assert view_a.finished  # A completed normally
    assert view_b.errors  # B ended cancelled


async def test_reconcile_a_does_not_touch_b() -> None:
    cid = conv(1)
    store = _Store({"chat-1": _session("chat-1", "ses_a"), "chat-2": _session("chat-2", "ses_b")})
    factory = _BlockingFactory()
    client = _ServerClient({"ses_a": "busy"})
    service = PromptService(
        store,  # type: ignore[arg-type]
        factory,  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
        max_concurrent_turns=3,
        parallel_enabled=True,
    )

    # Only B is running; A is stale on the server (busy, no local task).
    view_b = _View()
    res_b = await service.submit(cid, "chat-2", "beta", view_b, background=True)
    assert res_b.accepted is True
    key_b = SessionTurnKey(cid, "chat-2")
    task_b = service._running[key_b]
    await _wait_for(
        lambda: (
            key_b in service._backends
            and cast(_BlockingBackend, service._backends[key_b]).started.is_set()
        )
    )
    backend_b = cast(_BlockingBackend, service._backends[key_b])

    result = await service.reconcile(cid, "chat-1")

    assert result.aborted_stale is True
    assert client.aborted == ["ses_a"]  # ONLY A's server turn was aborted
    assert service.is_local_running(cid, "chat-2") is True
    assert backend_b.cancelled is False
    assert cast(_BlockingBackend, service._backends[key_b]) is backend_b

    backend_b.release.set()
    await task_b
    assert view_b.finished
