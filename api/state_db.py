"""SQLite state database for prompt idempotency and durable SSE events.

This module is the persistence foundation for the API (F1/F2 of
``g3-streaming-and-persistence``). It follows the ``api/tokens.py`` pattern:
stdlib ``sqlite3`` only, one connection per operation, an idempotent schema
with additive column migrations, WAL journaling and a busy timeout.

Two layers live here:

* :class:`StateDatabase` — synchronous SQL helpers. Constructing it never
  touches disk; every operation opens (and closes) its own connection and
  applies the schema. It raises ``sqlite3.Error`` on failure.
* :class:`SqliteStateStore` — async facade used by the API. All I/O runs in a
  single-worker thread pool guarded by an ``asyncio.Lock`` (single writer,
  ordered, never blocks the event loop). Failures are logged and returned as
  :class:`StateDbFailure` / empty sentinels so callers can fall back (fail-open)
  instead of producing 5xx responses.

This module is transport-only: it imports nothing from the core services or
FastAPI.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from utils.logging import get_module_logger, mask_conversation_key

logger = get_module_logger(__name__)

#: Default location of the API state database (separate from ``api_tokens.db``).
DEFAULT_STATE_DB_PATH = "data/api_state.db"
#: Default per-conversation durable event retention.
DEFAULT_EVENT_LOG_MAX_EVENTS = 512
DEFAULT_EVENT_LOG_TTL_SECONDS = 86400.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency (
    conversation TEXT NOT NULL,
    client_msg_id TEXT NOT NULL,
    turn_id TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (conversation, client_msg_id)
);
CREATE TABLE IF NOT EXISTS sse_events (
    conversation TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    type TEXT NOT NULL,
    turn_id TEXT,
    session_id TEXT,
    session_name TEXT,
    ts TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (conversation, event_id)
);
CREATE TABLE IF NOT EXISTS sse_meta (
    conversation TEXT PRIMARY KEY,
    cursor INTEGER NOT NULL DEFAULT 0,
    evicted_upto INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
"""

#: Indexes are created AFTER additive migrations so legacy tables are complete.
_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_idempotency_expires ON idempotency(expires_at);
CREATE INDEX IF NOT EXISTS idx_sse_events_created ON sse_events(conversation, created_at);
"""

#: Additive column migrations for forward compatibility with older DB files.
_COLUMN_MIGRATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "idempotency": (
        ("conversation", "TEXT NOT NULL DEFAULT ''"),
        ("client_msg_id", "TEXT NOT NULL DEFAULT ''"),
        ("turn_id", "TEXT NOT NULL DEFAULT ''"),
        ("status", "TEXT NOT NULL DEFAULT 'running'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
        ("updated_at", "REAL NOT NULL DEFAULT 0"),
        ("expires_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "sse_events": (
        ("event_id", "INTEGER NOT NULL DEFAULT 0"),
        ("type", "TEXT NOT NULL DEFAULT ''"),
        ("turn_id", "TEXT"),
        ("session_id", "TEXT"),
        ("session_name", "TEXT"),
        ("ts", "TEXT NOT NULL DEFAULT ''"),
        ("payload_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("created_at", "REAL NOT NULL DEFAULT 0"),
    ),
    "sse_meta": (
        ("cursor", "INTEGER NOT NULL DEFAULT 0"),
        ("evicted_upto", "INTEGER NOT NULL DEFAULT 0"),
        ("updated_at", "REAL NOT NULL DEFAULT 0"),
    ),
}


@dataclass(frozen=True, slots=True)
class StateDbFailure:
    """Sentinel returned by the async facade when a DB operation failed."""

    operation: str


@dataclass(frozen=True, slots=True)
class IdempotencyRow:
    """A persisted ``(conversation, client_msg_id)`` idempotency row."""

    turn_id: str
    status: str
    created_at: float
    updated_at: float
    expires_at: float


@dataclass(frozen=True, slots=True)
class ReserveOutcome:
    """Result of an atomic reservation: the row and whether it was created."""

    row: IdempotencyRow
    created: bool


@dataclass(frozen=True, slots=True)
class StoredEvent:
    """A durable event row read back from ``sse_events``."""

    conversation: str
    event_id: int
    type: str
    turn_id: str | None
    session_id: str | None
    session_name: str | None
    ts: str
    payload: dict[str, Any]
    created_at: float


@dataclass(frozen=True, slots=True)
class ConversationLogState:
    """Hydration snapshot for one conversation's durable event log."""

    cursor: int
    evicted_upto: int
    events: tuple[StoredEvent, ...]


