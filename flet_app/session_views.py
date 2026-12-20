"""Per-session render models for the Flet chat (P1 R-UI-03/05; D9 LRU).

Each bot session (its stable handle / ``name``) gets its OWN conversation
``ft.ListView`` and its OWN :class:`FletChatView` bound to that name. Only the
DISPLAYED session's conversation is mounted in the chat screen; every other
conversation stays detached. A background turn therefore writes into a detached
control and can never paint over a different, currently visible session.

The registry is a bounded LRU cache: at most ``max_sessions`` sessions keep a
conversation control + view. The currently displayed session and sessions with
an in-flight turn are protected from eviction (the cache may temporarily exceed
the cap when every cached session is protected). Evicting a session drops its
controls so returning to it rebuilds/reconciles from cached or server history.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

import flet as ft

from flet_app.core.design_system import DS
from flet_app.flet_chat_view import FletChatView

if TYPE_CHECKING:
    from services.conversation import ConversationKey

#: Maximum sessions kept (conversation control + view) in the registry.
MAX_CACHED_SESSIONS = 8


class RunningPort(Protocol):
    """The subset of ``PromptService`` the composer state reads."""

    def is_running(self, conversation_id: ConversationKey, session_name: str) -> bool: ...


def _new_column(name: str) -> ft.ListView:
    """Build one scrollable conversation list (same shape as the screen).

    ``key`` is the session handle: it keeps each session's control a distinct
    Flet control (a structurally equal, keyless control would make the holder
    content assignment a no-op) and gives Flutter a stable identity per session.
    ``build_controls_on_demand`` keeps the chat bounded for long histories while
    preserving auto-scroll and the turn spacing.
    """
    return ft.ListView(
        key=name,
        controls=[],
        spacing=DS.spacing.chat_turn_gap,
        scroll=ft.ScrollMode.AUTO,
        auto_scroll=True,
        build_controls_on_demand=True,
        expand=True,
    )


class SessionViewRegistry:
    """Lazily build and LRU-cache one conversation + view per session name."""

    def __init__(
        self,
        page: ft.Page,
        *,
        max_sessions: int = MAX_CACHED_SESSIONS,
        protected: Callable[[str], bool] | None = None,
        on_evict: Callable[[str], None] | None = None,
    ) -> None:
        self._page = page
        self._max_sessions = max(1, int(max_sessions))
        self._protected = protected
        self._on_evict = on_evict
        self._columns: OrderedDict[str, ft.ListView] = OrderedDict()
        self._views: dict[str, FletChatView] = {}

    def _is_protected(self, name: str) -> bool:
        if self._protected is None:
            return False
        return bool(self._protected(name))

    def _drop(self, name: str) -> None:
        self._columns.pop(name, None)
        self._views.pop(name, None)
        if self._on_evict is not None:
            self._on_evict(name)

    def _evict_lru(self, *, keep: str) -> None:
        while len(self._columns) > self._max_sessions:
            victim = next(
                (
                    candidate
                    for candidate in self._columns
                    if candidate != keep and not self._is_protected(candidate)
                ),
                None,
            )
            if victim is None:
                return
            self._drop(victim)

    def column_for(self, name: str) -> ft.ListView:
        """Return (creating lazily) the isolated conversation for ``name``."""
        column = self._columns.get(name)
        if column is None:
            column = _new_column(name)
            self._columns[name] = column
        self._columns.move_to_end(name)
        self._evict_lru(keep=name)
        return column

    def view_for(self, name: str) -> FletChatView:
        """Return (creating lazily) the view bound to ``name`` and its column."""
        view = self._views.get(name)
        if view is None:
            column = self.column_for(name)
            view = FletChatView(self._page, column, name)
            self._views[name] = view
        else:
            self._columns.move_to_end(name)
        return view

    def reset(self, name: str) -> None:
        """Drop a session's rendered turns; its view is rebuilt on next use."""
        column = self._columns.get(name)
        if column is not None:
            column.controls.clear()
            self._columns.move_to_end(name)
        self._views.pop(name, None)

    def evict(self, name: str) -> None:
        """Explicitly drop one session's cached control and view."""
        self._drop(name)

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
