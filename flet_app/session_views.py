"""Per-session render models for the Flet chat (P1 R-UI-03/05).

Each bot session (its stable handle / ``name``) gets its OWN conversation
``ft.Column`` and its OWN :class:`FletChatView` bound to that name. Only the
DISPLAYED session's column is mounted in the chat screen; every other column
stays detached. A background turn therefore writes into a detached column and
can never paint over a different, currently visible session.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

import flet as ft

from flet_app.core.design_system import DS
from flet_app.flet_chat_view import FletChatView

if TYPE_CHECKING:
    from services.conversation import ConversationKey


class RunningPort(Protocol):
    """The subset of ``PromptService`` the composer state reads."""

    def is_running(self, conversation_id: ConversationKey, session_name: str) -> bool: ...


def _new_column(name: str) -> ft.Column:
    """Build one scrollable conversation column (same shape as the screen).

    ``key`` is the session handle: it keeps each session's column a distinct
    Flet control (a structurally equal, keyless column would make the holder
    content assignment a no-op) and gives Flutter a stable identity per session.
    """
    return ft.Column(
        key=name,
        controls=[],
        spacing=DS.spacing.chat_turn_gap,
        scroll=ft.ScrollMode.AUTO,
        auto_scroll=True,
        expand=True,
    )


class SessionViewRegistry:
    """Lazily build and cache one column + one view per session name."""

    def __init__(self, page: ft.Page) -> None:
        self._page = page
        self._columns: dict[str, ft.Column] = {}
        self._views: dict[str, FletChatView] = {}

    def column_for(self, name: str) -> ft.Column:
        """Return (creating lazily) the isolated column for ``name``."""
        column = self._columns.get(name)
        if column is None:
            column = _new_column(name)
            self._columns[name] = column
        return column

    def view_for(self, name: str) -> FletChatView:
        """Return (creating lazily) the view bound to ``name`` and its column."""
        view = self._views.get(name)
        if view is None:
            view = FletChatView(self._page, self.column_for(name), name)
            self._views[name] = view
        return view

    def reset(self, name: str) -> None:
        """Drop a session's rendered turns; its view is rebuilt on next use."""
        column = self._columns.get(name)
        if column is not None:
            column.controls.clear()
        self._views.pop(name, None)

    def known(self) -> frozenset[str]:
        """Names that already have a column or view (diagnostics/tests)."""
        return frozenset(self._columns) | frozenset(self._views)


def composer_running(
    prompt_service: RunningPort,
    conversation_id: ConversationKey,
    session_name: str | None,
) -> bool:
    """True only when the DISPLAYED session has a turn in flight (R-UI-01)."""
    if session_name is None:
        return False
    return prompt_service.is_running(conversation_id, session_name)


class ActiveTurns:
    """Frontend-local set of sessions with a turn in flight (R-FLET-03/05).

    With the turn owned by the SERVER, the Flet client does not know the core's
    running map; it learns about turns from the SSE stream (``turn.started`` ->
    add, terminal -> discard) and from an accepted ``submit``. This tracker keeps
    the composer's cancel button and the "returning to a running session" mount
    rule working exactly like the old in-process port, without importing the core.
    """

    def __init__(self) -> None:
        self._names: set[str] = set()

    def add(self, session_name: str) -> None:
        """Mark ``session_name`` as running (idempotent)."""
        if session_name:
            self._names.add(session_name)

    def discard(self, session_name: str) -> None:
        """Clear ``session_name`` once its turn reached a terminal (idempotent)."""
        self._names.discard(session_name)

    def clear(self) -> None:
        """Forget every tracked turn (fresh load / resync)."""
        self._names.clear()

    def is_running(self, conversation_id: ConversationKey, session_name: str) -> bool:
        """Whether ``session_name`` has an in-flight turn."""
        return session_name in self._names

    def is_local_running(self, conversation_id: ConversationKey, session_name: str) -> bool:
        """Alias kept for ``mount_session_column``'s structural port."""
        return session_name in self._names

    def running_sessions(self, conversation_id: ConversationKey) -> frozenset[str]:
        """The currently tracked running session names."""
        return frozenset(self._names)
