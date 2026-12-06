"""Concurrency policies for the process-wide turn semaphore (P1b / R-LIMIT-01..06).

The guard is a pure decision over a set of active :class:`SessionTurnKey` values
and a target key. Extracting it behind :class:`ConcurrencyPolicy` keeps
``PromptService`` CLOSED for modification: new admission rules are added by
composing a new policy (or decorating an existing one), never by editing the
service.

Two policies ship here:

``GlobalLimitPolicy``
    The default: one turn per session, plus a process-wide ceiling on DISTINCT
    sessions. This is the N1 GLOBAL semaphore (R-LIMIT-01/02).

``PerClientCapPolicy``
    An OPTIONAL decorator that caps a single client on top of any inner policy.
    It is added/removed by wiring — ``PromptService`` never learns about it — so
    the sub-cap knob stays an extension (R-LIMIT-06).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from services.prompt_service import BusyReason, SessionTurnKey


class ConcurrencyPolicy(Protocol):
    """Decide whether ``target`` may start, given the active keys (R-LIMIT-01)."""

    def evaluate(
        self, active_keys: set[SessionTurnKey], target: SessionTurnKey
    ) -> BusyReason | None:
        """Return a rejection reason, or ``None`` to admit the target."""
        ...


class GlobalLimitPolicy:
    """Default policy: same-session is serial; distinct sessions up to a ceiling.

    ``evaluate`` performs no I/O and no awaits, so the caller can reserve the
    accepted slot in the same event-loop tick (R-LIMIT-02).
    """

    def __init__(self, limit: int) -> None:
        # The limit is already normalized by ``normalize_max_concurrent_turns``;
        # defend the invariant here too so a direct construction can never be 0.
        self._limit = max(1, limit)

    def evaluate(
        self, active_keys: set[SessionTurnKey], target: SessionTurnKey
    ) -> BusyReason | None:
        if target in active_keys:
            return "session_busy"
        if len(active_keys) >= self._limit:
            return "concurrency_limit"
        return None


class PerClientCapPolicy:
    """Decorator policy: cap how many turns one client may hold (R-LIMIT-06).

    The inner (global) policy is evaluated FIRST: the shared ceiling always
    wins. Only when the inner policy admits the turn is the per-client sub-cap
    checked, reusing the same ``concurrency_limit`` reason so the 409 contract
    is unchanged.
    """

    def __init__(self, inner: ConcurrencyPolicy, cap: int) -> None:
        self._inner = inner
        self._cap = max(1, cap)

    def evaluate(
        self, active_keys: set[SessionTurnKey], target: SessionTurnKey
    ) -> BusyReason | None:
        reason = self._inner.evaluate(active_keys, target)
        if reason is not None:
            return reason
        same_client = sum(
            1
            for key in active_keys
            if key.conversation_id == target.conversation_id
        )
        if same_client >= self._cap:
            return "concurrency_limit"
        return None
