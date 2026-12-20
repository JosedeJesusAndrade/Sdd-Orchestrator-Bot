"""Flet implementations of the ChatView / ProgressHandle ports.

The core (``PromptService``) reaches this module only through the PTB-free
protocols in ``services.chat_view``. Every method is ``async`` and mutates
Flet controls on the single Flet 1.0 asyncio loop: no blocking, no threads.

Presentation lives in ``flet_app.components.message_bubble``; this adapter
only decides *where* rendered turns go (the conversation column).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable
from typing import Literal, Protocol

import flet as ft

import core_config
from flet_app.components.message_bubble import (
    assistant_message,
    build_markdown,
    user_message,
)
from flet_app.core.design_system import DS
from flet_app.flet_strings import FLET_STRINGS
from services.agent_sessions import Message
from services.chat_view import ChatView, ProgressHandle

MessageRole = Literal["user", "assistant"]


class _Cancelable(Protocol):
    def cancel(self) -> None: ...


Scheduler = Callable[[float, Callable[[], None]], _Cancelable]
Canceler = Callable[[_Cancelable], None]

_EMPTY_HISTORY_TEXT = "Esta conversación no tiene mensajes de texto para mostrar."


def _default_schedule(delay: float, callback: Callable[[], None]) -> _Cancelable:
    return asyncio.get_running_loop().call_later(delay, callback)


def _default_cancel(handle: _Cancelable) -> None:
    handle.cancel()


class StreamThrottle:
    """Throttle ``page.update()`` calls to ``max_fps`` with a trailing edge.

    The first render in a window is applied immediately; later renders are
    coalesced into a single trailing render scheduled for the end of the
    interval, so the last streamed text is never lost and the update rate never
    exceeds the configured FPS. Shared by Flet desktop/web and the APK.
    """

    def __init__(
        self,
        page: ft.Page,
        *,
        max_fps: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        schedule: Scheduler | None = None,
        cancel: Canceler | None = None,
    ) -> None:
        self._page = page
        self._clock = clock
        fps = (
            core_config.FLET_STREAM_MAX_FPS
            if max_fps is None
            else core_config.normalize_flet_stream_max_fps(str(max_fps))
        )
        self._max_fps = fps
        self._interval = 1.0 / float(fps)
        self._schedule = schedule if schedule is not None else _default_schedule
        self._cancel = cancel if cancel is not None else _default_cancel
        self._last_update: float | None = None
        self._timer: _Cancelable | None = None
        self._pending: Callable[[], None] | None = None

    @property
    def max_fps(self) -> int:
        """Configured maximum page updates per second."""
        return self._max_fps

    @property
    def interval(self) -> float:
        """Minimum seconds between two page updates."""
        return self._interval

    def request(self, render: Callable[[], None]) -> None:
        """Apply ``render`` now or schedule one coalesced trailing refresh."""
        if self._timer is not None:
            self._pending = render
            return
        now = self._clock()
        if self._last_update is None or now - self._last_update >= self._interval:
            self._emit(render, now)
            return
        delay = self._interval - (now - self._last_update)
        self._pending = render
        self._timer = self._schedule(delay, self._fire)

    def _emit(self, render: Callable[[], None], now: float) -> None:
        render()
        self._last_update = now
        self._page.update()

    def _fire(self) -> None:
        self._timer = None
        render = self._pending
        self._pending = None
        if render is not None:
            self._emit(render, self._clock())

    def cancel(self) -> None:
        """Drop any pending trailing refresh (final/terminal updates own the row)."""
        if self._timer is not None:
            self._cancel(self._timer)
            self._timer = None
        self._pending = None


def render_history(column: ft.Column, messages: Iterable[Message]) -> int:
    """Clear ``column`` and render stored messages with the chat atoms.

    ``Message.role == "user"`` gets the user bubble; every other role renders
    as assistant markdown. Blank text is skipped; an all-blank history leaves
    one muted placeholder so the screen is never empty. Returns the number of
    rendered turns.
    """
    column.controls.clear()
    rendered = 0
    for message in messages:
        text = (message.text or "").strip()
        if not text:
            continue
        content = build_markdown(text)
        bubble = user_message(content) if message.role == "user" else assistant_message(content)
        column.controls.append(bubble)
        rendered += 1

    if rendered == 0:
        placeholder = ft.Text(
            value=_EMPTY_HISTORY_TEXT,
            size=DS.typography.small_size,
            color=DS.colors.text_secondary,
            italic=True,
        )
        column.controls.append(assistant_message(placeholder))

    return rendered


class FletProgressHandle(ProgressHandle):
    """In-place progress row backed by one ``ft.Text`` control.

    Implements the additive :class:`DeltaHandle` so the same placeholder
    accumulates streamed ``turn.delta`` text with a throttled refresh, and
    reconciles ``turn.text`` as the authoritative final text.
    """

    def __init__(
        self,
        page: ft.Page,
        control: ft.Text,
        *,
        max_fps: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        schedule: Scheduler | None = None,
        cancel: Canceler | None = None,
    ) -> None:
        self._page = page
        self._control = control
        self._accumulated = ""
        self._streaming = False
        self._final_locked = False
        self._throttle = StreamThrottle(
            page,
            max_fps=max_fps,
            clock=clock,
            schedule=schedule,
            cancel=cancel,
        )

    @property
    def streaming(self) -> bool:
        """Whether this handle has received streamed delta text."""
        return self._streaming

    @property
    def final_locked(self) -> bool:
        """Whether ``show_final`` pinned the authoritative ``turn.text``."""
        return self._final_locked

    @property
    def accumulated(self) -> str:
        """The streamed text accumulated so far."""
        return self._accumulated

    async def _set_text(self, text: str) -> None:
        self._control.value = text
        self._page.update()

    def _render_stream(self) -> None:
        self._control.value = self._accumulated

    async def update(self, text: str) -> None:
        if self._final_locked or self._streaming:
            return
        await self._set_text(text)

    async def delta(self, text: str) -> None:
        if not text or self._final_locked:
            return
        self._streaming = True
        self._accumulated += text
        self._throttle.request(self._render_stream)

    async def show_final(self, text: str) -> None:
        """Pin the authoritative ``turn.text`` without duplicating the bubble."""
        self._throttle.cancel()
        self._accumulated = text
        self._streaming = True
        self._final_locked = True
        self._control.value = text
        self._page.update()

    async def finish(self, text: str) -> None:
        if self._final_locked:
            self._throttle.cancel()
            return
        self._throttle.cancel()
        await self._set_text(text)

    async def error(self, text: str) -> None:
        if self._final_locked:
            self._throttle.cancel()
            return
        self._throttle.cancel()
        await self._set_text(text)


class FletChatView(ChatView):
    """Render conversation turns as Markdown in a per-session scrollable Column.

    The view is bound to ONE session ``name`` and writes exclusively into its own
    column. A background turn's view therefore renders into a detached column
    (R-UI-03): the visible session never receives another session's progress.
    """

    source_label = "📱 Flet"
    strings = FLET_STRINGS

    def __init__(
        self,
        page: ft.Page,
        conversation_column: ft.Column,
        session_name: str,
        *,
        max_fps: int | None = None,
    ) -> None:
        self._page = page
        self._column = conversation_column
        self.session_name = session_name
        self._max_fps = max_fps

    def reset(self) -> None:
        """Clear this session's rendered turns (new chat / re-load)."""
        self._column.controls.clear()
        self._page.update()

    def _append(self, control: ft.Control) -> None:
        self._column.controls.append(control)
        self._page.update()

    async def send(self, text: str, *, role: MessageRole = "assistant") -> bool:
        if not text:
            return False
        try:
            content = build_markdown(text)
            bubble = user_message(content) if role == "user" else assistant_message(content)
            self._append(bubble)
        except Exception:
            return False
        return True

    async def start_progress(self) -> FletProgressHandle:
        control = ft.Text(
            value=self.strings.processing,
            size=DS.typography.small_size,
            color=DS.colors.text_secondary,
            italic=True,
        )
        self._append(assistant_message(control))
        return FletProgressHandle(self._page, control, max_fps=self._max_fps)
