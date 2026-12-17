"""Session router tests (task 5.2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from services.conversation import ConversationKey
from services.session_service import (
    DeleteOutcome,
    DiscoveredSession,
    SessionDetails,
    SessionListSnapshot,
)
from services.session_store import SessionInfo
from tests.api.support import auth, build_client, fake_core


def _session(name: str = "chat-1", *, active: bool = True) -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id="ses_a",
        title=name,
        created="2026-05-19T00:00:00+00:00",
        last_used=None,
        prompt_count=2,
        is_active=active,
    )


class FakeSessionService:
    def __init__(self) -> None:
        self.get_info_calls: list[str] = []
        self.adopt_calls: list[tuple[Any, str, str]] = []
        self.create_calls: list[tuple[Any, str]] = []

    async def list_with_discovered(self, cid: ConversationKey) -> SessionListSnapshot:
        return SessionListSnapshot(
            sessions=(_session(),),
            unadopted=(
                DiscoveredSession(id="ses_b", title="Beta", updated="1", adopted_name=None),
            ),
        )

    async def discover(self, cid: ConversationKey) -> list[DiscoveredSession]:
        return [DiscoveredSession(id="ses_b", title="Beta", updated="1", adopted_name="chat-1")]

    async def create(self, cid: ConversationKey, name: str) -> SessionInfo:
        self.create_calls.append((cid, name))
        return _session(name)

    async def get_info(self, cid: ConversationKey, name: str | None = None) -> SessionDetails:
        self.get_info_calls.append(name or "")
        return SessionDetails(
            name=name or "chat-1",
            real_id="ses_a",
            title="Alpha",
            created="2026-05-19T00:00:00+00:00",
            last_used=None,
            prompt_count=2,
            enrichment={"message_count": 2},
        )

    async def switch(self, cid: ConversationKey, name: str) -> SessionInfo:
        return _session(name)

    async def delete(self, cid: ConversationKey, name: str) -> DeleteOutcome:
        return DeleteOutcome(deleted_name=name, opencode_kept=True, opencode_id="ses_a")

    async def adopt(self, cid: ConversationKey, real_id: str, name: str) -> None:
        self.adopt_calls.append((cid, real_id, name))


def _core() -> tuple[Any, FakeSessionService]:
    service = FakeSessionService()
    return fake_core(session_service=service), service


def test_list_sessions(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/sessions", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["sessions"][0]["name"] == "chat-1"
    assert body["unadopted"][0]["id"] == "ses_b"


def test_discover_is_not_shadowed_by_name_route(tmp_path: Path) -> None:
    core, service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/sessions/discover", headers=auth(token))
    assert response.status_code == 200
    assert response.json()[0]["id"] == "ses_b"
    assert service.get_info_calls == []


def test_get_session_details(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/sessions/chat-1", headers=auth(token))
    assert response.status_code == 200
    assert response.json()["enrichment"] == {"message_count": 2}


def test_create_session_requires_name(tmp_path: Path) -> None:
    core, service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        missing = client.post("/v1/sessions", json={}, headers=auth(token))
        created = client.post("/v1/sessions", json={"name": "chat-3"}, headers=auth(token))
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "invalid_request"
    assert created.status_code == 201
    assert service.create_calls[0][1] == "chat-3"


def test_switch_and_delete(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        switched = client.post("/v1/sessions/chat-1/switch", headers=auth(token))
        deleted = client.delete("/v1/sessions/chat-1", headers=auth(token))
    assert switched.status_code == 200
    assert switched.json()["is_active"] is True
    assert deleted.status_code == 200
    assert deleted.json()["opencode_kept"] is True


def test_adopt(tmp_path: Path) -> None:
    core, service = _core()
    client, _store, token, cid = build_client(core, tmp_path)
    with client:
        response = client.post(
            "/v1/sessions/adopt",
            json={"real_id": "ses_b", "name": "beta"},
            headers=auth(token),
        )
    assert response.status_code == 200
    assert response.json()["adopted"] is True
    assert service.adopt_calls[0][1:] == ("ses_b", "beta")
    assert cast(Any, client.app).state.session_conv_index.get("ses_b") == cid


def test_create_and_switch_register_session_conversation_index(tmp_path: Path) -> None:
    core, _service = _core()
    client, _store, token, cid = build_client(core, tmp_path)
    with client:
        created = client.post(
            "/v1/sessions", json={"name": "chat-3"}, headers=auth(token)
        )
        switched = client.post("/v1/sessions/chat-1/switch", headers=auth(token))
    assert created.status_code == 201
    assert switched.status_code == 200
    index = cast(Any, client.app).state.session_conv_index
    assert index.get("ses_a") == cid
    assert index.owns("ses_a", cid)
