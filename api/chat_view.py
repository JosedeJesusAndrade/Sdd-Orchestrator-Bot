"""API ``ChatView`` / ``ProgressHandle`` adapters (task 6.1 / R-TURN-08).

The core ``PromptService`` delivers through the frontend-agnostic ``ChatView``
port (``services.chat_view``). The API does not own a connection: a turn is
property of ``PromptService`` and continues after the SSE subscriber goes away
(O9, R-RES-05). So instead of writing to the HTTP response, these adapters write
to the conversation's durable :class:`~api.sse.ConversationEventSink`, and the
SSE router merely *reads* that sink.

Mapping (design §1/§3):

* ``start_progress()``  -> ``turn.started``
* ``handle.update()``   -> ``turn.progress`` (coalesced, tail-only)
* ``view.send()``       -> ``turn.text`` (discrete final text)
* ``handle.finish()``   -> ``turn.completed``
* ``handle.error()``    -> ``turn.cancelled`` when the text is the cancellation
                           copy, else ``turn.error``

``send`` returns ``True`` as soon as the text is buffered in the sink (G4): the
APK always receives it through the stream/replay, so there is no partial WiFi
delivery to report.

Importing this module never pulls in ``flet``/``telegram``: it only depends on
the core seam and the transport-only sink.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Protocol

import core_config
from api.metrics import MetricsRegistry
from api.sse import ConversationEventSink
from services.chat_view import CoreStrings, ProgressHandle
from services.conversation import ConversationKey
from utils.logging import (
    client_id_var,
    get_module_logger,
    mask_conversation_key,
    request_id_var,
)

logger = get_module_logger(__name__)

#: Map a terminal SSE event type to its ``prompt_total`` outcome label.
_TERMINAL_OUTCOME = {
    "turn.completed": "completed",
    "turn.cancelled": "cancelled",
    "turn.error": "error",
}

#: API-owned copy. The APK renders its own UI, so these are neutral fallbacks
#: that only appear inside the event payloads (never as user-facing prose).
API_STRINGS = CoreStrings(
    processing="processing",
    processing_elapsed="processing ({elapsed}s)",
    cancelled="cancelled",
    completed="completed",
    completed_no_output="completed",
    error="error: {error}",
    error_code="error ({code})",
    error_code_no_output="error ({code})",
    delivery_failed="delivery failed",
    permission_not_accepted="permission not accepted",
    permission_not_accepted_notice="permission not accepted",
    new_session="new session {name}",
)


def _normalize_flush_ms(value: int | None) -> int:
    """Clamp/invalid-fallback the delta flush window defensively."""
    if value is None:
        return core_config.API_STREAM_DELTA_FLUSH_MS
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = core_config.DEFAULT_STREAM_DELTA_FLUSH_MS
    return max(
        core_config.MIN_STREAM_DELTA_FLUSH_MS,
        min(core_config.MAX_STREAM_DELTA_FLUSH_MS, parsed),
    )


def _resolve_strings(
    strings: CoreStrings | Mapping[str, str] | None,
) -> CoreStrings:
    """Build the active copy bundle from optional overrides (neutral defaults)."""
    if strings is None:
        return API_STRINGS
    if isinstance(strings, CoreStrings):
        return strings
    overrides = dict(strings)
    if not overrides:
        return API_STRINGS
    return CoreStrings(
        processing=overrides.get("processing", API_STRINGS.processing),
        processing_elapsed=overrides.get(
            "processing_elapsed", API_STRINGS.processing_elapsed
        ),
        cancelled=overrides.get("cancelled", API_STRINGS.cancelled),
        completed=overrides.get("completed", API_STRINGS.completed),
        completed_no_output=overrides.get(
            "completed_no_output", API_STRINGS.completed_no_output
        ),
        error=overrides.get("error", API_STRINGS.error),
        error_code=overrides.get("error_code", API_STRINGS.error_code),
        error_code_no_output=overrides.get(
            "error_code_no_output", API_STRINGS.error_code_no_output
        ),
        delivery_failed=overrides.get("delivery_failed", API_STRINGS.delivery_failed),
        permission_not_accepted=overrides.get(
            "permission_not_accepted", API_STRINGS.permission_not_accepted
        ),
        permission_not_accepted_notice=overrides.get(
            "permission_not_accepted_notice",
            API_STRINGS.permission_not_accepted_notice,
        ),
        new_session=overrides.get("new_session", API_STRINGS.new_session),
    )


class _DeltaTimer(Protocol):
    """Cancel handle for a scheduled delta flush."""

    def cancel(self) -> None: ...


class DeltaScheduler(Protocol):
    """Injectable timer seam (defaults to the running loop's ``call_later``)."""

    def call_later(self, delay: float, callback: Callable[[], None]) -> _DeltaTimer: ...


class ApiChatView:
    """A ``ChatView`` that writes turn events to the conversation sink."""

    source_label = "API"
    strings = API_STRINGS

    def __init__(
        self,
        conversation: ConversationKey,
        turn_id: str,
        sink: ConversationEventSink,
        *,
        session_id: str | None = None,
        session_name: str | None = None,
        metrics: MetricsRegistry | None = None,
        source_label: str | None = None,
        strings: CoreStrings | Mapping[str, str] | None = None,
        on_terminal: Callable[[str], Awaitable[None]] | None = None,
        on_session_id: Callable[[str], None] | None = None,
        stream_delta_flush_ms: int | None = None,
        scheduler: DeltaScheduler | None = None,
    ) -> None:
        self.conversation = conversation
        self.turn_id = turn_id
        self.session_id = session_id
        self.session_name = session_name
        self._sink = sink
        self._metrics = metrics
        self._on_terminal = on_terminal
        self._on_session_id = on_session_id
        self._terminal_tasks: set[asyncio.Task[None]] = set()
        self._started_at: float | None = None
        self._delta_flush_ms = _normalize_flush_ms(stream_delta_flush_ms)
        self._scheduler = scheduler
        self._pending_delta: list[str] = []
        self._delta_seq = 0
        self._delta_timer: _DeltaTimer | None = None
        self._finished = False
        if source_label is not None:
            self.source_label = source_label
        self.strings = _resolve_strings(strings)

    async def send(self, text: str) -> bool:
        """Flush pending deltas, then buffer ``text`` as ``turn.text`` (G4)."""
        await self._flush_deltas()
        self.emit_text(text)
        return True

    async def start_progress(self) -> ProgressHandle:
        """Mark the turn busy, emit ``turn.started`` and return the handle."""
        self._started_at = time.monotonic()
        self._sink.begin_turn(self.turn_id, self.session_name)
        self.emit("turn.started", {})
        self._log_turn("turn_started")
        return ApiProgressHandle(self)

    def bind_session_id(self, session_id: str) -> None:
        """Adopt a session id created after submit (draft/new session).

        Updates subsequent SSE envelopes/log lines and notifies the owner
        (the router registers ``session_id -> conversation`` so permissions
        emitted by that new session route back to this stream).
        """
        if not session_id or session_id == self.session_id:
            return
        self.session_id = session_id
        callback = self._on_session_id
        if callback is None:
            return
        try:
            callback(session_id)
        except Exception:
            logger.warning(
                "session id callback failed",
                extra={
                    "event": "api_view_session_id_callback_failed",
                    "turn_id": self.turn_id,
                    "session_id": session_id,
                },
            )

    # -- emission helpers (also used by the progress handle) ---------------

    def emit(self, event_type: str, payload: dict[str, object]) -> None:
        """Append a discrete event for this turn to the conversation sink."""
        self._sink.append(
            event_type,
            payload,
            turn_id=self.turn_id,
            session_id=self.session_id,
            session_name=self.session_name,
        )

    def emit_text(self, text: str) -> None:
        """Append the final assistant text as a discrete ``turn.text``."""
        self.emit("turn.text", {"text": text})

    def emit_progress(self, text: str) -> None:
        """Overwrite the coalesced progress slot (last update wins)."""
        self._sink.update_progress(
            {"text": text, "coalesced": True},
            turn_id=self.turn_id,
            session_id=self.session_id,
            session_name=self.session_name,
        )

    def emit_delta(self, text: str) -> None:
        """Buffer an incremental visible-text delta and schedule its flush.

        Deltas within ``API_STREAM_DELTA_FLUSH_MS`` coalesce into one
        ``turn.delta`` payload with its own strictly increasing per-turn
        ``seq`` (starting at 1). ``0`` emits each delta immediately. Deltas
        are never synthesized after the terminal.
        """
        if not text or self._finished:
            return
        self._pending_delta.append(text)
        if self._delta_flush_ms <= 0:
            self._cancel_delta_timer()
            self._flush_pending_delta()
            return
        if self._delta_timer is not None:
            return
        delay = self._delta_flush_ms / 1000.0
        scheduler = self._scheduler
        if scheduler is not None:
            self._delta_timer = scheduler.call_later(delay, self._on_delta_timer)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._flush_pending_delta()
            return
        self._delta_timer = loop.call_later(delay, self._on_delta_timer)

    async def _flush_deltas(self) -> None:
        """Cancel any pending timer and emit the buffered deltas now."""
        self._cancel_delta_timer()
        self._flush_pending_delta()

    def _on_delta_timer(self) -> None:
        self._delta_timer = None
        self._flush_pending_delta()

    def _flush_pending_delta(self) -> None:
        payload = "".join(self._pending_delta)
        self._pending_delta.clear()
        if not payload or self._finished:
            return
        self._delta_seq += 1
        self._sink.emit_delta(
            {
                "turn_id": self.turn_id,
                "seq": self._delta_seq,
                "delta": payload,
                "kind": "text",
            },
            turn_id=self.turn_id,
            session_id=self.session_id,
            session_name=self.session_name,
        )

    def _cancel_delta_timer(self) -> None:
        timer = self._delta_timer
        if timer is not None:
            timer.cancel()
            self._delta_timer = None

    async def finish_turn(self, event_type: str, payload: dict[str, object]) -> None:
        """Flush deltas, emit the terminal, release the turn and record metrics.

        Pending deltas are flushed BEFORE the terminal; the timer is cancelled
        and ``_finished`` blocks any delta emitted afterwards. ``end_turn`` runs
        BEFORE the terminal so the sink sees the turn as inactive by the time
        the terminal is stored (idempotent per turn). The ``active_turns`` gauge
        is NOT touched here: it is rendered from the core at scrape time so it
        stays process-wide across every frontend.
        """
        await self._flush_deltas()
        self._cancel_delta_timer()
        self._finished = True
        self._pending_delta.clear()
        self._sink.end_turn(self.turn_id, self.session_name)
        self.emit(event_type, payload)
        outcome = _TERMINAL_OUTCOME.get(event_type)
        if self._metrics is not None and outcome is not None:
            elapsed = (
                None if self._started_at is None else time.monotonic() - self._started_at
            )
            self._metrics.record_prompt_outcome(outcome, duration_seconds=elapsed)
        if outcome is not None:
            self._schedule_terminal_callback(outcome)
        self._log_turn("turn_finished", extra={"terminal_event": event_type})

    def _schedule_terminal_callback(self, status: str) -> None:
        """Schedule the fail-open terminal callback without blocking the stream."""
        callback = self._on_terminal
        if callback is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning(
                "terminal callback skipped without running loop",
                extra={
                    "event": "terminal_callback_skipped",
                    "turn_id": self.turn_id,
                    "status": status,
                },
            )
            return

        async def _run() -> None:
            try:
                await callback(status)
            except Exception as exc:
                logger.warning(
                    "terminal callback failed",
                    extra={
                        "event": "terminal_callback_failed",
                        "turn_id": self.turn_id,
                        "status": status,
                        "error_type": type(exc).__name__,
                    },
                )

        task = loop.create_task(_run())
        self._terminal_tasks.add(task)

        def _discard(done: asyncio.Task[None]) -> None:
            self._terminal_tasks.discard(done)
            if not done.cancelled():
                with contextlib.suppress(asyncio.CancelledError):
                    done.exception()

        task.add_done_callback(_discard)

    def _log_turn(self, event: str, *, extra: dict[str, object] | None = None) -> None:
        """Log a turn lifecycle line with request_id, client_id, conv and session."""
        fields: dict[str, object] = {
            "event": event,
            "request_id": request_id_var.get(),
            "client_id": client_id_var.get(),
            "chat_id_masked": mask_conversation_key(str(self.conversation)),
            "session_id": self.session_id,
            "session_name": self.session_name,
            "turn_id": self.turn_id,
        }
        if extra:
            fields.update(extra)
        logger.info("turn lifecycle", extra=fields)


class ApiProgressHandle:
    """``ProgressHandle`` backed by the conversation sink.

    The core only knows ``update``/``finish``/``error``; the handle owns the
    mapping to the SSE vocabulary and makes the terminal idempotent (a second
    terminal call is ignored so the sink never records two outcomes).
    """

    def __init__(self, view: ApiChatView) -> None:
        self._view = view
        self._terminal = False

    async def update(self, text: str) -> None:
        if self._terminal:
            return
        self._view.emit_progress(text)

    async def delta(self, text: str) -> None:
        """Stream a visible-text delta (``DeltaHandle`` capability)."""
        if self._terminal:
            return
        self._view.emit_delta(text)

    async def finish(self, text: str) -> None:
        await self._finish("turn.completed", {"text": text})

    async def error(self, text: str) -> None:
        # The core signals cancellation through ``error(strings.cancelled)``;
        # every other ``error`` is a real failure (hard error, delivery failed,
        # permission-not-accepted).
        if text == self._view.strings.cancelled:
            await self._finish("turn.cancelled", {"text": text})
        else:
            await self._finish("turn.error", {"kind": "turn_error", "detail": text})

    async def _finish(self, event_type: str, payload: dict[str, object]) -> None:
        if self._terminal:
            return
        self._terminal = True
        await self._view.finish_turn(event_type, payload)
