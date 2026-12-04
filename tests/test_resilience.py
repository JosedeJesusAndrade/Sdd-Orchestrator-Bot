"""Resilience tests: the app must never be stuck/partial/busy after a restart.

Failure scenarios covered:
  1. disconnect with a running prompt  -> the server turn is aborted;
  2. restart/re-open with a busy server -> the stale turn is aborted and the
     real history is loaded;
  3. reconnect                          -> the real history replaces a static
     partial snapshot;
  4. sending while busy                 -> a clear UX notice, never a freeze.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import flet as ft
import pytest

from flet_app.flet_chat_view import render_history
from flet_app.resilience import BUSY_NOTICE, DisconnectGuard, busy_notice
from frontends.telegram.strings import TELEGRAM_STRINGS
from services.agent_sessions import Message
from services.prompt_service import PromptService, ReconcileResult, SessionTurnKey
from services.session_store import SessionInfo, SessionStore
from tests.conversation_keys import conv

SID = "ses_resilience_1"


def _session(real_id: str | None = SID) -> SessionInfo:
    return SessionInfo(
        name="default",
        real_id=real_id,
        title="default",
        created="",
        last_used=None,
        prompt_count=0,
    )


class _Store:
    def __init__(self, active: SessionInfo | None) -> None:
        self.active = active

    async def get_active_session(self, conversation_id: Any) -> SessionInfo | None:
        return self.active

    async def get_session(self, conversation_id: Any, name: str) -> SessionInfo | None:
        if self.active is not None and self.active.name == name:
            return self.active
        return None


class _Workdir:
    async def resolve(self, conversation_id: Any) -> Any:
        return SimpleNamespace(path=Path(r"C:\project"))

    async def resolve_for(self, conversation_id: Any, session_name: str) -> Any:
        return SimpleNamespace(path=Path(r"C:\project"))


class _Client:
    """Scripted ``OpenCodeServerClient`` double (only the resilience surface)."""

    def __init__(
        self,
        *,
        status: str | None = None,
        abort_ok: bool = True,
        abort_clears: bool = True,
    ) -> None:
        self.status = status
        self.abort_ok = abort_ok
        # A REAL abort turns the turn idle; a test can opt out to simulate the
        # server accepting the request yet staying busy.
        self.abort_clears = abort_clears
        self.aborted: list[str] = []
        self.status_queries: list[str] = []
        self.history: list[dict[str, Any]] = []

    async def get_session_status(self, session_id: str, *, directory: Any = None) -> str | None:
        self.status_queries.append(session_id)
        return self.status

    async def abort(self, session_id: str, *, directory: Any = None) -> bool:
        self.aborted.append(session_id)
        if self.abort_ok and self.abort_clears:
            self.status = "idle"
        return self.abort_ok

    async def get_messages(
        self, session_id: str, limit: int = 50, *, directory: Any = None
    ) -> list[dict[str, Any]]:
        return self.history


class _Backend:
    def __init__(self) -> None:
        self.cancelled = 0

    def cancel(self) -> None:
        self.cancelled += 1


class _FakeStore:
    """Minimal store so a real ``execute`` can run in the disconnect test."""

    async def get_model(self, conversation_id: Any) -> str:
        return "test/model"

    async def get_active_session(self, conversation_id: Any) -> SessionInfo | None:
        return _session()

    async def get_session(self, conversation_id: Any, name: str) -> SessionInfo | None:
        return _session()

    async def get_chat_setting(self, conversation_id: Any, key: str, default: Any = None) -> Any:
        return default

    async def increment_prompt_count(self, conversation_id: Any) -> int:
        return 1

    async def increment_prompt_count_for(self, conversation_id: Any, name: str) -> int:
        return 1

    async def update_session_id(self, conversation_id: Any, real_id: str) -> None:
        return None

    async def update_session_id_for(
        self, conversation_id: Any, name: str, real_id: str
    ) -> bool:
        return False


class _Handle:
    async def update(self, text: str) -> None:
        return None

    async def finish(self, text: str) -> None:
        return None

    async def error(self, text: str) -> None:
        return None


class _View:
    source_label = "test"
    strings = TELEGRAM_STRINGS

    async def start_progress(self) -> _Handle:
        return _Handle()

    async def send(self, text: str) -> bool:
        return True


class _RaisingBackend:
    """A running backend that raises right after the UI disconnects."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self._stop = asyncio.Event()

    async def execute(self, **kwargs: Any) -> None:
        self.started.set()
        await self._stop.wait()
        raise RuntimeError("Aborted")

    def cancel(self) -> None:
        self._stop.set()