@dataclass(frozen=True, slots=True)
class PruneOutcome:
    """How many events were removed and the resulting retention floor."""

    removed: int
    floor: int


_T = TypeVar("_T")


def _row_to_idempotency(row: Any) -> IdempotencyRow:
    return IdempotencyRow(
        turn_id=str(row[0]),
        status=str(row[1]),
        created_at=float(row[2]),
        updated_at=float(row[3]),
        expires_at=float(row[4]),
    )


def _row_to_event(conversation: str, row: Any) -> StoredEvent:
    payload_json = str(row[6])
    try:
        parsed = json.loads(payload_json)
    except (TypeError, ValueError):
        parsed = {}
    payload: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    return StoredEvent(
        conversation=conversation,
        event_id=int(row[0]),
        type=str(row[1]),
        turn_id=str(row[2]) if row[2] is not None else None,
        session_id=str(row[3]) if row[3] is not None else None,
        session_name=str(row[4]) if row[4] is not None else None,
        ts=str(row[5]),
        payload=payload,
        created_at=float(row[7]),
    )


def _read_meta(conn: sqlite3.Connection, conversation: str) -> tuple[int, int] | None:
    row = conn.execute(
        "SELECT cursor, evicted_upto FROM sse_meta WHERE conversation = ?",
        (conversation,),
    ).fetchone()
    if row is None:
        return None
    return int(row[0]), int(row[1])


def _write_meta(
    conn: sqlite3.Connection,
    conversation: str,
    cursor: int,
    evicted_upto: int,
    updated_at: float,
) -> None:
    conn.execute(
        "INSERT INTO sse_meta (conversation, cursor, evicted_upto, updated_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(conversation) DO UPDATE SET "
        "cursor = MAX(sse_meta.cursor, excluded.cursor), "
        "evicted_upto = MAX(sse_meta.evicted_upto, excluded.evicted_upto), "
        "updated_at = excluded.updated_at",
        (conversation, cursor, evicted_upto, updated_at),
    )


def _prune_events(
    conn: sqlite3.Connection,
    conversation: str,
    *,
    max_events: int,
    ttl: float,
    now: float,
) -> PruneOutcome:
    """Delete events over ``max_events`` or older than ``ttl`` (caller owns tx)."""
    keep = max(1, int(max_events))
    cutoff = now - max(0.0, float(ttl))
    rows = conn.execute(
        "SELECT event_id FROM sse_events WHERE conversation = ? AND ("
        "created_at < ? OR event_id NOT IN ("
        "SELECT event_id FROM sse_events WHERE conversation = ? "
        "ORDER BY event_id DESC LIMIT ?"
        "))",
        (conversation, cutoff, conversation, keep),
    ).fetchall()
    removed_ids = [int(row[0]) for row in rows]
    removed = 0
    max_removed = 0
    if removed_ids:
        placeholders = ",".join("?" for _ in removed_ids)
        cursor = conn.execute(
            f"DELETE FROM sse_events WHERE conversation = ? "
            f"AND event_id IN ({placeholders})",
            (conversation, *removed_ids),
        )
        removed = int(cursor.rowcount) if cursor.rowcount >= 0 else len(removed_ids)
        max_removed = max(removed_ids)
    meta = _read_meta(conn, conversation)
    if not removed_ids and meta is None:
        return PruneOutcome(removed=0, floor=0)
    prev_cursor = meta[0] if meta is not None else 0
    prev_floor = meta[1] if meta is not None else 0
    if meta is None:
        max_row = conn.execute(
            "SELECT MAX(event_id) FROM sse_events WHERE conversation = ?",
            (conversation,),
        ).fetchone()
        surviving = int(max_row[0]) if max_row is not None and max_row[0] is not None else 0
        prev_cursor = max(prev_cursor, surviving, max_removed)
    floor = max(prev_floor, max_removed)
    _write_meta(conn, conversation, prev_cursor, floor, now)
    return PruneOutcome(removed=removed, floor=floor)


