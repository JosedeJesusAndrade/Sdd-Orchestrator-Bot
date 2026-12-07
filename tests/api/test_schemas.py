"""Tests for the pydantic DTOs (task 1.4 / R-API-02, R-API-05).

The key contract: timestamps are ISO-8601 in UTC on the wire, and the field set
is explicit (no leaking of core-only types such as ``Path`` or ``datetime``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from api.schemas import (
    ConversationSummaryOut,
    DirectoryEntryOut,
    DirectoryListingOut,
    ErrorDetail,
    ErrorEnvelope,
    MessageOut,
    MessagePartOut,
    StatusSnapshotOut,
    epoch_to_dt,
    epoch_to_iso_utc,
)
from services.agent_sessions import ConversationSummary, Message, MessagePart
from services.status_service import StatusSnapshot
from services.workdir_contract import DirectoryEntry, DirectoryListing


def _is_iso_utc(value: str) -> bool:
    assert value.endswith("Z"), value
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.tzinfo is not None and parsed.utcoffset() == timedelta(0)


def test_message_timestamp_is_iso_utc() -> None:
    core = Message(
        id="msg_1",
        role="assistant",
        text="hola",
        timestamp=1_700_000_000,
        parts=(MessagePart(type="text", text="hola"),),
    )
    out = MessageOut.from_core(core)
    payload = json.loads(out.model_dump_json())
    assert _is_iso_utc(payload["timestamp"])
    assert payload["parts"] == [{"type": "text", "text": "hola"}]


def test_message_fields_are_explicit() -> None:
    assert set(MessageOut.model_fields) == {"id", "role", "text", "timestamp", "parts"}
    assert set(MessagePartOut.model_fields) == {"type", "text"}


def test_conversation_summary_epochs_become_utc() -> None:
    core = ConversationSummary(
        real_id="ses_abc",
        title="T",
        created_at=1_700_000_000,
        updated_at=1_700_000_100,
        message_count=3,
        directory="/tmp",
        agent="opencode",
        is_active=True,
        adopted_name="chat-1",
    )
    payload = json.loads(ConversationSummaryOut.from_core(core).model_dump_json())
    assert _is_iso_utc(payload["created_at"])
    assert _is_iso_utc(payload["updated_at"])
    assert payload["adopted_name"] == "chat-1"


def test_status_snapshot_datetimes_are_utc() -> None:
    aware = datetime(2026, 12, 1, 17, 4, 11, tzinfo=UTC)
    core = StatusSnapshot(
        session_name="default",
        session_real_id="ses_abc",
        model="deepseek/deepseek-flash",
        branch="main",
        workdir="/tmp",
        provider="opencode",
        session_count=1,
        created=aware,
        last_used=None,
        prompt_count=2,
        uptime_seconds=10,
    )
    payload = json.loads(StatusSnapshotOut.from_core(core).model_dump_json())
    assert _is_iso_utc(payload["created"])
    assert payload["last_used"] is None


def test_directory_listing_serializes_paths_as_strings() -> None:
    entry = DirectoryEntry(
        name="sub",
        path=Path("/tmp/sub"),
        is_dir=True,
        is_git=False,
        is_symlink=False,
    )
    listing = DirectoryListing(
        path=Path("/tmp"),
        parent=Path("/"),
        entries=(entry,),
        ancestors=(Path("/"),),
        is_git=True,
        is_writable=True,
    )
    payload = DirectoryListingOut.from_core(listing).model_dump(mode="json")
    assert payload["path"] == str(Path("/tmp"))
    assert payload["entries"][0]["path"] == str(Path("/tmp/sub"))
    assert payload["ancestors"] == [str(Path("/"))]
    assert isinstance(payload["entries"][0], dict)


def test_directory_entry_path_is_str() -> None:
    entry = DirectoryEntry(
        name="x", path=Path("/tmp/x"), is_dir=False, is_git=False, is_symlink=True
    )
    assert isinstance(DirectoryEntryOut.from_core(entry).path, str)


def test_error_envelope_shape() -> None:
    payload = ErrorEnvelope(
        error=ErrorDetail(code="busy", kind="busy", detail="already running")
    ).model_dump()
    assert payload == {"error": {"code": "busy", "kind": "busy", "detail": "already running"}}

def test_conversation_summary_nullable_and_new_fields() -> None:
    core = ConversationSummary(
        real_id=None,
        title="draft",
        created_at=0,
        updated_at=0,
        message_count=0,
        directory="",
        agent="",
        is_active=True,
        adopted_name="chat-1",
        name="chat-1",
        pending=True,
        busy=False,
    )
    payload = json.loads(ConversationSummaryOut.from_core(core).model_dump_json())
    assert payload["real_id"] is None
    assert payload["name"] == "chat-1"
    assert payload["pending"] is True
    assert payload["busy"] is False


def test_prompt_dtos_carry_session() -> None:
    from api.schemas import (
        PromptCancelRequest,
        PromptReconcileRequest,
        PromptStateResponse,
        PromptSubmitRequest,
        PromptSubmitResponse,
    )

    assert PromptSubmitRequest(text="hi", session="chat-1").session == "chat-1"
    response = PromptSubmitResponse(turn_id="t-1", status="running", session="chat-1")
    assert response.session == "chat-1"
    assert response.session_id is None
    state = PromptStateResponse(
        busy=False, session_id=None, server_status=None, session="chat-1"
    )
    assert state.session == "chat-1"
    assert PromptCancelRequest(session="chat-2").session == "chat-2"
    assert PromptReconcileRequest().session is None


# ── Epoch unit normalization (ms-as-seconds bugfix) ────────────────────


def test_epoch_to_dt_accepts_seconds_and_milliseconds_identically() -> None:
    # 1_790_000_000 s and 1_790_000_000_000 ms are the SAME instant.
    assert epoch_to_dt(1_790_000_000) == epoch_to_dt(1_790_000_000_000)
    assert epoch_to_iso_utc(1_790_000_000_000) == epoch_to_iso_utc(1_790_000_000)


def test_epoch_to_dt_handles_a_real_world_millisecond_value() -> None:
    # ~1.79e12 is the shape OpenCode writes today; on Windows the old seconds
    # path raised ``OSError: [Errno 22]``.
    milliseconds = 1_792_003_123_456
    expected = datetime.fromtimestamp(1_792_003_123.456, tz=UTC)
    assert epoch_to_dt(milliseconds) == expected


def test_conversation_summary_millisecond_epochs_do_not_raise() -> None:
    core = ConversationSummary(
        real_id="ses_ms",
        title="T",
        created_at=1_790_000_000_000,
        updated_at=1_790_000_100_000,
        message_count=1,
        directory="/tmp",
        agent="opencode",
        is_active=True,
        adopted_name="chat-1",
    )
    payload = json.loads(ConversationSummaryOut.from_core(core).model_dump_json())
    assert _is_iso_utc(payload["created_at"])
    assert _is_iso_utc(payload["updated_at"])
    assert payload["created_at"].startswith("2026-")


def test_epoch_to_dt_bad_value_falls_back_instead_of_raising() -> None:
    assert epoch_to_dt(10**30) == datetime(1970, 1, 1, tzinfo=UTC)
    assert _is_iso_utc(epoch_to_iso_utc(10**30))
