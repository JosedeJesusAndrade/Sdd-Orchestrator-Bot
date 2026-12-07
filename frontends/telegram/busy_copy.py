"""Map a ``SubmissionResult`` to Telegram copy by machine reason (R-PIPE-03).

The mapping is a REGISTRY of reason -> copy builder, not an if/else chain: a new
rejection reason is added with :func:`register_busy_copy` without touching the
dispatch logic in :func:`copy_for`. This keeps this adapter OPEN for extension
(new reasons) and CLOSED for modification.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from services.prompt_service import SubmissionResult

    #: A builder receives the rejection result (or ``None`` for a gateway reason)
    #: and the locale strings module.
    CopyBuilder = Callable[[Any, Any], str]


def _session_busy(_result: Any, strings: Any) -> str:
    return str(strings.OPEN_BUSY)


def _concurrency_limit(_result: Any, strings: Any) -> str:
    return str(strings.CONCURRENCY_LIMIT)


def _denied(_result: Any, strings: Any) -> str:
    return str(strings.PROMPT_DENIED)


#: Reason -> copy builder. Extend via ``register_busy_copy``; never edit
#: ``copy_for`` to add a reason.
_BY_REASON: dict[str, CopyBuilder] = {
    "session_busy": _session_busy,
    "concurrency_limit": _concurrency_limit,
}


def register_busy_copy(reason: str, builder: CopyBuilder) -> None:
    """Register (or override) the copy builder for one busy ``reason``."""
    _BY_REASON[reason] = builder


def copy_for(result: SubmissionResult, strings: Any) -> str | None:
    """Return the Telegram copy for ``result``, or ``None`` when accepted.

    Precedence:
      - accepted -> no copy (the turn ran/scheduled);
      - not accepted and not busy -> the denial copy;
      - busy -> the registered builder for ``reason`` (unknown reasons fall back
        to the generic busy copy so a rejection is NEVER silent).
    """
    if result.accepted:
        return None
    if not result.busy:
        return _denied(result, strings)
    builder = _BY_REASON.get(result.reason or "")
    if builder is None:
        return _session_busy(result, strings)
    return builder(result, strings)


def copy_for_reason(reason: str | None, strings: Any) -> str:
    """Return the busy copy for a gateway ``reason`` (never silent)."""
    builder = _BY_REASON.get(reason or "")
    if builder is None:
        return _session_busy(None, strings)
    return builder(None, strings)


def copy_for_denial(strings: Any) -> str:
    """Return the generic "prompt denied" copy for a gateway forbidden error."""
    return _denied(None, strings)
