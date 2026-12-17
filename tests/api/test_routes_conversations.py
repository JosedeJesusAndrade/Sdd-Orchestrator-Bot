"""Conversations/sidebar router tests (task 5.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from services.agent_sessions import ConversationSummary, Message, MessagePart
from services.conversation import ConversationKey
from services.conversations_service import ConversationHistoryError, SidebarSnapshot
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.session_store import SessionInfo
from tests.api.support import auth, build_client, fake_core


def _summary(real_id: str = "ses_a", title: str = "Alpha") -> ConversationSummary:
    return ConversationSummary(
        real_id=real_id,
        title=title,
        created_at=1_700_000_000,
        updated_at=1_700_000_100,
        message_count=3,
        directory="C:/work",
        agent="build",
        is_active=True,
        adopted_name="chat-1",
    )


def _session(name: str = "chat-1", real_id: str | None = "ses_a") -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="2026-05-19T00:00:00+00:00",
        last_used=None,
        prompt_count=0,
        is_active=True,
    )


class FakeConversations:
    def __init__(
        self,
        summaries: list[ConversationSummary] | None = None,
        messages: list[Message] | None = None,
        *,
        messages_error: Exception | None = None,
    ) -> None:
        self.summaries = list(summaries or [])
        self._messages = list(messages or [])
        self._messages_error = messages_error
        self.messages_calls: list[dict[str, Any]] = []
        self.open_calls: list[tuple[Any, str, str]] = []

    async def list_conversations(self, cid: ConversationKey) -> list[ConversationSummary]:
        return list(self.summaries)

    async def sidebar(self, cid: ConversationKey) -> SidebarSnapshot:
        return SidebarSnapshot(
            sessions=list(self.summaries),
            active_real_id="ses_a",
            workdir=str(Path("C:/work")),
            model="deepseek/deepseek-flash",
            profile_name="Tester",
            state="running",
            active_name="chat-1",
        )

    async def messages(
        self,
        cid: ConversationKey,
        target: str,
        limit: int = 50,
        before: int | None = None,
    ) -> list[Message]:
        self.messages_calls.append(
            {"cid": cid, "target": target, "limit": limit, "before": before}
        )
        if target == "unknown":
            from services.session_store import SessionNotFoundError

            raise SessionNotFoundError(target)
        if self._messages_error is not None:
            raise self._messages_error
        return list(self._messages)

    async def resolve_target(self, cid: ConversationKey, target: str) -> SessionInfo:
        if target in {"chat-1"}:
            return _session("chat-1", "ses_a")
        if target in {"chat-2"}:
            return _session("chat-2", None)
        from services.session_store import SessionNotFoundError

        raise SessionNotFoundError(target)

    async def open(self, cid: ConversationKey, real_id: str, title: str) -> str:
        self.open_calls.append((cid, real_id, title))
        return "chat-9"


class FakeSessionService:
    def __init__(
        self, rename_result: SessionInfo | None = None, *, new_chat_real_id: str | None = None
    ) -> None:
        self._rename_result = rename_result
        self._new_chat_real_id = new_chat_real_id
        self.rename_calls: list[tuple[Any, str, str]] = []

    async def new_chat(self, cid: ConversationKey) -> SessionInfo:
        return _session("chat-2", real_id=self._new_chat_real_id)

    async def rename(
        self, cid: ConversationKey, real_id: str, title: str
    ) -> SessionInfo | None:
        self.rename_calls.append((cid, real_id, title))
        return self._rename_result


class FakeSessionStore:
    def __init__(self, active: SessionInfo | None = None) -> None:
        self._active = active

    async def get_active_session(self, cid: ConversationKey) -> SessionInfo | None:
        return self._active

    async def get_model(self, cid: ConversationKey) -> str:
        return "deepseek/deepseek-flash"


class FakeWorkdir:
    async def resolve(self, cid: ConversationKey) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path("C:/work"), source=WorkdirSource.SETTING, mismatch=False
        )


class FakePromptService:
    def __init__(self, running: bool = False) -> None:
        self._running = running

    def is_running(self, cid: ConversationKey, session_name: str) -> bool:
        return self._running

    def any_running(self, cid: ConversationKey) -> bool:
        return self._running


def _core(conversations: FakeConversations | None = None, **overrides: object) -> Any:
    services: dict[str, object] = {
        "conversations_service": conversations or FakeConversations([_summary()]),
        "session_service": FakeSessionService(),
        "session_store": FakeSessionStore(_session()),
        "effective_workdir": FakeWorkdir(),
        "prompt_service": FakePromptService(running=True),
    }
    services.update(overrides)
    return fake_core(**services)


def test_sidebar_returns_fused_snapshot(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get("/v1/sidebar", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["active_real_id"] == "ses_a"
    assert body["active_name"] == "chat-1"
    assert body["workdir"] == str(Path("C:/work"))
    assert body["model"] == "deepseek/deepseek-flash"
    assert body["state"] == "running"
    assert body["sessions"][0]["real_id"] == "ses_a"
    assert body["profile_name"]


def test_conversations_honor_limit(tmp_path: Path) -> None:
    conversations = FakeConversations([_summary("ses_a"), _summary("ses_b"), _summary("ses_c")])
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.get("/v1/conversations?limit=2", headers=auth(token))
    assert response.status_code == 200
    assert [item["real_id"] for item in response.json()] == ["ses_a", "ses_b"]


def test_messages_delegate_and_serialize_iso_timestamp(tmp_path: Path) -> None:
    message = Message(
        id="m1",
        role="user",
        text="hi",
        timestamp=1_700_000_000,
        parts=(MessagePart(type="text", text="hi"),),
    )
    conversations = FakeConversations(messages=[message])
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.get(
            "/v1/conversations/ses_a/messages?limit=5&before=99", headers=auth(token)
        )
    assert response.status_code == 200
    body = response.json()
    assert body[0]["text"] == "hi"
    assert body[0]["timestamp"].endswith("Z")
    call = conversations.messages_calls[0]
    assert call["target"] == "ses_a"
    assert call["limit"] == 5
    assert call["before"] == 99


def test_messages_history_failure_is_503_never_empty(tmp_path: Path) -> None:
    conversations = FakeConversations(
        messages_error=ConversationHistoryError("db down")
    )
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.get("/v1/conversations/ses_a/messages", headers=auth(token))
    assert response.status_code == 503
    assert response.json()["error"]["kind"] == "history_unavailable"
    assert response.json()["error"]["code"] == "history_unavailable"


def test_messages_unexpected_error_is_500_not_503(tmp_path: Path) -> None:
    """O9: only history outages become 503; unexpected errors map to 500."""
    conversations = FakeConversations(messages_error=RuntimeError("boom"))
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with TestClient(client.app, raise_server_exceptions=False) as tolerant:
        response = tolerant.get(
            "/v1/conversations/ses_a/messages", headers=auth(token)
        )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"


def test_new_conversation_returns_201(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.post("/v1/conversations/new", headers=auth(token))
    assert response.status_code == 201
    assert response.json()["name"] == "chat-2"


def test_open_adopts_with_supplied_title(tmp_path: Path) -> None:
    conversations = FakeConversations([_summary()])
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.post(
            "/v1/conversations/ses_a/open",
            json={"title": "Hello"},
            headers=auth(token),
        )
    assert response.status_code == 200
    assert response.json() == {"name": "chat-9"}
    assert conversations.open_calls[0][1:] == ("ses_a", "Hello")


def test_open_without_body_uses_real_id_as_title(tmp_path: Path) -> None:
    conversations = FakeConversations([_summary()])
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.post("/v1/conversations/ses_a/open", headers=auth(token))
    assert response.status_code == 200
    assert conversations.open_calls[0][1:] == ("ses_a", "ses_a")


def test_rename_unbound_returns_null(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.patch(
            "/v1/conversations/ses_a", json={"title": "New"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json() is None

def test_messages_by_handle_delegates_with_target(tmp_path: Path) -> None:
    conversations = FakeConversations()
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.get("/v1/conversations/chat-1/messages", headers=auth(token))
    assert response.status_code == 200
    assert conversations.messages_calls[0]["target"] == "chat-1"


def test_messages_unknown_handle_is_404(tmp_path: Path) -> None:
    conversations = FakeConversations()
    client, _store, token, _cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.get("/v1/conversations/unknown/messages", headers=auth(token))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_open_by_handle_activates(tmp_path: Path) -> None:
    conversations = FakeConversations([_summary()])
    client, _store, token, cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.post("/v1/conversations/chat-1/open", headers=auth(token))
    assert response.status_code == 200
    assert response.json() == {"name": "chat-9"}
    assert conversations.open_calls[0][1:] == ("chat-1", "chat-1")
    assert cast(Any, client.app).state.session_conv_index.get("ses_a") == cid


def test_open_by_real_id_registers_index(tmp_path: Path) -> None:
    conversations = FakeConversations([_summary()])
    client, _store, token, cid = build_client(_core(conversations), tmp_path)
    with client:
        response = client.post("/v1/conversations/ses_a/open", headers=auth(token))
    assert response.status_code == 200
    assert cast(Any, client.app).state.session_conv_index.get("ses_a") == cid


def test_new_conversation_registers_returned_real_id(tmp_path: Path) -> None:
    service = FakeSessionService(new_chat_real_id="ses_new")
    client, _store, token, cid = build_client(_core(session_service=service), tmp_path)
    with client:
        response = client.post("/v1/conversations/new", headers=auth(token))
    assert response.status_code == 201
    assert cast(Any, client.app).state.session_conv_index.get("ses_new") == cid
