"""SQLite token store: hashing, revocation, listing, no plaintext (task 3.3)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from api.tokens import TokenStore, hash_token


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
