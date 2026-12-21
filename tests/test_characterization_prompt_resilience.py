"""Characterization: PromptService reconcile/abort semantics against v1 status.

Focuses on gaps left by ``test_resilience``/``test_prompt_submit``: status
``retry`` counts as busy, absent/unsupported status, probe failures keep the
local truth, missing sessions reset cached state, and abort routing (workdir,
missing ids, transport failure, disconnect while idle).

The fake client only speaks the semantic client contract
(``get_session_status``/``abort``), so the assertions survive the v2 transport
rewrite unchanged.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.prompt_service import PromptService, ReconcileResult, SessionTurnKey
from services.session_store import SessionInfo
from tests.characterization_fixtures import V1_SESSION_ID, V1_WORKDIR
from tests.conversation_keys import conv

SID = V1_SESSION_ID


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
    def __init__(self, session: SessionInfo | None) -> None:
        self._session = session

    async def get_session(self, conversation_id: Any, name: str) -> SessionInfo | None:
        if self._session is not None and self._session.name == name:
            return self._session
        return None


class _Workdir:
    def __init__(self) -> None:
        self.resolved: list[tuple[str, str]] = []

    async def resolve_for(self, conversation_id: Any, session_name: str) -> WorkdirResolution:
        self.resolved.append((str(conversation_id), session_name))
        return WorkdirResolution(
            path=Path(V1_WORKDIR),
            source=WorkdirSource.ACTIVE_SESSION,
            mismatch=False,
        )


class _Client:
    def __init__(
        self,
        status: str | None = "idle",
        *,
        abort_ok: bool = True,
        abort_clears: bool = True,
        status_error: Exception | None = None,
        abort_error: Exception | None = None,
    ) -> None:
        self.status = status
        self.abort_ok = abort_ok
        self.abort_clears = abort_clears
        self.status_error = status_error
        self.abort_error = abort_error
        self.status_queries: list[tuple[str, Any]] = []
        self.aborted: list[tuple[str, Any]] = []

    async def get_session_status(self, session_id: str, *, directory: Any = None) -> str | None:
        self.status_queries.append((session_id, directory))
        if self.status_error is not None:
            raise self.status_error
        return self.status

    async def abort(self, session_id: str, *, directory: Any = None) -> bool:
        self.aborted.append((session_id, directory))
        if self.abort_error is not None:
            raise self.abort_error
        if self.abort_ok and self.abort_clears:
            self.status = "idle"
        return self.abort_ok


def _service(
    store: _Store,
    client: _Client | None,
    *,
    attempts: int = 2,
    workdir: _Workdir | None = None,
) -> PromptService:
    return PromptService(
        session_store=store,  # type: ignore[arg-type]
        provider_factory=object(),  # type: ignore[arg-type]
        effective_workdir=(workdir or _Workdir()),  # type: ignore[arg-type]
        server_client=client,  # type: ignore[arg-type]
        stale_abort_attempts=attempts,
        stale_abort_backoff_s=0.0,
    )


@pytest.mark.parametrize("status", ["busy", "retry"])
async def test_reconcile_treats_busy_and_retry_as_busy_and_aborts_orphan(
    status: str,
) -> None:
    client = _Client(status=status)
    workdir = _Workdir()
    service = _service(_Store(_session()), client, workdir=workdir)

    result = await service.reconcile(conv(1), "default")

    assert result.session_id == SID
    assert result.server_status == status
    assert result.aborted_stale is True
    assert result.busy is False
    assert client.aborted == [(SID, str(Path(V1_WORKDIR)))]
    assert service.is_running(conv(1), "default") is False


async def test_reconcile_local_running_with_retry_stays_busy_without_abort() -> None:
    client = _Client(status="retry")
    service = _service(_Store(_session()), client)
    key = SessionTurnKey(conv(1), "default")
    service._running[key] = asyncio.current_task()  # type: ignore[assignment]

    result = await service.reconcile(conv(1), "default")

    assert result.server_status == "retry"
    assert result.busy is True
    assert result.aborted_stale is False
    assert client.aborted == []
    assert service.is_running(conv(1), "default") is True


async def test_reconcile_without_server_client_uses_local_truth() -> None:
    service = _service(_Store(_session()), None)
    idle = await service.reconcile(conv(1), "default")
    assert idle == ReconcileResult(session_id=SID, busy=False)

    key = SessionTurnKey(conv(1), "default")
    service._running[key] = asyncio.current_task()  # type: ignore[assignment]
    running = await service.reconcile(conv(1), "default")
    assert running.busy is True


async def test_reconcile_missing_or_unbound_session_returns_empty_and_clears_cache() -> None:
    key = SessionTurnKey(conv(1), "default")

    for store in (_Store(None), _Store(_session(real_id=None))):
        client = _Client(status="busy")
        service = _service(store, client)
        service._server_busy[key] = True

        result = await service.reconcile(conv(1), "default")

        assert result == ReconcileResult()
        assert service.is_running(conv(1), "default") is False
        assert client.status_queries == []


async def test_reconcile_probe_failure_uses_local_truth_and_none_status_is_idle() -> None:
    failing = _Client(status_error=RuntimeError("status endpoint down"))
    service = _service(_Store(_session()), failing)
    assert (await service.reconcile(conv(1), "default")).busy is False

    key = SessionTurnKey(conv(1), "default")
    service._running[key] = asyncio.current_task()  # type: ignore[assignment]
    assert (await service.reconcile(conv(1), "default")).busy is True

    unsupported = _Client(status=None)
    other = _service(_Store(_session()), unsupported)
    result = await other.reconcile(conv(1), "default")
    assert result.session_id == SID
    assert result.server_status is None
    assert result.busy is False
    assert unsupported.aborted == []


async def test_abort_session_semantics_workdir_clear_and_failures() -> None:
    client = _Client()
    workdir = _Workdir()
    service = _service(_Store(_session()), client, workdir=workdir)
    key = SessionTurnKey(conv(1), "default")
    service._server_busy[key] = True

    assert await service.abort_session(conv(1), "default") is True
    assert client.aborted == [(SID, str(Path(V1_WORKDIR)))]
    assert service.is_running(conv(1), "default") is False
    assert workdir.resolved == [(str(conv(1)), "default")]

    # No server client / no real_id -> False without any transport call.
    assert await _service(_Store(_session()), None).abort_session(conv(1), "default") is False
    assert (
        await _service(_Store(_session(real_id=None)), client).abort_session(conv(1), "default")
        is False
    )

    # Transport failure -> False (best effort, never raises).
    failing = _Client(abort_error=RuntimeError("abort failed"))
    assert await _service(_Store(_session()), failing).abort_session(conv(1), "default") is False


async def test_abort_on_disconnect_without_local_turn_still_aborts_server_session() -> None:
    client = _Client()
    service = _service(_Store(_session()), client)

    handled = await service.abort_on_disconnect(conv(1), "default")

    assert handled is True
    assert client.aborted == [(SID, str(Path(V1_WORKDIR)))]
