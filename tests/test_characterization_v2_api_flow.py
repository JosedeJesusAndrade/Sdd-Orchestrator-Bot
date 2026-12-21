"""Characterization: /v1 API flow over a fake v2 transport.

Exercises the real ``create_app`` + ``PromptService`` + ``OpenCodeServerBackend``
+ ``OpenCodeServerClient`` (httpx.MockTransport) over v2 wire shapes: prompt
streaming visible text only, permission list/reply decision to the engine,
cancel -> interrupt, stale orphan reconciliation via the active map, new
session creation/early persistence and history reload.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import httpx

from api.app import create_app
from api.keys import mint_conversation_key
from api.sse import EventBroker
from api.tokens import TokenStore
from services.agent_sessions import Message, MessagePart
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.opencode_server.client import OpenCodeServerClient
from services.opencode_server_backend import OpenCodeServerBackend
from services.permission_router import PermissionRouter
from services.prompt_service import PromptService
from services.session_store import SessionInfo
from tests.api.support import auth, fake_core, make_settings
from tests.characterization_fixtures import (
    V2_MESSAGE_PAYLOAD,
    V2_PERMISSION_REQUEST,
    V2_SESSION_ID,
    v2_execution,
    v2_execution_failed,
    v2_idle,
    v2_permission_asked,
    v2_reasoning_delta,
    v2_text_delta,
    v2_text_ended,
    v2_text_started,
    v2_tool_event,
)

SID = V2_SESSION_ID


class _SSEStream(httpx.AsyncByteStream):
    def __init__(self, script: list[Any]) -> None:
        self._script = script

    async def __aiter__(self) -> Any:
        for item in self._script:
            if isinstance(item, asyncio.Event):
                await item.wait()
            elif isinstance(item, Exception):
                raise item
            else:
                yield _sse_frame(item).encode("utf-8")
        # Keep the live stream open until the backend cancels it.
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        return None


def _sse_frame(event: dict[str, Any]) -> str:
    raw = {key: value for key, value in event.items() if key != "session_id"}
    raw.setdefault("created", 1_700_000_000_000)
    return f"data: {json.dumps(raw)}\n\n"


class FakeV2Server:
    """Minimal v2 HTTP/SSE engine driven by httpx.MockTransport."""

    def __init__(
        self,
        *,
        sse_events: list[Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
        active: set[str] | None = None,
        create_session_id: str = "ses_new",
    ) -> None:
        self.sse_events = list(sse_events or [])
        self.messages = list(messages or [])
        self.active = set(active or set())
        self.create_session_id = create_session_id
        self.current_model: dict[str, Any] = {
            "providerID": "deepseek",
            "id": "deepseek-flash",
        }
        self.current_agent = "sdd-orchestrator"
        self.requests: list[dict[str, Any]] = []
        self.created: list[dict[str, Any]] = []
        self.prompted: list[dict[str, Any]] = []
        self.configure: list[dict[str, Any]] = []
        self.replies: list[dict[str, Any]] = []
        self.interrupts: list[dict[str, Any]] = []
        self.permission_lists: list[str] = []
        self.pending_permissions: list[dict[str, Any]] = []
        self.reply_received = asyncio.Event()
        self.prompt_received = asyncio.Event()
        self.sse_connected = asyncio.Event()

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        path = request.url.path
        params = dict(request.url.params)
        body: Any = None
        if request.content:
            try:
                body = json.loads(request.content)
            except ValueError:
                body = None
        self.requests.append({"method": method, "path": path, "params": params, "body": body})

        if method == "GET" and path == "/api/event":
            self.sse_connected.set()
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=_SSEStream(self.sse_events),
            )
        if method == "POST" and path == "/api/session":
            if isinstance(body, dict):
                self.created.append(body)
            return httpx.Response(200, json={"data": {"id": self.create_session_id}})
        if method == "GET" and path == "/api/session/active":
            return httpx.Response(
                200,
                json={"data": {sid: {"type": "running"} for sid in sorted(self.active)}},
            )
        if method == "GET" and path.endswith("/permission") and "/api/session/" in path:
            sid = path.split("/")[3]
            self.permission_lists.append(sid)
            pending = [
                item for item in self.pending_permissions if item.get("sessionID") in (sid, None)
            ]
            return httpx.Response(200, json={"data": pending})
        if method == "POST" and "/permission/" in path and path.endswith("/reply"):
            parts = path.split("/")
            sid, request_id = parts[3], parts[5]
            self.replies.append(
                {"session_id": sid, "request_id": request_id, "body": body, "path": path}
            )
            self.pending_permissions = [
                item for item in self.pending_permissions if item.get("id") != request_id
            ]
            self.reply_received.set()
            return httpx.Response(204)
        if method == "POST" and path.endswith("/interrupt"):
            sid = path.split("/")[3]
            self.interrupts.append({"session_id": sid, "params": params})
            self.active.discard(sid)
            return httpx.Response(200, json={"interrupted": True})
        if method == "POST" and path.endswith("/prompt"):
            sid = path.split("/")[3]
            if isinstance(body, dict):
                self.prompted.append({"session_id": sid, "body": body})
            self.prompt_received.set()
            return httpx.Response(200, json={"data": {"id": "inbox_1"}})
        if method == "POST" and path.endswith("/model"):
            sid = path.split("/")[3]
            self.configure.append({"kind": "model", "session_id": sid, "body": body})
            if isinstance(body, dict) and isinstance(body.get("model"), dict):
                self.current_model = body["model"]
            return httpx.Response(204)
        if method == "POST" and path.endswith("/agent"):
            sid = path.split("/")[3]
            self.configure.append({"kind": "agent", "session_id": sid, "body": body})
            if isinstance(body, dict) and isinstance(body.get("agent"), str):
                self.current_agent = body["agent"]
            return httpx.Response(204)
        if method == "GET" and path.startswith("/api/session/") and path.count("/") == 3:
            sid = path.split("/")[3]
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": sid,
                        "title": "Demo",
                        "model": self.current_model,
                        "agent": self.current_agent,
                    }
                },
            )
        if method == "GET" and path.endswith("/message"):
            sid = path.split("/")[3]
            return httpx.Response(
                200,
                json={
                    "data": self.messages,
                    "cursor": {"previous": None, "next": None},
                    "session": sid,
                },
            )
        return httpx.Response(404, json={"_tag": "NotFound", "message": "not found"})


class FakeStore:
    def __init__(
        self,
        *,
        session_name: str = "chat-1",
        real_id: str | None = SID,
        model: str = "deepseek/deepseek-flash",
    ) -> None:
        self.session_name = session_name
        self.real_id = real_id
        self.model = model
        self.persisted: list[tuple[str, str, str]] = []

    def _session(self) -> SessionInfo:
        return SessionInfo(
            name=self.session_name,
            real_id=self.real_id,
            title="Demo",
            created="2026-05-19T00:00:00+00:00",
            last_used=None,
            prompt_count=0,
            is_active=True,
        )

    async def get_model(self, conversation_id: Any) -> str:
        return self.model

    async def get_active_session(self, conversation_id: Any) -> SessionInfo:
        return self._session()

    async def get_session(self, conversation_id: Any, name: str) -> SessionInfo | None:
        return self._session() if name == self.session_name else None

    async def get_chat_setting(self, conversation_id: Any, key: str, default: Any = None) -> Any:
        return default

    async def increment_prompt_count(self, conversation_id: Any) -> int:
        return 0

    async def increment_prompt_count_for(self, conversation_id: Any, name: str) -> int:
        return 0

    async def update_session_id(self, conversation_id: Any, real_id: str) -> None:
        self.real_id = real_id

    async def update_session_id_for(self, conversation_id: Any, name: str, real_id: str) -> bool:
        if name != self.session_name:
            return False
        self.persisted.append((str(conversation_id), name, real_id))
        self.real_id = real_id
        return True


class _Workdir:
    def __init__(self, path: Path) -> None:
        self._path = path

    async def resolve_for(self, conversation_id: Any, session_name: str) -> WorkdirResolution:
        return WorkdirResolution(
            path=self._path,
            source=WorkdirSource.ACTIVE_SESSION,
            mismatch=False,
        )


class _Factory:
    def __init__(self, client: OpenCodeServerClient, router: PermissionRouter) -> None:
        self._client = client
        self._router = router

    def create(self, provider: str | None = None, **kwargs: Any) -> OpenCodeServerBackend:
        del provider, kwargs
        return OpenCodeServerBackend(
            self._client,
            permission_handler=self._router.request_permission,
            progress_interval=0.0,
            timeout=10.0,
            first_event_timeout=5.0,
        )


class _Harness:
    def __init__(
        self,
        tmp_path: Path,
        *,
        server: FakeV2Server,
        session_real_id: str | None = SID,
        model: str = "deepseek/deepseek-flash",
    ) -> None:
        self.server = server
        self.settings = replace(make_settings(tmp_path), stream_delta_flush_ms=0)
        self.token_store = TokenStore(self.settings.tokens_path)
        self.token, client_id = self.token_store.issue()
        self.cid = mint_conversation_key(client_id)
        self.store = FakeStore(real_id=session_real_id, model=model)
        self.router = PermissionRouter(presenters=[], timeout=0)
        self.client = OpenCodeServerClient(
            "http://127.0.0.1:4096",
            "secret",
            tmp_path / "work",
            transport=httpx.MockTransport(server.handler),
        )
        self.service = PromptService(
            session_store=self.store,
            provider_factory=cast(Any, _Factory(self.client, self.router)),
            effective_workdir=_Workdir(tmp_path / "work"),  # type: ignore[arg-type]
            server_client=self.client,
            stale_abort_attempts=2,
            stale_abort_backoff_s=0.0,
        )
        self.broker = EventBroker()
        core = fake_core(
            prompt_service=self.service,
            permission_router=self.router,
            session_store=self.store,
        )
        self.app = create_app(
            cast(Any, core),
            self.settings,
            broker=self.broker,
            token_store=self.token_store,
        )

    async def aclose(self) -> None:
        await self.client.close()

    def drain(self, subscription: Any) -> list[Any]:
        events = []
        while not subscription.queue.empty():
            events.append(subscription.queue.get_nowait())
        return events


async def _wait_until(predicate: Any, *, timeout: float = 2.0) -> None:
    async def waiter() -> None:
        while not predicate():
            await asyncio.sleep(0)

    await asyncio.wait_for(waiter(), timeout=timeout)


async def _wait_terminal(sink: Any, *, timeout: float = 2.0) -> Any:
    async def waiter() -> Any:
        while sink.terminal is None:
            await asyncio.sleep(0)
        return sink.terminal

    return await asyncio.wait_for(waiter(), timeout=timeout)


async def test_v2_api_submit_streams_visible_text_only_and_history_reloads(
    tmp_path: Path,
) -> None:
    server = FakeV2Server(
        sse_events=[
            v2_reasoning_delta("RAZONAMIENTO-PRIVADO", session_id=SID),
            v2_tool_event("session.tool.called", session_id=SID),
            v2_text_started(session_id=SID),
            v2_text_delta("Hola", session_id=SID),
            v2_text_delta(" mundo", session_id=SID),
            v2_text_ended("Hola mundo", session_id=SID),
            v2_execution("session.execution.succeeded", session_id=SID),
        ],
        messages=cast(list[dict[str, Any]], V2_MESSAGE_PAYLOAD["data"]),
    )
    harness = _Harness(tmp_path, server=server)
    try:
        async with harness.app.router.lifespan_context(harness.app):
            sink = harness.broker.sink_for(str(harness.cid))
            subscription = sink.subscribe()
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/v1/prompts",
                    json={"text": "hola"},
                    headers=auth(harness.token),
                )
                assert response.status_code == 202
                assert response.json()["session_id"] == SID

                terminal = await _wait_terminal(sink)
                assert terminal.type == "turn.completed"

                events = harness.drain(subscription)
                types = [event.type for event in events]
                assert "turn.delta" in types
                assert "turn.text" in types
                assert not any(
                    "RAZONAMIENTO-PRIVADO" in json.dumps(event.payload)
                    or "ruido interno" in json.dumps(event.payload)
                    for event in events
                )
                delta_text = "".join(
                    str(event.payload.get("delta", ""))
                    for event in events
                    if event.type == "turn.delta"
                )
                assert delta_text == "Hola mundo"
                final_events = [event for event in events if event.type == "turn.text"]
                assert final_events[-1].payload["text"] == "Hola mundo"

                messages = await harness.service.load_server_history(
                    harness.cid, "chat-1", limit=10
                )
                assert messages == [
                    Message(
                        id="msg_u1",
                        role="user",
                        text="Pregunta",
                        timestamp=1_700_000_001_000,
                        parts=(MessagePart(type="text", text="Pregunta"),),
                    ),
                    Message(
                        id="msg_a1",
                        role="assistant",
                        text="Uno\n\nDos",
                        timestamp=1_700_000_002_000,
                        parts=(
                            MessagePart(type="text", text="Uno"),
                            MessagePart(type="text", text="Dos"),
                        ),
                    ),
                    Message(
                        id="msg_u2",
                        role="user",
                        text="Seguimiento",
                        timestamp=1_700_000_005_000,
                        parts=(MessagePart(type="text", text="Seguimiento"),),
                    ),
                    Message(
                        id="msg_a3",
                        role="assistant",
                        text="Final",
                        timestamp=0,
                        parts=(MessagePart(type="text", text="Final"),),
                    ),
                ]

        paths = [request["path"] for request in server.requests]
        assert paths.index("/api/event") < paths.index(f"/api/session/{SID}")
        assert paths.index(f"/api/session/{SID}") < paths.index(f"/api/session/{SID}/prompt")
        assert server.configure == []  # model/agent already match: no redundant switch
        assert server.prompted == [{"session_id": SID, "body": {"text": "hola"}}]
        message_requests = [
            request for request in server.requests if request["path"].endswith("/message")
        ]
        assert message_requests
        assert message_requests[-1]["params"]["limit"] == "10"
        assert message_requests[-1]["params"]["order"] == "asc"
    finally:
        await harness.aclose()


async def test_v2_api_permission_event_lists_and_reply_reaches_engine(tmp_path: Path) -> None:
    server = FakeV2Server()
    server.pending_permissions = [dict(V2_PERMISSION_REQUEST)]
    server.sse_events = [
        v2_text_delta("Procesando ", session_id=SID),
        v2_permission_asked("per_1", session_id=SID, message="¿Permitir?"),
        server.reply_received,
        v2_text_delta("listo", session_id=SID),
        v2_text_ended("Procesando listo", session_id=SID),
        v2_execution("session.execution.succeeded", session_id=SID),
    ]
    harness = _Harness(tmp_path, server=server)
    try:
        async with harness.app.router.lifespan_context(harness.app):
            sink = harness.broker.sink_for(str(harness.cid))
            subscription = sink.subscribe()
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/v1/prompts",
                    json={"text": "permiso"},
                    headers=auth(harness.token),
                )
                assert response.status_code == 202

                await _wait_until(lambda: len(harness.router.pending_requests()) == 1)
                pending = harness.router.pending_requests()[0]
                assert pending.id == "per_1"
                assert pending.permission == "bash"
                assert pending.message == "¿Permitir?"

                listed = await client.get("/v1/permissions", headers=auth(harness.token))
                assert listed.status_code == 200
                requests = listed.json()["requests"]
                assert [item["id"] for item in requests] == ["per_1"]

                replied = await client.post(
                    "/v1/permissions/per_1/reply",
                    json={"reply": "always"},
                    headers=auth(harness.token),
                )
                assert replied.status_code == 200
                assert replied.json() == {"accepted": True}

                terminal = await _wait_terminal(sink)
                assert terminal.type == "turn.completed"

                events = harness.drain(subscription)
                types = [event.type for event in events]
                assert "permission.asked" in types
                assert "permission.resolved" in types
                final_events = [event for event in events if event.type == "turn.text"]
                assert final_events[-1].payload["text"] == "Procesando listo"

        assert server.replies == [
            {
                "session_id": SID,
                "request_id": "per_1",
                "body": {"decision": "always"},
                "path": f"/api/session/{SID}/permission/per_1/reply",
            }
        ]
    finally:
        await harness.aclose()


async def test_v2_api_cancel_interrupts_with_resume_false(tmp_path: Path) -> None:
    hang = asyncio.Event()
    server = FakeV2Server(
        sse_events=[
            v2_text_delta("parcial", session_id=SID),
            hang,
        ]
    )
    harness = _Harness(tmp_path, server=server)
    try:
        async with harness.app.router.lifespan_context(harness.app):
            sink = harness.broker.sink_for(str(harness.cid))
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/v1/prompts",
                    json={"text": "cancelame"},
                    headers=auth(harness.token),
                )
                assert response.status_code == 202
                await asyncio.wait_for(server.prompt_received.wait(), timeout=2.0)

                cancelled = await client.post(
                    "/v1/prompts/cancel",
                    json={"session": "chat-1"},
                    headers=auth(harness.token),
                )
                assert cancelled.status_code == 200
                assert cancelled.json()["cancelled"] is True

                terminal = await _wait_terminal(sink)
                assert terminal.type == "turn.cancelled"

        assert server.interrupts
        assert all(item["params"].get("resume") == "false" for item in server.interrupts)
        assert all(item["session_id"] == SID for item in server.interrupts)
    finally:
        await harness.aclose()


async def test_v2_api_reconcile_stale_orphan_uses_active_map_and_interrupt(
    tmp_path: Path,
) -> None:
    server = FakeV2Server(active={SID})
    harness = _Harness(tmp_path, server=server)
    try:
        async with harness.app.router.lifespan_context(harness.app):
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/v1/prompts/reconcile",
                    json={"session": "chat-1"},
                    headers=auth(harness.token),
                )
                assert response.status_code == 200
                body = response.json()
                assert body["aborted_stale"] is True
                assert body["busy"] is False
                assert body["session_id"] == SID

        active_requests = [
            request for request in server.requests if request["path"] == "/api/session/active"
        ]
        assert len(active_requests) >= 2
        assert server.interrupts
        assert all(item["params"].get("resume") == "false" for item in server.interrupts)
        assert all(item["session_id"] == SID for item in server.interrupts)
    finally:
        await harness.aclose()


async def test_v2_api_busy_409_envelope_unchanged_and_single_prompt_sent(
    tmp_path: Path,
) -> None:
    hang = asyncio.Event()
    server = FakeV2Server(sse_events=[v2_text_delta("trabajando", session_id=SID), hang])
    harness = _Harness(tmp_path, server=server)
    try:
        async with harness.app.router.lifespan_context(harness.app):
            sink = harness.broker.sink_for(str(harness.cid))
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                first = await client.post(
                    "/v1/prompts",
                    json={"text": "primero"},
                    headers=auth(harness.token),
                )
                assert first.status_code == 202
                await asyncio.wait_for(server.prompt_received.wait(), timeout=2.0)
                server.active.add(SID)

                second = await client.post(
                    "/v1/prompts",
                    json={"text": "segundo"},
                    headers=auth(harness.token),
                )
                assert second.status_code == 409
                error = second.json()["error"]
                assert error["code"] == "busy"
                assert error["reason"] == "session_busy"

                await client.post(
                    "/v1/prompts/cancel",
                    json={"session": "chat-1"},
                    headers=auth(harness.token),
                )
                terminal = await _wait_terminal(sink)
                assert terminal.type == "turn.cancelled"

        assert len(server.prompted) == 1
    finally:
        await harness.aclose()


async def test_v2_api_new_session_created_title_location_and_id_persisted(
    tmp_path: Path,
) -> None:
    new_sid = "ses_newapi000000000001"
    server = FakeV2Server(
        create_session_id=new_sid,
        sse_events=[
            v2_text_delta("nueva", session_id=new_sid),
            v2_idle(session_id=new_sid),
        ],
    )
    harness = _Harness(tmp_path, server=server, session_real_id=None, model="openai/gpt-5")
    try:
        async with harness.app.router.lifespan_context(harness.app):
            sink = harness.broker.sink_for(str(harness.cid))
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                prompt = "P" * 80
                response = await client.post(
                    "/v1/prompts",
                    json={"text": prompt},
                    headers=auth(harness.token),
                )
                assert response.status_code == 202
                # New sessions are created inside the background turn; the id
                # is persisted early through the sink (not known at 202 time).
                assert response.json()["session_id"] is None
                terminal = await _wait_terminal(sink)
                assert terminal.type == "turn.completed"

        assert server.created
        created = server.created[0]
        assert created["title"] == "P" * 60
        assert created["location"]["directory"].endswith("/work")
        assert created["model"] == {"providerID": "openai", "id": "gpt-5"}
        assert created["agent"] == "sdd-orchestrator"
        assert server.prompted == [{"session_id": new_sid, "body": {"text": prompt}}]
        assert harness.store.persisted
        assert harness.store.persisted[-1][2] == new_sid
        assert harness.store.real_id == new_sid
    finally:
        await harness.aclose()


async def test_v2_api_execution_failed_surfaces_error_envelope(tmp_path: Path) -> None:
    server = FakeV2Server(
        sse_events=[
            v2_reasoning_delta("privado", session_id=SID),
            v2_execution_failed("quota exceeded", session_id=SID),
        ]
    )
    harness = _Harness(tmp_path, server=server)
    try:
        async with harness.app.router.lifespan_context(harness.app):
            sink = harness.broker.sink_for(str(harness.cid))
            transport = httpx.ASGITransport(app=harness.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post(
                    "/v1/prompts",
                    json={"text": "falla"},
                    headers=auth(harness.token),
                )
                assert response.status_code == 202
                terminal = await _wait_terminal(sink)
                assert terminal.type == "turn.error"
                assert "quota exceeded" in json.dumps(terminal.payload)
                assert "privado" not in json.dumps(terminal.payload)
    finally:
        await harness.aclose()
