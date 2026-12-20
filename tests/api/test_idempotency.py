"""Idempotency map unit tests (task 5.5 / R-TURN-04; F2 persistent store)."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

import pytest

from api.idempotency import (
    IdempotencyEntry,
    IdempotencyStore,
    PersistentIdempotencyStore,
    Reservation,
)
from api.state_db import SqliteStateStore, StateDbFailure
from services.conversation import ConversationKey

CID = ConversationKey("api:abc")


def _store(window: float = 10.0, *, max_entries: int = 16) -> tuple[IdempotencyStore, list[float]]:
    now = [100.0]
    store = IdempotencyStore(window=window, max_entries=max_entries, clock=lambda: now[0])
    return store, now


def test_missing_returns_none() -> None:
    store, _now = _store()
    assert store.get(CID, "msg") is None


def test_put_then_get_returns_same_turn() -> None:
    store, _now = _store()
    store.put(CID, "msg", "t-123", "running")
    entry = store.get(CID, "msg")
    assert entry is not None
    assert entry.turn_id == "t-123"
    assert entry.status == "running"


def test_entry_expires_after_window() -> None:
    store, now = _store(window=10.0)
    store.put(CID, "msg", "t-123", "running")
    now[0] += 9.0
    assert store.get(CID, "msg") is not None
    now[0] += 1.0
    assert store.get(CID, "msg") is None
    assert len(store) == 0


def test_expired_entries_are_pruned_on_put() -> None:
    store, now = _store(window=5.0)
    store.put(CID, "old", "t-old", "running")
    now[0] += 6.0
    store.put(CID, "new", "t-new", "running")
    assert len(store) == 1
    assert store.get(CID, "old") is None


def test_hard_cap_evicts_oldest() -> None:
    store, now = _store(window=100.0, max_entries=2)
    store.put(CID, "a", "t-a", "running")
    now[0] += 1.0
    store.put(CID, "b", "t-b", "running")
    now[0] += 1.0
    store.put(CID, "c", "t-c", "running")
    assert len(store) == 2
    assert store.get(CID, "a") is None
    assert store.get(CID, "c") is not None


def test_keys_are_scoped_per_conversation() -> None:
    store, _now = _store()
    other = ConversationKey("api:def")
    store.put(CID, "msg", "t-a", "running")
    assert store.get(other, "msg") is None


def test_clear_drops_everything() -> None:
    store, _now = _store()
    store.put(CID, "msg", "t-a", "running")
    store.clear()
    assert len(store) == 0


def test_reserve_created_once_and_conflict_returns_existing() -> None:
    store, _now = _store()
    first = store.reserve(CID, "msg", "t-1")
    assert isinstance(first, Reservation)
    assert first.created is True
    assert first.entry.turn_id == "t-1"
    assert first.entry.status == "running"

    conflict = store.reserve(CID, "msg", "t-2")
    assert conflict.created is False
    assert conflict.entry.turn_id == "t-1"
    assert len(store) == 1


def test_memory_status_transitions_and_rollback() -> None:
    store, _now = _store()
    store.reserve(CID, "msg", "t-1")
    assert store.update_status(CID, "msg", "completed") is True
    # A completed entry is not rolled back as if it were still running.
    assert store.delete_if_running(CID, "msg", "t-1") is False
    assert store.update_status(CID, "missing", "error") is False

    store.reserve(CID, "msg-2", "t-2")
    assert store.delete_if_running(CID, "msg-2", "other") is False
    assert store.delete_if_running(CID, "msg-2", "t-2") is True
    assert store.get(CID, "msg-2") is None


async def test_memory_async_wrappers_and_prune_expired() -> None:
    store, now = _store(window=10.0)
    reserved = await store.areserve(CID, "msg", "t-1")
    assert reserved.created is True
    assert (await store.aget(CID, "msg")) is not None
    await store.aupdate_status(CID, "msg", "completed")
    entry = await store.aget(CID, "msg")
    assert isinstance(entry, IdempotencyEntry)
    assert entry.status == "completed"

    now[0] += 11.0
    assert await store.aprune_expired() == 1
    assert await store.aget(CID, "msg") is None


def _persistent(
    tmp_path: Path, *, window: float = 10.0
) -> tuple[PersistentIdempotencyStore, SqliteStateStore, list[float]]:
    now = [1000.0]
    state = SqliteStateStore(str(tmp_path / "state.db"), clock=lambda: now[0])
    store = PersistentIdempotencyStore(
        state, window=window, clock=lambda: now[0]
    )
    return store, state, now


async def test_persistent_reserve_persists_row_and_conflict_returns_existing(
    tmp_path: Path,
) -> None:
    store, state, _now = _persistent(tmp_path, window=10.0)
    first = await store.areserve(CID, "msg", "t-1")
    assert first.created is True
    assert first.entry.turn_id == "t-1"
    assert first.entry.status == "running"

    conn = sqlite3.connect(tmp_path / "state.db")
    try:
        row = conn.execute(
            "SELECT conversation, client_msg_id, turn_id, status, created_at, "
            "updated_at, expires_at FROM idempotency"
        ).fetchone()
    finally:
        conn.close()
    assert row == ("api:abc", "msg", "t-1", "running", 1000.0, 1000.0, 1010.0)

    conflict = await store.areserve(CID, "msg", "t-2")
    assert conflict.created is False
    assert conflict.entry.turn_id == "t-1"
    loaded = await store.aget(CID, "msg")
    assert loaded is not None
    assert loaded.turn_id == "t-1"
    await state.aclose()


async def test_persistent_concurrent_reserve_has_single_winner(tmp_path: Path) -> None:
    store, state, _now = _persistent(tmp_path)
    results = await asyncio.gather(
        *(store.areserve(CID, "same-msg", f"turn-{index}") for index in range(25))
    )
    winners = [result for result in results if result.created]
    assert len(winners) == 1
    winner_turn = winners[0].entry.turn_id
    assert all(result.entry.turn_id == winner_turn for result in results)
    await state.aclose()


async def test_persistent_terminal_statuses_survive_restart(tmp_path: Path) -> None:
    store, state, _now = _persistent(tmp_path)
    cases = [("c", "completed"), ("e", "error"), ("x", "cancelled")]
    for suffix, status in cases:
        reserved = await store.areserve(CID, f"msg-{suffix}", f"turn-{suffix}")
        assert reserved.created is True
        await store.aupdate_status(CID, f"msg-{suffix}", status)
    await state.aclose()

    now = [1000.0]
    state2 = SqliteStateStore(str(tmp_path / "state.db"), clock=lambda: now[0])
    store2 = PersistentIdempotencyStore(
        state2, window=10.0, clock=lambda: now[0]
    )
    await store2.initialize()
    for suffix, status in cases:
        entry = await store2.aget(CID, f"msg-{suffix}")
        assert entry is not None
        assert entry.turn_id == f"turn-{suffix}"
        assert entry.status == status
        retry = await store2.areserve(
            CID, f"msg-{suffix}", f"turn-retry-{suffix}"
        )
        assert retry.created is False
        assert retry.entry.turn_id == f"turn-{suffix}"
        assert retry.entry.status == status
    await state2.aclose()


async def test_persistent_delete_if_running_rolls_back_reservation(
    tmp_path: Path,
) -> None:
    store, state, _now = _persistent(tmp_path)
    await store.areserve(CID, "msg", "t-1")
    await store.adelete_if_running(CID, "msg", "other")
    assert (await store.aget(CID, "msg")) is not None
    await store.adelete_if_running(CID, "msg", "t-1")
    assert (await store.aget(CID, "msg")) is None

    again = await store.areserve(CID, "msg", "t-2")
    assert again.created is True
    assert again.entry.turn_id == "t-2"

    await store.aupdate_status(CID, "msg", "completed")
    await store.adelete_if_running(CID, "msg", "t-2")
    entry = await store.aget(CID, "msg")
    assert entry is not None
    assert entry.status == "completed"
    await state.aclose()


async def test_persistent_orphan_running_becomes_error_on_initialize(
    tmp_path: Path,
) -> None:
    store, state, _now = _persistent(tmp_path)
    await store.areserve(CID, "msg", "turn-orphan")
    await state.aclose()

    now = [1000.0]
    state2 = SqliteStateStore(str(tmp_path / "state.db"), clock=lambda: now[0])
    store2 = PersistentIdempotencyStore(
        state2, window=10.0, clock=lambda: now[0]
    )
    await store2.initialize()
    entry = await store2.aget(CID, "msg")
    assert entry is not None
    assert entry.turn_id == "turn-orphan"
    assert entry.status == "error"
    retry = await store2.areserve(CID, "msg", "turn-new")
    assert retry.created is False
    assert retry.entry.turn_id == "turn-orphan"
    assert retry.entry.status == "error"
    await state2.aclose()


async def test_persistent_ttl_expiry_treats_entry_as_new(tmp_path: Path) -> None:
    store, state, now = _persistent(tmp_path, window=10.0)
    first = await store.areserve(CID, "msg", "t-1")
    assert first.created is True
    now[0] = 1009.0
    assert (await store.aget(CID, "msg")) is not None
    now[0] = 1010.0
    assert (await store.aget(CID, "msg")) is None

    second = await store.areserve(CID, "msg", "t-2")
    assert second.created is True
    assert second.entry.turn_id == "t-2"

    now[0] = 1025.0
    removed = await store.aprune_expired()
    assert removed == 1
    third = await store.areserve(CID, "msg", "t-3")
    assert third.created is True
    assert third.entry.turn_id == "t-3"
    await state.aclose()


async def test_persistent_fail_open_falls_back_to_memory(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad_dir = tmp_path / "bad_state"
    bad_dir.mkdir()
    now = [1000.0]
    state = SqliteStateStore(str(bad_dir), clock=lambda: now[0])
    store = PersistentIdempotencyStore(state, window=10.0, clock=lambda: now[0])

    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        first = await store.areserve(CID, "msg", "t-1")
        assert first.created is True
        second = await store.areserve(CID, "msg", "t-2")
        assert second.created is False
        assert second.entry.turn_id == "t-1"
        entry = await store.aget(CID, "msg")
        assert entry is not None
        await store.aupdate_status(CID, "msg", "completed")
        updated = await store.aget(CID, "msg")
        assert updated is not None
        assert updated.status == "completed"
        await store.adelete_if_running(CID, "msg", "t-1")
        assert await store.aprune_expired() == 0

    events = [getattr(record, "event", None) for record in caplog.records]
    assert "idempotency_db_failed" in events
    assert not isinstance(first, StateDbFailure)
    await state.aclose()
