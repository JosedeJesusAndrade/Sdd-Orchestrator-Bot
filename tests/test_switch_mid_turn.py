"""Tracer: switching mid-turn keeps the turn on its ORIGIN session (T6.5/T6.6).

The bug P1 fixes: a turn launched from ``chat-1`` used to follow the *displayed*
session, so switching to ``chat-2`` mid-turn could re-attribute the captured
``ses_`` and paint progress into the wrong conversation. These are the
end-to-end tracers for R-TURN-01, R-UI-02, R-UI-03 and R-UI-05:

* persistence and render stay on ``chat-1`` even after the user shows ``chat-2``;
* cancelling the displayed session never touches another session's turn.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import flet as ft

from flet_app.data.session_switch import SessionSwitcher
from flet_app.data.sidebar import SidebarSnapshot
from flet_app.data.state import LoadReady
from flet_app.main import mount_session_column, select_session_and_mount
from flet_app.screens.chat_screen import build_chat_screen
from flet_app.session_views import SessionViewRegistry
from services.agent_sessions import Message
from services.ai_backend import AIBackendResult
from services.prompt_service import PromptService
from services.session_store import SessionStore
from tests.conversation_keys import conv

_REPO = str(Path(__file__).resolve().parents[1])
SID = "ses_origin1"


class _BlockingBackend:
    """Backend that starts a turn and waits for an explicit release."""

    supports_live_progress = False

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False
        self.session_ids: list[str | None] = []

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: Any = None,
        on_progress: Any = None,
        on_delta: Any = None,
    ) -> AIBackendResult:
        self.session_ids.append(session_id)
        self.started.set()
        await self.release.wait()
        if self.cancelled:
            return AIBackendResult(stdout="", cancelled=True, session_id=SID)
        return AIBackendResult(stdout="respuesta de A\n", session_id=SID)

    def cancel(self) -> None:
        self.cancelled = True
        self.release.set()


class _Factory:
    def __init__(self, backend: _BlockingBackend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> _BlockingBackend:
        return self._backend


class _FakePage:
    def __init__(self) -> None:
        self.update_calls = 0

    def update(self, *controls: ft.Control) -> None:
        self.update_calls += 1


def _registry() -> SessionViewRegistry:
    return SessionViewRegistry(cast(ft.Page, _FakePage()))


def _service(store: SessionStore, backend: _BlockingBackend) -> PromptService:
    return PromptService(session_store=store, provider_factory=_Factory(backend))


async def _two_sessions(store: SessionStore, cid: Any) -> None:
    await store.create_session(cid, "chat-1")
    await store.create_session(cid, "chat-2")
    await store.switch_session(cid, "chat-1")


async def test_progress_renders_in_origin_not_displayed(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await _two_sessions(store, cid)
    backend = _BlockingBackend()
    service = _service(store, backend)
    registry = _registry()
    chat = build_chat_screen(model="deepseek/deepseek-flash", workdir=_REPO)

    # The user is viewing chat-1 and sends there.
    chat.set_conversation(registry.column_for("chat-1"))
    view_origin = registry.view_for("chat-1")
    ctx = await service._capture_turn_context(cid, "chat-1")

    task = asyncio.create_task(service.execute(ctx, "hola A", view_origin))
    await backend.started.wait()

    # Mid-turn the user navigates to chat-2 (read-only switch).
    chat.set_conversation(registry.column_for("chat-2"))
    origin_column = registry.column_for("chat-1")
    displayed_column = registry.column_for("chat-2")
    assert chat.conversation_holder.content is displayed_column

    backend.release.set()
    await task

    # 1) The captured ses_ is persisted to the ORIGIN, never the displayed one.
    chat_1 = await store.get_session(cid, "chat-1")
    chat_2 = await store.get_session(cid, "chat-2")
    assert chat_1 is not None and chat_1.real_id == SID
    assert chat_2 is not None and chat_2.real_id is None

    # 2) Progress + response landed in the ORIGIN column, not the displayed one.
    assert origin_column.controls
    assert displayed_column.controls == []

    # 3) Returning to chat-1 shows its progress/response.
    chat.set_conversation(registry.column_for("chat-1"))
    assert chat.conversation_holder.content is origin_column
    assert origin_column.controls


async def test_cancel_targets_displayed_only(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await _two_sessions(store, cid)
    backend = _BlockingBackend()
    service = _service(store, backend)
    registry = _registry()
    view_origin = registry.view_for("chat-1")

    ctx = await service._capture_turn_context(cid, "chat-1")
    task = asyncio.create_task(service.execute(ctx, "hola A", view_origin))
    await backend.started.wait()

    # Displayed session is chat-2 (no turn): cancelling it is a no-op.
    displayed = "chat-2"
    assert service.cancel(cid, displayed) is False
    assert backend.cancelled is False
    assert service.is_local_running(cid, "chat-1") is True

    # Showing chat-1 and cancelling stops ONLY its turn.
    displayed = "chat-1"
    assert service.cancel(cid, displayed) is True
    await task

    assert backend.cancelled is True
    assert service.is_local_running(cid, "chat-1") is False


async def test_returning_to_a_running_session_preserves_progress(tmp_path: Path) -> None:
    """F-P4: select_session -> mount_session must not wipe an in-flight session.

    The draft has no ``real_id`` yet, so the history loader returns ``[]``. The
    real ``select_session_and_mount`` path must mount the live column and keep
    the progress placeholder/user bubble instead of calling ``chat.reset()``.
    """
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await _two_sessions(store, cid)
    backend = _BlockingBackend()
    service = _service(store, backend)
    registry = _registry()
    page = _FakePage()
    chat = build_chat_screen(model="deepseek/deepseek-flash", workdir=_REPO)

    # chat-1 starts a turn while the user looks at chat-2.
    await store.switch_session(cid, "chat-1")
    ctx = await service._capture_turn_context(cid, "chat-1")
    view_origin = registry.view_for("chat-1")
    task = asyncio.create_task(service.execute(ctx, "hola A", view_origin))
    await backend.started.wait()
    chat.set_conversation(registry.column_for("chat-2"))

    origin_column = registry.column_for("chat-1")
    progress_before = len(origin_column.controls)
    assert progress_before > 0

    snapshot = SidebarSnapshot(
        expanded=False,
        sessions=(),
        active_real_id=None,
        workdir=_REPO,
        model="deepseek/deepseek-flash",
        state=LoadReady(None),
        error=None,
        profile_name="Ana",
        active_name="chat-1",
    )

    class _FakeSidebar:
        @property
        def snapshot(self) -> SidebarSnapshot:
            return snapshot

        async def select(self, name: str) -> SidebarSnapshot:
            return snapshot

    async def _load_history(name: str) -> list[Any]:
        return []

    async def _refresh() -> None:
        return None

    dismissed: list[bool] = []

    def _mount(name: str, messages: Any) -> None:
        mount_session_column(
            name,
            messages,
            registry=registry,
            chat=chat,
            prompt_service=service,
            conversation_id=cid,
            after_mount=page.update,
        )

    switcher = SessionSwitcher(_FakeSidebar(), _load_history)
    await select_session_and_mount(
        "chat-1",
        switcher=switcher,
        mount=_mount,
        refresh_after_select=_refresh,
        on_dismiss=lambda: dismissed.append(True),
    )

    # The live column is mounted and its in-flight progress survived the mount.
    assert chat.conversation_holder.content is origin_column
    assert len(origin_column.controls) == progress_before
    assert dismissed == [True]

    backend.release.set()
    await task


async def test_returning_to_a_running_session_with_prior_history_keeps_progress(
    tmp_path: Path,
) -> None:
    """F-P4 residual: a running session with PRIOR turns must not re-render.

    The fetched history is NON-empty (the session already had turns), so the old
    ``if history`` branch would call ``render_history`` -> ``controls.clear()``
    and wipe the in-flight placeholder/user bubble. The real
    ``select_session_and_mount`` path must keep the identical live controls.
    """
    store = SessionStore(tmp_path / "sessions.json")
    cid = conv(1)
    await _two_sessions(store, cid)
    backend = _BlockingBackend()
    service = _service(store, backend)
    registry = _registry()
    chat = build_chat_screen(model="deepseek/deepseek-flash", workdir=_REPO)

    # chat-1 starts a turn while the user looks at chat-2.
    await store.switch_session(cid, "chat-1")
    ctx = await service._capture_turn_context(cid, "chat-1")
    view_origin = registry.view_for("chat-1")
    task = asyncio.create_task(service.execute(ctx, "hola A", view_origin))
    await backend.started.wait()
    chat.set_conversation(registry.column_for("chat-2"))

    origin_column = registry.column_for("chat-1")
    live_controls = [id(control) for control in origin_column.controls]
    assert live_controls

    prior_history = [
        Message(id="m-1", role="user", text="turno previo", timestamp=1),
        Message(id="m-2", role="assistant", text="respuesta previa", timestamp=2),
    ]

    snapshot = SidebarSnapshot(
        expanded=False,
        sessions=(),
        active_real_id=None,
        workdir=_REPO,
        model="deepseek/deepseek-flash",
        state=LoadReady(None),
        error=None,
        profile_name="Ana",
        active_name="chat-1",
    )

    class _FakeSidebar:
        @property
        def snapshot(self) -> SidebarSnapshot:
            return snapshot

        async def select(self, name: str) -> SidebarSnapshot:
            return snapshot

    async def _load_history(name: str) -> list[Message]:
        return prior_history

    async def _refresh() -> None:
        return None

    def _mount(name: str, messages: Any) -> None:
        mount_session_column(
            name,
            messages,
            registry=registry,
            chat=chat,
            prompt_service=service,
            conversation_id=cid,
            after_mount=lambda: None,
        )

    switcher = SessionSwitcher(_FakeSidebar(), _load_history)
    await select_session_and_mount(
        "chat-1",
        switcher=switcher,
        mount=_mount,
        refresh_after_select=_refresh,
        on_dismiss=lambda: None,
    )

    # The live column is mounted and its IDENTICAL in-flight controls survived:
    # the non-empty history was NOT re-rendered over them.
    assert chat.conversation_holder.content is origin_column
    assert [id(control) for control in origin_column.controls] == live_controls

    backend.release.set()
    await task
