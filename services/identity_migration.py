"""One-shot identity continuity for Flet: ``flet:local`` -> ``api:{client_id}``.

When Flet completes its first pairing it becomes an ``api:{client_id}`` client
(``R-ID-01``). Its pre-pairing history lives under the stable ``flet:local`` key;
this module COPIES that bucket to the new key so no history is lost silently
(``R-ID-02``). The operation is:

* **idempotent** — a non-empty destination is a no-op (a re-launch never
  duplicates history or overwrites real data);
* **backed up** — ``sessions.json.bak-<ts>`` is written BEFORE the copy;
* **atomic** — the write reuses :class:`services.session_store.SessionStore`'s
  ``tmp -> replace`` path.

The source bucket is preserved (copy, not move) so a still-running legacy Flet
client on an older build keeps working.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from services.conversation import ConversationKey, make_conversation_key
from services.session_store import SessionStore

#: The legacy Flet key whose history is migrated on first pairing.
DEFAULT_MIGRATION_SOURCE = "flet:local"

#: Namespace prefix for API-originated keys (mirrors ``api.keys``; kept local so
#: the core stays transport-agnostic and never imports ``api``).
_API_KEY_PREFIX = "api"

MigrationOutcome = Literal["migrated", "noop_target_nonempty", "noop_no_source"]


@dataclass(frozen=True, slots=True)
class MigrationResult:
    """Outcome of a ``migrate_identity`` call (never raises for a no-op)."""

    outcome: MigrationOutcome
    source: str
    target: str
    sessions_copied: int = 0
    backup_path: str | None = None

    @property
    def migrated(self) -> bool:
        return self.outcome == "migrated"


def _bucket_is_empty(bucket: dict[str, Any] | None) -> bool:
    """Whether a conversation bucket carries no meaningful state."""
    if not bucket:
        return True
    if bucket.get("sessions"):
        return False
    if bucket.get("active"):
        return False
    if bucket.get("model"):
        return False
    return not bucket.get("settings")


def _sessions_in(bucket: dict[str, Any]) -> int:
    sessions = bucket.get("sessions")
    return len(sessions) if isinstance(sessions, dict) else 0


def _stamp() -> str:
    """A filesystem-safe UTC timestamp for the backup filename."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")


async def migrate_identity(
    store: SessionStore,
    *,
    client_id: str,
    source: str = DEFAULT_MIGRATION_SOURCE,
) -> MigrationResult:
    """Copy ``source``'s bucket to ``api:{client_id}`` exactly once.

    A non-empty destination wins (idempotent no-op); a missing/empty source is a
    no-op. On success the pre-migration file is backed up first.
    """
    target_key = make_conversation_key(_API_KEY_PREFIX, client_id)
    target_bucket = await store.get_bucket(target_key)
    if not _bucket_is_empty(target_bucket):
        return MigrationResult(
            outcome="noop_target_nonempty",
            source=source,
            target=str(target_key),
        )

    source_bucket = await store.get_bucket(ConversationKey(source))
    if _bucket_is_empty(source_bucket):
        return MigrationResult(
            outcome="noop_no_source",
            source=source,
            target=str(target_key),
        )

    assert source_bucket is not None  # narrowed by _bucket_is_empty above
    backup = store.write_timestamped_backup(_stamp())
    await store.set_bucket(target_key, copy.deepcopy(source_bucket))
    return MigrationResult(
        outcome="migrated",
        source=source,
        target=str(target_key),
        sessions_copied=_sessions_in(source_bucket),
        backup_path=str(backup) if backup is not None else None,
    )


__all__ = [
    "DEFAULT_MIGRATION_SOURCE",
    "MigrationOutcome",
    "MigrationResult",
    "migrate_identity",
]
