"""Unit tests for SessionStore."""

import asyncio
import json
import logging
import tempfile
from pathlib import Path

import pytest

from services.session_store import SessionStore
from tests.conversation_keys import conv


@pytest.fixture
def tmp_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "test_sessions.json"
        store = SessionStore(path)
        yield store


def test_get_model_default(tmp_store):
    """get_model returns DEFAULT_MODEL for unknown chat."""
    model = asyncio.run(tmp_store.get_model(conv(12345)))
    assert model == "deepseek/deepseek-flash"


def test_set_and_get_model(tmp_store):
    """set_model persists and get_model retrieves."""
    asyncio.run(tmp_store.set_model(conv(12345), "test-model"))
    model = asyncio.run(tmp_store.get_model(conv(12345)))
    assert model == "test-model"


def test_create_session(tmp_store):
    """create_session adds a named session."""
    session = asyncio.run(tmp_store.create_session(conv(12345), "test-session"))
    assert session.name == "test-session"
    assert session.is_active is True
    assert session.real_id is None
    assert session.prompt_count == 0


def test_list_sessions(tmp_store):
    """list_sessions returns all sessions for a chat."""
    asyncio.run(tmp_store.create_session(conv(12345), "session-a"))
    asyncio.run(tmp_store.create_session(conv(12345), "session-b"))
    sessions = asyncio.run(tmp_store.list_sessions(conv(12345)))
    assert len(sessions) == 2
    names = {s.name for s in sessions}
    assert names == {"session-a", "session-b"}


def test_increment_prompt_count(tmp_store):
    """increment_prompt_count increases counter."""
    asyncio.run(tmp_store.create_session(conv(12345), "test"))
    count = asyncio.run(tmp_store.increment_prompt_count(conv(12345)))
    assert count == 1
    count = asyncio.run(tmp_store.increment_prompt_count(conv(12345)))
    assert count == 2


def test_chat_settings(tmp_store):
    """get/set_chat_setting persists per-chat config."""
    asyncio.run(tmp_store.set_chat_setting(conv(12345), "model", "custom-model"))
    model = asyncio.run(tmp_store.get_chat_setting(conv(12345), "model"))
    assert model == "custom-model"

    # Default returned for unknown key
    timeout = asyncio.run(tmp_store.get_chat_setting(conv(12345), "timeout", 300))
    assert timeout == 300


# ── P4: workdir, legacy records ────────────────────────────────────────


def test_create_session_stamps_workdir_and_last_used(tmp_store):
    now = "2026-11-17T00:00:00+00:00"
    created = asyncio.run(
        tmp_store.create_session(conv(12345), "chat-1", workdir="C:/wA", last_used=now)
    )

    assert created.workdir == "C:/wA"
    assert created.last_used == now

    listed = asyncio.run(tmp_store.list_sessions(conv(12345)))
    assert listed[0].workdir == "C:/wA"
    assert listed[0].last_used == now
    active = asyncio.run(tmp_store.get_active_session(conv(12345)))
    assert active is not None and active.workdir == "C:/wA"


def test_create_session_without_workdir_leaves_it_none(tmp_store):
    created = asyncio.run(tmp_store.create_session(conv(12345), "plain"))

    assert created.workdir is None
    assert created.last_used is None


def test_legacy_record_without_workdir_reads_none_without_migration(tmp_path: Path):
    path = tmp_path / "sessions.json"
    legacy = {
        "telegram:1": {
            "active": "default",
            "sessions": {
                "default": {
                    "id": "ses_old",
                    "title": "default",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 0,
                }
            },
        }
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")
    store = SessionStore(path)

    sessions = asyncio.run(store.list_sessions(conv("telegram:1")))

    assert len(sessions) == 1
    assert sessions[0].workdir is None
    # No migration: the legacy payload has no ``workdir`` key and no .bak
    # is produced (the .bak is only written when keys are migrated).
    assert not (tmp_path / "sessions.json.bak").exists()


def test_get_active_session_returns_none_for_a_fresh_key(tmp_store):
    assert asyncio.run(tmp_store.get_active_session(conv(12345))) is None


def test_switch_session_updates_the_active_session(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))
    asyncio.run(tmp_store.create_session(conv(12345), "chat-2"))

    session = asyncio.run(tmp_store.switch_session(conv(12345), "chat-1"))

    assert session.name == "chat-1"
    active = asyncio.run(tmp_store.get_active_session(conv(12345)))
    assert active is not None and active.name == "chat-1"


