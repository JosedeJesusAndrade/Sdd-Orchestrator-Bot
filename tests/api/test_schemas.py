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
    HealthSnapshotOut,
    MessageOut,
    MessagePartOut,
    ProjectEntryOut,
    ProjectsSnapshotOut,
    PromptSubmitRequest,
    PullRequestBranchNameOut,
    PullRequestOutcomeOut,
    ResetActiveOut,
    ResolveResultOut,
    StatusSnapshotOut,
    TranscriptionOut,
    WorkdirProjectErrorOut,
    epoch_to_dt,
    epoch_to_iso_utc,
)
from services.agent_sessions import ConversationSummary, Message, MessagePart
from services.health_service import HealthSnapshot
from services.status_service import StatusSnapshot
from services.workdir_contract import DirectoryEntry, DirectoryListing
from services.workdir_service import (
    AmbiguousWorkdirError,
    ProjectEntry,
    ProjectsSnapshot,
    ResolveResult,
    WorkdirNoProjectsError,
    WorkdirNotFoundError,
    WorkdirPermissionDeniedError,
    WorkdirRootNotFoundError,
)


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


# ── Extras DTOs + additive prompt copy fields ──────────────────────────


def test_prompt_submit_request_copy_fields_default_to_none() -> None:
    legacy = PromptSubmitRequest(text="hi")
    assert legacy.source_label is None
    assert legacy.strings is None

    enriched = PromptSubmitRequest(
        text="hi", source_label="Telegram", strings={"cancelled": "cancelado"}
    )
    assert enriched.source_label == "Telegram"
    assert enriched.strings == {"cancelled": "cancelado"}


def test_extras_scalar_dtos_serialize() -> None:
    assert TranscriptionOut(text=None).model_dump() == {"text": None}
    assert PullRequestBranchNameOut(branch_name="feature/x-1").model_dump() == {
        "branch_name": "feature/x-1"
    }
    assert ResetActiveOut(name="default").model_dump() == {"name": "default"}

    outcome = PullRequestOutcomeOut(
        created=True,
        title="T",
        url="https://github.com/a/b/pull/1",
        output="ok",
        branch_name="feature/t-1234",
    )
    payload = outcome.model_dump()
    assert payload["created"] is True
    assert payload["nothing_to_commit"] is False
    assert payload["error_stage"] is None
    assert payload["error_detail"] == ""


def test_projects_snapshot_out_maps_entries_and_paths() -> None:
    entry = ProjectEntry(name="Alpha Project", alias="alpha", path=Path("/work/alpha"))
    snapshot = ProjectsSnapshot(root=Path("/work"), current=Path("/work/alpha"), entries=(entry,))

    out = ProjectsSnapshotOut.from_core(snapshot)

    payload = out.model_dump()
    assert payload == {
        "root": str(Path("/work")),
        "current": str(Path("/work/alpha")),
        "entries": [
            {
                "name": "Alpha Project",
                "alias": "alpha",
                "path": str(Path("/work/alpha")),
                "is_current": False,
            }
        ],
        "error": None,
    }


def test_projects_snapshot_out_discriminates_error_kinds() -> None:
    missing = ProjectsSnapshot(
        root=Path("/missing"),
        current=Path("/missing"),
        entries=(),
        error=WorkdirRootNotFoundError(Path("/missing")),
    )
    missing_payload = ProjectsSnapshotOut.from_core(missing).model_dump()
    assert missing_payload["error"] == {
        "kind": "root_not_found",
        "root": str(Path("/missing")),
        "query": None,
        "candidates": [],
    }

    denied = ProjectsSnapshot(
        root=Path("/work"), current=Path("/work"), entries=(), error=WorkdirPermissionDeniedError()
    )
    assert ProjectsSnapshotOut.from_core(denied).error == WorkdirProjectErrorOut(
        kind="permission_denied"
    )

    empty = ProjectsSnapshot(
        root=Path("/work"), current=Path("/work"), entries=(), error=WorkdirNoProjectsError()
    )
    assert ProjectsSnapshotOut.from_core(empty).error == WorkdirProjectErrorOut(
        kind="no_projects"
    )


def test_resolve_result_out_maps_success_and_discriminated_errors() -> None:
    entry = ProjectEntry(
        name="beta", alias="beta", path=Path("/work/beta"), is_current=True
    )
    ok = ResolveResultOut.from_core(ResolveResult(query="beta", entry=entry))
    assert ok.found is True
    assert ok.entry == ProjectEntryOut(
        name="beta", alias="beta", path=str(Path("/work/beta")), is_current=True
    )
    assert ok.error is None

    ambiguous = ResolveResultOut.from_core(
        ResolveResult(query="alpha-", error=AmbiguousWorkdirError(("alpha-one", "alpha-two")))
    ).model_dump()
    assert ambiguous["found"] is False
    assert ambiguous["entry"] is None
    assert ambiguous["candidates"] == ["alpha-one", "alpha-two"]
    assert ambiguous["error"] == {
        "kind": "ambiguous",
        "root": None,
        "query": None,
        "candidates": ["alpha-one", "alpha-two"],
    }

    not_found = ResolveResultOut.from_core(
        ResolveResult(query="zzz", error=WorkdirNotFoundError("zzz"))
    )
    assert not_found.error == WorkdirProjectErrorOut(kind="not_found", query="zzz")


def test_health_snapshot_out_uses_existing_contract() -> None:
    core = HealthSnapshot(
        version="1.2.3",
        uptime_seconds=10,
        python="3.13",
        connected=None,
        bot_user="?",
        oc_session_count=2,
        workdir="/work",
        model="deepseek/deepseek-flash",
    )
    assert HealthSnapshotOut.from_core(core).model_dump() == {
        "version": "1.2.3",
        "uptime_seconds": 10,
        "python": "3.13",
        "connected": None,
        "bot_user": "?",
        "oc_session_count": 2,
        "workdir": "/work",
        "model": "deepseek/deepseek-flash",
    }
