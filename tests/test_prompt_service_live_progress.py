"""PromptService integration with live-progress backends.

Covers the Phase 2 contract:
  - the elapsed-time ticker runs ONLY for backends without live progress;
  - ``on_progress`` is forwarded only to live backends;
  - the session id is persisted from ``AIBackendResult.session_id`` with no
    stdout regex fallback.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest

from frontends.telegram.strings import TELEGRAM_STRINGS
from services.ai_backend import AIBackendResult
from services.chat_view import ConversationKey
from services.opencode_server.errors import OpenCodeStreamError
from services.prompt_service import PromptService
from services.session_store import SessionInfo
from tests.conversation_keys import conv

SID = "ses_live123"


def _session(real_id: str | None) -> SessionInfo:
    return SessionInfo(
        name="default",
        real_id=real_id,
        title="default",
        created="",
        last_used=None,
        prompt_count=0,
    )


class _Store:
    def __init__(self, active: SessionInfo | None = None) -> None:
        self.active = active
        self.updated: list[tuple[ConversationKey, str]] = []
        self.increments = 0

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return "test/model"

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo | None:
        return self.active

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        if self.active is not None and self.active.name == name:
            return self.active
        return None

    async def get_chat_setting(
        self, conversation_id: ConversationKey, key: str, default: Any = None
    ) -> Any:
        return default

    async def increment_prompt_count(self, conversation_id: ConversationKey) -> int:
        self.increments += 1
        return self.increments

    async def increment_prompt_count_for(
        self, conversation_id: ConversationKey, name: str
    ) -> int:
        self.increments += 1
        return self.increments

    async def update_session_id(self, conversation_id: ConversationKey, real_id: str) -> None:
        self.updated.append((conversation_id, real_id))

    async def update_session_id_for(
        self, conversation_id: ConversationKey, name: str, real_id: str
    ) -> bool:
        if self.active is None or self.active.name != name:
            return False
        if self.active.real_id == real_id or self.active.real_id:
            return False
        self.updated.append((conversation_id, real_id))
        from dataclasses import replace

        self.active = replace(self.active, real_id=real_id)
        return True


class _Handle:
    def __init__(self, view: _View) -> None:
        self._view = view
        self.updates: list[str] = []
        self.finished: list[str] = []
        self.errors: list[str] = []
        self.second_update = asyncio.Event()

    async def update(self, text: str) -> None:
        self.updates.append(text)
        self._view.first_update.set()
        if len(self.updates) >= 2:
            self.second_update.set()

    async def finish(self, text: str) -> None:
        self.finished.append(text)

    async def error(self, text: str) -> None:
        self.errors.append(text)


class _View:
    source_label = "test"
    strings = TELEGRAM_STRINGS

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.deltas: list[str] = []
        self.first_update = asyncio.Event()

    async def send(self, text: str) -> bool:
        self.sent.append(text)
        return True

    async def start_progress(self) -> _Handle:
        self.handle = _Handle(self)
        return self.handle


class _DeltaHandle(_Handle):
    async def delta(self, text: str) -> None:
        self._view.deltas.append(text)


class _DeltaView(_View):
    async def start_progress(self) -> _DeltaHandle:
        self.handle = _DeltaHandle(self)
        return self.handle


_WAIT_TIMEOUT = 1.0
_NO_TICK_TIMEOUT = 0.05


class _Backend:
    def __init__(
        self,
        *,
        live: bool,
        result: AIBackendResult,
        gate: asyncio.Event | None = None,
    ) -> None:
        self.supports_live_progress = live
        self._result = result
        self._gate = gate
        self.received_on_progress: Any = None
        self.received_on_delta: Any = None
        self.received_kwargs: set[str] = set()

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
        self.received_on_progress = on_progress
        self.received_on_delta = on_delta
        if on_progress is not None:
            self.received_kwargs.add("on_progress")
        if on_delta is not None:
            self.received_kwargs.add("on_delta")
        if on_progress is not None:
            await on_progress("texto en vivo")
        if on_delta is not None:
            await on_delta("delta en vivo")
        if self._gate is not None:
            await asyncio.wait_for(self._gate.wait(), timeout=_WAIT_TIMEOUT)
        return self._result

    def cancel(self) -> None:
        return None


class _Factory:
    def __init__(self, backend: _Backend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> _Backend:
        return self._backend


async def _run(service: PromptService, cid: ConversationKey, view: Any, text: str = "hola") -> str:
    ctx = await service._capture_turn_context(cid, "default")
    return await service.execute(ctx, text, view)


async def test_live_backend_replaces_the_ticker(monkeypatch) -> None:
    import services.prompt_service as prompt_service

    monkeypatch.setattr(prompt_service, "PROGRESS_UPDATE_INTERVAL", 0.01)
    release = asyncio.Event()
    backend = _Backend(
        live=True,
        result=AIBackendResult(stdout="listo"),
        gate=release,
    )
    view = _View()
    service = PromptService(
        session_store=_Store(_session(None)), provider_factory=_Factory(backend)
    )

    run_task = asyncio.create_task(_run(service, conv(1), view))
    try:
        await asyncio.wait_for(view.first_update.wait(), timeout=_WAIT_TIMEOUT)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                view.handle.second_update.wait(), timeout=_NO_TICK_TIMEOUT
            )
    finally:
        release.set()
    await asyncio.wait_for(run_task, timeout=_WAIT_TIMEOUT)

    # Only the live callback touched the placeholder: no "(Ns)" ticker.
    assert view.handle.updates == ["texto en vivo"]
    assert backend.received_on_progress is not None


async def test_cli_backend_keeps_the_ticker(monkeypatch) -> None:
    import services.prompt_service as prompt_service

    monkeypatch.setattr(prompt_service, "PROGRESS_UPDATE_INTERVAL", 0.01)
    view = _View()
    backend = _Backend(
        live=False,
        result=AIBackendResult(stdout="listo"),
        gate=view.first_update,
    )
    service = PromptService(
        session_store=_Store(_session(None)), provider_factory=_Factory(backend)
    )

    await _run(service, conv(1), view)

    assert backend.received_on_progress is None
    assert view.handle.updates
    assert all("procesando" in text for text in view.handle.updates)


async def test_final_text_is_delivered_and_placeholder_finishes() -> None:
    backend = _Backend(live=True, result=AIBackendResult(stdout="Respuesta final"))
    view = _View()
    service = PromptService(
        session_store=_Store(_session("ses_existing")), provider_factory=_Factory(backend)
    )

    await _run(service, conv(1), view)

    assert view.sent == ["Respuesta final"]
    assert view.handle.finished == ["\u2705 Completado."]


class _FailingBackend(_Backend):
    async def execute(self, *args: Any, **kwargs: Any) -> AIBackendResult:
        raise OpenCodeStreamError("El turno no terminó a tiempo.")


async def test_backend_failure_replaces_the_placeholder_and_reraises() -> None:
    view = _View()
    service = PromptService(
        session_store=_Store(_session(None)),
        provider_factory=_Factory(_FailingBackend(live=True, result=AIBackendResult())),
    )

    with pytest.raises(OpenCodeStreamError):
        await _run(service, conv(1), view)

    assert view.handle.errors
    assert view.handle.errors[0].startswith("\u274c Error:")
    assert not view.handle.finished


async def test_session_id_is_not_scraped_from_stdout() -> None:
    store = _Store(_session(None))
    backend = _Backend(
        live=True,
        result=AIBackendResult(stdout=f"texto con {SID} adentro", session_id=None),
    )
    service = PromptService(session_store=store, provider_factory=_Factory(backend))

    await _run(service, conv(1), _View())

    assert store.updated == []


async def test_session_id_from_result_is_persisted() -> None:
    store = _Store(_session(None))
    backend = _Backend(
        live=True,
        result=AIBackendResult(stdout="listo", session_id=SID),
    )
    service = PromptService(session_store=store, provider_factory=_Factory(backend))

    await _run(service, conv(1), _View())

    assert store.updated == [(conv(1), SID)]


async def test_unapplied_permission_decision_is_visible_not_a_silent_success() -> None:
    """#12: a reply the server never accepted must be explicit to the user."""
    backend = _Backend(
        live=True,
        result=AIBackendResult(
            stdout="Respuesta final",
            permission_reply_not_accepted=True,
        ),
    )
    view = _View()
    service = PromptService(
        session_store=_Store(_session("ses_existing")),
        provider_factory=_Factory(backend),
    )

    await _run(service, conv(1), view)

    assert view.sent == [f"Respuesta final\n\n{TELEGRAM_STRINGS.permission_not_accepted_notice}"]
    assert view.handle.finished == []
    assert view.handle.errors == [
        "\u26a0\ufe0f La decisi\u00f3n de permiso no se aplic\u00f3 en el servidor."
    ]


