"""Admin ``/session_preview`` handler test (T4.2 / R-LEAK-01).

Drives the real handler with container fakes only: the preview must render from
``session_service.list_with_discovered`` / ``discover`` and the ``session_store``
active pointer, never from a direct ``persistence``/``opencode`` import.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from frontends.telegram.keys import telegram_key
from handlers.admin import session_preview_command
from services.session_service import DiscoveredSession, SessionListSnapshot
from services.session_store import SessionInfo
from tests.handler_fakes import (
    CHAT_ID,
    FakeMessage,
    FakeSender,
    gateway_container,
    make_context,
    make_update,
)


def _info(
    name: str = "work",
    real_id: str | None = "ses_abcdef1234567890",
    *,
    prompt_count: int = 0,
    is_active: bool = False,
) -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="2026-05-19T00:00:00",
        last_used=None,
        prompt_count=prompt_count,
        is_active=is_active,
    )


class FakeSessionService:
    def __init__(
        self,
        snapshot: SessionListSnapshot,
        *,
        discovered: list[DiscoveredSession] | None = None,
        discover_error: Exception | None = None,
    ) -> None:
        self._snapshot = snapshot
        self._discovered = list(discovered or [])
        self._discover_error = discover_error
        self.list_keys: list[Any] = []
        self.discover_keys: list[Any] = []

    async def list_with_discovered(self, conversation_id: Any) -> SessionListSnapshot:
        self.list_keys.append(conversation_id)
        return self._snapshot

    async def discover(self, conversation_id: Any) -> list[DiscoveredSession]:
        self.discover_keys.append(conversation_id)
        if self._discover_error is not None:
            raise self._discover_error
        return self._discovered


class FakeStore:
    def __init__(self, active: SessionInfo | None) -> None:
        self._active = active

    async def get_active_session(self, conversation_id: Any) -> SessionInfo | None:
        return self._active


def _container(
    service: FakeSessionService,
    store: FakeStore,
    sender: FakeSender,
) -> Any:
    return gateway_container(
        SimpleNamespace(session_service=service), message_sender=sender
    )


async def test_session_preview_renders_from_container_services() -> None:
    info = _info(prompt_count=7)
    snapshot = SessionListSnapshot(sessions=(info,), unadopted=())
    service = FakeSessionService(
        snapshot,
        discovered=[
            DiscoveredSession(id="ses_oc1", title="OpenCode one"),
            DiscoveredSession(id="ses_oc2", title="OpenCode two"),
        ],
    )
    sender = FakeSender()
    context = make_context(_container(service, FakeStore(info), sender))

    await session_preview_command(make_update(FakeMessage()), context)

    key = telegram_key(CHAT_ID)
    assert service.list_keys == [key]
    assert service.discover_keys == [key]

    assert len(sender.formatted) == 1
    chat_id, text = sender.formatted[0]
    assert chat_id == CHAT_ID
    assert "*Sesiones del Bot*" in text
    assert "*work*" in text
    assert "ses_abcdef1234567890"[:20] + "..." in text
    assert "prompts: 7" in text
    assert "*Sesiones OpenCode (raw)*" in text
    assert "ses_oc1" in text
    assert "OpenCode one" in text


async def test_session_preview_reports_when_no_sessions_exist() -> None:
    service = FakeSessionService(SessionListSnapshot(sessions=(), unadopted=()))
    sender = FakeSender()
    context = make_context(_container(service, FakeStore(None), sender))

    await session_preview_command(make_update(FakeMessage()), context)

    assert len(sender.formatted) == 1
    assert "No hay sesiones mapeadas" in sender.formatted[0][1]


async def test_session_preview_degrades_gracefully_on_discovery_error() -> None:
    info = _info()
    service = FakeSessionService(
        SessionListSnapshot(sessions=(info,), unadopted=()),
        discover_error=RuntimeError("boom"),
    )
    sender = FakeSender()
    context = make_context(_container(service, FakeStore(info), sender))

    await session_preview_command(make_update(FakeMessage()), context)

    assert len(sender.formatted) == 1
    assert "Error: boom" in sender.formatted[0][1]
