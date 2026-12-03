"""Permission ownership on listing AND reply (O3/O4, R-AUTH-05).

Per-device isolation must hold identically for ``GET /v1/permissions`` and
``POST /v1/permissions/{id}/reply``: a device that does not own the session must
never resolve (or even see) another device's pending request.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.keys import mint_conversation_key
from api.tokens import TokenStore
from services.permissions import PermissionDecision, PermissionRequest
from tests.api.support import auth, fake_core


class FakePermissionRouter:
    def __init__(self, pending: tuple[PermissionRequest, ...]) -> None:
        self._pending = pending
        self.replies: list[tuple[str, PermissionDecision]] = []

    def pending_requests(self) -> tuple[PermissionRequest, ...]:
        return self._pending

    async def resolve_from_ui(self, request_id: str, decision: PermissionDecision) -> bool:
        self.replies.append((request_id, decision))
        return True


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


def _two_device_client(
    tmp_path: Path, router: FakePermissionRouter
) -> tuple[TestClient, str, Any, str, Any]:
    """Build one app with two paired devices (distinct cids)."""
    settings = replace(
        ApiSettings.from_config(), tokens_path=str(tmp_path / "tokens.db")
    )
    store = TokenStore(settings.tokens_path)
    token_a, client_a = store.issue()
    token_b, client_b = store.issue()
    app = create_app(
        cast(Any, fake_core(permission_router=router)), settings, token_store=store
    )
    return (
        TestClient(app),
        token_a,
        mint_conversation_key(client_a),
        token_b,
        mint_conversation_key(client_b),
    )


def test_reply_from_a_different_device_is_rejected(tmp_path: Path) -> None:
    router = FakePermissionRouter((_request("p1", "ses_a"),))
    client, token_a, cid_a, token_b, _cid_b = _two_device_client(tmp_path, router)
    cast(Any, client.app).state.session_conv_index.register("ses_a", cid_a)

    with client:
        foreign = client.post(
            "/v1/permissions/p1/reply", json={"reply": "once"}, headers=auth(token_b)
        )

    assert foreign.status_code == 200
    assert foreign.json() == {"accepted": False}
    assert router.replies == []


def test_reply_from_the_owning_device_is_accepted(tmp_path: Path) -> None:
    router = FakePermissionRouter((_request("p1", "ses_a"),))
    client, token_a, cid_a, _token_b, _cid_b = _two_device_client(tmp_path, router)
    cast(Any, client.app).state.session_conv_index.register("ses_a", cid_a)

    with client:
        own = client.post(
            "/v1/permissions/p1/reply", json={"reply": "once"}, headers=auth(token_a)
        )

    assert own.json() == {"accepted": True}
    assert router.replies[0][0] == "p1"


def test_listing_uses_the_same_ownership_source(tmp_path: Path) -> None:
    router = FakePermissionRouter((_request("p1", "ses_a"),))
    client, token_a, cid_a, token_b, _cid_b = _two_device_client(tmp_path, router)
    cast(Any, client.app).state.session_conv_index.register("ses_a", cid_a)

    with client:
        own = client.get("/v1/permissions", headers=auth(token_a))
        foreign = client.get("/v1/permissions", headers=auth(token_b))

    assert [item["id"] for item in own.json()["requests"]] == ["p1"]
    assert foreign.json() == {"requests": []}
