"""Core ports (structural ``Protocol`` seams) — C3, no over-abstraction.

Only the seams the edge needs to type against live here. Each is a narrow
``Protocol`` satisfied structurally by an existing core service, so adapters can
depend on the capability instead of a concrete class (DIP) while the core stays
closed for modification (OCP): a new implementation is injected, never edited
in.
"""

from __future__ import annotations

from typing import Protocol


class ActiveTurnsSource(Protocol):
    """Process-wide source of the active-turn gauge (R-PORT-02).

    ``PromptService`` satisfies this structurally; ``GET /metrics`` pulls the
    value through this port instead of a stringly ``getattr``.
    """

    def total_active_turns(self) -> int:
        """Return the number of turns currently active across the process."""
        ...


class ConcurrencyStatusSource(Protocol):
    """Typed view of the effective concurrency policy (R-OBS-01 / R-LIMIT-05).

    ``CoreStack`` satisfies this structurally: ``backend`` is its own field and
    ``parallel_enabled``/``max_concurrent_turns`` delegate to the active
    ``PromptService``. The status router and the app factory type against this
    narrow capability instead of duck-typing the values with ``getattr`` (ISP).
    Members are read-only because the core stack is a frozen dataclass.
    """

    @property
    def backend(self) -> str: ...

    @property
    def parallel_enabled(self) -> bool: ...

    @property
    def max_concurrent_turns(self) -> int: ...
