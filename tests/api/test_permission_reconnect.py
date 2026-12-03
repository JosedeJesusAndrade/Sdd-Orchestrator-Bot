"""Permission reconnect (task 6.4 / R-PERM-03/04).

``permission.asked`` is emitted over the stream, the client disconnects, then
recovers the still-open request via ``GET /v1/permissions``, replies through
``POST /v1/permissions/{id}/reply`` (``resolve_from_ui``), and sees
``permission.resolved`` on reconnect. The router, presenter and broker are real;
only the engine/session store are fakes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import httpx

from api.app import create_app
from api.keys import mint_conversation_key
from api.sse import EventBroker, EventEnvelope, Subscription
from api.tokens import TokenStore
from services.conversation import ConversationKey
from services.permission_router import PermissionRouter
from services.permissions import PermissionRequest
from services.session_store import SessionInfo
from tests.api.support import auth, fake_core, make_settings

_SESSION = SessionInfo(
    name="chat-1",
    real_id="ses_1",
    title="Demo",
    created="2026-05-19T00:00:00+00:00",
    last_used=None,
    prompt_count=0,
    is_active=True,
)


class FakeSessionStore:
    """Only ``list_sessions`` is used by the permissions router filter."""

    def __init__(self, sessions: list[SessionInfo]) -> None:
        self._sessions = sessions

    async def list_sessions(self, conversation_id: ConversationKey) -> list[SessionInfo]:
        return list(self._sessions)


def _request() -> PermissionRequest:
    return PermissionRequest(
        id="perm-1",
        session_id="ses_1",
        permission="bash",
        patterns=("ls",),
        metadata={"agent": "build", "command": "ls -la"},
        always=(),
        message_id=None,
        call_id=None,
    )


async def _wait_for_event(
    subscription: Subscription, event_type: str, *, attempts: int = 2000
) -> EventEnvelope:
    for _ in range(attempts):
        while not subscription.queue.empty():
            event = subscription.queue.get_nowait()
            if event.type == event_type:
                return event
        await asyncio.sleep(0)
    raise AssertionError(f"event {event_type} was never emitted")


def _build(tmp_path: Path) -> tuple[Any, EventBroker, PermissionRouter, str, ConversationKey]:
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, client_id = store.issue()
    cid = mint_conversation_key(client_id)

    broker = EventBroker()
    permission_router = PermissionRouter(presenters=[], timeout=0)
    core = fake_core(
        permission_router=permission_router,
        session_store=FakeSessionStore([_SESSION]),
    )
    app = create_app(cast(Any, core), settings, broker=broker, token_store=store)
    return app, broker, permission_router, token, cid


async def test_permission_asked_survives_disconnect_and_resolves_on_reconnect(
    tmp_path: Path,
) -> None:
    app, broker, permission_router, token, cid = _build(tmp_path)
    request = _request()

    async with app.router.lifespan_context(app):
        # The prompt path registers session -> conversation (task 6.1/6.2).
        app.state.session_conv_index.register(request.session_id, cid)

        _sink, subscription, _replay = broker.subscribe(str(cid))
        task = asyncio.create_task(permission_router.request_permission(request))
        asked = await _wait_for_event(subscription, "permission.asked")
        assert asked.payload["request_id"] == "perm-1"
        broker.unsubscribe(str(cid), subscription)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            listed = await client.get("/v1/permissions", headers=auth(token))
            assert listed.status_code == 200
            assert [item["id"] for item in listed.json()["requests"]] == ["perm-1"]

            replied = await client.post(
                "/v1/permissions/perm-1/reply",
                json={"reply": "once"},
                headers=auth(token),
            )
            assert replied.status_code == 200
            assert replied.json() == {"accepted": True}

        decision = await task
        assert decision.reply == "once"

        _sink2, subscription2, replay = broker.subscribe(
            str(cid), last_event_id=asked.event_id
        )
        try:
            types = [event.type for event in replay.events]
            assert "permission.resolved" in types
            resolved = next(
                event for event in replay.events if event.type == "permission.resolved"
            )
            assert resolved.payload == {
                "request_id": "perm-1",
                "reply": "once",
                "timed_out": False,
                "via": "ui",
            }
        finally:
            broker.unsubscribe(str(cid), subscription2)


async def test_resolved_request_is_no_longer_listed(tmp_path: Path) -> None:
    app, broker, permission_router, token, cid = _build(tmp_path)
    request = _request()

    async with app.router.lifespan_context(app):
        app.state.session_conv_index.register(request.session_id, cid)
        task = asyncio.create_task(permission_router.request_permission(request))
        # Wait until the request is open and shown.
        _sink, subscription, _replay = broker.subscribe(str(cid))
        await _wait_for_event(subscription, "permission.asked")

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            before = await client.get("/v1/permissions", headers=auth(token))
            assert len(before.json()["requests"]) == 1

            await client.post(
                "/v1/permissions/perm-1/reply",
                json={"reply": "reject"},
                headers=auth(token),
            )
            await task

            after = await client.get("/v1/permissions", headers=auth(token))
            assert after.json() == {"requests": []}
        broker.unsubscribe(str(cid), subscription)