async def test_live_backend_with_delta_handle_streams_deltas_and_keeps_final_text() -> None:
    backend = _Backend(live=True, result=AIBackendResult(stdout="Respuesta final"))
    view = _DeltaView()
    service = PromptService(
        session_store=_Store(_session("ses_existing")), provider_factory=_Factory(backend)
    )

    await _run(service, conv(1), view)

    assert "on_delta" in backend.received_kwargs
    assert backend.received_on_delta is not None
    assert view.deltas == ["delta en vivo"]
    assert view.handle.updates == ["texto en vivo"]
    assert view.sent == ["Respuesta final"]
    assert view.handle.finished == ["\u2705 Completado."]


async def test_live_backend_without_delta_handle_does_not_pass_on_delta() -> None:
    backend = _Backend(live=True, result=AIBackendResult(stdout="listo"))
    view = _View()
    service = PromptService(
        session_store=_Store(_session("ses_existing")), provider_factory=_Factory(backend)
    )

    await _run(service, conv(1), view)

    assert backend.received_on_delta is None
    assert "on_delta" not in backend.received_kwargs
    assert "on_progress" in backend.received_kwargs


async def test_cli_backend_never_receives_on_delta_even_with_delta_handle(monkeypatch) -> None:
    import services.prompt_service as prompt_service

    monkeypatch.setattr(prompt_service, "PROGRESS_UPDATE_INTERVAL", 0.01)
    view = _DeltaView()
    backend = _Backend(
        live=False, result=AIBackendResult(stdout="listo"), gate=view.first_update
    )
    service = PromptService(
        session_store=_Store(_session("ses_existing")), provider_factory=_Factory(backend)
    )

    await _run(service, conv(1), view)

    assert backend.received_on_delta is None
    assert "on_delta" not in backend.received_kwargs
    assert view.deltas == []
    assert view.handle.updates
    assert view.sent == ["listo"]
