"""Idempotency map unit tests (task 5.5 / R-TURN-04)."""

from __future__ import annotations

from api.idempotency import IdempotencyStore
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
