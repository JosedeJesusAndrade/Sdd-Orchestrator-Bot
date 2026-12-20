"""Per-chat SSE event pump for the Telegram client (Phase 3B / R-TG-CLI-02).

The pump consumes ``GatewayClient.events`` for one chat, keeps the
``Last-Event-ID`` cursor in memory, reconnects with capped exponential backoff
and reconciles server state on startup and on ``resync``. Comment heartbeat
frames are observed as liveness keepalives without advancing the cursor. It is
transport-only and UI-free: turn/permission handling is injected through
callbacks.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from gateway.sse import HEARTBEAT_EVENT, RESYNC_EVENT, backoff_delay
from utils.logging import get_module_logger

if TYPE_CHECKING:
    from gateway import dto
    from gateway.client import Event, GatewayClient

logger = get_module_logger(__name__)

TurnHandler = Callable[["Event"], Awaitable[None]]
PayloadHandler = Callable[[Mapping[str, Any]], Awaitable[None]]
ReconcileHandler = Callable[["ResyncSnapshot"], Awaitable[None]]
Sleeper = Callable[[float], Awaitable[None]]
T = TypeVar("T")

_HELLO_EVENT = "hello"


@dataclass(frozen=True, slots=True)
class ResyncSnapshot:
    """Server state recovered from REST during startup/resync reconciliation."""

    reason: str
    state: dto.PromptStateResponse | None
    sessions: dto.SessionListSnapshotOut | None
    messages: tuple[dto.MessageOut, ...]
    permissions: tuple[dto.PermissionRequestOut, ...]
    event: Event | None = None


def _pending_permission_payload(request: dto.PermissionRequestOut) -> dict[str, Any]:
    """Translate a pending permission DTO into the ``permission.asked`` shape."""
    metadata = dict(request.metadata or {})
    parts: list[str] = []
    command = metadata.get("command")
    if isinstance(command, str) and command.strip():
        parts.append(command.strip())
    for key in ("path", "description", "title"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(f"{key}: {value.strip()}")
    agent = metadata.get("agent")
    return {
        "request_id": request.id,
        "permission": request.permission,
        "patterns": list(request.patterns),
        "agent": agent if isinstance(agent, str) and agent else None,
        "metadata_summary": "; ".join(parts)[:200],
        "metadata": metadata,
        "always": list(request.always),
    }


def _resync_reason(event: Event) -> str:
    reason = event.payload.get("reason")
    return reason if isinstance(reason, str) and reason else "resync"


class TelegramEventPump:
    """Resilient per-chat SSE consumer with memory-only reconnect cursor."""

    def __init__(
        self,
        gateway: GatewayClient,
        *,
        chat_id: int | None = None,
        on_turn: TurnHandler | None = None,
        on_permission_asked: PayloadHandler | None = None,
        on_permission_resolved: PayloadHandler | None = None,
        on_reconcile: ReconcileHandler | None = None,
        on_heartbeat: PayloadHandler | None = None,
        session: str | None = None,
        base_delay: float = 0.5,
        max_delay: float = 30.0,
        jitter: float = 0.5,
        sleep: Sleeper = asyncio.sleep,
        rand: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._gateway = gateway
        self._chat_id = chat_id
        self._on_turn = on_turn
        self._on_permission_asked = on_permission_asked
        self._on_permission_resolved = on_permission_resolved
        self._on_reconcile = on_reconcile
        self._on_heartbeat = on_heartbeat
        self._session = session
        self._base_delay = base_delay
        self._max_delay = max_delay
        self._jitter = jitter
        self._sleep = sleep
        self._rand = rand
        self._clock = clock
        self._last_event_id: int | None = None
        self._reconnects = 0
        self._heartbeats = 0
        self._last_liveness: float | None = None
        self._startup_reconciled = False
        self._stopped = asyncio.Event()

    @property
    def last_event_id(self) -> int | None:
        """Highest event id seen; replayed as ``Last-Event-ID`` on reconnect."""
        return self._last_event_id

    @property
    def reconnects(self) -> int:
        """Number of reconnection cycles performed."""
        return self._reconnects

    @property
    def stopped(self) -> bool:
        """Whether clean shutdown has been requested."""
        return self._stopped.is_set()

    @property
    def heartbeats(self) -> int:
        """Number of comment heartbeat frames observed on the stream."""
        return self._heartbeats

    @property
    def last_liveness(self) -> float | None:
        """Clock reading of the last event/heartbeat observed."""
        return self._last_liveness

    def stop(self) -> None:
        """Request a clean shutdown; the run loop exits after the current step."""
        self._stopped.set()

    async def run(self, *, max_cycles: int | None = None) -> None:
        """Consume the stream until stopped (or ``max_cycles`` for tests)."""
        cycles = 0
        while not self._stopped.is_set() and (max_cycles is None or cycles < max_cycles):
            cycles += 1
            if not self._startup_reconciled:
                self._startup_reconciled = True
                await self.reconcile(reason="startup")
            try:
                async for event in self._gateway.events(
                    session=self._session, last_event_id=self._last_event_id
                ):
                    if self._stopped.is_set():
                        break
                    self._last_liveness = self._clock()
                    if not self._track(event):
                        continue
                    await self._dispatch(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "SSE stream failed; reconnecting",
                    extra={
                        "event": "telegram_sse_reconnect",
                        "chat_id": self._chat_id,
                        "error_type": type(exc).__name__,
                    },
                )

            if self._stopped.is_set():
                return
            if max_cycles is not None and cycles >= max_cycles:
                return
            delay = backoff_delay(
                self._reconnects,
                base=self._base_delay,
                cap=self._max_delay,
                jitter=self._jitter,
                rand=self._rand,
            )
            self._reconnects += 1
            await self._sleep(delay)

    async def reconcile(self, *, reason: str = "resync", event: Event | None = None) -> ResyncSnapshot:
        """Fetch server truth and dispatch recovery callbacks without resubmitting."""
        state = await self._call(
            self._gateway.state(), None, "state"
        )
        sessions = await self._call(
            self._gateway.list_sessions(), None, "list_sessions"
        )
        handle = self._active_handle(state, sessions)
        messages: list[dto.MessageOut] = []
        if handle is not None:
            messages = await self._call(
                self._gateway.messages(handle), messages, "messages"
            )
        permissions = await self._call(
            self._gateway.list_permissions(), [], "list_permissions"
        )
        snapshot = ResyncSnapshot(
            reason=reason,
            state=state,
            sessions=sessions,
            messages=tuple(messages),
            permissions=tuple(permissions),
            event=event,
        )
        if self._on_reconcile is not None:
            await self._on_reconcile(snapshot)
        if self._on_permission_asked is not None:
            for request in snapshot.permissions:
                await self._on_permission_asked(_pending_permission_payload(request))
        return snapshot

    async def _call(self, awaitable: Awaitable[T], default: T, name: str) -> T:
        try:
            return await awaitable
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Telegram event pump reconciliation step failed",
                extra={
                    "event": "telegram_reconcile_step_failed",
                    "chat_id": self._chat_id,
                    "step": name,
                    "error_type": type(exc).__name__,
                },
            )
            return default

    def _active_handle(
        self,
        state: dto.PromptStateResponse | None,
        sessions: dto.SessionListSnapshotOut | None,
    ) -> str | None:
        if state is not None and state.session:
            return state.session
        if sessions is not None:
            active = next((item for item in sessions.sessions if item.is_active), None)
            if active is not None:
                return active.name
        return None

    def _track(self, event: Event) -> bool:
        # ``hello``/``resync`` are per-connection control frames, not resumable
        # events. They consume a server sequence id but can be emitted after
        # live events queued in the handshake window, so counting their id
        # would drop those lower-id (real) events as duplicates.
        if event.type in (_HELLO_EVENT, RESYNC_EVENT):
            return True
        event_id = event.event_id
        if event_id <= 0:
            return True
        if self._last_event_id is not None and event_id <= self._last_event_id:
            return False
        self._last_event_id = event_id
        return True

    async def _dispatch(self, event: Event) -> None:
        event_type = event.type
        if event_type == _HELLO_EVENT:
            return
        if event_type == HEARTBEAT_EVENT:
            self._heartbeats += 1
            if self._on_heartbeat is not None:
                await self._on_heartbeat(event.payload)
            return
        if event_type.startswith("turn."):
            if self._on_turn is not None:
                await self._on_turn(event)
        elif event_type == "permission.asked":
            if self._on_permission_asked is not None:
                await self._on_permission_asked(event.payload)
        elif event_type == "permission.resolved":
            if self._on_permission_resolved is not None:
                await self._on_permission_resolved(event.payload)
        elif event_type == RESYNC_EVENT:
            await self.reconcile(reason=_resync_reason(event), event=event)


__all__ = ["ResyncSnapshot", "TelegramEventPump"]
