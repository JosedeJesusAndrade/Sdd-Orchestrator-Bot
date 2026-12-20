"""Bounded prompt-idempotency map plus optional SQLite persistence (R-TURN-04).

A retried ``POST /v1/prompts`` carrying the same ``client_msg_id`` must return the
same ``turn_id`` instead of starting a second turn. Two stores implement the
async :class:`IdempotencyPort` consumed by the prompt router:

* :class:`IdempotencyStore` — the original in-memory, time-windowed, size-capped
  map. It remains the compatibility/fallback store and gains the atomic
  ``reserve`` / transition helpers.
* :class:`PersistentIdempotencyStore` — SQLite-backed (via
  :class:`~api.state_db.SqliteStateStore`) with an in-memory mirror. It reserves
  atomically with ``BEGIN IMMEDIATE`` + ``INSERT OR IGNORE`` before the turn is
  submitted, persists status transitions, survives restarts and fails open to
  memory when the database errors.

This module is transport-only and imports nothing from the core services.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from api.state_db import (
    DEFAULT_STATE_DB_PATH,
    IdempotencyRow,
    SqliteStateStore,
    StateDbFailure,
)
from services.conversation import ConversationKey
from utils.logging import get_module_logger, mask_conversation_key

logger = get_module_logger(__name__)

#: Upper bound on concurrently remembered prompts (per process).
DEFAULT_MAX_ENTRIES = 1024
#: Default idempotency window in seconds (``API_IDEMPOTENCY_WINDOW``).
DEFAULT_WINDOW_SECONDS = 600.0

#: Persisted/known prompt idempotency states.
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"

_Key = tuple[str, str]


@dataclass(frozen=True)
class IdempotencyEntry:
    """The cached outcome of an accepted prompt submission."""

    turn_id: str
    status: str
    stored_at: float


@dataclass(frozen=True)
class Reservation:
    """Result of an atomic reservation attempt."""

    entry: IdempotencyEntry
    created: bool


class IdempotencyPort(Protocol):
    """Async idempotency surface consumed by the prompt router."""

    async def areserve(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
        status: str = STATUS_RUNNING,
    ) -> Reservation: ...

    async def aget(
        self, conversation_id: ConversationKey, client_msg_id: str
    ) -> IdempotencyEntry | None: ...

    async def aupdate_status(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        status: str,
    ) -> None: ...

    async def adelete_if_running(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
    ) -> None: ...

    async def aprune_expired(self, now: float | None = None) -> int: ...


class IdempotencyStore:
    """A time-windowed, size-capped ``(cid, client_msg_id) -> entry`` map."""

    def __init__(
        self,
        window: float = DEFAULT_WINDOW_SECONDS,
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
        return self._remember(
            conversation_id,
            client_msg_id,
            turn_id,
            status,
            stored_at=self._clock(),
        )

    def reserve(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
        status: str = STATUS_RUNNING,
    ) -> Reservation:
        """Atomically check-and-insert an entry (no ``await`` in between)."""
        existing = self.get(conversation_id, client_msg_id)
        if existing is not None:
            return Reservation(entry=existing, created=False)
        entry = self.put(conversation_id, client_msg_id, turn_id, status)
        return Reservation(entry=entry, created=True)

    def update_status(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        status: str,
    ) -> bool:
        """Update an existing (non-expired) entry's status; returns success."""
        key = (str(conversation_id), client_msg_id)
        entry = self._entries.get(key)
        if entry is None:
            return False
        if self._is_expired(entry):
            self._entries.pop(key, None)
            return False
        self._entries[key] = IdempotencyEntry(
            turn_id=entry.turn_id,
            status=status,
            stored_at=entry.stored_at,
        )
        return True

    def delete_if_running(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
    ) -> bool:
        """Roll back a still-``running`` reservation created for ``turn_id``."""
        key = (str(conversation_id), client_msg_id)
        entry = self._entries.get(key)
        if entry is None:
            return False
        if self._is_expired(entry):
            self._entries.pop(key, None)
            return False
        if entry.turn_id == turn_id and entry.status == STATUS_RUNNING:
            self._entries.pop(key, None)
            return True
        return False

    def prune_expired(self, now: float | None = None) -> int:
        """Drop expired entries; returns how many were removed."""
        reference = self._clock() if now is None else now
        expired = [
            key
            for key, entry in self._entries.items()
            if (reference - entry.stored_at) >= self._window
        ]
        for key in expired:
            self._entries.pop(key, None)
        return len(expired)

    def clear(self) -> None:
        """Drop every cached entry (tests / shutdown)."""
        self._entries.clear()

    # -- async facade (IdempotencyPort) --------------------------------

    async def areserve(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
        status: str = STATUS_RUNNING,
    ) -> Reservation:
        return self.reserve(conversation_id, client_msg_id, turn_id, status)

    async def aget(
        self, conversation_id: ConversationKey, client_msg_id: str
    ) -> IdempotencyEntry | None:
        return self.get(conversation_id, client_msg_id)

    async def aupdate_status(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        status: str,
    ) -> None:
        self.update_status(conversation_id, client_msg_id, status)

    async def adelete_if_running(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
    ) -> None:
        self.delete_if_running(conversation_id, client_msg_id, turn_id)

    async def aprune_expired(self, now: float | None = None) -> int:
        return self.prune_expired(now)

    # -- internals -----------------------------------------------------

    def _remember(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
        status: str,
        *,
        stored_at: float,
    ) -> IdempotencyEntry:
        key = (str(conversation_id), client_msg_id)
        self._prune(stored_at)
        if key not in self._entries:
            while len(self._entries) >= self._max_entries:
                oldest = min(
                    self._entries,
                    key=lambda item: self._entries[item].stored_at,
                )
                self._entries.pop(oldest, None)
        entry = IdempotencyEntry(
            turn_id=turn_id, status=status, stored_at=stored_at
        )
        self._entries[key] = entry
        return entry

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


