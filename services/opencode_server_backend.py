"""AIBackend implementation backed by the long-lived OpenCode v2 HTTP server.

Why this exists: ``opencode run`` is a one-shot subprocess. It cannot answer
``permission.asked``, it blocks per prompt, and the session id only leaks out
through ``--format json``. This backend talks to ``opencode serve`` (v2
``/api/*``) instead:

  1. The session id is explicit (created via ``POST /api/session``; explicit
     sessions skip creation and switch model/agent only when they differ).
  2. The SSE stream (``GET /api/event``) is opened **before** the prompt is
     sent — a verified race: the server can emit ``permission.asked`` right
     after the prompt, and the request would be lost.
  3. Visible assistant text arrives as ``session.text.started/delta/ended``
     keyed by ``(assistantMessageID, ordinal)``; deltas are forwarded to
     ``on_delta`` and throttled progress. ``text.ended`` is authoritative and
     reasoning/tool/step/shell events are ignored.
  4. ``permission.asked`` (``action/resources/save/source``) is mapped to the
     internal ``PermissionRequest`` and delegated to an optional handler.
     Without one the backend FAILS CLOSED (replies ``reject``).
  5. Terminals are ``session.execution.succeeded/failed/interrupted`` and
     ``session.idle`` after reconciling ``/api/session/active``; ``failed``
     surfaces ``error.message``. The timeout is an **idle** deadline (reset by
     every event of this session), not a wall-clock limit; setup steps and the
     first post-prompt event are bounded so a silent stream fails fast.
  6. Every call is scoped to the CONVERSATION's ``workdir`` and the SSE stream
     is filtered by event session id so other sessions never leak in.

The SSE reconnect/backoff, per-session permission/active/message reconciliation
and event-id dedup live here (not in the HTTP client) because only this layer
knows which session it is waiting for and when it is safe to stop.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, NoReturn, TypeVar, cast

from core_config import OPENCODE_SSE_CONNECT_TIMEOUT
from services.ai_backend import AIBackendResult
from services.opencode_server.client import OpenCodeServerClient
from services.opencode_server.errors import (
    OpenCodeServerError,
    OpenCodeStreamError,
    OpenCodeUnavailableError,
)
from services.opencode_server.manager import OpenCodeServerManager
from services.opencode_v2.permissions import permission_from_v2
from services.permissions import (
    PERMISSION_BUDGET_EXPIRED_REASON,
    PERMISSION_TURN_ENDED_REASON,
    PermissionDecision,
    PermissionRequest,
)
from utils.logging import get_module_logger, log_exception

logger = get_module_logger(__name__)

PermissionHandler = Callable[[PermissionRequest], Awaitable[PermissionDecision]]

#: Default SSE connect wait. Configurable (core_config) and deliberately in the
#: 5-10 s band: 2 s was too aggressive and killed first-turn warm-ups.
CONNECT_WAIT = OPENCODE_SSE_CONNECT_TIMEOUT
REQUEST_TIMEOUT = 30.0
FIRST_EVENT_TIMEOUT = 30.0
DEDUP_LIMIT = 512
DEFAULT_PROGRESS_INTERVAL = 0.5
DEFAULT_PROGRESS_TAIL = 600
DEFAULT_RECONNECT_INITIAL = 0.5
DEFAULT_RECONNECT_MAX = 5.0
DEFAULT_PERMISSION_TIMEOUT = 300.0
#: Slack on top of the router timeout so its reject reply can settle the task
#: before the backend would cancel it (defense in depth only).
PERMISSION_GRACE = 1.0
PHASE3_REJECT_MESSAGE = "Las aprobaciones se habilitan en la Fase 3."
#: Delay before the single safe reply retry (connect-phase failures only).
REPLY_RETRY_DELAY = 0.5

_STREAM_END = object()
_PERMISSION_SETTLED = object()
_T = TypeVar("_T")


@dataclass(frozen=True)
class _PermissionEvent:
    """A permission request reconstructed from the v2 permission endpoints."""

    request: PermissionRequest


@dataclass(frozen=True)
class _StreamFailure:
    """A stream failure; the pump reconnects after reporting it."""

    error: Exception


@dataclass(frozen=True)
class _Reconcile:
    """Reconnect probe result: reconcile the local turn with the active map."""

    status: str | None


class _ProgressEmitter:
    """Throttled, tail-only ``on_progress`` bridge."""

    def __init__(
        self,
        callback: Callable[[str], Awaitable[None]] | None,
        interval: float,
        tail: int,
    ) -> None:
        self._callback = callback
        self._interval = interval
        self._tail = tail
        self._last = 0.0

    async def emit(self, text: str) -> None:
        if self._callback is None or not text:
            return
        now = time.monotonic()
        if now - self._last < self._interval:
            return
        self._last = now
        try:
            await self._callback(text[-self._tail :])
        except Exception:
            log_exception(
                "opencode_progress_callback_failed",
                module=__name__,
                level=logging.DEBUG,
            )


_BlockKey = tuple[str, int]
_BLOCK_SEPARATOR = "\n\n"


def _edge_newlines(text: str, *, leading: bool) -> int:
    stripped = text.lstrip("\n") if leading else text.rstrip("\n")
    return len(text) - len(stripped)


def _block_gap(left: str, right: str) -> str:
    """Separator between two text blocks, never duplicating existing newlines."""
    if not left or not right:
        return ""
    existing = _edge_newlines(left, leading=False) + _edge_newlines(right, leading=True)
    return "\n" * max(0, len(_BLOCK_SEPARATOR) - existing)


def _join_text_blocks(blocks: Iterable[str]) -> str:
    """Join non-empty visible blocks, preserving paragraph separation."""
    result = ""
    for block in blocks:
        if not block:
            continue
        if not result:
            result = block
        else:
            result += _block_gap(result, block) + block
    return result


@dataclass
class _TurnState:
    """Per-turn accumulation of visible assistant text blocks.

    OpenCode v2 keys visible text by ``(assistantMessageID, ordinal)``. Only
    ``session.text.delta/ended`` feed these blocks; reasoning, tool, step and
    shell events never reach this state. ``session.text.ended`` is
    authoritative and never emits a delta; duplicate/late deltas for an ended
    block are ignored. Distinct blocks are separated by a blank line, while
    deltas inside one block concatenate verbatim.
    """

    blocks: dict[_BlockKey, str] = field(default_factory=dict)
    block_order: list[_BlockKey] = field(default_factory=list)
    ended: set[_BlockKey] = field(default_factory=set)

    @property
    def text(self) -> str:
        """The final user-visible response (paragraph-separated blocks)."""
        return _join_text_blocks(self.blocks.get(key, "") for key in self.block_order)

    @property
    def progress(self) -> str:
        """Live placeholder: visible text only (never reasoning/tool/step)."""
        return self.text

    def ensure_block(self, key: _BlockKey) -> None:
        if key not in self.blocks:
            self.blocks[key] = ""
            self.block_order.append(key)

    def is_ended(self, key: _BlockKey) -> bool:
        return key in self.ended

    def separator_before(self, key: _BlockKey, delta: str) -> str:
        """Boundary separator when ``delta`` opens a not-yet-filled block."""
        if self.blocks.get(key):
            return ""
        return _block_gap(self.text, delta)

    def append_text(self, key: _BlockKey, delta: str) -> bool:
        """Append a delta to a visible block; ignored once the block ended."""
        if key in self.ended:
            return False
        self.ensure_block(key)
        self.blocks[key] += delta
        return True

    def end_block(self, key: _BlockKey, text: str | None) -> bool:
        """Mark a block ended; first ``ended`` wins and text is authoritative."""
        if key in self.ended:
            return False
        self.ensure_block(key)
        if text is not None:
            self.blocks[key] = text
        self.ended.add(key)
        return True

    def needs_recovery(self) -> bool:
        """True when the turn is empty or has a block that never ended."""
        return not self.text or any(key not in self.ended for key in self.block_order)

    def recover(self, text: str) -> bool:
        """Install recovered final text (no deltas); authoritative when incomplete."""
        if not text or not self.needs_recovery():
            return False
        self.blocks = {("__recovered__", 0): text}
        self.block_order = [("__recovered__", 0)]
        self.ended = {("__recovered__", 0)}
        return True


class _PermissionBudget:
    """Absolute deadline for one spell with at least one pending permission.

    The deadline is armed ONCE when the first request of the spell appears and
    is NOT re-armed when a permission settles while others are still pending:
    "wait up to ``permission_timeout + grace``" describes the whole human
    interaction, not each individual wait. The spell ends (``clear()``) when
    every request has settled; a later spell gets a fresh budget.

    ``timeout <= 0`` means no deadline at all (D4: wait indefinitely).
    """

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout
        self._deadline: float | None = None

    def remaining(self, now: float) -> float | None:
        if self._timeout <= 0:
            return None
        if self._deadline is None:
            self._deadline = now + self._timeout + PERMISSION_GRACE
        return self._deadline - now

    def clear(self) -> None:
        self._deadline = None


class OpenCodeServerBackend:
    """Streams a prompt through ``opencode serve`` and returns the final text."""

    #: ``execute`` pushes incremental text through ``on_progress``.
    supports_live_progress = True

    def __init__(
        self,
        client: OpenCodeServerClient,
        *,
        permission_handler: PermissionHandler | None = None,
        timeout: float = 300.0,
        permission_timeout: float = DEFAULT_PERMISSION_TIMEOUT,
        manager: OpenCodeServerManager | None = None,
        progress_interval: float = DEFAULT_PROGRESS_INTERVAL,
        progress_tail: int = DEFAULT_PROGRESS_TAIL,
        reconnect_initial: float = DEFAULT_RECONNECT_INITIAL,
        reconnect_max: float = DEFAULT_RECONNECT_MAX,
        connect_timeout: float = CONNECT_WAIT,
        request_timeout: float = REQUEST_TIMEOUT,
        first_event_timeout: float = FIRST_EVENT_TIMEOUT,
        reply_retry_delay: float = REPLY_RETRY_DELAY,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        """``clock``/``sleep`` are additive, optional seams for deterministic
        deadline tests: ``clock`` defaults to the monotonic clock used for
        deadlines, and ``sleep`` (when provided) is raced against bounded waits
        instead of real timeouts. Production leaves both at their defaults so
        runtime behavior is unchanged.
        """
        self._client = client
        self._permission_handler = permission_handler
        self._timeout = timeout
        self._permission_timeout = permission_timeout
        self._manager = manager
        self._manager_ready = False
        self._progress_interval = progress_interval
        self._progress_tail = progress_tail
        self._reconnect_initial = reconnect_initial
        self._reconnect_max = reconnect_max
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._first_event_timeout = first_event_timeout
        self._reply_retry_delay = reply_retry_delay
        self._clock = clock if clock is not None else time.monotonic
        self._sleep = sleep

        self._cancelled = False
        self._reply_not_accepted = 0
        self._session_id_sink: Callable[[str], Awaitable[None]] | None = None
        self._active_session_id: str | None = None
        self._active_directory: str | None = None
        self._queue: asyncio.Queue[object] | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._abort_task: asyncio.Task[None] | None = None
        self._progress: _ProgressEmitter | None = None
        self._on_delta: Callable[[str], Awaitable[None]] | None = None

    def set_session_id_sink(self, sink: Callable[[str], Awaitable[None]] | None) -> None:
        """Install a callback fired the moment a new session id is known.

        Persisting early is what makes a cancelled/abandoned turn recoverable:
        the id is stored before the (possibly never-ending) stream starts.
        """
        self._session_id_sink = sink

    async def _notify_session_created(self, sid: str) -> None:
        """Best-effort early report of the created id; never breaks the turn."""
        if self._session_id_sink is None:
            return
        try:
            await self._session_id_sink(sid)
        except Exception:
            log_exception(
                "opencode_session_id_sink_failed",
                module=__name__,
                level=logging.WARNING,
                session_id=sid,
            )

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> AIBackendResult:
        """Run one prompt through the server and stream its output.

        ``workdir`` is the CONVERSATION's directory and scopes every call
        (session create, location queries, prompt, permissions, fallback,
        abort). Location-scoped v2 requests carry
        ``location[directory]=<workdir>``; session routes are addressed by id.
        The SSE stream is global and filters by the event's session id. When
        ``workdir`` is ``None`` the client's default directory is used.
        """
        effective_timeout = timeout if timeout is not None else self._timeout
        directory = workdir
        self._cancelled = False
        self._reply_not_accepted = 0
        self._abort_task = None
        self._active_directory = directory
        self._progress = _ProgressEmitter(
            on_progress,
            self._progress_interval,
            self._progress_tail,
        )
        # Deltas are NOT throttled or tail-truncated: they carry visible text
        # increments only (never reasoning), validated at classification time.
        self._on_delta = on_delta

        logger.info(
            "OpenCode prompt backend start",
            extra={
                "event": "opencode_prompt_backend_start",
                "session_id": session_id,
                "directory": directory or self._client.directory,
                "model": model,
                "agent": agent,
            },
        )

        try:
            if self._manager is not None and not self._manager_ready:
                await self._manager.ensure_running(directory=directory)
                self._manager_ready = True

            is_new = session_id is None
            sid = session_id
            if sid is None:
                sid = await self._create_session(
                    prompt,
                    directory,
                    model=model,
                    agent=agent,
                )
                # Persist BEFORE streaming: a cancelled/abandoned turn must not
                # lose the id it just created.
                await self._notify_session_created(sid)
            self._active_session_id = sid

            if self._cancelled:
                return AIBackendResult(session_id=sid, cancelled=True)

            return await self._run_stream(
                session_id=sid,
                prompt=prompt,
                model=model,
                agent=agent,
                effective_timeout=effective_timeout,
                directory=directory,
                is_new=is_new,
            )
        except OpenCodeUnavailableError:
            # The server may have died: let the next prompt re-probe.
            self._manager_ready = False
            raise
        finally:
            self._progress = None
            self._on_delta = None
            if self._abort_task is not None:
                # Let the best-effort abort read the active ids: clearing them
                # first would turn a scheduled abort into a silent no-op.
                with contextlib.suppress(Exception):
                    await self._abort_task
                self._abort_task = None
            self._active_session_id = None
            self._active_directory = None
            self._session_id_sink = None

    async def _create_session(
        self,
        prompt: str,
        directory: str | None,
        *,
        model: str,
        agent: str | None,
    ) -> str:
        """Create the session with initial model/agent and a bounded wait."""
        try:
            sid = await self._wait_for(
                self._client.create_session(
                    title=prompt[:60],
                    directory=directory,
                    agent=agent,
                    model=model,
                ),
                timeout=self._request_timeout,
            )
        except TimeoutError as exc:
            logger.error(
                "OpenCode session creation timed out",
                extra={
                    "event": "opencode_session_create_timeout",
                    "directory": directory or self._client.directory,
                    "timeout_s": self._request_timeout,
                },
            )
            raise OpenCodeUnavailableError(
                f"El servidor OpenCode no creó la sesión en "
                f"{self._request_timeout:g}s (directory={directory or self._client.directory})."
            ) from exc

        logger.info(
            "OpenCode session created",
            extra={
                "event": "opencode_session_created",
                "session_id": sid,
                "directory": directory or self._client.directory,
            },
        )
        return sid

    def cancel(self) -> None:
        """Stop the active prompt: flag + close the stream + best-effort abort."""
        self._cancelled = True
        if self._queue is not None:
            with contextlib.suppress(asyncio.QueueFull):
                self._queue.put_nowait(_STREAM_END)
        if self._pump_task is not None:
            self._pump_task.cancel()
        if self._abort_task is None and self._active_session_id is not None:
            try:
                self._abort_task = asyncio.create_task(self._abort())
            except RuntimeError:
                log_exception(
                    "opencode_abort_schedule_failed",
                    module=__name__,
                    level=logging.DEBUG,
                )

    async def _abort(self) -> None:
        sid = self._active_session_id
        if sid is None:
            return
        try:
            await self._client.abort(sid, directory=self._active_directory)
        except Exception:
            log_exception(
                "opencode_abort_failed",
                module=__name__,
                level=logging.WARNING,
            )

    # ── Stream orchestration ───────────────────────────────────────────────

    async def _run_stream(
        self,
        *,
        session_id: str,
        prompt: str,
        model: str,
        agent: str | None,
        effective_timeout: float,
        directory: str | None,
        is_new: bool,
    ) -> AIBackendResult:
        queue: asyncio.Queue[object] = asyncio.Queue()
        connected = asyncio.Event()
        stop = asyncio.Event()
        self._queue = queue

        pump = asyncio.create_task(self._pump(session_id, queue, connected, stop, directory))
        self._pump_task = pump

        turn = _TurnState()
        seen_ids: set[str] = set()
        seen_order: deque[str] = deque()
        handled_permissions: set[str] = set()
        pending_permissions: set[asyncio.Task[None]] = set()
        pending_by_id: dict[str, asyncio.Task[None]] = {}
        last_error: Exception | None = None
        timed_out = False
        terminal_event: str | None = None

        try:
            try:
                await self._wait_for(connected.wait(), timeout=self._connect_timeout)
            except TimeoutError as exc:
                logger.error(
                    "SSE stream did not connect before the prompt",
                    extra={
                        "event": "opencode_sse_connect_timeout",
                        "session_id": session_id,
                        "directory": directory or self._client.directory,
                        "timeout_s": self._connect_timeout,
                    },
                )
                raise OpenCodeStreamError(
                    f"El stream SSE no se abrió en {self._connect_timeout:g}s "
                    f"(directory={directory or self._client.directory}).",
                    directory=directory,
                ) from exc

            logger.info(
                "OpenCode SSE stream connected",
                extra={
                    "event": "opencode_sse_connected",
                    "session_id": session_id,
                    "directory": directory or self._client.directory,
                },
            )

            if not is_new:
                # Existing sessions are switched only when model/agent differ;
                # v2 applies them on the session before the prompt. A failure
                # here is fatal and NEVER sends the prompt.
                await self._configure_existing_session(
                    session_id,
                    model=model,
                    agent=agent,
                    directory=directory,
                )

            try:
                await self._wait_for(
                    self._client.send_prompt(
                        session_id,
                        prompt,
                        model=model,
                        agent=agent,
                        directory=directory,
                    ),
                    timeout=self._request_timeout,
                )
            except TimeoutError as exc:
                logger.error(
                    "OpenCode prompt send timed out",
                    extra={
                        "event": "opencode_prompt_send_timeout",
                        "session_id": session_id,
                        "directory": directory or self._client.directory,
                        "timeout_s": self._request_timeout,
                    },
                )
                raise OpenCodeUnavailableError(
                    f"El servidor OpenCode no aceptó el prompt en "
                    f"{self._request_timeout:g}s (session={session_id})."
                ) from exc

            logger.info(
                "OpenCode prompt sent",
                extra={
                    "event": "opencode_prompt_sent",
                    "session_id": session_id,
                    "directory": directory or self._client.directory,
                },
            )

            deadline = self._clock() + effective_timeout
            first_deadline = self._clock() + self._first_event_timeout
            saw_event = False
            waited_for_permission = False
            permission_budget = _PermissionBudget(self._permission_timeout)
            permission_expired = False
            try:
                while not self._cancelled:
                    if pending_permissions:
                        # A human is deciding: SUSPEND the prompt idle deadline
                        # entirely. The turn is bounded only by the permission
                        # budget (0 = wait indefinitely for the human), never by
                        # OPENCODE_TIMEOUT. The budget is absolute for the whole
                        # spell, so settling one of several dialogs does not
                        # restart it.
                        waited_for_permission = True
                        wait_timeout = permission_budget.remaining(self._clock())
                        if wait_timeout is not None and wait_timeout <= 0:
                            timed_out = True
                            permission_expired = True
                            break
                    else:
                        if waited_for_permission:
                            # The dialog closed: restart the idle deadline so the
                            # human wait does not consume the prompt budget.
                            deadline = self._clock() + effective_timeout
                            waited_for_permission = False
                        permission_budget.clear()
                        remaining = deadline - self._clock()
                        if not saw_event:
                            # A healthy stream emits session events immediately.
                            # No event at all means the stream is scoped wrong
                            # or dead: fail fast instead of waiting out the
                            # (possibly 20 min) idle deadline in silence.
                            remaining = min(remaining, first_deadline - self._clock())
                        if remaining <= 0:
                            if not saw_event:
                                self._raise_no_events(session_id, directory)
                            timed_out = True
                            break
                        wait_timeout = remaining
                    try:
                        if pending_permissions:
                            item = await self._wait_with_permission(
                                queue, pending_permissions, wait_timeout
                            )
                            if item is _PERMISSION_SETTLED:
                                continue
                        else:
                            item = await self._wait_for_item(queue, wait_timeout)
                    except TimeoutError:
                        if not saw_event:
                            self._raise_no_events(session_id, directory)
                        if pending_permissions:
                            permission_expired = True
                        timed_out = True
                        break

                    if item is _STREAM_END:
                        break
                    if isinstance(item, _StreamFailure):
                        last_error = item.error
                        continue
                    if isinstance(item, _Reconcile):
                        reconciled = await self._handle_reconcile(
                            item,
                            session_id=session_id,
                            directory=directory,
                            turn=turn,
                            pending_permissions=pending_permissions,
                        )
                        if reconciled is not None:
                            terminal_event = reconciled
                            break
                        continue
                    if isinstance(item, _PermissionEvent):
                        saw_event = True
                        request = item.request
                        if request.session_id and request.session_id != session_id:
                            continue
                        if request.id in handled_permissions:
                            continue
                        handled_permissions.add(request.id)
                        await self._dispatch_permission(
                            request,
                            pending_permissions,
                            pending_by_id,
                            handled_permissions,
                        )
                        continue

                    event = cast(dict[str, Any], item)
                    event_id = _optional_str(event.get("id"))
                    if _is_duplicate(event_id, seen_ids, seen_order):
                        continue
                    if not _event_belongs_to_session(event, session_id):
                        continue

                    saw_event = True
                    deadline = self._clock() + effective_timeout
                    terminal = await self._process_event(
                        event,
                        session_id=session_id,
                        directory=directory,
                        turn=turn,
                        handled_permissions=handled_permissions,
                        pending_permissions=pending_permissions,
                        pending_by_id=pending_by_id,
                    )
                    if terminal is not None:
                        terminal_event = terminal
                        break
            except BaseException:
                await self._finish_permissions(
                    pending_permissions,
                    cancelled=False,
                    turn_ended=True,
                )
                pending_by_id.clear()
                raise

            # Give an in-flight reply a chance to leave before we return. Any
            # end that is not a cancellation/timeout means the turn is over:
            # dialogs left open are SETTLED (cancelled with a clear reason),
            # never awaited — gathering an unresolved handler would hang the
            # turn forever (N4).
            await self._finish_permissions(
                pending_permissions,
                cancelled=self._cancelled or timed_out,
                expired=permission_expired,
                turn_ended=not (self._cancelled or timed_out),
            )
            pending_by_id.clear()

            if self._cancelled:
                return AIBackendResult(
                    session_id=session_id,
                    cancelled=True,
                    permission_reply_not_accepted=self._reply_not_accepted > 0,
                )

            if timed_out:
                await self._abort()
                if permission_expired:
                    # N2: report what the budget really waited for, including
                    # the grace period, not just the configured timeout.
                    timeout_s = self._permission_timeout + PERMISSION_GRACE
                else:
                    timeout_s = effective_timeout
                logger.error(
                    "OpenCode permission budget expired without a decision"
                    if permission_expired
                    else "OpenCode prompt timed out without a terminal event",
                    extra={
                        "event": "opencode_prompt_timeout",
                        "session_id": session_id,
                        "timeout_s": timeout_s,
                        "reason": ("permission_budget_expired" if permission_expired else "idle"),
                        "text_length": len(turn.text),
                        "reasoning_length": 0,
                    },
                )
                if permission_expired:
                    raise OpenCodeStreamError(
                        f"El permiso de OpenCode no se resolvió en {timeout_s:g}s "
                        "(la interfaz no respondió a la solicitud).",
                        directory=directory,
                    )
                raise OpenCodeStreamError(
                    f"El turno de OpenCode no terminó en {effective_timeout:g}s "
                    "(sin session.idle ni mensaje final).",
                    directory=directory,
                )

            if terminal_event == "session.execution.interrupted":
                logger.info(
                    "OpenCode stream interrupted by the server",
                    extra={
                        "event": "opencode_stream_interrupted",
                        "session_id": session_id,
                        "terminal_event": terminal_event,
                    },
                )
                return AIBackendResult(
                    session_id=session_id,
                    cancelled=True,
                    permission_reply_not_accepted=self._reply_not_accepted > 0,
                )

            logger.info(
                "OpenCode stream completed",
                extra={
                    "event": "opencode_stream_completed",
                    "session_id": session_id,
                    "terminal_event": terminal_event,
                    "text_length": len(turn.text),
                    "reasoning_length": 0,
                },
            )

            text = turn.text
            if not text:
                text = await self._fallback_text(session_id, directory)

            if not text and last_error is not None:
                return AIBackendResult(
                    stderr=str(last_error),
                    returncode=1,
                    session_id=session_id,
                    permission_reply_not_accepted=self._reply_not_accepted > 0,
                )

            return AIBackendResult(
                stdout=text,
                session_id=session_id,
                permission_reply_not_accepted=self._reply_not_accepted > 0,
            )
        finally:
            self._queue = None
            self._pump_task = None
            stop.set()
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump

    async def _configure_existing_session(
        self,
        session_id: str,
        *,
        model: str,
        agent: str | None,
        directory: str | None,
    ) -> None:
        """Switch model/agent on an existing session before the prompt."""
        try:
            await self._wait_for(
                self._client.configure_session(
                    session_id,
                    model=model,
                    agent=agent,
                    directory=directory,
                ),
                timeout=self._request_timeout,
            )
        except TimeoutError as exc:
            logger.error(
                "OpenCode session configuration timed out",
                extra={
                    "event": "opencode_session_configure_timeout",
                    "session_id": session_id,
                    "directory": directory or self._client.directory,
                    "timeout_s": self._request_timeout,
                },
            )
            raise OpenCodeUnavailableError(
                f"El servidor OpenCode no configuró la sesión en "
                f"{self._request_timeout:g}s (session={session_id})."
            ) from exc

    async def _handle_reconcile(
        self,
        item: _Reconcile,
        *,
        session_id: str,
        directory: str | None,
        turn: _TurnState,
        pending_permissions: set[asyncio.Task[None]],
    ) -> str | None:
        """Reconcile a gap: recover only when the session is confirmed idle."""
        if pending_permissions or item.status != "idle":
            return None
        recovered = await self._recover_final_text(session_id, directory, turn)
        logger.info(
            "OpenCode turn reconciled after a stream gap",
            extra={
                "event": "opencode_stream_reconciled",
                "session_id": session_id,
                "status": item.status,
                "recovered_length": len(recovered),
            },
        )
        return "reconnect.idle"

    async def _wait_for(self, awaitable: Awaitable[_T], *, timeout: float) -> _T:
        """Race ``awaitable`` against a timeout (production: ``asyncio.wait_for``).

        When a test injects ``sleep``, that sleeper is raced instead of real
        time; its completion is treated exactly like a timeout.
        """
        if self._sleep is None:
            return await asyncio.wait_for(awaitable, timeout=timeout)
        target: asyncio.Future[_T] = asyncio.ensure_future(awaitable)
        sleeper: asyncio.Future[None] | None = None
        try:
            # Let an already-ready awaitable finish before arming the seam.
            await asyncio.sleep(0)
            if target.done():
                return target.result()
            sleeper = asyncio.ensure_future(self._sleep(timeout))
            waiters: set[asyncio.Future[Any]] = {target, sleeper}
            done, _ = await asyncio.wait(
                waiters,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if target in done:
                return target.result()
            raise TimeoutError
        finally:
            if sleeper is not None and not sleeper.done():
                sleeper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await sleeper
            if not target.done():
                target.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await target

    async def _wait_for_item(
        self,
        queue: asyncio.Queue[object],
        timeout: float | None,
    ) -> object:
        if self._sleep is None:
            return await asyncio.wait_for(queue.get(), timeout=timeout)
        if timeout is None:
            return await queue.get()
        getter: asyncio.Task[object] = asyncio.create_task(queue.get())
        try:
            done = await self._wait_first({getter}, timeout)
            if not done:
                raise TimeoutError
            return getter.result()
        finally:
            if not getter.done():
                getter.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await getter

    async def _wait_first(
        self,
        waiters: set[asyncio.Future[Any]],
        timeout: float | None,
    ) -> set[asyncio.Future[Any]]:
        """FIRST_COMPLETED wait; an injected ``sleep`` acts as the timeout."""
        if timeout is None or self._sleep is None:
            done, _ = await asyncio.wait(
                waiters,
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            return done
        sleeper: asyncio.Future[None] = asyncio.ensure_future(self._sleep(timeout))
        all_waiters: set[asyncio.Future[Any]] = {*waiters, sleeper}
        try:
            done, _ = await asyncio.wait(
                all_waiters,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not sleeper.done():
                sleeper.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await sleeper
        done.discard(sleeper)
        return done

    async def _wait_with_permission(
        self,
        queue: asyncio.Queue[object],
        pending: set[asyncio.Task[None]],
        timeout: float | None,
    ) -> object:
        """Await the next SSE item OR any pending permission settling.

        Returns the queue item when the stream wins, or ``_PERMISSION_SETTLED``
        when a permission task finished first (the caller re-checks the pending
        set and keeps waiting for the rest). Raises ``TimeoutError`` ONLY when
        the wait itself timed out with nothing completed: a settled permission
        next to another still-pending one is not an expired budget.
        """
        getter: asyncio.Task[object] = asyncio.create_task(queue.get())
        waiters: set[asyncio.Future[Any]] = {getter, *pending}
        try:
            done = await self._wait_first(waiters, timeout)
        except BaseException:
            getter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await getter
            raise
        if not done:
            # Nothing completed before the timeout: a real budget expiry.
            getter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await getter
            raise TimeoutError
        getter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await getter
        for finished in done:
            if finished is not getter:
                pending.discard(cast(asyncio.Task[None], finished))
        if getter.done() and not getter.cancelled():
            # The item arrived in the same tick we cancelled the getter: never
            # drop an SSE event just because a permission settled first.
            return getter.result()
        return _PERMISSION_SETTLED

    def _raise_no_events(self, session_id: str, directory: str | None) -> NoReturn:
        """Fail fast when the SSE stream produced no event for this session."""
        resolved = directory or self._client.directory
        logger.error(
            "OpenCode stream produced no events after the prompt",
            extra={
                "event": "opencode_stream_no_events",
                "session_id": session_id,
                "directory": resolved,
                "timeout_s": self._first_event_timeout,
            },
        )
        raise OpenCodeStreamError(
            f"El stream SSE no emitió eventos para la sesión {session_id} en "
            f"{self._first_event_timeout:g}s (directory={resolved}). Revisa que el "
            "workdir de la conversación sea el directorio del proyecto.",
            directory=directory,
        )

    async def _process_event(
        self,
        event: dict[str, Any],
        *,
        session_id: str,
        directory: str | None,
        turn: _TurnState,
        handled_permissions: set[str],
        pending_permissions: set[asyncio.Task[None]],
        pending_by_id: dict[str, asyncio.Task[None]],
    ) -> str | None:
        """Apply one normalized v2 event. Returns a terminal reason at end."""
        event_type = event.get("type")
        if not isinstance(event_type, str) or not event_type:
            return None
        raw_data = event.get("data")
        data = cast(dict[str, Any], raw_data) if isinstance(raw_data, dict) else {}

        if event_type == "session.text.started":
            key = _text_block_key(data)
            if key is not None:
                turn.ensure_block(key)
            return None

        if event_type == "session.text.delta":
            key = _text_block_key(data)
            delta = data.get("delta")
            if key is None or not isinstance(delta, str) or not delta:
                return None
            separator = turn.separator_before(key, delta)
            if turn.append_text(key, delta):
                await self._emit_delta(separator + delta)
                await self._emit_progress(turn)
            return None

        if event_type == "session.text.ended":
            key = _text_block_key(data)
            if key is None:
                return None
            raw_text = data.get("text")
            authoritative = raw_text if isinstance(raw_text, str) else None
            turn.end_block(key, authoritative)
            return None

        if event_type == "permission.asked":
            request = permission_from_v2(data, session_id_fallback=session_id)
            if request is None or not request.id:
                return None
            if request.session_id and request.session_id != session_id:
                return None
            if request.id in handled_permissions:
                return None
            handled_permissions.add(request.id)
            await self._dispatch_permission(
                request,
                pending_permissions,
                pending_by_id,
                handled_permissions,
            )
            return None

        if event_type == "permission.replied":
            request_id = data.get("requestID")
            if isinstance(request_id, str) and request_id:
                task = pending_by_id.pop(request_id, None)
                if task is not None:
                    pending_permissions.discard(task)
                    task.cancel(PERMISSION_TURN_ENDED_REASON)
            return None

        if event_type == "session.execution.succeeded":
            return "session.execution.succeeded"

        if event_type == "session.execution.failed":
            raise OpenCodeStreamError(
                f"OpenCode reportó un error en la sesión ({_execution_error_message(data)}).",
                directory=directory,
            )

        if event_type == "session.execution.interrupted":
            return "session.execution.interrupted"

        if event_type == "session.idle":
            if pending_permissions:
                return None
            status = await self._probe_session_status(session_id, directory)
            if status in ("busy", "retry"):
                return None
            return "session.idle"

        # session.execution.started, reasoning.*, tool.*, step.*, shell.*,
        # inbox.*, compaction.* and unknown events: stream alive only.
        return None

    async def _probe_session_status(
        self,
        session_id: str,
        directory: str | None,
    ) -> str | None:
        try:
            return await self._client.get_session_status(session_id, directory=directory)
        except Exception:
            log_exception(
                "opencode_stream_status_probe_failed",
                module=__name__,
                level=logging.WARNING,
                session_id=session_id,
            )
            return None

    async def _emit_delta(self, delta: str) -> None:
        """Forward a visible text delta (no throttle, no tail)."""
        callback = self._on_delta
        if callback is None or not delta:
            return
        try:
            await callback(delta)
        except Exception:
            log_exception(
                "opencode_delta_callback_failed",
                module=__name__,
                level=logging.DEBUG,
            )

    async def _emit_progress(self, turn: _TurnState) -> None:
        if self._progress is not None:
            await self._progress.emit(turn.progress)

    async def _dispatch_permission(
        self,
        request: PermissionRequest,
        pending: set[asyncio.Task[None]],
        pending_by_id: dict[str, asyncio.Task[None]],
        handled_permissions: set[str],
    ) -> None:
        """Reply now (fail closed) or delegate to the Phase 3 handler."""
        if self._permission_handler is None:
            logger.warning(
                "Permission request rejected: approver not configured",
                extra={
                    "event": "permission_fail_closed",
                    "request_id": request.id,
                    "session_id": request.session_id,
                },
            )
            accepted = await self._reply_permission(
                request,
                PermissionDecision(reply="reject", message=PHASE3_REJECT_MESSAGE),
            )
            if not accepted and request.id:
                handled_permissions.discard(request.id)
            return

        task = asyncio.create_task(self._resolve_permission(request, handled_permissions))
        pending.add(task)
        pending_by_id[request.id] = task

        def _settled(done: asyncio.Task[None], request_id: str = request.id) -> None:
            pending.discard(done)
            if pending_by_id.get(request_id) is done:
                pending_by_id.pop(request_id, None)

        task.add_done_callback(_settled)

    async def _resolve_permission(
        self,
        request: PermissionRequest,
        handled_permissions: set[str],
    ) -> None:
        handler = self._permission_handler
        if handler is None:  # defensive: the handler can never disappear here
            return
        try:
            decision = await handler(request)
        except Exception:
            log_exception(
                "permission_handler_failed",
                module=__name__,
                level=logging.ERROR,
            )
            decision = PermissionDecision(
                reply="reject",
                message="Error interno al solicitar la aprobación.",
            )
        accepted = await self._reply_permission(request, decision)
        if not accepted and request.id:
            # A definitive non-accepted reply (wire False/404/409/400/malformed)
            # leaves the request pending on the server. Drop the dedupe mark so
            # a later reconcile can surface it again instead of swallowing it;
            # fail-closed behavior is unchanged (nothing is auto-approved).
            handled_permissions.discard(request.id)

    async def _reply_permission(
        self,
        request: PermissionRequest,
        decision: PermissionDecision,
    ) -> bool:
        """Send the decision; retry ONCE only when the request never landed.

        A connect-phase failure (``httpx.ConnectError``/``ConnectTimeout``) is
        the ONLY safe retry: the server never saw the reply, so resending it
        cannot duplicate a side effect. A read timeout or a 5xx is ambiguous
        (the server may already have applied it), so it is never retried.

        Returns ``True`` when the server accepted the reply. On failure
        (``False`` from the wire seam, 404/409/400, transport error) it returns
        ``False`` AND records the explicit "not accepted" state exposed by
        ``AIBackendResult``: a silent success would tell the user their decision
        was applied when it was not.
        """
        try:
            accepted = await self._send_permission_reply(request, decision)
        except OpenCodeUnavailableError as exc:
            if not exc.retryable:
                self._record_reply_not_accepted(request, decision, exc, retried=False)
                return False
            logger.warning(
                "Retrying permission reply after a connect failure",
                extra={
                    "event": "permission_reply_retry",
                    "request_id": request.id,
                    "session_id": request.session_id,
                    "retry_delay_s": self._reply_retry_delay,
                },
            )
        except Exception as exc:
            # A 4xx/5xx is typed by the client; anything else here is just as
            # ambiguous, so never retry it.
            self._record_reply_not_accepted(request, decision, exc, retried=False)
            return False
        else:
            if accepted:
                return True
            self._record_reply_not_accepted(request, decision, None, retried=False)
            return False

        await asyncio.sleep(self._reply_retry_delay)
        try:
            accepted = await self._send_permission_reply(request, decision)
        except Exception as exc:
            self._record_reply_not_accepted(request, decision, exc, retried=True)
            return False
        if not accepted:
            self._record_reply_not_accepted(request, decision, None, retried=True)
            return False

        logger.info(
            "Permission reply accepted after retry",
            extra={
                "event": "permission_reply_retried",
                "request_id": request.id,
                "session_id": request.session_id,
            },
        )
        return True

    async def _send_permission_reply(
        self,
        request: PermissionRequest,
        decision: PermissionDecision,
    ) -> bool:
        session_id = request.session_id or self._active_session_id or ""
        return bool(
            await self._client.reply_permission(
                request.id,
                decision.reply,
                decision.message,
                session_id=session_id,
                directory=self._active_directory,
            )
        )

    def _record_reply_not_accepted(
        self,
        request: PermissionRequest,
        decision: PermissionDecision,
        exc: Exception | None,
        *,
        retried: bool,
    ) -> None:
        """Record + log an unapplied decision (never a silent success).

        ``_reply_not_accepted`` is surfaced through ``AIBackendResult`` so a
        frontend can warn the user that the agent may still be waiting.
        """
        self._reply_not_accepted += 1
        logger.error(
            "Permission reply not accepted: the user's decision was NOT applied",
            extra={
                "event": "permission_reply_not_accepted",
                "request_id": request.id,
                "session_id": request.session_id,
                "reply": decision.reply,
                "retried": retried,
                "error_type": type(exc).__name__ if exc is not None else "ReplyNotAccepted",
                "error": str(exc)[:200]
                if exc is not None
                else "El servidor no aceptó la respuesta",
            },
        )

    @staticmethod
    async def _finish_permissions(
        pending: set[asyncio.Task[None]],
        *,
        cancelled: bool,
        expired: bool = False,
        turn_ended: bool = False,
    ) -> None:
        """Settle in-flight permission tasks before the turn returns.

        ``expired`` tags the cancellation so the router reports "the human
        timed out" instead of "the turn was interrupted". ``turn_ended``
        cancels dialogs still open when the turn reached a terminal event:
        awaiting an answer that will never come would hang the turn forever.
        """
        if not pending:
            return
        if cancelled or turn_ended:
            reason: str | None = None
            if expired:
                reason = PERMISSION_BUDGET_EXPIRED_REASON
            elif turn_ended:
                reason = PERMISSION_TURN_ENDED_REASON
            for task in pending:
                task.cancel(reason)
        await asyncio.gather(*pending, return_exceptions=True)
        pending.clear()

    # ── SSE pump: reconnect, backoff, reconcile ────────────────────────────

    async def _pump(
        self,
        session_id: str,
        queue: asyncio.Queue[object],
        connected: asyncio.Event,
        stop: asyncio.Event,
        directory: str | None,
    ) -> None:
        """Feed events into ``queue`` forever; reconnect forever while alive."""
        attempt = 0
        while not stop.is_set():
            if attempt:
                # We may have missed a permission or the terminal while
                # disconnected: reconcile per-session permissions + active map.
                for request in await self._pending_permissions(session_id, directory):
                    await queue.put(_PermissionEvent(request))
                await queue.put(_Reconcile(await self._probe_session_status(session_id, directory)))
                delay = min(
                    self._reconnect_initial * (2 ** (attempt - 1)),
                    self._reconnect_max,
                )
                logger.warning(
                    "Reconnecting to the OpenCode SSE stream",
                    extra={
                        "event": "opencode_sse_reconnect",
                        "session_id": session_id,
                        "attempt": attempt,
                        "delay_s": round(delay, 3),
                    },
                )
                try:
                    await self._wait_for(stop.wait(), timeout=delay)
                    break
                except TimeoutError:
                    pass

            attempt += 1
            try:
                async for event in self._client.stream_events(
                    on_connect=connected.set,
                    directory=directory,
                ):
                    if stop.is_set():
                        break
                    await queue.put(event)
                if stop.is_set():
                    break
                await queue.put(
                    _StreamFailure(
                        OpenCodeUnavailableError("La conexión SSE terminó inesperadamente.")
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await queue.put(_StreamFailure(exc))

        await queue.put(_STREAM_END)

    async def _pending_permissions(
        self,
        session_id: str,
        directory: str | None,
    ) -> list[PermissionRequest]:
        try:
            pending = await self._client.list_permissions(
                session_id=session_id,
                directory=directory,
            )
        except Exception:
            log_exception(
                "opencode_permission_reconcile_failed",
                module=__name__,
                level=logging.WARNING,
            )
            return []
        return [
            request
            for request in pending
            if not request.session_id or request.session_id == session_id
        ]

    # ── Fallback / recovery ────────────────────────────────────────────────

    async def _fallback_text(self, session_id: str, directory: str | None) -> str:
        """Last-resort final text: the last assistant message from the server."""
        try:
            messages = await self._client.get_messages(session_id, directory=directory)
        except OpenCodeServerError:
            log_exception(
                "opencode_messages_fallback_failed",
                module=__name__,
                level=logging.WARNING,
            )
            return ""
        return _assistant_text(messages)

    async def _recover_final_text(
        self,
        session_id: str,
        directory: str | None,
        turn: _TurnState,
    ) -> str:
        """Recover missing final text after a gap; never emits deltas."""
        try:
            messages = await self._client.get_messages(
                session_id,
                limit=50,
                directory=directory,
            )
        except Exception:
            log_exception(
                "opencode_stream_reconcile_messages_failed",
                module=__name__,
                level=logging.WARNING,
                session_id=session_id,
            )
            return ""
        recovered = _assistant_text(messages)
        if recovered:
            turn.recover(recovered)
        return recovered


# ── Event parsing helpers ──────────────────────────────────────────────────


def _event_belongs_to_session(event: dict[str, Any], session_id: str) -> bool:
    event_session = event.get("session_id")
    return not isinstance(event_session, str) or not event_session or event_session == session_id


def _text_block_key(data: dict[str, Any]) -> _BlockKey | None:
    message_id = data.get("assistantMessageID")
    ordinal = data.get("ordinal")
    if not isinstance(message_id, str) or not message_id:
        return None
    if isinstance(ordinal, bool) or not isinstance(ordinal, int):
        return None
    return (message_id, ordinal)


def _is_duplicate(
    event_id: str | None,
    seen: set[str],
    order: deque[str],
) -> bool:
    if not event_id:
        return False
    if event_id in seen:
        return True
    seen.add(event_id)
    order.append(event_id)
    if len(order) > DEDUP_LIMIT:
        seen.discard(order.popleft())
    return False


def _execution_error_message(data: dict[str, Any]) -> str:
    """Extract ``session.execution.failed`` human text (``error.message`` first)."""
    error = data.get("error")
    if isinstance(error, dict):
        error_data = cast(dict[str, Any], error)
        message = error_data.get("message")
        if isinstance(message, str) and message:
            return message
        fallback = _error_message({"error": error_data})
        if fallback != "error desconocido":
            return fallback
        if error_data:
            try:
                summary = json.dumps(error_data, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                summary = str(error_data)
            return summary[:200]
    return _error_message(data)


def _error_message(payload: dict[str, Any]) -> str:
    """Best-effort human-readable message from ``error`` payloads."""
    error = payload.get("error", payload)
    if isinstance(error, dict):
        data = error.get("data")
        if isinstance(data, dict):
            data_message = data.get("message")
            if isinstance(data_message, str) and data_message:
                return data_message
        for key in ("message", "name", "type"):
            value = error.get(key)
            if isinstance(value, str) and value:
                return value
    if isinstance(error, str) and error:
        return error
    return "error desconocido"


def _assistant_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        info = message.get("info")
        if not isinstance(info, dict) or info.get("role") != "assistant":
            continue
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        texts = [
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        ]
        if texts:
            return _join_text_blocks(texts)
    return ""


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
