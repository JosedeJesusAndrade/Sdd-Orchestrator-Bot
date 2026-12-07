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

from collections.abc import Sequence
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


#: Shown when a send collides with an existing session (unlikely from the UI).
SESSION_EXISTS_NOTICE = "⚠️ Esa sesión ya existe."


def reason_notice(
    reason: str | None,
    *,
    retry_after: float | None = None,
    limit: int | None = None,
) -> str:
    """Copy for a gateway ``409`` chosen by machine ``reason`` (R-FLET-06).

    Mirrors :func:`busy_notice` but takes the gateway's typed ``reason`` instead
    of a core ``SubmissionResult``, so the HTTP client never inspects text. The
    ``Retry-After`` hint is appended when the server sends one.
    """
    if reason == "concurrency_limit":
        notice = concurrency_limit_notice(
            DEFAULT_CONCURRENCY_LIMIT if limit is None else limit
        )
    elif reason == "session_exists":
        notice = SESSION_EXISTS_NOTICE
    else:
        notice = SESSION_BUSY_NOTICE
    if retry_after is not None and retry_after > 0:
        notice = f"{notice} Reintenta en ~{retry_after:.0f}s."
    return notice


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