class StateDatabase:
    """Synchronous SQLite helper for the API state store (lazy on construction)."""

    def __init__(self, db_path: str = DEFAULT_STATE_DB_PATH) -> None:
        self._db_path = str(db_path)

    @property
    def db_path(self) -> str:
        return self._db_path

    def initialize(self) -> None:
        """Create the directory, open the DB and apply the idempotent schema."""
        conn = self._connect()
        conn.close()

    # -- idempotency ----------------------------------------------------

    def reserve_idempotency(
        self,
        conversation: str,
        client_msg_id: str,
        turn_id: str,
        status: str,
        now: float,
        expires_at: float,
    ) -> ReserveOutcome:
        """Atomically reserve ``(conversation, client_msg_id)``.

        Expired rows for the key are removed, then ``INSERT OR IGNORE`` decides
        the winner: ``rowcount == 1`` means this caller created the reservation;
        otherwise the existing row is returned with ``created=False``.
        """
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM idempotency WHERE conversation = ? "
                "AND client_msg_id = ? AND expires_at <= ?",
                (conversation, client_msg_id, now),
            )
            cursor = conn.execute(
                "INSERT OR IGNORE INTO idempotency "
                "(conversation, client_msg_id, turn_id, status, created_at, "
                "updated_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    conversation,
                    client_msg_id,
                    turn_id,
                    status,
                    now,
                    now,
                    expires_at,
                ),
            )
            created = cursor.rowcount == 1
            row = conn.execute(
                "SELECT turn_id, status, created_at, updated_at, expires_at "
                "FROM idempotency WHERE conversation = ? AND client_msg_id = ?",
                (conversation, client_msg_id),
            ).fetchone()
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        if row is None:
            raise sqlite3.OperationalError("reservation row missing after insert")
        return ReserveOutcome(row=_row_to_idempotency(row), created=created)

    def get_idempotency(
        self, conversation: str, client_msg_id: str, now: float
    ) -> IdempotencyRow | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT turn_id, status, created_at, updated_at, expires_at "
                "FROM idempotency WHERE conversation = ? AND client_msg_id = ?",
                (conversation, client_msg_id),
            ).fetchone()
            if row is None:
                return None
            parsed = _row_to_idempotency(row)
            if parsed.expires_at <= now:
                conn.execute(
                    "DELETE FROM idempotency WHERE conversation = ? "
                    "AND client_msg_id = ?",
                    (conversation, client_msg_id),
                )
                return None
            return parsed
        finally:
            conn.close()

    def update_idempotency_status(
        self,
        conversation: str,
        client_msg_id: str,
        status: str,
        now: float,
    ) -> bool:
        conn = self._connect()
        try:
            cursor = conn.execute(
                "UPDATE idempotency SET status = ?, updated_at = ? "
                "WHERE conversation = ? AND client_msg_id = ?",
                (status, now, conversation, client_msg_id),
            )
            return cursor.rowcount > 0
        finally:
            conn.close()

    def delete_idempotency_if_running(
        self,
        conversation: str,
        client_msg_id: str,
        turn_id: str,
    ) -> bool:
        conn = self._connect()
        try:
            cursor = conn.execute(
                "DELETE FROM idempotency WHERE conversation = ? "
                "AND client_msg_id = ? AND turn_id = ? AND status = 'running'",
                (conversation, client_msg_id, turn_id),
            )
            return cursor.rowcount > 0
        finally:
            conn.close()

    def prune_expired_idempotency(self, now: float) -> int:
        conn = self._connect()
        try:
            cursor = conn.execute(
                "DELETE FROM idempotency WHERE expires_at <= ?", (now,)
            )
            return max(0, int(cursor.rowcount))
        finally:
            conn.close()

    def sweep_orphan_running(self, now: float) -> int:
        """Mark every ``running`` reservation as ``error`` (startup sweep)."""
        conn = self._connect()
        try:
            cursor = conn.execute(
                "UPDATE idempotency SET status = 'error', updated_at = ? "
                "WHERE status = 'running'",
                (now,),
            )
            return max(0, int(cursor.rowcount))
        finally:
            conn.close()

    # -- durable event log ----------------------------------------------

    def append_event(
        self,
        conversation: str,
        event_id: int,
        event_type: str,
        payload: dict[str, Any],
        *,
        turn_id: str | None,
        session_id: str | None,
        session_name: str | None,
        ts: str,
        now: float,
        max_events: int,
        ttl: float,
    ) -> PruneOutcome:
        payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO sse_events "
                "(conversation, event_id, type, turn_id, session_id, "
                "session_name, ts, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conversation,
                    int(event_id),
                    event_type,
                    turn_id,
                    session_id,
                    session_name,
                    ts,
                    payload_json,
                    now,
                ),
            )
            meta = _read_meta(conn, conversation)
            cursor = max(meta[0] if meta is not None else 0, int(event_id))
            evicted = meta[1] if meta is not None else 0
            _write_meta(conn, conversation, cursor, evicted, now)
            outcome = _prune_events(
                conn, conversation, max_events=max_events, ttl=ttl, now=now
            )
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return outcome

    def read_after(
        self, conversation: str, last_event_id: int, up_to: int
    ) -> tuple[StoredEvent, ...]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT event_id, type, turn_id, session_id, session_name, ts, "
                "payload_json, created_at FROM sse_events "
                "WHERE conversation = ? AND event_id > ? AND event_id <= ? "
                "ORDER BY event_id ASC",
                (conversation, int(last_event_id), int(up_to)),
            ).fetchall()
        finally:
            conn.close()
        return tuple(_row_to_event(conversation, row) for row in rows)

    def load_conversation(
        self,
        conversation: str,
        *,
        max_buffer: int,
        ttl: float,
        now: float,
    ) -> ConversationLogState:
        conn = self._connect()
        try:
            meta = _read_meta(conn, conversation)
            floor = meta[1] if meta is not None else 0
            meta_cursor = meta[0] if meta is not None else 0
            max_row = conn.execute(
                "SELECT MAX(event_id) FROM sse_events WHERE conversation = ?",
                (conversation,),
            ).fetchone()
            max_event_id = (
                int(max_row[0])
                if max_row is not None and max_row[0] is not None
                else 0
            )
            cursor = max(meta_cursor, max_event_id)
            cutoff = now - max(0.0, float(ttl))
            rows = conn.execute(
                "SELECT event_id, type, turn_id, session_id, session_name, ts, "
                "payload_json, created_at FROM sse_events "
                "WHERE conversation = ? AND event_id > ? AND created_at >= ? "
                "ORDER BY event_id DESC LIMIT ?",
                (conversation, floor, cutoff, max(1, int(max_buffer))),
            ).fetchall()
        finally:
            conn.close()
        events = tuple(_row_to_event(conversation, row) for row in reversed(rows))
        return ConversationLogState(
            cursor=cursor, evicted_upto=floor, events=events
        )

    def save_cursor(self, conversation: str, cursor: int, now: float) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO sse_meta (conversation, cursor, evicted_upto, updated_at) "
                "VALUES (?, ?, 0, ?) "
                "ON CONFLICT(conversation) DO UPDATE SET "
                "cursor = MAX(sse_meta.cursor, excluded.cursor), "
                "updated_at = excluded.updated_at",
                (conversation, int(cursor), now),
            )
        finally:
            conn.close()

    def prune_conversation(
        self,
        conversation: str,
        *,
        max_events: int,
        ttl: float,
        now: float,
    ) -> PruneOutcome:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            outcome = _prune_events(
                conn, conversation, max_events=max_events, ttl=ttl, now=now
            )
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return outcome

    def prune_all(self, *, max_events: int, ttl: float, now: float) -> int:
        conn = self._connect()
        total = 0
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT conversation FROM sse_events "
                "UNION SELECT conversation FROM sse_meta"
            ).fetchall()
            for row in rows:
                outcome = _prune_events(
                    conn,
                    str(row[0]),
                    max_events=max_events,
                    ttl=ttl,
                    now=now,
                )
                total += outcome.removed
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return total

    # -- internals -----------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        path = Path(self._db_path)
        if path.parent != Path(""):
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=5.0)
        try:
            conn.isolation_level = None
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_SCHEMA)
            _migrate_columns(conn)
            conn.executescript(_INDEXES)
        except Exception:
            conn.close()
            raise
        return conn


