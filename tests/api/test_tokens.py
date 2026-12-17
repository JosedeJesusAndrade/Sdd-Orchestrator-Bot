"""SQLite token store: hashing, revocation, listing, no plaintext (task 3.3)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from api.tokens import TokenStore, hash_token

_LEGACY_SCHEMA = """
CREATE TABLE clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL UNIQUE,
    token_hash TEXT NOT NULL UNIQUE,
    label TEXT,
    created_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    last_seen TEXT
)
"""


def _store(tmp_path: Path) -> TokenStore:
    return TokenStore(str(tmp_path / "tokens.db"))


def test_issue_returns_token_and_client_id(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token, client_id = store.issue()
    assert token
    assert client_id
    record = store.lookup(token)
    assert record is not None
    assert record.client_id == client_id
    assert record.revoked is False


def test_token_is_stored_only_as_hash(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token, client_id = store.issue()

    db_path = tmp_path / "tokens.db"
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT token_hash FROM clients WHERE client_id = ?", (client_id,)
        ).fetchone()
    assert row is not None
    stored_hash = row[0]
    assert stored_hash == hash_token(token)
    assert stored_hash != token
    assert token not in db_path.read_bytes().decode("latin-1")


def test_unknown_token_returns_none(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.lookup("never-issued") is None


def test_revoked_token_stops_authenticating(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token, client_id = store.issue()
    assert store.revoke(client_id) is True
    assert store.lookup(token) is None


def test_revoke_unknown_client_returns_false(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.revoke("missing") is False


def test_list_returns_all_clients_with_revoked_flag(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _token_a, client_a = store.issue(label="phone")
    _token_b, client_b = store.issue(label="tablet")
    store.revoke(client_b)

    records = {record.client_id: record for record in store.list()}
    assert set(records) == {client_a, client_b}
    assert records[client_a].label == "phone"
    assert records[client_a].revoked is False
    assert records[client_b].revoked is True


def test_touch_updates_last_seen(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token, client_id = store.issue()
    before = store.lookup(token)
    assert before is not None
    assert before.last_seen is None

    store.touch(client_id)
    after = store.lookup(token)
    assert after is not None
    assert after.last_seen is not None


def test_two_issues_are_distinct(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token_a, client_a = store.issue()
    token_b, client_b = store.issue()
    assert token_a != token_b
    assert client_a != client_b


def test_parent_directory_is_created(tmp_path: Path) -> None:
    nested = tmp_path / "deep" / "nested" / "tokens.db"
    store = TokenStore(str(nested))
    store.issue()
    assert nested.exists()


def test_legacy_database_without_identity_migrates_without_losing_tokens(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "tokens.db"
    token = "legacy-plaintext-token"
    client_id = "a1b2c3d4e5f6"
    with sqlite3.connect(db_path) as conn:
        conn.execute(_LEGACY_SCHEMA)
        conn.execute(
            "INSERT INTO clients "
            "(client_id, token_hash, label, created_at, revoked, last_seen) "
            "VALUES (?, ?, ?, ?, 0, NULL)",
            (client_id, hash_token(token), "phone", "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()

    store = TokenStore(str(db_path))
    record = store.lookup(token)
    assert record is not None
    assert record.client_id == client_id
    assert record.label == "phone"
    assert record.identity is None

    with sqlite3.connect(db_path) as conn:
        columns = [str(row[1]) for row in conn.execute("PRAGMA table_info(clients)")]
    assert columns.count("identity") == 1


def test_migration_is_idempotent_across_reopens(tmp_path: Path) -> None:
    db_path = tmp_path / "tokens.db"
    token = "legacy-token"
    with sqlite3.connect(db_path) as conn:
        conn.execute(_LEGACY_SCHEMA)
        conn.execute(
            "INSERT INTO clients "
            "(client_id, token_hash, label, created_at, revoked, last_seen) "
            "VALUES (?, ?, ?, ?, 0, NULL)",
            (
                "abc123abc123",
                hash_token(token),
                None,
                "2026-01-01T00:00:00+00:00",
            ),
        )
        conn.commit()

    first = TokenStore(str(db_path))
    assert first.lookup(token) is not None
    second = TokenStore(str(db_path))
    assert second.lookup(token) is not None
    new_token, _client_id = second.issue(identity="telegram:12345")
    assert second.lookup(new_token) is not None

    with sqlite3.connect(db_path) as conn:
        columns = [str(row[1]) for row in conn.execute("PRAGMA table_info(clients)")]
    assert columns.count("identity") == 1


def test_issue_with_identity_round_trips(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token, client_id = store.issue(label="chat", identity="telegram:12345")
    record = store.lookup(token)
    assert record is not None
    assert record.client_id == client_id
    assert record.identity == "telegram:12345"

    records = store.list()
    assert [item.identity for item in records] == ["telegram:12345"]


def test_issue_accepts_negative_chat_identity(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token, _client_id = store.issue(identity="telegram:-100123")
    record = store.lookup(token)
    assert record is not None
    assert record.identity == "telegram:-100123"


def test_issue_without_identity_stores_null(tmp_path: Path) -> None:
    store = _store(tmp_path)
    token, _client_id = store.issue()
    record = store.lookup(token)
    assert record is not None
    assert record.identity is None


def test_legacy_and_chat_tokens_coexist_and_revoke_independently(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    legacy_token, legacy_client = store.issue(label="flet")
    chat_token, chat_client = store.issue(identity="telegram:111")

    records = {record.client_id: record for record in store.list()}
    assert records[legacy_client].identity is None
    assert records[chat_client].identity == "telegram:111"

    assert store.revoke(chat_client) is True
    assert store.lookup(chat_token) is None
    legacy_record = store.lookup(legacy_token)
    assert legacy_record is not None
    assert legacy_record.client_id == legacy_client
    assert legacy_record.revoked is False


def test_invalid_identity_is_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for invalid in ("", "telegram:", "telegram:abc", "api:123", "flet:local", "12345"):
        with pytest.raises(ValueError):
            store.issue(identity=invalid)
    assert store.list() == []