class PersistentIdempotencyStore:
    """SQLite-backed idempotency store with an in-memory mirror (fail-open)."""

    def __init__(
        self,
        store: SqliteStateStore,
        *,
        window: float = DEFAULT_WINDOW_SECONDS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._store = store
        self._window = max(0.0, window)
        self._clock: Callable[[], float] = clock or time.time
        self._memory = IdempotencyStore(
            window=self._window,
            max_entries=max_entries,
            clock=self._clock,
        )

    @property
    def window(self) -> float:
        return self._window

    @property
    def store(self) -> SqliteStateStore:
        return self._store

    async def initialize(self) -> None:
        """Create the schema and transition orphan ``running`` rows to ``error``."""
        ok = await self._store.initialize()
        if not ok:
            self._log_db_failure("initialize", None)
            return
        swept = await self._store.sweep_orphan_running()
        if isinstance(swept, StateDbFailure):
            self._log_db_failure("sweep_orphan_running", None)
            return
        if swept:
            logger.info(
                "orphan running idempotency entries marked error",
                extra={
                    "event": "idempotency_orphans_swept",
                    "count": swept,
                },
            )

    async def sweep_orphan_running(self) -> int:
        swept = await self._store.sweep_orphan_running()
        if isinstance(swept, StateDbFailure):
            self._log_db_failure("sweep_orphan_running", None)
            return 0
        return swept

    async def areserve(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
        status: str = STATUS_RUNNING,
    ) -> Reservation:
        outcome = await self._store.areserve(
            str(conversation_id),
            client_msg_id,
            turn_id,
            status,
            window=self._window,
        )
        if isinstance(outcome, StateDbFailure):
            self._log_db_failure("areserve", str(conversation_id))
            return self._memory.reserve(conversation_id, client_msg_id, turn_id, status)
        row = outcome.row
        self._memory._remember(
            conversation_id,
            client_msg_id,
            row.turn_id,
            row.status,
            stored_at=row.created_at,
        )
        entry = IdempotencyEntry(
            turn_id=row.turn_id, status=row.status, stored_at=row.created_at
        )
        return Reservation(entry=entry, created=outcome.created)

    async def aget(
        self, conversation_id: ConversationKey, client_msg_id: str
    ) -> IdempotencyEntry | None:
        cached = self._memory.get(conversation_id, client_msg_id)
        if cached is not None:
            return cached
        result = await self._store.aget(str(conversation_id), client_msg_id)
        if isinstance(result, StateDbFailure):
            self._log_db_failure("aget", str(conversation_id))
            return None
        if result is None:
            return None
        entry = self._entry_from_row(result)
        self._memory._remember(
            conversation_id,
            client_msg_id,
            entry.turn_id,
            entry.status,
            stored_at=entry.stored_at,
        )
        return entry

    async def aupdate_status(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        status: str,
    ) -> None:
        result = await self._store.aupdate_status(
            str(conversation_id), client_msg_id, status
        )
        if isinstance(result, StateDbFailure):
            self._log_db_failure("aupdate_status", str(conversation_id))
        self._memory.update_status(conversation_id, client_msg_id, status)

    async def adelete_if_running(
        self,
        conversation_id: ConversationKey,
        client_msg_id: str,
        turn_id: str,
    ) -> None:
        result = await self._store.adelete_if_running(
            str(conversation_id), client_msg_id, turn_id
        )
        if isinstance(result, StateDbFailure):
            self._log_db_failure("adelete_if_running", str(conversation_id))
        self._memory.delete_if_running(conversation_id, client_msg_id, turn_id)

    async def aprune_expired(self, now: float | None = None) -> int:
        moment = self._clock() if now is None else now
        result = await self._store.aprune_expired(now=moment)
        removed = self._memory.prune_expired(moment)
        if isinstance(result, StateDbFailure):
            self._log_db_failure("aprune_expired", None)
            return removed
        return result

    # -- internals -----------------------------------------------------

    @staticmethod
    def _entry_from_row(row: IdempotencyRow) -> IdempotencyEntry:
        return IdempotencyEntry(
            turn_id=row.turn_id, status=row.status, stored_at=row.created_at
        )

    def _log_db_failure(self, operation: str, conversation_id: str | None) -> None:
        masked = (
            mask_conversation_key(conversation_id)
            if conversation_id is not None
            else None
        )
        logger.warning(
            "idempotency persistence failed; falling back to memory",
            extra={
                "event": "idempotency_db_failed",
                "operation": operation,
                "chat_id_masked": masked,
            },
        )


__all__ = [
    "DEFAULT_MAX_ENTRIES",
    "DEFAULT_STATE_DB_PATH",
    "DEFAULT_WINDOW_SECONDS",
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_ERROR",
    "STATUS_RUNNING",
    "IdempotencyEntry",
    "IdempotencyPort",
    "IdempotencyStore",
    "PersistentIdempotencyStore",
    "Reservation",
]
