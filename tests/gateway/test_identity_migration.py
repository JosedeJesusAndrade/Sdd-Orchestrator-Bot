"""One-shot identity continuity ``flet:local`` -> ``api:{client_id}`` (R-ID-02).

The migration copies the legacy bucket once, backs the file up BEFORE the write,
is idempotent (a non-empty destination is a no-op) and never moves the source so
an older Flet build keeps working.
"""

from __future__ import annotations

from pathlib import Path

from services.conversation import ConversationKey
from services.identity_migration import migrate_identity
from services.session_store import SessionStore

_SOURCE = "flet:local"


def _bucket(title: str = "Hola") -> dict[str, object]:
    return {
        "active": "chat-1",
        "model": "deepseek/deepseek-flash",
        "sessions": {
            "chat-1": {
                "id": "ses_1",
                "title": title,
                "created": "2026-01-01T00:00:00",
                "prompt_count": 2,
            }
        },
    }


async def test_copies_source_into_the_api_bucket(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    await store.set_bucket(ConversationKey(_SOURCE), _bucket())

    result = await migrate_identity(store, client_id="client-1")

    assert result.outcome == "migrated"
    assert result.migrated is True
    assert result.sessions_copied == 1
    assert result.target == "api:client-1"
    assert await store.get_bucket(ConversationKey("api:client-1")) == _bucket()


async def test_source_is_preserved_copy_not_move(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    await store.set_bucket(ConversationKey(_SOURCE), _bucket())

    await migrate_identity(store, client_id="client-1")

    assert await store.get_bucket(ConversationKey(_SOURCE)) == _bucket()


async def test_backup_is_written_before_the_copy(tmp_path: Path) -> None:
    path = tmp_path / "sessions.json"
    store = SessionStore(path)
    await store.set_bucket(ConversationKey(_SOURCE), _bucket())

    result = await migrate_identity(store, client_id="client-1")

    assert result.backup_path is not None
    backup = Path(result.backup_path)
    assert backup.exists()
    assert backup.name.startswith("sessions.json.bak-")
    # The backup carries the pre-migration payload (the source bucket).
    assert _SOURCE in backup.read_text(encoding="utf-8")


async def test_second_run_is_an_idempotent_noop(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    await store.set_bucket(ConversationKey(_SOURCE), _bucket())

    first = await migrate_identity(store, client_id="client-1")
    second = await migrate_identity(store, client_id="client-1")

    assert first.outcome == "migrated"
    assert second.outcome == "noop_target_nonempty"
    assert second.migrated is False
    assert second.sessions_copied == 0
    # No duplication: the destination still carries exactly one session.
    target = await store.get_bucket(ConversationKey("api:client-1"))
    assert target is not None
    assert len(target["sessions"]) == 1


async def test_non_empty_destination_wins(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    await store.set_bucket(ConversationKey(_SOURCE), _bucket("Legacy"))
    await store.set_bucket(ConversationKey("api:client-1"), _bucket("Real"))

    result = await migrate_identity(store, client_id="client-1")

    assert result.outcome == "noop_target_nonempty"
    target = await store.get_bucket(ConversationKey("api:client-1"))
    assert target == _bucket("Real")


async def test_missing_source_is_a_noop(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")

    result = await migrate_identity(store, client_id="client-1")

    assert result.outcome == "noop_no_source"
    assert result.migrated is False


async def test_empty_source_is_a_noop(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    await store.set_bucket(ConversationKey(_SOURCE), {"sessions": {}})

    result = await migrate_identity(store, client_id="client-1")

    assert result.outcome == "noop_no_source"


async def test_migration_leaves_telegram_chat_history_untouched(
    tmp_path: Path,
) -> None:
    path = tmp_path / "sessions.json"
    store = SessionStore(path)
    telegram_key = ConversationKey("telegram:12345")
    await store.set_bucket(ConversationKey(_SOURCE), _bucket("Legacy"))
    await store.set_bucket(telegram_key, _bucket("Telegram"))
    before = await store.get_bucket(telegram_key)

    result = await migrate_identity(store, client_id="client-1")

    assert result.outcome == "migrated"
    assert await store.get_bucket(telegram_key) == before
    assert await store.get_bucket(ConversationKey("api:telegram:12345")) is None


async def test_migration_with_only_telegram_history_is_a_noop(tmp_path: Path) -> None:
    path = tmp_path / "sessions.json"
    store = SessionStore(path)
    telegram_key = ConversationKey("telegram:12345")
    await store.set_bucket(telegram_key, _bucket("Telegram"))
    before = path.read_text(encoding="utf-8")

    result = await migrate_identity(store, client_id="client-1")

    assert result.outcome == "noop_no_source"
    assert await store.get_bucket(telegram_key) == _bucket("Telegram")
    assert path.read_text(encoding="utf-8") == before