# ── P1: per-session primitives (get_session / update_for / increment_for) ──


def test_get_session_by_name_ignores_active(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))
    asyncio.run(tmp_store.create_session(conv(12345), "chat-2"))  # active

    chat_1 = asyncio.run(tmp_store.get_session(conv(12345), "chat-1"))

    assert chat_1 is not None
    assert chat_1.name == "chat-1"
    assert chat_1.is_active is False
    assert asyncio.run(tmp_store.get_session(conv(12345), "missing")) is None


def test_update_session_id_for_is_idempotent(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))

    first = asyncio.run(tmp_store.update_session_id_for(conv(12345), "chat-1", "ses_A"))
    second = asyncio.run(tmp_store.update_session_id_for(conv(12345), "chat-1", "ses_A"))

    assert first is True
    assert second is False
    session = asyncio.run(tmp_store.get_session(conv(12345), "chat-1"))
    assert session is not None and session.real_id == "ses_A"


def test_update_session_id_for_dedupes_binding(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))
    asyncio.run(tmp_store.create_session(conv(12345), "chat-2"))

    assert asyncio.run(tmp_store.update_session_id_for(conv(12345), "chat-1", "ses_X")) is True
    # The same real id cannot be bound to a second session.
    assert asyncio.run(tmp_store.update_session_id_for(conv(12345), "chat-2", "ses_X")) is False

    chat_2 = asyncio.run(tmp_store.get_session(conv(12345), "chat-2"))
    assert chat_2 is not None and chat_2.real_id is None


def test_update_session_id_for_first_binding_wins(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))
    asyncio.run(tmp_store.update_session_id_for(conv(12345), "chat-1", "ses_first"))

    assert asyncio.run(tmp_store.update_session_id_for(conv(12345), "chat-1", "ses_late")) is False
    session = asyncio.run(tmp_store.get_session(conv(12345), "chat-1"))
    assert session is not None and session.real_id == "ses_first"


def test_update_session_id_for_missing_name_is_a_noop(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))

    assert asyncio.run(tmp_store.update_session_id_for(conv(12345), "ghost", "ses_A")) is False


def test_increment_prompt_count_for_named_session(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))
    asyncio.run(tmp_store.create_session(conv(12345), "chat-2"))  # active

    count = asyncio.run(tmp_store.increment_prompt_count_for(conv(12345), "chat-1"))

    assert count == 1
    chat_1 = asyncio.run(tmp_store.get_session(conv(12345), "chat-1"))
    chat_2 = asyncio.run(tmp_store.get_session(conv(12345), "chat-2"))
    assert chat_1 is not None and chat_1.prompt_count == 1
    assert chat_2 is not None and chat_2.prompt_count == 0
    assert chat_2.is_active is True


def test_prune_primitive_does_not_seed_default(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))
    asyncio.run(tmp_store.create_session(conv(12345), "chat-2"))  # active

    removed = asyncio.run(tmp_store.prune_session(conv(12345), "chat-1"))

    assert removed is None
    names = {s.name for s in asyncio.run(tmp_store.list_sessions(conv(12345)))}
    assert names == {"chat-2"}
    assert "default" not in names
    active = asyncio.run(tmp_store.get_active_session(conv(12345)))
    assert active is not None and active.name == "chat-2"


def test_prune_active_session_does_not_seed_default(tmp_store):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))

    asyncio.run(tmp_store.prune_session(conv(12345), "chat-1"))

    assert asyncio.run(tmp_store.list_sessions(conv(12345))) == []
    assert asyncio.run(tmp_store.get_active_session(conv(12345))) is None


def test_update_session_id_for_rejects_malformed_real_id(tmp_store, caplog):
    asyncio.run(tmp_store.create_session(conv(12345), "chat-1"))

    with caplog.at_level(logging.WARNING, logger="opencode_bot.services.session_store"):
        bound = asyncio.run(
            tmp_store.update_session_id_for(conv(12345), "chat-1", "garbage-real-id")
        )

    assert bound is False
    chat_1 = asyncio.run(tmp_store.get_session(conv(12345), "chat-1"))
    assert chat_1 is not None and chat_1.real_id is None
    events = [getattr(record, "event", "") for record in caplog.records]
    assert "session_id_rejected" in events
