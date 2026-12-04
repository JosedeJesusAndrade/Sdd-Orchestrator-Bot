"""Session switching: skip the currently loaded one and cache per-session history.

Tapping a session in the drawer has two jobs: make it active and (re)render its
history. Tapping the session the chat is ALREADY showing must do neither — it
only closes the drawer, so the user gets back to the chat with zero reload
(BUG #2).

Identity is the stable bot HANDLE (``chat-N``, ``default``), never the
``real_id``: drafts have no ``real_id`` yet and a handle never changes when the
``ses_`` is captured. The history loader receives the handle and resolves the
``real_id`` (or returns ``[]`` for a draft).

The skip compares against the LOADED session (``current``), never the sidebar's
active session: at startup the newest is active while the chat still shows the
welcome, so tapping it must LOAD it. Only once its messages are rendered does a
repeat tap skip.

The first visit to a session reads the agent history once; a per-handle cache
serves every later visit with zero I/O until the cache is invalidated (a new
prompt or a new chat, see :meth:`SessionSwitcher.invalidate`).

This controller is flet-free and headless: it drives two ports and holds only the
cache plus the currently loaded handle.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from flet_app.data.sidebar import SidebarSnapshot
from services.agent_sessions import Message

HistoryLoader = Callable[[str], Awaitable[list[Message]]]


class SidebarPort(Protocol):
    """The subset of ``SidebarController`` the switcher drives."""

    @property
    def snapshot(self) -> SidebarSnapshot: ...

    async def select(self, target: str) -> SidebarSnapshot: ...


@dataclass(frozen=True)
class SwitchResult:
    """Outcome of a switch: the reloaded snapshot and the history to render."""

    snapshot: SidebarSnapshot
    messages: tuple[Message, ...]


class SessionSwitcher:
    """Skip the currently loaded session and cache each session's history (BUG #2)."""

    def __init__(self, sidebar: SidebarPort, load_history: HistoryLoader) -> None:
        self._sidebar = sidebar
        self._load_history = load_history
        self._cache: dict[str, tuple[Message, ...]] = {}
        #: The handle the chat is currently showing (``None`` until a load).
        self._current: str | None = None

    @property
    def current(self) -> str | None:
        """The handle the chat is currently showing (``None`` before any load)."""
        return self._current

    async def switch(self, name: str) -> SwitchResult | None:
        """Activate the session HANDLE ``name`` and return its history.

        Returns ``None`` ONLY when ``name`` is the session the chat is already
        showing (``current``): the caller then just closes the drawer, touching
        no service (0 reload, BUG #2).
        """
        if name == self._current:
            return None

        snapshot = await self._sidebar.select(name)
        cached = self._cache.get(name)
        if cached is None:
            cached = tuple(await self._load_history(name))
            self._cache[name] = cached
        # These messages are now what the chat renders: a repeat tap skips.
        self._current = name
        return SwitchResult(snapshot=snapshot, messages=cached)

    def reset_current(self) -> None:
        """Forget the loaded session so the next tap loads (new chat/reset)."""
        self._current = None

    def cached(self, name: str) -> tuple[Message, ...] | None:
        """Return the cached history for ``name`` (``None`` when not cached)."""
        return self._cache.get(name)

    def invalidate(self, name: str | None = None) -> None:
        """Drop one session's cache entry, or the whole cache when ``None``."""
        if name is None:
            self._cache.clear()
        else:
            self._cache.pop(name, None)