class _RaisingFactory:
    def __init__(self, backend: _RaisingBackend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None) -> _RaisingBackend:
        return self._backend


def _service(
    client: _Client,
    *,
    active: SessionInfo | None = None,
    attempts: int = 3,
    backoff: float = 1.0,
) -> PromptService:
    resolved = _session() if active is None else active
    return PromptService(
        session_store=_Store(resolved),  # type: ignore[arg-type]
        provider_factory=object(),  # type: ignore[arg-type]
        effective_workdir=_Workdir(),  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
        stale_abort_attempts=attempts,
        stale_abort_backoff_s=backoff,
    )


# 1. disconnect with a running prompt -> abort called -----------------------


async def test_disconnect_with_running_prompt_aborts_the_server_turn() -> None:
    client = _Client(status="busy")
    service = _service(client)
    key = conv(1)
    turn = SessionTurnKey(key, "default")
    backend = _Backend()
    # Simulate an in-flight prompt owned by this process.
    service._running[turn] = asyncio.current_task()  # type: ignore[assignment]
    service._backends[turn] = backend  # type: ignore[assignment]

    handled = await service.abort_on_disconnect(key, "default")

    assert handled is True
    assert backend.cancelled == 1
    assert client.aborted == [SID]
    # The server-abort clears the cached busy flag; ``_running`` is cleared by
    # the execute() finally when the cancelled task unwinds.
    assert service._server_busy.get(turn) is False


async def test_disconnect_abort_logs_info_not_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The abort-on-disconnect is an EXPECTED user action. Even though the
    # unwinding prompt raises (a dead page rejecting the final edit, the aborted
    # stream, ...), it must be reported as INFO ``prompt_aborted`` — the ERROR
    # stream is reserved for real prompt failures.
    client = _Client(status="busy")
    backend = _RaisingBackend()
    service = PromptService(
        session_store=_FakeStore(),
        provider_factory=_RaisingFactory(backend),  # type: ignore[arg-type]
        effective_workdir=_Workdir(),  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
    )
    key = conv(9)
    view: Any = _View()

    with caplog.at_level(logging.INFO, logger="opencode_bot.services.prompt_service"):
        ctx = await service._capture_turn_context(key, "default")
        task = asyncio.create_task(service.execute(ctx, "hola", view))
        await backend.started.wait()
        await service.abort_on_disconnect(key, "default")
        with pytest.raises(RuntimeError):
            await task

    events = [getattr(record, "event", "") for record in caplog.records]
    assert "prompt_error" not in events
    aborted = [
        record for record in caplog.records if getattr(record, "event", "") == "prompt_aborted"
    ]
    assert aborted, "the disconnect must log prompt_aborted"
    assert all(record.levelno == logging.INFO for record in aborted)
    assert all(getattr(record, "reason", "") == "disconnect" for record in aborted)


# 2. restart/re-open with a busy server -> reconcile + real history --------


async def test_reconcile_aborts_stale_busy_turn_and_loads_real_history() -> None:
    client = _Client(status="busy")
    client.history = [
        {
            "info": {"id": "m1", "role": "user", "time": {"created": 1}},
            "parts": [{"type": "text", "text": "hola"}],
        },
        {
            "info": {"id": "m2", "role": "assistant", "time": {"created": 2}},
            "parts": [{"type": "text", "text": "respuesta real"}],
        },
    ]
    service = _service(client)
    key = conv(1)

    result = await service.reconcile(key, "default")

    assert result.aborted_stale is True
    assert result.busy is False
    assert client.aborted == [SID]
    assert service.is_running(key, "default") is False

    messages = await service.load_server_history(key, "default")

    assert messages is not None
    assert [(m.role, m.text) for m in messages] == [
        ("user", "hola"),
        ("assistant", "respuesta real"),
    ]


