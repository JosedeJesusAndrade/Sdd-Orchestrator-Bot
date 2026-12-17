"""Permission ownership on listing AND reply (O3/O4, R-AUTH-05).

Per-device isolation must hold identically for ``GET /v1/permissions`` and
``POST /v1/permissions/{id}/reply``: a device that does not own the session must
never resolve (or even see) another device's pending request.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.keys import mint_conversation_key
from api.tokens import TokenStore
from services.conversation import make_conversation_key
from services.permissions import PermissionDecision, PermissionRequest
from services.prompt_service import SubmissionResult
from services.session_service import SessionService
from services.session_store import SessionStore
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


class _PresentingPermissionRouter:
    """Permission router double that captures the presenter registered at startup."""

    def __init__(self) -> None:
        self.presenter: Any = None

    def add_presenter(self, presenter: Any) -> None:
        self.presenter = presenter

    def pending_requests(self) -> tuple[PermissionRequest, ...]:
        return ()

    async def resolve_from_ui(
        self, request_id: str, decision: PermissionDecision
    ) -> bool:
        return False


class _RacingPrompts:
    """Emits a permission INSIDE submit to exercise the real race."""

    parallel_enabled = True
    max_concurrent_turns = 3

    def __init__(self, router: _PresentingPermissionRouter) -> None:
        self._router = router
        self.calls = 0

    async def submit(
        self,
        cid: Any,
        session_name: str,
        text: str,
        view: Any,
        *,
        gate: Any = None,
        handler: str = "submit",
        background: bool = False,
    ) -> SubmissionResult:
        self.calls += 1
        assert self._router.presenter is not None
        await self._router.presenter.show(_request("p_tg", "ses_tg"))
        return SubmissionResult(
            accepted=True, turn_id="turn_race", session_id="ses_tg"
        )


def test_telegram_prompt_indexes_session_before_submit_routes_permission(
    tmp_path: Path,
) -> None:
    settings = replace(
        ApiSettings.from_config(), tokens_path=str(tmp_path / "tokens.db")
    )
    token_store = TokenStore(settings.tokens_path)
    token, _client_id = token_store.issue(identity="telegram:12345")
    cid = make_conversation_key("telegram", "12345")
    session_store = SessionStore(tmp_path / "sessions.json")
    payload = {
        str(cid): {
            "active": "chat-1",
            "sessions": {
                "chat-1": {
                    "id": "ses_tg",
                    "title": "chat-1",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 0,
                }
            },
        }
    }
    (tmp_path / "sessions.json").write_text(json.dumps(payload), encoding="utf-8")
    router = _PresentingPermissionRouter()
    prompts = _RacingPrompts(router)
    core = fake_core(
        prompt_service=prompts,
        session_store=session_store,
        session_service=SessionService(session_store),
        permission_router=router,
    )
    app = create_app(cast(Any, core), settings, token_store=token_store)

    with TestClient(app) as client:
        response = client.post(
            "/v1/prompts", json={"text": "hola"}, headers=auth(token)
        )
        sink = cast(Any, app).state.broker.peek(str(cid))
        events = (
            []
            if sink is None
            else [(event.type, event.payload) for event in sink.replay(0).events]
        )

    assert response.status_code == 202
    assert prompts.calls == 1
    assert events
    assert events[0][0] == "permission.asked"
    assert events[0][1]["request_id"] == "p_tg"
    assert cast(Any, app).state.session_conv_index.owns("ses_tg", cid)
