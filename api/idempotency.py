"""Bounded prompt-idempotency map (task 5.5 / R-TURN-04, D-SPEC-05).

A retried ``POST /v1/prompts`` carrying the same ``client_msg_id`` must return the
same ``turn_id`` instead of starting a second turn. v1 keeps that mapping in
memory (a restart loses it and the client re-syncs via SSE, D-SPEC-05).

The map is bounded two ways so a misbehaving client cannot grow it forever:

- **Time window**: entries older than ``window`` seconds are treated as absent
  and dropped lazily on ``get``/``put``.
- **Hard cap**: before inserting, expired entries are pruned; if the map is still
  full the oldest entry is evicted (FIFO by insertion time).

This module is transport-only and imports nothing from the core services.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from services.conversation import ConversationKey

#: Upper bound on concurrently remembered prompts (per process).
DEFAULT_MAX_ENTRIES = 1024

_Key = tuple[str, str]


@dataclass(frozen=True)
class IdempotencyEntry:
    """The cached outcome of an accepted prompt submission."""

    turn_id: str
    status: str
    stored_at: float


class IdempotencyStore:
    """A time-windowed, size-capped ``(cid, client_msg_id) -> entry`` map."""

    def __init__(
        self,
        window: float = 600.0,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window = max(0.0, window)
        self._max_entries = max(1, max_entries)
        self._clock = clock
        self._entries: dict[_Key, IdempotencyEntry] = {}

    @property
    def window(self) -> float:
        """The age in seconds after which an entry is considered expired."""
        return self._window

    def __len__(self) -> int:
        return len(self._entries)

    def get(
        self, conversation_id: ConversationKey, client_msg_id: str
    ) -> IdempotencyEntry | None:
        """Return the cached entry, or ``None`` when absent or expired."""
        key = (str(conversation_id), client_msg_id)
        entry = self._entries.get(key)
        if entry is None:
            return None
        if self._is_expired(entry):
            self._entries.pop(key, None)
            return None
        return entry

    def put(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
        status: str,
    ) -> IdempotencyEntry:
        """Remember an accepted submission, pruning/evicting as needed."""
        now = self._clock()
        self._prune(now)
        while len(self._entries) >= self._max_entries:
            oldest = min(self._entries, key=lambda key: self._entries[key].stored_at)
            self._entries.pop(oldest, None)

        entry = IdempotencyEntry(turn_id=turn_id, status=status, stored_at=now)
        self._entries[(str(conversation_id), client_msg_id)] = entry
        return entry

    def clear(self) -> None:
        """Drop every cached entry (tests / shutdown)."""
        self._entries.clear()

    def _is_expired(self, entry: IdempotencyEntry) -> bool:
        return (self._clock() - entry.stored_at) >= self._window

    def _prune(self, now: float) -> None:
        expired = [
            key
            for key, entry in self._entries.items()
            if (now - entry.stored_at) >= self._window
        ]
        for key in expired:
            self._entries.pop(key, None)