async def test_reconcile_resets_local_when_abort_fails_and_server_stays_busy(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Hard cleanup: the server is busy with no local task, the abort FAILS and
    # the server STAYS busy after every retry. The reconcile must NOT leave the
    # local state stuck forever (the log-analysis bug: busy for ~17h until a
    # manual restart). After the bounded retries it RESETS the local flag and
    # records the residual server state as an ERROR.
    client = _Client(status="busy", abort_ok=False, abort_clears=False)
    service = _service(client, attempts=3, backoff=0.01)
    key = conv(1)

    with caplog.at_level(logging.INFO, logger="opencode_bot.services.prompt_service"):
        result = await service.reconcile(key, "default")

    assert result.aborted_stale is False
    assert result.busy is False
    # Bounded retries: exactly attempts abort calls, each followed by a re-check.
    assert client.aborted == [SID, SID, SID]
    assert len(client.status_queries) == 1 + 3  # initial probe + one per attempt
    # The local state is NOT stuck.
    assert service.is_running(key, "default") is False
    assert busy_notice(result) is None
    # ...and the real failure is recorded as an ERROR.
    errors = [
        record
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and getattr(record, "event", "") == "opencode_stale_abort_failed"
    ]
    assert len(errors) == 1
    assert getattr(errors[0], "server_status", None) == "busy"


async def test_reconcile_keeps_a_live_local_turn_untouched() -> None:
    client = _Client(status="busy")
    service = _service(client)
    key = conv(1)
    service._running[SessionTurnKey(key, "default")] = asyncio.current_task()  # type: ignore[assignment]

    result = await service.reconcile(key, "default")

    assert result.busy is True
    assert result.aborted_stale is False
    assert client.aborted == []


async def test_reconcile_with_idle_server_is_clean(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _Client(status="idle")
    service = _service(client)
    key = conv(1)

    with caplog.at_level(logging.INFO, logger="opencode_bot.services.prompt_service"):
        result = await service.reconcile(key, "default")

    assert result.busy is False
    assert result.aborted_stale is False
    assert client.aborted == []
    assert service.is_running(key, "default") is False
    assert busy_notice(result) is None
    # An idle server is not a failure: no ERROR record at all.
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


class _PerSessionClient:
    """Server double with independent busy state per OpenCode session id."""

    def __init__(self, busy_ids: set[str]) -> None:
        self._busy = dict.fromkeys(busy_ids, True)
        self.aborted: list[str] = []
        self.status_queries: list[str] = []

    async def get_session_status(
        self, session_id: str, *, directory: Any = None
    ) -> str | None:
        self.status_queries.append(session_id)
        return "busy" if self._busy.get(session_id) else "idle"

    async def abort(self, session_id: str, *, directory: Any = None) -> bool:
        self.aborted.append(session_id)
        self._busy[session_id] = False
        return True

    async def get_messages(
        self, session_id: str, limit: int = 50, *, directory: Any = None
    ) -> list[dict[str, Any]]:
        return []


async def test_reconcile_targets_named_session(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await store.create_session(cid, "chat-1")
    await store.create_session(cid, "chat-2")
    await store.update_session_id_for(cid, "chat-1", "ses_a")
    await store.update_session_id_for(cid, "chat-2", "ses_b")
    client = _Client(status="busy")
    service = PromptService(
        session_store=store,
        provider_factory=object(),  # type: ignore[arg-type]
        effective_workdir=_Workdir(),  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
        stale_abort_attempts=2,
        stale_abort_backoff_s=0.01,
    )

    result = await service.reconcile(cid, "chat-2")

    assert result.session_id == "ses_b"
    # Only the NAMED session's server id is probed/aborted; chat-1 is untouched.
    assert client.aborted == ["ses_b"]
    assert set(client.status_queries) == {"ses_b"}
    assert service.is_running(cid, "chat-2") is False
    assert service.is_running(cid, "chat-1") is False


async def test_reconnect_reconciles_each_session_and_clears_orphans(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await store.create_session(cid, "chat-1")
    await store.create_session(cid, "chat-2")
    await store.update_session_id_for(cid, "chat-1", "ses_a")
    await store.update_session_id_for(cid, "chat-2", "ses_b")
    client = _PerSessionClient({"ses_a", "ses_b"})
    service = PromptService(
        session_store=store,
        provider_factory=object(),  # type: ignore[arg-type]
        effective_workdir=_Workdir(),  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
        stale_abort_attempts=2,
        stale_abort_backoff_s=0.01,
    )

    # The reconnect loop reconciles every visible/known session (R-RES-01).
    for name in ("chat-1", "chat-2"):
        await service.reconcile(cid, name)

    # Each orphan was aborted once and nothing is left "loading"/busy.
    assert client.aborted == ["ses_a", "ses_b"]
    assert service.running_sessions(cid) == frozenset()
    assert service.is_running(cid, "chat-1") is False
    assert service.is_running(cid, "chat-2") is False


# 3. reconnect -> real history replaces a static partial --------------------


def test_render_history_replaces_a_stale_partial() -> None:
    partial = ft.Text("RESPUESTA PARCIAL CONGELADA")
    column = ft.Column(controls=[partial])

    rendered = render_history(
        column,
        [
            Message(id="m1", role="user", text="hola", timestamp=1),
            Message(id="m2", role="assistant", text="respuesta real", timestamp=2),
        ],
    )

    assert rendered == 2
    assert partial not in column.controls
    assert len(column.controls) == 2


# 4. sending while busy -> clear UX, never a freeze -------------------------


def test_busy_state_yields_a_clear_notice_not_a_freeze() -> None:
    assert busy_notice(ReconcileResult(busy=True)) == BUSY_NOTICE
    assert busy_notice(ReconcileResult(busy=False)) is None
    assert "sigue trabajando" in BUSY_NOTICE


# 5. transient blip vs real close -> only the close aborts (F5) -------------


async def test_disconnect_blip_does_not_abort_the_turn() -> None:
    aborts: list[int] = []

    async def abort() -> bool:
        aborts.append(1)
        return True

    guard = DisconnectGuard(abort, grace_s=0.05)

    await guard.on_disconnect()
    assert guard.armed is True
    # A quick reconnect (the Wi-Fi came back) disarms the pending abort.
    guard.disarm()
    await asyncio.sleep(0.1)

    assert aborts == []
    assert guard.armed is False


async def test_close_aborts_immediately_even_after_a_disconnect() -> None:
    aborts: list[int] = []

    async def abort() -> bool:
        aborts.append(1)
        return True

    guard = DisconnectGuard(abort, grace_s=10.0)

    await guard.on_disconnect()
    closed = await guard.on_close()

    assert closed is True
    assert aborts == [1]
    # The pending grace timer was cancelled: no second (orphan) abort later.
    await asyncio.sleep(0.02)
    assert aborts == [1]


async def test_disconnect_without_reconnect_aborts_after_grace() -> None:
    aborts: list[int] = []

    async def abort() -> bool:
        aborts.append(1)
        return True

    guard = DisconnectGuard(abort, grace_s=0.02)

    await guard.on_disconnect()
    assert aborts == []
    await asyncio.sleep(0.06)

    # No reconnect within the grace window -> a real disconnect -> abort.
    assert aborts == [1]
    assert guard.armed is False


# 6. the SSE connect wait is no longer aggressive ---------------------------


def test_sse_connect_timeout_default_is_not_aggressive() -> None:
    from core_config import OPENCODE_SSE_CONNECT_TIMEOUT
    from services.opencode_server_backend import CONNECT_WAIT

    # The old 2 s killed healthy first-turn warm-ups; the default must be in the
    # 5-10 s band, and the backend must use it.
    assert OPENCODE_SSE_CONNECT_TIMEOUT >= 5.0
    assert OPENCODE_SSE_CONNECT_TIMEOUT <= 10.0
    assert CONNECT_WAIT == OPENCODE_SSE_CONNECT_TIMEOUT
