"""SQLite device-token store (task 3.3 / R-AUTH-02, R-AUTH-03; ADR-6).

Long-lived bearer tokens must survive restarts, be revocable and listable, and
never be stored in plaintext. Tokens live in a small SQLite database (stdlib
``sqlite3``); the table stores ``sha256(token)`` only. The plaintext token is
returned exactly once — from :meth:`TokenStore.issue` — and never persisted.

The store is lazy: constructing it never touches disk, so ``create_app`` stays
side-effect free. Every operation opens its own connection, applies the schema
(``IF NOT EXISTS``), and closes it — simple and thread-safe enough for v1.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from utils.logging import get_module_logger

logger = get_module_logger(__name__)

#: token_urlsafe(32) yields ~43 chars; client_id is 12 hex chars (6 bytes).
_CLIENT_ID_BYTES = 6
_TOKEN_BYTES = 32

#: Allowed pinned identity format for chat tokens.
_IDENTITY_PATTERN = re.compile(r"^telegram:-?\d+$", re.ASCII)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL UNIQUE,
    token_hash TEXT NOT NULL UNIQUE,
    label TEXT,
    identity TEXT,
    created_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    last_seen TEXT
)
"""


@dataclass(frozen=True)
class ClientRecord:
    """A persisted client row. Never carries the token hash or plaintext token."""

    client_id: str
    identity: str | None
    label: str | None
    created_at: str
    revoked: bool
    last_seen: str | None


def is_valid_identity(identity: str | None) -> bool:
    """Return whether ``identity`` is a supported pinned chat identity."""
    return identity is not None and _IDENTITY_PATTERN.fullmatch(identity) is not None


def hash_token(token: str) -> str:
    """Return the hex-encoded SHA-256 of ``token`` (what the DB stores)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def mask_secret(value: str) -> str:
    """Mask a secret for logs: keep first/last 2 chars, stars in the middle."""
    if len(value) <= 4:
        return "*" * len(value)
    return f"{value[:2]}{'*' * (len(value) - 4)}{value[-2:]}"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class TokenStore:
    """SQLite-backed registry of device tokens keyed by hashed bearer token."""

    def __init__(self, db_path: str = "data/api_tokens.db") -> None:
        self._db_path = str(db_path)

    @property
    def db_path(self) -> str:
        return self._db_path

    def issue(
        self, label: str | None = None, identity: str | None = None
    ) -> tuple[str, str]:
        """Mint a token and client_id, persist only the hash, return both.

        Returns:
            ``(token, client_id)`` — ``token`` is the plaintext bearer value
            (returned exactly once); ``client_id`` is the opaque device id.
        """
        if identity is not None and not is_valid_identity(identity):
            raise ValueError(f"invalid token identity: {identity!r}")
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        client_id = secrets.token_hex(_CLIENT_ID_BYTES)
        now = _utc_now()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO clients "
                "(client_id, token_hash, label, identity, created_at, revoked, last_seen) "
                "VALUES (?, ?, ?, ?, ?, 0, NULL)",
                (client_id, hash_token(token), label, identity, now),
            )
            conn.commit()
        finally:
            conn.close()
        logger.info(
            "token issued",
            extra={
                "event": "token_issued",
                "client_id_masked": mask_secret(client_id),
            },
        )
        return token, client_id

    def lookup(self, token: str) -> ClientRecord | None:
        """Resolve a bearer token to its record, or ``None`` if unknown/revoked."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT client_id, identity, label, created_at, revoked, last_seen "
                "FROM clients WHERE token_hash = ? AND revoked = 0",
                (hash_token(token),),
            ).fetchone()
        finally:
            conn.close()
        return _row_to_record(row)

    def revoke(self, client_id: str) -> bool:
        """Mark a device as revoked. Returns whether a row was affected."""
        conn = self._connect()
        try:
            cursor = conn.execute(
                "UPDATE clients SET revoked = 1 WHERE client_id = ?",
                (client_id,),
            )
            conn.commit()
            revoked = cursor.rowcount > 0
        finally:
            conn.close()
        logger.info(
            "token revoked",
            extra={
                "event": "token_revoked",
                "client_id_masked": mask_secret(client_id),
                "found": revoked,
            },
        )
        return revoked

    def list(self) -> list[ClientRecord]:
        """Return every client row (including revoked ones), oldest first."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT client_id, identity, label, created_at, revoked, last_seen "
                "FROM clients ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
        return [record for row in rows if (record := _row_to_record(row)) is not None]

    def touch(self, client_id: str) -> None:
        """Update ``last_seen`` for a client (best effort, no-op if unknown)."""
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE clients SET last_seen = ? WHERE client_id = ?",
                (_utc_now(), client_id),
            )
            conn.commit()
        finally:
            conn.close()

    # -- internals -----------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        path = Path(self._db_path)
        if path.parent != Path(""):
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute(_SCHEMA)
        _migrate_identity(conn)
        conn.commit()
        return conn


def _migrate_identity(conn: sqlite3.Connection) -> None:
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(clients)")}
    if "identity" not in columns:
        conn.execute("ALTER TABLE clients ADD COLUMN identity TEXT")


def _row_to_record(row: Any) -> ClientRecord | None:
    if row is None:
        return None
    return ClientRecord(
        client_id=str(row[0]),
        identity=str(row[1]) if row[1] is not None else None,
        label=str(row[2]) if row[2] is not None else None,
        created_at=str(row[3]),
        revoked=bool(row[4]),
        last_seen=str(row[5]) if row[5] is not None else None,
    )
