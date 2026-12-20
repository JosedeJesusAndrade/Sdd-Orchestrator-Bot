"""Flet talks to the real ``/v1`` app through ``HttpGateway`` (T2.4 / R-FLET-02..10).

The REST half drives the REAL FastAPI app over ``httpx.ASGITransport`` (no socket)
around a small fake core, then reads it through :class:`gateway.http.HttpGateway`
exactly like Flet does. The SSE half feeds a finite ``text/event-stream`` body
through ``httpx.MockTransport`` so the frame parser + ``Last-Event-ID`` refresh
are exercised without a live server.

No bot, no Flet, no network.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from api.app import create_app
from api.tokens import TokenStore
from gateway.auth import LocalTokenStore, static_token_provider
from gateway.errors import GatewayAuthError, GatewayNotFoundError
from gateway.http import HttpGateway
from gateway.pairing import PairingClient
from services.agent_sessions import ConversationSummary, Message, MessagePart
from services.conversation import ConversationKey
from services.conversations_service import SidebarSnapshot
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.model_catalog import ModelCatalogSnapshot, ModelGroup, ModelOption
from services.session_store import SessionNotFoundError, SessionStore
from services.settings_service import ChatSettings
from services.status_service import StatusSnapshot
from tests.api.support import fake_core, make_settings

# ── Fake core doubles (shape-compatible with the routers) ──────────────


class _Conversations:
    def __init__(self) -> None:
        self.summaries = [
            ConversationSummary(
                real_id="ses_a",
                title="Alpha",
                created_at=1_700_000_000,
                updated_at=1_700_000_100,
                message_count=1,
                directory="C:/work",
                agent="build",
                is_active=True,
                adopted_name="chat-1",
                name="chat-1",
            )
        ]
        self._messages = [
            Message(
                id="m1",
                role="user",
                text="hola",
                timestamp=1_700_000_000,
                parts=(MessagePart(type="text", text="hola"),),
            )
        ]

    async def list_conversations(self, cid: ConversationKey) -> list[ConversationSummary]:
        return list(self.summaries)

    async def sidebar(self, cid: ConversationKey) -> SidebarSnapshot:
        return SidebarSnapshot(
            sessions=list(self.summaries),
            active_real_id="ses_a",
            workdir="C:/work",
            model="deepseek/deepseek-flash",
            profile_name="Tester",
            state="idle",
            active_name="chat-1",
        )

    async def messages(
        self,
        cid: ConversationKey,
        handle: str,
        limit: int = 50,
        before: int | None = None,
    ) -> list[Message]:
        if handle == "missing":
            raise SessionNotFoundError(handle)
        return list(self._messages)

    async def workdir_peers(self, cid: ConversationKey, session: str) -> list[str]:
        return ["B"] if session == "A" else []


class _Status:
    async def snapshot(self, cid: ConversationKey) -> StatusSnapshot:
        return StatusSnapshot(
            session_name="chat-1",
            session_real_id="ses_a",
            model="deepseek/deepseek-flash",
            branch="main",
            workdir="C:/work",
            provider="opencode",
            session_count=1,
            created=None,
            last_used=None,
            prompt_count=0,
            uptime_seconds=1,
        )


class _Settings:
    async def get(self, cid: ConversationKey) -> ChatSettings:
        return ChatSettings(
            model="deepseek/deepseek-flash", timeout=60, workdir="C:/work", provider="opencode"
        )


class _Catalog:
    async def list(self, cid: ConversationKey) -> ModelCatalogSnapshot:
        option = ModelOption(
            id="deepseek/deepseek-flash", provider="DeepSeek", label="Flash", is_default=True
        )
        return ModelCatalogSnapshot(
            options=(option,),
            groups=(ModelGroup(provider="DeepSeek", label="DeepSeek", options=(option,)),),
            source="http",
            degraded=False,
            fetched_at=datetime(2026, 5, 19, tzinfo=UTC),
        )


class _Workdir:
    def roots(self) -> tuple[Path, ...]:
        return (Path.home(),)

    async def recent(self, cid: ConversationKey) -> tuple[Path, ...]:
        return ()

    async def current(self, cid: ConversationKey) -> Path:
        return Path("C:/work")


class _EffectiveWorkdir:
    async def resolve(self, cid: ConversationKey) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path("C:/work"), source=WorkdirSource.SETTING, mismatch=False
        )


def _build(
    tmp_path: Path,
) -> tuple[httpx.AsyncClient, HttpGateway, TokenStore, str, str, SessionStore]:
    """Build the ASGI app + an ``HttpGateway`` authenticated with a real token."""
    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token, client_id = token_store.issue()
    store = SessionStore(tmp_path / "sessions.json")
    core = fake_core(
        conversations_service=_Conversations(),
        session_store=store,
        status_service=_Status(),
        settings_service=_Settings(),
        model_catalog=_Catalog(),
        workdir_service=_Workdir(),
        effective_workdir=_EffectiveWorkdir(),
    )
    app = create_app(cast(Any, core), settings, token_store=token_store)
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    gateway = HttpGateway(http, static_token_provider(token))
    return http, gateway, token_store, token, client_id, store


# ── REST over ASGI ─────────────────────────────────────────────────────


async def test_sidebar_maps_the_fused_snapshot(tmp_path: Path) -> None:
    http, gateway, *_ = _build(tmp_path)
    snapshot = await gateway.sidebar()
    await http.aclose()

    assert snapshot.model == "deepseek/deepseek-flash"
    assert snapshot.workdir == "C:/work"
    assert snapshot.active_name == "chat-1"
    assert [row.name for row in snapshot.sessions] == ["chat-1"]


async def test_conversations_and_messages(tmp_path: Path) -> None:
    http, gateway, *_ = _build(tmp_path)
    rows = await gateway.conversations(limit=10)
    msgs = await gateway.messages("chat-1", limit=10)
    await http.aclose()

    assert [row.real_id for row in rows] == ["ses_a"]
    assert [m.text for m in msgs] == ["hola"]


async def test_messages_unknown_handle_maps_to_not_found(tmp_path: Path) -> None:
    http, gateway, *_ = _build(tmp_path)
    with pytest.raises(GatewayNotFoundError):
        await gateway.messages("missing")
    await http.aclose()


async def test_workdir_peers(tmp_path: Path) -> None:
    http, gateway, *_ = _build(tmp_path)
    response = await gateway.workdir_peers("A")
    await http.aclose()

    assert response.peers == ["B"]


async def test_status_settings_and_models(tmp_path: Path) -> None:
    http, gateway, *_ = _build(tmp_path)
    status = await gateway.status()
    settings = await gateway.get_settings()
    models = await gateway.models()
    await http.aclose()

    assert status.max_concurrent_turns >= 1
    assert settings.model == "deepseek/deepseek-flash"
    assert [option.id for option in models.options] == ["deepseek/deepseek-flash"]


async def test_identity_migration_copies_history_to_the_api_key(tmp_path: Path) -> None:
    http, gateway, _token_store, _token, client_id, store = _build(tmp_path)
    legacy = ConversationKey("flet:local")
    await store.set_bucket(
        legacy,
        {"active": "chat-1", "model": "m", "sessions": {"chat-1": {"id": "ses_1"}}},
    )

    await gateway.migrate_identity("flet:local")

    target = await store.get_bucket(ConversationKey(f"api:{client_id}"))
    assert target is not None
    assert target["sessions"] == {"chat-1": {"id": "ses_1"}}
    await http.aclose()


async def test_pairing_code_exchange_persists_a_device_token(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    app = create_app(cast(Any, fake_core()), settings, token_store=token_store)
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    store = LocalTokenStore(tmp_path / "flet_client.json")
    pairing = PairingClient(http, store=store)

    issued = await pairing.request_code()
    credentials = await pairing.pair(issued.code)
    await http.aclose()

    assert credentials.token
    persisted = store.load()
    assert persisted is not None and persisted.token == credentials.token


async def test_bad_token_is_auth_error(tmp_path: Path) -> None:
    http, _gateway, *_ = _build(tmp_path)
    bad = HttpGateway(http, static_token_provider("not-a-token"))
    with pytest.raises(GatewayAuthError):
        await bad.sidebar()
    await http.aclose()


# ── SSE over a mock transport ──────────────────────────────────────────


def _envelope(event_type: str, event_id: int, **payload: object) -> str:
    return json.dumps(
        {
            "v": 1,
            "type": event_type,
            "event_id": event_id,
            "conversation": "api:client-1",
            "turn_id": "t-1",
            "session_id": None,
            "session_name": "chat-1",
            "ts": "2026-05-19T00:00:00Z",
            "payload": payload,
        },
        separators=(",", ":"),
    )


async def test_events_parses_frames_and_sends_last_event_id() -> None:
    seen: dict[str, str | None] = {}

    body = (
        f"id: 1\nevent: hello\ndata: {_envelope('hello', 1)}\n\n"
        f"id: 2\nevent: turn.text\ndata: {_envelope('turn.text', 2, text='hola')}\n\n"
        ": hb 2\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen["last_event_id"] = request.headers.get("Last-Event-ID")
        seen["session"] = request.url.params.get("session")
        seen["accept"] = request.headers.get("Accept")
        return httpx.Response(
            200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"}
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    )
    gateway = HttpGateway(http, static_token_provider("tok"))

    events = [event async for event in gateway.events(session="chat-1", last_event_id=5)]
    await http.aclose()

    assert [event.type for event in events] == ["hello", "turn.text", "heartbeat"]
    assert events[1].payload["text"] == "hola"
    assert events[2].event_id == 0
    assert events[2].payload == {"comment": "hb 2"}
    assert seen["last_event_id"] == "5"
    assert seen["session"] == "chat-1"
    assert seen["accept"] == "text/event-stream"


async def test_events_propagates_heartbeat_frames_between_payload_events() -> None:
    body = (
        ": hb 0\n\n"
        ": hb 7\n\n"
        f"id: 8\nevent: turn.text\ndata: {_envelope('turn.text', 8, text='hola')}\n\n"
        ": hb 8\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"}
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    )
    gateway = HttpGateway(http, static_token_provider("tok"))

    events = [event async for event in gateway.events()]
    await http.aclose()

    assert [event.type for event in events] == [
        "heartbeat",
        "heartbeat",
        "turn.text",
        "heartbeat",
    ]
    assert [event.payload for event in events] == [
        {"comment": "hb 0"},
        {"comment": "hb 7"},
        {"text": "hola"},
        {"comment": "hb 8"},
    ]
    assert [event.event_id for event in events] == [0, 0, 8, 0]

async def test_events_stream_turn_delta_then_authoritative_text_and_terminal() -> None:
    body = (
        f"id: 1\nevent: hello\ndata: {_envelope('hello', 1)}\n\n"
        f"id: 2\nevent: turn.delta\ndata: {_envelope('turn.delta', 2, turn_id='t-1', seq=1, delta='Hola ', kind='text')}\n\n"
        f"id: 3\nevent: turn.delta\ndata: {_envelope('turn.delta', 3, turn_id='t-1', seq=2, delta='mundo', kind='text')}\n\n"
        f"id: 4\nevent: turn.text\ndata: {_envelope('turn.text', 4, text='Hola mundo')}\n\n"
        f"id: 5\nevent: turn.completed\ndata: {_envelope('turn.completed', 5, text='done')}\n\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"}
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    )
    gateway = HttpGateway(http, static_token_provider("tok"))

    events = [event async for event in gateway.events(session="chat-1")]
    await http.aclose()

    assert [event.type for event in events] == [
        "hello",
        "turn.delta",
        "turn.delta",
        "turn.text",
        "turn.completed",
    ]
    deltas = [event.payload for event in events if event.type == "turn.delta"]
    assert deltas == [
        {"turn_id": "t-1", "seq": 1, "delta": "Hola ", "kind": "text"},
        {"turn_id": "t-1", "seq": 2, "delta": "mundo", "kind": "text"},
    ]

    # A legacy consumer that ignores turn.delta still completes via turn.text + terminal.
    legacy = [event for event in events if event.type != "turn.delta"]
    assert [event.type for event in legacy] == ["hello", "turn.text", "turn.completed"]
    assert legacy[1].payload["text"] == "Hola mundo"
