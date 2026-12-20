"""Tests for the SQLite state database foundation (F1 / tasks 1.1-1.3)."""

from __future__ import annotations

import ast
import asyncio
import logging
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from api.state_db import (
    ConversationLogState,
    PruneOutcome,
    ReserveOutcome,
    SqliteStateStore,
    StateDatabase,
    StateDbFailure,
)
from utils.logging import mask_conversation_key


def _db(tmp_path: Path) -> tuple[StateDatabase, Path]:
    path = tmp_path / "state" / "api_state.db"
    return StateDatabase(str(path)), path


def _table_columns(path: Path, table: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


def test_constructor_is_lazy_and_initialize_creates_schema(tmp_path: Path) -> None:
    db, path = _db(tmp_path)
    assert path.exists() is False

    db.initialize()
    assert path.is_file()

    conn = sqlite3.connect(path)
    try:
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        indexes = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()

    assert {"idempotency", "sse_events", "sse_meta"} <= tables
    assert {"idx_idempotency_expires", "idx_sse_events_created"} <= indexes
    assert journal_mode == "wal"
    assert {
        "conversation",
        "client_msg_id",
        "turn_id",
        "status",
        "created_at",
        "updated_at",
        "expires_at",
    } <= _table_columns(path, "idempotency")
    assert {
        "conversation",
        "event_id",
        "type",
        "turn_id",
        "session_id",
        "session_name",
        "ts",
        "payload_json",
        "created_at",
    } <= _table_columns(path, "sse_events")
    assert {"conversation", "cursor", "evicted_upto", "updated_at"} <= _table_columns(
        path, "sse_meta"
    )

    # Running initialize again is idempotent.
    db.initialize()


def test_connect_sets_wal_and_busy_timeout(tmp_path: Path) -> None:
    db, _path = _db(tmp_path)
    conn = db._connect()
    try:
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        busy_timeout = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
    finally:
        conn.close()
    assert journal_mode == "wal"
    assert busy_timeout > 0


def test_migration_adds_missing_columns_idempotently(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE idempotency ("
            "conversation TEXT NOT NULL, client_msg_id TEXT NOT NULL, "
            "turn_id TEXT NOT NULL, PRIMARY KEY (conversation, client_msg_id))"
        )
        conn.execute(
            "CREATE TABLE sse_events ("
            "conversation TEXT NOT NULL, event_id INTEGER NOT NULL, "
            "PRIMARY KEY (conversation, event_id))"
        )
        conn.commit()
    finally:
        conn.close()

    db = StateDatabase(str(path))
    db.initialize()
    db.initialize()

    assert {"status", "created_at", "updated_at", "expires_at"} <= _table_columns(
        path, "idempotency"
    )
    assert {"type", "payload_json", "created_at", "session_name"} <= _table_columns(
        path, "sse_events"
    )


def test_state_db_has_no_core_or_fastapi_imports() -> None:
    source = Path("api/state_db.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    assert "sqlite3" in modules
    forbidden = {"fastapi", "services", "flet_app", "frontends"}
    assert not any(
        module.split(".", 1)[0] in forbidden for module in modules
    ), modules


def test_state_database_idempotency_crud_expiry_and_sweep(tmp_path: Path) -> None:
    db, _path = _db(tmp_path)
    db.initialize()

    first = db.reserve_idempotency(
        "api:abc", "msg-1", "turn_1", "running", now=100.0, expires_at=700.0
    )
    assert isinstance(first, ReserveOutcome)
    assert first.created is True
    assert first.row.turn_id == "turn_1"
    assert first.row.status == "running"
    assert first.row.created_at == 100.0
    assert first.row.expires_at == 700.0

    conflict = db.reserve_idempotency(
        "api:abc", "msg-1", "turn_2", "running", now=101.0, expires_at=701.0
    )
    assert conflict.created is False
    assert conflict.row.turn_id == "turn_1"
    assert conflict.row.status == "running"

    assert db.update_idempotency_status("api:abc", "msg-1", "completed", 102.0) is True
    assert db.update_idempotency_status("api:abc", "missing", "error", 102.0) is False
    loaded = db.get_idempotency("api:abc", "msg-1", now=103.0)
    assert loaded is not None
    assert loaded.status == "completed"
    assert loaded.updated_at == 102.0

    assert db.delete_idempotency_if_running("api:abc", "msg-1", "turn_1") is False

    db.reserve_idempotency(
        "api:abc", "msg-2", "turn_3", "running", now=110.0, expires_at=710.0
    )
    assert db.delete_idempotency_if_running("api:abc", "msg-2", "other") is False
    assert db.delete_idempotency_if_running("api:abc", "msg-2", "turn_3") is True
    assert db.get_idempotency("api:abc", "msg-2", now=111.0) is None

    db.reserve_idempotency(
        "api:abc", "msg-exp", "turn_4", "running", now=120.0, expires_at=130.0
    )
    assert db.prune_expired_idempotency(now=130.0) == 1

    db.reserve_idempotency(
        "api:abc", "msg-orphan", "turn_5", "running", now=200.0, expires_at=800.0
    )
    assert db.sweep_orphan_running(now=201.0) == 1
    swept = db.get_idempotency("api:abc", "msg-orphan", now=202.0)
    assert swept is not None
    assert swept.status == "error"


def test_state_database_event_log_append_read_meta_and_prune(tmp_path: Path) -> None:
    db, _path = _db(tmp_path)
    db.initialize()
    conv = "api:abc"

    for event_id in range(1, 6):
        outcome = db.append_event(
            conv,
            event_id,
            "turn.text",
            {"text": f"chunk-{event_id}"},
            turn_id="turn_1",
            session_id="ses_1",
            session_name="chat-1",
            ts=f"2026-01-01T00:00:0{event_id}Z",
            now=100.0,
            max_events=10,
            ttl=1000.0,
        )
        assert isinstance(outcome, PruneOutcome)
        assert outcome.removed == 0
        assert outcome.floor == 0

    read = db.read_after(conv, 2, 5)
    assert [event.event_id for event in read] == [3, 4, 5]
    assert read[0].payload == {"text": "chunk-3"}
    assert read[0].session_name == "chat-1"
    assert read[0].turn_id == "turn_1"

    db.save_cursor(conv, 7, now=101.0)
    db.save_cursor(conv, 4, now=102.0)  # never moves the cursor backwards
    loaded = db.load_conversation(conv, max_buffer=2, ttl=1000.0, now=103.0)
    assert isinstance(loaded, ConversationLogState)
    assert loaded.cursor == 7
    assert loaded.evicted_upto == 0
    assert [event.event_id for event in loaded.events] == [4, 5]

    pruned = db.prune_conversation(conv, max_events=3, ttl=1000.0, now=104.0)
    assert pruned.removed == 2
    assert pruned.floor == 2
    assert [event.event_id for event in db.read_after(conv, 0, 10)] == [3, 4, 5]

    expired = db.append_event(
        conv,
        6,
        "turn.completed",
        {"text": "done"},
        turn_id="turn_2",
        session_id=None,
        session_name=None,
        ts="2026-01-01T01:00:00Z",
        now=2000.0,
        max_events=10,
        ttl=100.0,
    )
    assert expired.floor == 5
    assert expired.removed == 3
    remaining = db.read_after(conv, 0, 10)
    assert [event.event_id for event in remaining] == [6]


def test_prune_all_updates_floor_across_conversations(tmp_path: Path) -> None:
    db, _path = _db(tmp_path)
    db.initialize()
    for event_id in range(1, 4):
        db.append_event(
            "api:a",
            event_id,
            "turn.text",
            {"text": str(event_id)},
            turn_id="t",
            session_id=None,
            session_name=None,
            ts="",
            now=50.0,
            max_events=10,
            ttl=1000.0,
        )
    for event_id in (1, 2):
        db.append_event(
            "api:b",
            event_id,
            "turn.text",
            {"text": str(event_id)},
            turn_id="t",
            session_id=None,
            session_name=None,
            ts="",
            now=50.0,
            max_events=10,
            ttl=1000.0,
        )

    removed = db.prune_all(max_events=1, ttl=1000.0, now=60.0)
    assert removed == 3
    state_a = db.load_conversation("api:a", max_buffer=10, ttl=1000.0, now=60.0)
    state_b = db.load_conversation("api:b", max_buffer=10, ttl=1000.0, now=60.0)
    assert state_a.evicted_upto == 2
    assert [event.event_id for event in state_a.events] == [3]
    assert state_b.evicted_upto == 1
    assert [event.event_id for event in state_b.events] == [2]


def test_reload_with_new_instance_restores_cursor_floor_and_max_event(
    tmp_path: Path,
) -> None:
    path = tmp_path / "reload.db"
    db1 = StateDatabase(str(path))
    db1.initialize()
    conv = "api:reload"
    for event_id in range(1, 4):
        db1.append_event(
            conv,
            event_id,
            "turn.text",
            {"n": event_id},
            turn_id="t",
            session_id=None,
            session_name=None,
            ts="",
            now=10.0,
            max_events=10,
            ttl=1000.0,
        )
    db1.save_cursor(conv, 5, now=11.0)
    db1.prune_conversation(conv, max_events=1, ttl=1000.0, now=12.0)

    db2 = StateDatabase(str(path))
    db2.initialize()
    restored = db2.load_conversation(conv, max_buffer=10, ttl=1000.0, now=13.0)
    assert restored.cursor == 5
    assert restored.evicted_upto == 2
    assert [event.event_id for event in restored.events] == [3]

    db2.append_event(
        conv,
        6,
        "turn.text",
        {"n": 6},
        turn_id="t",
        session_id=None,
        session_name=None,
        ts="",
        now=14.0,
        max_events=10,
        ttl=1000.0,
    )
    advanced = db2.load_conversation(conv, max_buffer=10, ttl=1000.0, now=15.0)
    assert advanced.cursor == 6


async def test_sqlite_state_store_initialize_and_close(tmp_path: Path) -> None:
    path = tmp_path / "store.db"
    store = SqliteStateStore(str(path), max_events=2, ttl=100.0)
    assert path.exists() is False
    assert store.max_events == 2
    assert store.ttl == 100.0

    assert await store.initialize() is True
    assert path.is_file()

    await store.aclose()
    await store.aclose()  # idempotent
    failed = await store.areserve("api:abc", "msg", "turn_1")
    assert isinstance(failed, StateDbFailure)


async def test_sqlite_state_store_io_does_not_block_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteStateStore(str(tmp_path / "slow.db"))
    await store.initialize()
    started = threading.Event()
    finished = threading.Event()

    def slow_prune(self: StateDatabase, now: float) -> int:
        started.set()
        time.sleep(0.15)
        finished.set()
        return 0

    monkeypatch.setattr(StateDatabase, "prune_expired_idempotency", slow_prune)
    task = asyncio.create_task(store.aprune_expired())
    for _ in range(1000):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    assert started.is_set()
    assert finished.is_set() is False

    # The event loop keeps making progress while the worker thread sleeps.
    await asyncio.sleep(0.02)
    assert task.done() is False
    assert finished.is_set() is False

    assert await task == 0
    assert finished.is_set() is True
    await store.aclose()


async def test_sqlite_state_store_fail_open_logs_and_returns_sentinels(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad_dir = tmp_path / "not_a_file"
    bad_dir.mkdir()
    store = SqliteStateStore(str(bad_dir))
    with caplog.at_level(logging.ERROR, logger="opencode_bot"):
        assert await store.initialize() is False
        reserve = await store.areserve("api:abc", "msg", "turn_1")
        assert isinstance(reserve, StateDbFailure)
        got = await store.aget("api:abc", "msg")
        assert isinstance(got, StateDbFailure)
        updated = await store.aupdate_status("api:abc", "msg", "completed")
        assert isinstance(updated, StateDbFailure)
        deleted = await store.adelete_if_running("api:abc", "msg", "turn_1")
        assert isinstance(deleted, StateDbFailure)
        pruned = await store.aprune_expired()
        assert isinstance(pruned, StateDbFailure)
        swept = await store.sweep_orphan_running()
        assert isinstance(swept, StateDbFailure)
        appended = await store.append_event(
            "api:abc", 1, "turn.text", {"text": "x"}
        )
        assert isinstance(appended, StateDbFailure)
        read = await store.read_after("api:abc", 0, 10)
        assert isinstance(read, StateDbFailure)
        loaded = await store.load_conversation("api:abc", max_buffer=10)
        assert isinstance(loaded, StateDbFailure)
        assert await store.save_cursor("api:abc", 3) is False
        pruned_conv = await store.prune_conversation("api:abc")
        assert isinstance(pruned_conv, StateDbFailure)
        pruned_all = await store.prune_all()
        assert isinstance(pruned_all, StateDbFailure)

    events = [
        getattr(record, "event", None) for record in caplog.records
    ]
    assert events.count("state_db_error") >= 12
    masked = [
        getattr(record, "chat_id_masked", None)
        for record in caplog.records
        if getattr(record, "event", None) == "state_db_error"
    ]
    assert mask_conversation_key("api:abc") in masked
    await store.aclose()


async def test_sqlite_state_store_event_log_prune_and_load(tmp_path: Path) -> None:
    store = SqliteStateStore(
        str(tmp_path / "events.db"), max_events=2, ttl=100.0
    )
    await store.initialize()
    conv = "api:events"

    for event_id in range(1, 4):
        outcome = await store.append_event(
            conv,
            event_id,
            "turn.text",
            {"text": f"chunk-{event_id}"},
            turn_id="turn_1",
            session_id="ses_1",
            session_name="chat-1",
            ts="2026-01-01T00:00:00Z",
            now=100.0,
        )
        assert not isinstance(outcome, StateDbFailure)
    assert isinstance(outcome, PruneOutcome)
    assert outcome.floor == 1

    read = await store.read_after(conv, 0, 10)
    assert not isinstance(read, StateDbFailure)
    assert [event.event_id for event in read] == [2, 3]
    loaded = await store.load_conversation(conv, max_buffer=10, now=100.0)
    assert not isinstance(loaded, StateDbFailure)
    assert loaded.cursor == 3
    assert loaded.evicted_upto == 1
    assert [event.event_id for event in loaded.events] == [2, 3]

    expired = await store.append_event(
        conv,
        4,
        "turn.completed",
        {"text": "done"},
        turn_id="turn_2",
        now=500.0,
    )
    assert isinstance(expired, PruneOutcome)
    assert expired.floor == 3
    assert expired.removed == 2

    assert await store.save_cursor(conv, 9, now=501.0) is True
    after = await store.load_conversation(conv, max_buffer=10, now=502.0)
    assert not isinstance(after, StateDbFailure)
    assert after.cursor == 9
    assert [event.event_id for event in after.events] == [4]

    total = await store.prune_all(now=503.0)
    assert isinstance(total, int)
    await store.aclose()
