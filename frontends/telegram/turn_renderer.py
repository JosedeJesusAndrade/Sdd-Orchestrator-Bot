"""Telegram turn renderer backed by SSE ``turn.*`` events (Phase 3B).

The renderer reconstructs the Telegram UX from stream events: it owns one
placeholder per ``(session_id, turn_id)``, coalesces progress edits, delivers
final text through ``MessageSender.send_formatted`` and maps terminals to the
Telegram copy bundle. ``reconcile`` recovers in-flight/terminal turns after a
bot restart without resubmitting the prompt (R-TG-CLI-02/03).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from frontends.telegram.message_sender import MessageSenderPort
from frontends.telegram.strings import TELEGRAM_STRINGS
from telegram_config import (
    TELEGRAM_MAX_MESSAGE_LENGTH,
    TELEGRAM_STREAM_EDIT_INTERVAL_S,
    normalize_telegram_stream_edit_interval_s,
)
from utils.logging import get_module_logger, log_exception

if TYPE_CHECKING:
    from frontends.telegram.event_pump import ResyncSnapshot
    from gateway.client import Event

logger = get_module_logger(__name__)

TELEGRAM_SOURCE_LABEL = "\U0001f4f1 Telegram"

Sleeper = Callable[[float], Awaitable[None]]


class _NoopProgress:
    async def update(self, text: str) -> None:
        del text

    async def finish(self, text: str) -> None:
        del text

    async def error(self, text: str) -> None:
        del text


class TelegramTurnView:
    """Metadata-only TurnView for HTTP submits; rendering comes from SSE."""

    source_label = TELEGRAM_SOURCE_LABEL
    strings = TELEGRAM_STRINGS

    async def send(self, text: str) -> bool:
        del text
        return True

    async def start_progress(self) -> _NoopProgress:
        return _NoopProgress()


@dataclass
class _TurnState:
    session_id: str
    session_name: str | None
    turn_id: str
    message_id: int | None = None
    started: bool = False
    terminal: bool = False
    last_progress: str | None = None
    pending_progress: str | None = None
    progress_task: asyncio.Task[None] | None = None
    delta_text: str = ""
    last_delta_seq: int = 0
    last_edit_at: float | None = None
    last_delta_edit: str | None = None
    delta_task: asyncio.Task[None] | None = None


class TelegramTurnRenderer:
    """Render SSE turn events into Telegram messages for one chat."""

    source_label = TELEGRAM_SOURCE_LABEL
    strings = TELEGRAM_STRINGS

    def __init__(
        self,
        sender: MessageSenderPort,
        chat_id: int,
        *,
        delta_edit_interval: float | None = None,
        max_preview_length: int = TELEGRAM_MAX_MESSAGE_LENGTH,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleeper = asyncio.sleep,
    ) -> None:
        self._sender = sender
        self._chat_id = chat_id
        self._delta_edit_interval = (
            TELEGRAM_STREAM_EDIT_INTERVAL_S
            if delta_edit_interval is None
            else normalize_telegram_stream_edit_interval_s(str(delta_edit_interval))
        )
        self._max_preview_length = max_preview_length
        self._clock = clock
        self._sleep = sleep
        self._turns: dict[tuple[str, str], _TurnState] = {}
        self._reconciled_messages: set[str] = set()

    async def handle_event(self, event: Event) -> None:
        event_type = event.type
        if event_type == "turn.started":
            await self._on_started(event)
        elif event_type == "turn.delta":
            await self._on_delta(event)
        elif event_type == "turn.progress":
            await self._on_progress(event)
        elif event_type == "turn.text":
            await self._on_text(event)
        elif event_type == "turn.completed":
            await self._on_terminal(event, "completed")
        elif event_type == "turn.cancelled":
            await self._on_terminal(event, "cancelled")
        elif event_type == "turn.error":
            await self._on_terminal(event, "error")

    async def reconcile(self, snapshot: ResyncSnapshot) -> None:
        state = snapshot.state
        if state is None:
            return
        active = next((item for item in (snapshot.sessions.sessions if snapshot.sessions else []) if item.is_active), None)
        active_name = active.name if active is not None else state.session
        session_id = state.session_id or active_name or ""
        if state.busy:
            if self._has_active(session_id, active_name):
                return
            turn_state = _TurnState(
                session_id=session_id,
                session_name=active_name,
                turn_id="",
            )
            self._turns[(session_id, "")] = turn_state
            await self._open_placeholder(turn_state)
            return

        last_assistant = next(
            (
                message
                for message in reversed(snapshot.messages)
                if message.role == "assistant" and message.text.strip()
            ),
            None,
        )
        orphans = [
            turn_state
            for turn_state in self._turns.values()
            if not turn_state.terminal and turn_state.turn_id == ""
        ]
        if orphans:
            for turn_state in orphans:
                if (
                    last_assistant is not None
                    and last_assistant.id not in self._reconciled_messages
                ):
                    await self._deliver_text(last_assistant.text)
                    self._reconciled_messages.add(last_assistant.id)
                await self._finish_state(turn_state, self.strings.completed)
            return
        if last_assistant is not None and last_assistant.id not in self._reconciled_messages:
            await self._deliver_text(last_assistant.text)
            self._reconciled_messages.add(last_assistant.id)

    def _has_active(self, session_id: str, session_name: str | None) -> bool:
        for turn_state in self._turns.values():
            if turn_state.terminal:
                continue
            if turn_state.session_id == session_id:
                return True
            if session_name and (
                turn_state.session_name == session_name
                or turn_state.session_id == session_name
            ):
                return True
        return False

    def _state_for(self, event: Event) -> tuple[tuple[str, str], _TurnState]:
        session_id = event.session_id or event.session_name or ""
        session_name = event.session_name
        turn_id = event.turn_id or ""
        key = (session_id, turn_id)
        existing = self._turns.get(key)
        if existing is not None:
            return key, existing
        if turn_id:
            for old_key, turn_state in list(self._turns.items()):
                if turn_state.terminal or turn_state.turn_id != "":
                    continue
                matches_session = turn_state.session_id == session_id or (
                    session_name is not None
                    and (
                        turn_state.session_name == session_name
                        or turn_state.session_id == session_name
                    )
                )
                if not matches_session:
                    continue
                del self._turns[old_key]
                turn_state.turn_id = turn_id
                turn_state.session_id = session_id or turn_state.session_id
                turn_state.session_name = session_name or turn_state.session_name
                self._turns[key] = turn_state
                return key, turn_state
        turn_state = _TurnState(
            session_id=session_id,
            session_name=session_name,
            turn_id=turn_id,
        )
        self._turns[key] = turn_state
        return key, turn_state

    async def _open_placeholder(self, turn_state: _TurnState) -> None:
        if turn_state.started:
            return
        turn_state.started = True
        message = await self._sender.send_plain(
            self._chat_id, self.strings.processing
        )
        if message is not None:
            turn_state.message_id = message.message_id

    async def _on_started(self, event: Event) -> None:
        _key, turn_state = self._state_for(event)
        await self._open_placeholder(turn_state)

    async def _on_progress(self, event: Event) -> None:
        _key, turn_state = self._state_for(event)
        if turn_state.terminal:
            return
        text = event.payload.get("text")
        turn_state.pending_progress = (
            text if isinstance(text, str) and text else self.strings.processing
        )
        task = turn_state.progress_task
        if task is not None and not task.done():
            return
        task = asyncio.create_task(self._flush_progress(turn_state))
        turn_state.progress_task = task
        try:
            await task
        finally:
            if turn_state.progress_task is task:
                turn_state.progress_task = None

    async def _flush_progress(self, turn_state: _TurnState) -> None:
        while turn_state.pending_progress is not None and not turn_state.terminal:
            text = turn_state.pending_progress
            turn_state.pending_progress = None
            if turn_state.message_id is None or text == turn_state.last_progress:
                continue
            try:
                await self._sender.edit_message(
                    self._chat_id, turn_state.message_id, text
                )
            except Exception as exc:
                logger.warning(
                    "Telegram progress edit failed",
                    extra={
                        "event": "telegram_progress_edit_failed",
                        "chat_id": self._chat_id,
                        "error_type": type(exc).__name__,
                    },
                )
            turn_state.last_progress = text

    async def _on_delta(self, event: Event) -> None:
        _key, turn_state = self._state_for(event)
        if turn_state.terminal:
            return
        payload = event.payload
        if payload.get("kind") != "text":
            return
        delta = payload.get("delta")
        if not isinstance(delta, str) or not delta:
            return
        seq = payload.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            if seq <= turn_state.last_delta_seq:
                return
            if seq > turn_state.last_delta_seq + 1:
                logger.warning(
                    "Telegram delta sequence gap",
                    extra={
                        "event": "telegram_delta_seq_gap",
                        "chat_id": self._chat_id,
                        "expected_seq": turn_state.last_delta_seq + 1,
                        "received_seq": seq,
                    },
                )
            turn_state.last_delta_seq = seq
        turn_state.delta_text += delta
        await self._open_placeholder(turn_state)
        if turn_state.message_id is None:
            return
        if self._schedule_delta_flush(turn_state):
            await self._edit_delta_preview(turn_state)

    def _schedule_delta_flush(self, turn_state: _TurnState) -> bool:
        task = turn_state.delta_task
        if task is not None and not task.done():
            return False
        if turn_state.last_delta_edit == turn_state.delta_text:
            return False
        now = self._clock()
        if (
            turn_state.last_edit_at is None
            or now - turn_state.last_edit_at >= self._delta_edit_interval
        ):
            # First edit (or interval elapsed): apply in place right away.
            if turn_state.message_id is not None:
                turn_state.last_edit_at = now
                return True
            return False
        turn_state.delta_task = asyncio.create_task(self._flush_delta(turn_state))
        return False

    async def _flush_delta(self, turn_state: _TurnState) -> None:
        while not turn_state.terminal:
            if turn_state.last_delta_edit == turn_state.delta_text:
                return
            last = turn_state.last_edit_at
            if last is not None:
                remaining = self._delta_edit_interval - (self._clock() - last)
                if remaining > 0:
                    await self._sleep(remaining)
                    if turn_state.terminal:
                        return
            snapshot = turn_state.delta_text
            if snapshot == turn_state.last_delta_edit:
                return
            await self._edit_delta_preview(turn_state)

    async def _edit_delta_preview(self, turn_state: _TurnState) -> None:
        if turn_state.terminal or turn_state.message_id is None:
            return
        snapshot = turn_state.delta_text
        preview = snapshot[: self._max_preview_length]
        try:
            await self._sender.edit_message(
                self._chat_id, turn_state.message_id, preview
            )
        except Exception as exc:
            logger.warning(
                "Telegram delta edit failed",
                extra={
                    "event": "telegram_delta_edit_failed",
                    "chat_id": self._chat_id,
                    "error_type": type(exc).__name__,
                },
            )
        turn_state.last_delta_edit = snapshot
        turn_state.last_edit_at = self._clock()

    async def _cancel_delta_task(self, turn_state: _TurnState) -> None:
        task = turn_state.delta_task
        turn_state.delta_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    async def _on_text(self, event: Event) -> None:
        _key, turn_state = self._state_for(event)
        if turn_state.terminal:
            return
        await self._cancel_delta_task(turn_state)
        text = event.payload.get("text")
        if isinstance(text, str) and text:
            await self._deliver_text(text)

    async def _deliver_text(self, text: str) -> None:
        try:
            await self._sender.send_formatted(self._chat_id, text)
        except Exception as exc:
            log_exception(
                "telegram_text_delivery_failed",
                module=__name__,
                level=logging.WARNING,
                error_type=type(exc).__name__,
            )

    async def _on_terminal(self, event: Event, outcome: str) -> None:
        _key, turn_state = self._state_for(event)
        if turn_state.terminal:
            return
        turn_state.terminal = True
        await self._cancel_delta_task(turn_state)
        task = turn_state.progress_task
        if task is not None:
            with contextlib.suppress(Exception):
                await task
            turn_state.progress_task = None
        await self._finish_state(turn_state, self._terminal_text(event, outcome))

    def _terminal_text(self, event: Event, outcome: str) -> str:
        if outcome == "completed":
            return self.strings.completed
        if outcome == "cancelled":
            return self.strings.cancelled
        detail = event.payload.get("detail")
        if isinstance(detail, str) and detail.strip():
            return detail
        text = event.payload.get("text")
        if isinstance(text, str) and text.strip():
            return text
        kind = event.payload.get("kind")
        return self.strings.error.format(error=kind if isinstance(kind, str) else "error")

    async def _finish_state(self, turn_state: _TurnState, text: str) -> None:
        turn_state.terminal = True
        if turn_state.message_id is not None:
            try:
                await self._sender.edit_message(
                    self._chat_id, turn_state.message_id, text
                )
            except Exception as exc:
                logger.warning(
                    "Telegram terminal edit failed",
                    extra={
                        "event": "telegram_terminal_edit_failed",
                        "chat_id": self._chat_id,
                        "error_type": type(exc).__name__,
                    },
                )
            return
        try:
            await self._sender.send_plain(self._chat_id, text)
        except Exception as exc:
            logger.warning(
                "Telegram terminal send failed",
                extra={
                    "event": "telegram_terminal_send_failed",
                    "chat_id": self._chat_id,
                    "error_type": type(exc).__name__,
                },
            )


__all__ = ["TELEGRAM_SOURCE_LABEL", "TelegramTurnRenderer", "TelegramTurnView"]
