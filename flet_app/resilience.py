"""Resilience helpers for the Flet frontend (UI-copy decisions only).

Principle: the app must NEVER be stuck, partial or busy-misreported after a
disconnect, restart or crash. The state is derived from the SERVER, never from
the lost in-memory UI state; the user must always see a clear outcome instead of
a frozen screen.

The heavy lifting (reconcile, abort, history sync) lives in ``PromptService`` so
it stays frontend-agnostic; this module only turns the reconciled state into the
copy the Flet UI shows.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from services.prompt_service import ReconcileResult, SubmissionResult

#: Shown when a prompt cannot be started because THIS session is still busy.
BUSY_NOTICE = (
    "⏳ El agente sigue trabajando en esta sesión. Espera un momento o pulsa "
    "detener para cancelar el turno."
)

#: Alias for the session-scoped rejection (``reason="session_busy"``).
SESSION_BUSY_NOTICE = BUSY_NOTICE

#: Default concurrent-turn limit (R-CONC-01). The effective limit is shown in
#: the copy too, so an elevated ``API_MAX_CONCURRENT_TURNS`` is never hidden.
DEFAULT_CONCURRENCY_LIMIT = 3

#: Shown when the DISTINCT-session limit is reached (R-CONC-03). ``{limit}`` is
#: the effective limit in force, not a hard-coded 3.
CONCURRENCY_LIMIT_NOTICE = (
    "⚠️ Límite de turnos simultáneos alcanzado. El valor predeterminado es 3 y el "
    "límite efectivo actual es {limit}. Puedes elevarlo definiendo la variable de "
    "entorno API_MAX_CONCURRENT_TURNS (rango 1–8)."
)


def concurrency_limit_notice(limit: int) -> str:
    """Return the limit copy for the EFFECTIVE ``limit`` in force."""
    return CONCURRENCY_LIMIT_NOTICE.format(limit=limit)

#: Grace window for a dropped connection. A transient network blip (phone loses
#: Wi-Fi for a few seconds) reconnects well within this window; a real disconnect
#: does not, and only then is the abandoned turn aborted.
DISCONNECT_GRACE_S = 45.0


class DisconnectGuard:
    """Decide WHEN a dropped connection should abort the in-flight turn (F5).

    A Flet ``on_disconnect`` fires on ANY lost websocket, including a transient
    network blip. Aborting there would kill a legitimately running turn — bad UX.
    So a disconnect only ARMS a grace timer: if the connection comes back
    (``disarm`` from ``on_connect``) the timer is cancelled and the turn keeps
    running; if the grace elapses the turn really is orphaned and gets aborted.
    A ``close`` (the user closed the app) aborts immediately.
    """

    def __init__(
        self,
        abort: Callable[[], Awaitable[bool]],
        *,
        grace_s: float = DISCONNECT_GRACE_S,
    ) -> None:
        self._abort = abort
        self._grace_s = grace_s
        self._timer: asyncio.Task[None] | None = None

    @property
    def armed(self) -> bool:
        """True while a disconnect grace timer is still pending."""
        return self._timer is not None and not self._timer.done()

    def disarm(self) -> None:
        """Cancel a pending abort; the reconnect proved it was only a blip."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def schedule_disconnect(self) -> None:
        """Arm the grace timer synchronously.

        Unlike :meth:`on_disconnect`, this arms the timer the moment it is
        called (instead of when a queued coroutine finally starts). That way a
        ``disarm`` that arrives on the same tick — before the scheduled task has
        had a chance to run — still cancels it and prevents the abort. Requires
        a running event loop.
        """
        self.disarm()
        self._timer = asyncio.get_running_loop().create_task(self._abort_after_grace())

    async def on_disconnect(self) -> None:
        """Arm the grace timer; abort only if no reconnect arrives in time."""
        self.schedule_disconnect()

    async def on_close(self) -> bool:
        """Abort immediately: closing the app is not a blip."""
        self.disarm()
        return await self._abort()

    async def _abort_after_grace(self) -> None:
        await asyncio.sleep(self._grace_s)
        self._timer = None
        await self._abort()


def busy_notice(
    result: SubmissionResult | ReconcileResult,
    *,
    max_concurrent_turns: int | None = None,
) -> str | None:
    """Return the user-facing notice for a rejected send, else ``None``.

    The copy is chosen by ``reason`` (R-UI-04/R-CONC-03): a busy SAME session
    keeps the historical notice, while an exceeded DISTINCT-session limit shows
    the default 3 AND the effective limit (plus the ``API_MAX_CONCURRENT_TURNS``
    hint). ``ReconcileResult`` is still accepted for callers that only have the
    server truth; it maps to the session-scoped notice.
    """
    if isinstance(result, ReconcileResult):
        return SESSION_BUSY_NOTICE if result.busy else None
    if not result.busy:
        return None
    if result.reason == "concurrency_limit":
        limit = (
            DEFAULT_CONCURRENCY_LIMIT
            if max_concurrent_turns is None
            else max_concurrent_turns
        )
        return concurrency_limit_notice(limit)
    return SESSION_BUSY_NOTICE


@dataclass(frozen=True, slots=True)
class WorkdirPeerNotice:
    """What the composer should render for the current workdir-peer situation."""

    peers: tuple[str, ...] = ()
    show_banner: bool = False
    show_indicator: bool = False


class WorkdirPeerNoticeState:
    """First-occurrence banner, then a discreet indicator (R-WORKDIR-02).

    The banner is shown ONCE per "situation" (a session that starts sharing its
    workdir with another active turn); later evaluations while the peers persist
    show only the discreet indicator and never repeat the banner. When the peers
    disappear the warned state is cleared so a future conflict warns again. This
    is a pure state machine: it never blocks or serializes sends (R-WORKDIR-03).
    """

    def __init__(self) -> None:
        self._warned: set[str] = set()

    @property
    def warned(self) -> frozenset[str]:
        """Sessions that already saw the banner in the current situation."""
        return frozenset(self._warned)

    def evaluate(
        self, session_name: str, peers: Sequence[str]
    ) -> WorkdirPeerNotice:
        """Decide the banner/indicator for ``session_name`` given ``peers``."""
        unique = tuple(
            dict.fromkeys(peer for peer in peers if peer and peer != session_name)
        )
        if not unique:
            self._warned.discard(session_name)
            return WorkdirPeerNotice()
        if session_name in self._warned:
            return WorkdirPeerNotice(unique, show_indicator=True)
        self._warned.add(session_name)
        return WorkdirPeerNotice(unique, show_banner=True)

    def dismiss(self, session_name: str) -> None:
        """Dismiss the banner; a persistent situation falls back to the indicator."""
        self._warned.add(session_name)