def _migrate_columns(conn: sqlite3.Connection) -> None:
    for table, columns in _COLUMN_MIGRATIONS.items():
        existing = {
            str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")
        }
        for name, declaration in columns:
            if name not in existing:
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {name} {declaration}"
                )


class SqliteStateStore:
    """Async single-writer facade over :class:`StateDatabase` (fail-open)."""

    def __init__(
        self,
        db_path: str = DEFAULT_STATE_DB_PATH,
        *,
        max_events: int = DEFAULT_EVENT_LOG_MAX_EVENTS,
        ttl: float = DEFAULT_EVENT_LOG_TTL_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._db = StateDatabase(db_path)
        self._max_events = max(1, int(max_events))
        self._ttl = max(0.0, float(ttl))
        self._clock: Callable[[], float] = clock or time.time
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="api-state"
        )
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._closed = False

    @property
    def db_path(self) -> str:
        return self._db.db_path

    @property
    def max_events(self) -> int:
        return self._max_events

    @property
    def ttl(self) -> float:
        return self._ttl

    # -- lifecycle ------------------------------------------------------

    async def initialize(self) -> bool:
        result = await self._serialized("initialize", self._db.initialize)
        return not isinstance(result, StateDbFailure)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self._executor.shutdown(wait=True)

    # -- idempotency ----------------------------------------------------

    async def areserve(
        self,
        conversation: str,
        client_msg_id: str,
        turn_id: str,
        status: str = "running",
        *,
        window: float = 600.0,
    ) -> ReserveOutcome | StateDbFailure:
        now = self._clock()
        return await self._serialized(
            "areserve",
            self._db.reserve_idempotency,
            conversation,
            client_msg_id,
            turn_id,
            status,
            now,
            now + max(0.0, float(window)),
            conversation_id=conversation,
        )

    async def aget(
        self, conversation: str, client_msg_id: str
    ) -> IdempotencyRow | None | StateDbFailure:
        now = self._clock()
        return await self._serialized(
            "aget",
            self._db.get_idempotency,
            conversation,
            client_msg_id,
            now,
            conversation_id=conversation,
        )

    async def aupdate_status(
        self, conversation: str, client_msg_id: str, status: str
    ) -> bool | StateDbFailure:
        now = self._clock()
        return await self._serialized(
            "aupdate_status",
            self._db.update_idempotency_status,
            conversation,
            client_msg_id,
            status,
            now,
            conversation_id=conversation,
        )

    async def adelete_if_running(
        self, conversation: str, client_msg_id: str, turn_id: str
    ) -> bool | StateDbFailure:
        return await self._serialized(
            "adelete_if_running",
            self._db.delete_idempotency_if_running,
            conversation,
            client_msg_id,
            turn_id,
            conversation_id=conversation,
        )

    async def aprune_expired(self, now: float | None = None) -> int | StateDbFailure:
        moment = self._clock() if now is None else now
        return await self._serialized(
            "aprune_expired", self._db.prune_expired_idempotency, moment
        )

    async def sweep_orphan_running(self) -> int | StateDbFailure:
        now = self._clock()
        return await self._serialized(
            "sweep_orphan_running", self._db.sweep_orphan_running, now
        )

    # -- durable event log ----------------------------------------------

    async def append_event(
        self,
        conversation: str,
        event_id: int,
        event_type: str,
        payload: dict[str, Any],
        *,
        turn_id: str | None = None,
        session_id: str | None = None,
        session_name: str | None = None,
        ts: str = "",
        max_events: int | None = None,
        ttl: float | None = None,
        now: float | None = None,
    ) -> PruneOutcome | StateDbFailure:
        moment = self._clock() if now is None else now
        return await self._serialized(
            "append_event",
            self._db.append_event,
            conversation,
            int(event_id),
            event_type,
            payload,
            turn_id=turn_id,
            session_id=session_id,
            session_name=session_name,
            ts=ts,
            now=moment,
            max_events=self._max_events if max_events is None else max_events,
            ttl=self._ttl if ttl is None else ttl,
            conversation_id=conversation,
        )

    async def read_after(
        self, conversation: str, last_event_id: int, up_to: int
    ) -> tuple[StoredEvent, ...] | StateDbFailure:
        return await self._serialized(
            "read_after",
            self._db.read_after,
            conversation,
            int(last_event_id),
            int(up_to),
            conversation_id=conversation,
        )

    async def load_conversation(
        self,
        conversation: str,
        *,
        max_buffer: int,
        ttl: float | None = None,
        now: float | None = None,
    ) -> ConversationLogState | StateDbFailure:
        moment = self._clock() if now is None else now
        return await self._serialized(
            "load_conversation",
            self._db.load_conversation,
            conversation,
            max_buffer=max_buffer,
            ttl=self._ttl if ttl is None else ttl,
            now=moment,
            conversation_id=conversation,
        )

    async def save_cursor(
        self, conversation: str, cursor: int, *, now: float | None = None
    ) -> bool:
        moment = self._clock() if now is None else now
        result = await self._serialized(
            "save_cursor",
            self._db.save_cursor,
            conversation,
            int(cursor),
            moment,
            conversation_id=conversation,
        )
        return not isinstance(result, StateDbFailure)

    async def prune_conversation(
        self,
        conversation: str,
        *,
        max_events: int | None = None,
        ttl: float | None = None,
        now: float | None = None,
    ) -> PruneOutcome | StateDbFailure:
        moment = self._clock() if now is None else now
        return await self._serialized(
            "prune_conversation",
            self._db.prune_conversation,
            conversation,
            max_events=self._max_events if max_events is None else max_events,
            ttl=self._ttl if ttl is None else ttl,
            now=moment,
            conversation_id=conversation,
        )

    async def prune_all(
        self,
        *,
        max_events: int | None = None,
        ttl: float | None = None,
        now: float | None = None,
    ) -> int | StateDbFailure:
        moment = self._clock() if now is None else now
        return await self._serialized(
            "prune_all",
            self._db.prune_all,
            max_events=self._max_events if max_events is None else max_events,
            ttl=self._ttl if ttl is None else ttl,
            now=moment,
        )

    # -- internals -----------------------------------------------------

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    async def _serialized(
        self,
        operation: str,
        func: Callable[..., _T],
        *args: Any,
        conversation_id: str | None = None,
        **kwargs: Any,
    ) -> _T | StateDbFailure:
        lock = self._get_lock()
        async with lock:
            return await self._run(
                operation,
                func,
                *args,
                conversation_id=conversation_id,
                **kwargs,
            )

    async def _run(
        self,
        operation: str,
        func: Callable[..., _T],
        *args: Any,
        conversation_id: str | None = None,
        **kwargs: Any,
    ) -> _T | StateDbFailure:
        if self._closed:
            return StateDbFailure(operation)
        loop = asyncio.get_running_loop()
        try:
            call = functools.partial(func, *args, **kwargs)
            return await loop.run_in_executor(self._executor, call)
        except Exception as exc:
            self._log_error(operation, conversation_id, exc)
            return StateDbFailure(operation)

    def _log_error(
        self, operation: str, conversation_id: str | None, exc: Exception
    ) -> None:
        masked = (
            mask_conversation_key(conversation_id)
            if conversation_id is not None
            else None
        )
        logger.error(
            "state db operation failed",
            extra={
                "event": "state_db_error",
                "operation": operation,
                "chat_id_masked": masked,
                "error_type": type(exc).__name__,
                "error": str(exc),
            },
        )
