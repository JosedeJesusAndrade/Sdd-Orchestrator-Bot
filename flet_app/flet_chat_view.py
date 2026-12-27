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
    render_message_content,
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
    exceeds the configured FPS. Shared by the APK and the dev workshop.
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


def message_control(message: Message) -> ft.Control | None:
    """Build one rendered turn control (or ``None`` for blank text)."""
    text = (message.text or "").strip()
    if not text:
        return None
    content = render_message_content(text)
    return user_message(content) if message.role == "user" else assistant_message(content)


def render_history(column: ft.ListView, messages: Iterable[Message]) -> int:
    """Clear ``column`` and render stored messages with the chat atoms.

    ``Message.role == "user"`` gets the user bubble; every other role renders
    as assistant markdown (width-bounded, tables wrap within the chat).
    Blank text is skipped;
    an all-blank history leaves one muted placeholder so the screen is never
    empty. Never calls ``page.update()`` (batch contract, R-MEM-01). Returns the
    number of rendered turns.
    """
    column.controls.clear()
    rendered = 0
    for message in messages:
        bubble = message_control(message)
        if bubble is None:
            continue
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
    """In-place progress row backed by one ``ft.Text`` inside a container.

    Streaming keeps a throttled ``ft.Text`` (``turn.delta`` ~20 fps), and the
    authoritative final text reconciles the SAME row to ``ft.Markdown`` via the
    holder's content (R-MEM-04 / D9) without duplicating the bubble.
    """

    def __init__(
        self,
        page: ft.Page,
        holder: ft.Container | ft.Text,
        *,
        max_fps: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        schedule: Scheduler | None = None,
        cancel: Canceler | None = None,
    ) -> None:
        self._page = page
        if isinstance(holder, ft.Container):
            self._holder = holder
            content = holder.content
            if isinstance(content, ft.Text):
                self._control = content
            else:
                self._control = ft.Text(value="")
                holder.content = self._control
        else:
            self._control = holder
            self._holder = ft.Container(content=holder)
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

    @property
    def holder(self) -> ft.Container:
        """The row container whose content switches Text -> Markdown."""
        return self._holder

    async def _set_text(self, text: str, *, update: bool = True) -> None:
        self._holder.content = self._control
        self._control.value = text
        if update:
            self._page.update()

    def _render_stream(self) -> None:
        if isinstance(self._holder.content, ft.Text):
            self._control.value = self._accumulated

    def _render_markdown(self, text: str, *, update: bool = True) -> None:
        self._holder.content = build_markdown(text)
        if update:
            self._page.update()

    def cancel(self) -> None:
        """Cancel any pending throttled refresh (resync/reset/close cleanup)."""
        self._throttle.cancel()

    async def update(self, text: str, *, update: bool = True) -> None:
        if self._final_locked or self._streaming:
            return
        await self._set_text(text, update=update)

    async def delta(self, text: str) -> None:
        if not text or self._final_locked:
            return
        self._streaming = True
        self._accumulated += text
        self._throttle.request(self._render_stream)

    async def show_final(self, text: str, *, update: bool = True) -> None:
        """Pin the authoritative ``turn.text`` as Markdown (no duplicate bubble)."""
        self._throttle.cancel()
        self._accumulated = text
        self._streaming = True
        self._final_locked = True
        self._render_markdown(text, update=update)

    async def finish(self, text: str, *, update: bool = True) -> None:
        if self._final_locked:
            self._throttle.cancel()
            return
        self._throttle.cancel()
        if self._streaming or self._accumulated:
            self._accumulated = text
            self._render_markdown(text, update=update)
            return
        await self._set_text(text, update=update)

    async def error(self, text: str, *, update: bool = True) -> None:
        if self._final_locked:
            self._throttle.cancel()
            return
        self._throttle.cancel()
        await self._set_text(text, update=update)


class FletChatView(ChatView):
    """Render conversation turns as Markdown in a per-session scrollable ListView.

    The view is bound to ONE session ``name`` and writes exclusively into its own
    conversation. A background turn's view therefore renders into a detached
    control (R-UI-03): the visible session never receives another session's
    progress.
    """

    source_label = "📱 App"
    strings = FLET_STRINGS

    def __init__(
        self,
        page: ft.Page,
        conversation_column: ft.ListView,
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

    def _append(self, control: ft.Control, *, update: bool = True) -> None:
        self._column.controls.append(control)
        if update:
            self._page.update()

    async def send(
        self,
        text: str,
        *,
        role: MessageRole = "assistant",
        update: bool = True,
    ) -> bool:
        if not text:
            return False
        try:
            content = render_message_content(text)
            bubble = user_message(content) if role == "user" else assistant_message(content)
            self._append(bubble, update=update)
        except Exception:
            return False
        return True

    async def start_progress(self, *, update: bool = True) -> FletProgressHandle:
        control = ft.Text(
            value=self.strings.processing,
            size=DS.typography.small_size,
            color=DS.colors.text_secondary,
            italic=True,
        )
        holder = ft.Container(content=control)
        self._append(assistant_message(holder), update=update)
        return FletProgressHandle(self._page, holder, max_fps=self._max_fps)
