"""Permissions router tests (task 5.6 / R-PERM-02/03/05)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from services.conversation import ConversationKey
from services.permissions import PermissionDecision, PermissionRequest
from tests.api.support import auth, build_client, fake_core


def _request(request_id: str, session_id: str) -> PermissionRequest:
    return PermissionRequest(
        id=request_id,
        session_id=session_id,
        permission="bash",
        patterns=("ls",),
        metadata={"agent": "build"},
        always=(),
        message_id=None,
        call_id=None,
    )


class FakePermissionRouter:
    def __init__(self, pending: tuple[PermissionRequest, ...] = (), *, accepted: bool = True) -> None:
        self._pending = pending
        self._accepted = accepted
        self.replies: list[tuple[str, PermissionDecision]] = []

    def pending_requests(self) -> tuple[PermissionRequest, ...]:
        return self._pending

    async def resolve_from_ui(self, request_id: str, decision: PermissionDecision) -> bool:
        self.replies.append((request_id, decision))
        return self._accepted


def _core(permission_router: object | None) -> Any:
    return fake_core(permission_router=permission_router)


def _register_owner(client: Any, session_id: str, cid: ConversationKey) -> None:
    """Seed the single ownership source (SessionConvIndex, O4)."""
    client.app.state.session_conv_index.register(session_id, cid)


def test_list_filters_to_authenticated_conversation(tmp_path: Path) -> None:
    router = FakePermissionRouter(
        pending=(_request("p1", "ses_a"), _request("p2", "ses_other"))
    )
    client, _store, token, cid = build_client(_core(router), tmp_path)
    _register_owner(client, "ses_a", cid)
    with client:
        response = client.get("/v1/permissions", headers=auth(token))
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["requests"]] == ["p1"]


def test_reply_delegates_to_resolve_from_ui(tmp_path: Path) -> None:
    router = FakePermissionRouter(pending=(_request("p1", "ses_a"),), accepted=True)
    client, _store, token, cid = build_client(_core(router), tmp_path)
    _register_owner(client, "ses_a", cid)
    with client:
        response = client.post(
            "/v1/permissions/p1/reply", json={"reply": "always"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json() == {"accepted": True}
    assert router.replies[0][0] == "p1"
    assert router.replies[0][1].reply == "always"


def test_unknown_request_is_not_silently_accepted(tmp_path: Path) -> None:
    router = FakePermissionRouter(accepted=False)
    client, _store, token, _cid = build_client(_core(router), tmp_path)
    with client:
        response = client.post(
            "/v1/permissions/nope/reply", json={"reply": "once"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json() == {"accepted": False}


def test_no_permission_router_degrades_to_empty(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(None), tmp_path)
    with client:
        listed = client.get("/v1/permissions", headers=auth(token))
        replied = client.post(
            "/v1/permissions/p1/reply", json={"reply": "once"}, headers=auth(token)
        )
    assert listed.json() == {"requests": []}
    assert replied.json() == {"accepted": False}
