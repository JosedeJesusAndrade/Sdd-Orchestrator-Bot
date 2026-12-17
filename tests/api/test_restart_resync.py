"""Restart -> ``resync`` + server reconciliation (task 9.2 / R-SSE-04, R-RES-03).

A restart loses the in-memory sink, so a client that reconnects with an old
``Last-Event-ID`` gets ``resync`` (there is no durable event log in v1). After
the resync the client re-fetches history and the server-derived turn state, and
the API answers from the reconciled truth instead of leaving the UI "loading".

The SSE handshake uses a brand-new broker (a restart) while the REST re-fetch
runs through the REAL app/router with fake services, matching the documented
reconnect flow.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import httpx

from api.app import create_app
from api.keys import mint_conversation_key
from api.sse import EventBroker, event_stream
from api.tokens import TokenStore
from services.agent_sessions import Message
from services.conversation import ConversationKey
from services.permissions import PermissionRequest
from services.prompt_service import ReconcileResult
from tests.api.support import auth, fake_core, make_settings

_CID = "api:restarted"


class FakeClock:
    """Deterministic monotonic clock; ``sleep`` advances time instantly."""

    def __init__(self) -> None:
        self.value = 0.0

    def time(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.value += delay


def _data(frame: str) -> dict[str, Any] | None:
    for line in frame.splitlines():
        if line.startswith("data: "):
            return cast(dict[str, Any], json.loads(line[len("data: ") :]))
    return None


class FakeConversations:
    """History source that returns a real (non-empty) message list."""

    async def messages(
        self,
        cid: Any,
        target: str,
        *,
        limit: int = 50,
        before: int | None = None,
    ) -> list[Message]:
        return [
            Message(id="m1", role="user", text="hi", timestamp=0),
            Message(id="m2", role="assistant", text="hello", timestamp=1),
        ]


class FakePromptService:
    """Server-derived state: the orphaned turn is gone and the session is idle."""

    async def reconcile(self, cid: Any, session_name: str) -> ReconcileResult:
        return ReconcileResult(session_id="ses_1", server_status="idle", busy=False)


async def test_restart_empty_buffer_emits_resync_then_state_is_reconciled(
    tmp_path: Path,
) -> None:
    # Before the "restart": a broker that built up events for this conversation.
    old_broker = EventBroker()
    old_sink = old_broker.sink_for(_CID)
    for event_type in ("turn.started", "turn.text", "turn.completed"):
        old_sink.append(event_type, {})
    last_event_id = old_sink.last_event_id
    assert last_event_id >= 3

    # Restart: a brand-new broker whose sink starts empty (in-memory buffer lost).
    new_broker = EventBroker()
    assert new_broker.has_sink(_CID) is False
    sink, subscription, replay = new_broker.subscribe(_CID, last_event_id=last_event_id)
    assert replay.resync_reason == "unknown"

    clock = FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=last_event_id,
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
        replay_result=replay,
    )
    try:
        assert await anext(agen) == "retry: 3000\n\n"
        hello = _data(await anext(agen))
        assert hello is not None
        assert hello["type"] == "hello"

        resync = _data(await anext(agen))
        assert resync is not None
        assert resync["type"] == "resync"
        assert resync["payload"]["reason"] == "unknown"
        assert resync["payload"]["last_event_id"] == last_event_id
    finally:
        await agen.aclose()
        new_broker.unsubscribe(_CID, subscription)

    # After the resync the client re-fetches history + prompts/state from the
    # restarted API, which answers from the reconciled server truth.
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, client_id = store.issue()
    cid = mint_conversation_key(client_id)
    core = fake_core(
        conversations_service=FakeConversations(),
        prompt_service=FakePromptService(),
    )
    app = create_app(
        cast(Any, core), settings, broker=new_broker, token_store=store
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        messages = await client.get(
            "/v1/conversations/ses_1/messages", headers=auth(token)
        )
        assert messages.status_code == 200
        assert [item["id"] for item in messages.json()] == ["m1", "m2"]

        state = await client.get("/v1/prompts/state", headers=auth(token))
        assert state.status_code == 200
        body = state.json()
        assert body == {
            "busy": False,
            "session_id": "ses_1",
            "server_status": "idle",
            "session": "default",
        }

    # The REST path used a different token; the resync conversation is unaffected.
    assert str(cid) != _CID


class FakePermissionRouter:
    def __init__(self, pending: tuple[PermissionRequest, ...]) -> None:
        self._pending = pending

    def pending_requests(self) -> tuple[PermissionRequest, ...]:
        return self._pending


async def test_telegram_chat_restart_resync_reconciles_identity_state_and_permissions(
    tmp_path: Path,
) -> None:
    telegram_cid = "telegram:111"
    old_broker = EventBroker()
    old_sink = old_broker.sink_for(telegram_cid)
    for event_type in ("turn.started", "turn.text", "turn.completed"):
        old_sink.append(event_type, {})
    last_event_id = old_sink.last_event_id

    new_broker = EventBroker()
    sink, subscription, replay = new_broker.subscribe(
        telegram_cid, last_event_id=last_event_id
    )
    try:
        assert replay.resync_reason == "unknown"
        clock = FakeClock()
        agen = event_stream(
            sink,
            subscription,
            last_event_id=last_event_id,
            heartbeat=20.0,
            retry_ms=3000,
            clock=clock.time,
            sleep=clock.sleep,
            replay_result=replay,
        )
        try:
            await anext(agen)
            await anext(agen)
            resync = _data(await anext(agen))
        finally:
            await agen.aclose()
        assert resync is not None
        assert resync["type"] == "resync"
        assert resync["payload"]["reason"] == "unknown"
    finally:
        new_broker.unsubscribe(telegram_cid, subscription)

    pending = PermissionRequest(
        id="per_tg",
        session_id="ses_tg",
        permission="bash",
        patterns=("ls",),
        metadata={"command": "ls"},
        always=(),
        message_id=None,
        call_id=None,
    )
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, _client_id = store.issue(identity=telegram_cid)
    core = fake_core(
        conversations_service=FakeConversations(),
        prompt_service=FakePromptService(),
        permission_router=FakePermissionRouter((pending,)),
    )
    app = create_app(
        cast(Any, core), settings, broker=new_broker, token_store=store
    )
    app.state.session_conv_index.register(
        "ses_tg", ConversationKey(telegram_cid)
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        messages = await client.get(
            "/v1/conversations/ses_1/messages", headers=auth(token)
        )
        assert messages.status_code == 200
        assert [item["id"] for item in messages.json()] == ["m1", "m2"]

        state = await client.get("/v1/prompts/state", headers=auth(token))
        assert state.status_code == 200
        assert state.json()["busy"] is False

        permissions = await client.get("/v1/permissions", headers=auth(token))
        assert permissions.status_code == 200
        assert [item["id"] for item in permissions.json()["requests"]] == ["per_tg"]
