"""HTTP Telegram path over ASGI: submit, SSE render/terminal, permissions, extras.

The real FastAPI app is driven in-process through a streaming ASGI transport that
supports long-lived SSE responses, so the production wiring exercised here is the
same one ``bot.py`` uses (``HttpGateway`` + per-chat pump/renderer/consumer +
``ChatTokenStore``). No sockets, no Telegram network, no engine.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx

import bot
from api.app import create_app
from api.sse import EventBroker
from api.tokens import TokenStore
from frontends.telegram.strings import TELEGRAM_STRINGS
from frontends.telegram.token_store import ChatTokenCredentials, ChatTokenStore
from gateway.http import HttpGateway
from handlers.messages import handle_message
from services.agent_sessions import Message
from services.conversation import ConversationKey
from services.health_service import HealthSnapshot
from services.permissions import PermissionDecision, PermissionRequest
from services.prompt_service import ReconcileResult, SubmissionResult
from services.pull_request_service import PullRequestResult
from services.session_service import SessionDetails, SessionListSnapshot
from services.session_store import SessionInfo
from services.workdir_service import WorkdirService
from tests.api.support import fake_core, make_settings
from tests.handler_fakes import CHAT_ID, FakeMessage, make_context, make_update

_CHAT_111 = CHAT_ID
_CHAT_222 = CHAT_ID + 1
_CID_111 = f"telegram:{_CHAT_111}"
_CID_222 = f"telegram:{_CHAT_222}"


# ── Streaming ASGI transport (supports infinite SSE streams) ───────────


class _BodyStream(httpx.AsyncByteStream):
    def __init__(self, iterator: AsyncIterator[bytes]) -> None:
        self._iterator = iterator

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._iterator:
            yield chunk

    async def aclose(self) -> None:
        close = getattr(self._iterator, "aclose", None)
        if callable(close):
            await close()


class _StreamingASGITransport(httpx.AsyncBaseTransport):
    """Minimal ASGI transport that streams ``http.response.body`` chunks."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "headers": [(key.lower(), value) for key, value in request.headers.raw],
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query,
            "server": (request.url.host, request.url.port),
            "client": ("127.0.0.1", 12345),
            "root_path": "",
        }
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        disconnect = asyncio.Event()
        request_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            await queue.put(message)

        app_task = asyncio.create_task(self._app(scope, receive, send))
        start_message: dict[str, Any] | None = None
        try:
            while start_message is None:
                message = await queue.get()
                if message["type"] == "http.response.start":
                    start_message = message
                elif message["type"] == "http.response.body" and not message.get(
                    "more_body", False
                ):
                    break
        except BaseException:
            disconnect.set()
            app_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await app_task
            raise
        if start_message is None:
            disconnect.set()
            app_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await app_task
            raise RuntimeError("ASGI app ended without a response start")
        status = int(start_message["status"])
        headers = httpx.Headers(
            [
                (key.decode("latin-1"), value.decode("latin-1"))
                for key, value in start_message.get("headers", [])
            ]
        )

        async def body_iterator() -> AsyncIterator[bytes]:
            try:
                while True:
                    message = await queue.get()
                    if message["type"] != "http.response.body":
                        continue
                    chunk: bytes = message.get("body", b"")
                    if chunk:
                        yield chunk
                    if not message.get("more_body", False):
                        break
            finally:
                disconnect.set()
                if not app_task.done():
                    app_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await app_task

        return httpx.Response(
            status, headers=headers, stream=_BodyStream(body_iterator())
        )


# ── Fake core services ─────────────────────────────────────────────────


class _FakeStore:
    def __init__(self) -> None:
        self.reset_calls: list[object] = []
        self.active = SimpleNamespace(name="chat-1")

    async def reset_session(self, cid: object) -> None:
        self.reset_calls.append(cid)

    async def get_active_session(self, cid: object) -> Any:
        del cid
        return self.active


class _FakeSessionService:
    async def resolve_or_active(self, cid: object, requested: str | None) -> SessionInfo:
        del cid
        name = requested or "chat-1"
        return SessionInfo(
            name=name,
            real_id="ses_a",
            title=name,
            created="2026-05-19T00:00:00+00:00",
            last_used=None,
            prompt_count=0,
            is_active=True,
        )

    async def list_with_discovered(self, cid: object) -> SessionListSnapshot:
        del cid
        session = await self.resolve_or_active(None, None)
        return SessionListSnapshot(sessions=(session,), unadopted=())

    async def get_info(self, cid: object, name: str | None = None) -> SessionDetails:
        del cid
        return SessionDetails(
            name=name or "chat-1",
            real_id="ses_a",
            title=name or "chat-1",
            created="2026-05-19T00:00:00+00:00",
            last_used=None,
            prompt_count=0,
            enrichment={},
        )


class _FakeConversations:
    def __init__(self, messages: list[Any] | None = None) -> None:
        self._messages = list(messages or [])

    async def messages(
        self,
        cid: object,
        handle: str,
        limit: int = 50,
        before: int | None = None,
    ) -> list[Any]:
        del cid, handle, limit, before
        return list(self._messages)


class _FakePromptService:
    parallel_enabled = True
    max_concurrent_turns = 3

    def __init__(self, *, emit: bool = True) -> None:
        self.emit = emit
        self.busy = False
        self.calls: list[dict[str, Any]] = []

    def active_turns(self, cid: object) -> int:
        del cid
        return 0

    async def reconcile(self, cid: object, session_name: str) -> ReconcileResult:
        del cid, session_name
        return ReconcileResult(
            session_id="ses_a",
            server_status="busy" if self.busy else "idle",
            busy=self.busy,
        )

    async def submit(
        self,
        cid: ConversationKey,
        session_name: str,
        text: str,
        view: Any,
        *,
        gate: object = None,
        handler: str = "submit",
        background: bool = False,
        turn_id: str | None = None,
    ) -> SubmissionResult:
        del gate, handler, background, turn_id
        self.calls.append(
            {
                "cid": cid,
                "session": session_name,
                "text": text,
                "view": view,
            }
        )
        if self.emit:
            handle = await view.start_progress()
            await view.send("respuesta")
            await handle.finish(view.strings.completed)
        return SubmissionResult(
            accepted=True, session_id="ses_a", turn_id=view.turn_id
        )

    def cancel(self, cid: object, session_name: str) -> bool:
        del cid, session_name
        return False

    async def abort_session(self, cid: object, session_name: str) -> bool:
        del cid, session_name
        return False


class _FakePermissionRouter:
    def __init__(self, pending: tuple[PermissionRequest, ...] = ()) -> None:
        self._pending = list(pending)
        self.resolve_calls: list[tuple[str, PermissionDecision]] = []

    def pending_requests(self) -> tuple[PermissionRequest, ...]:
        return tuple(self._pending)

    async def resolve_from_ui(
        self, request_id: str, decision: PermissionDecision
    ) -> bool:
        self.resolve_calls.append((request_id, decision))
        return any(request.id == request_id for request in self._pending)

    def add_presenter(self, presenter: object) -> None:
        del presenter


class _FakeTranscription:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, bytes]] = []

    async def transcribe(self, file_path: str, key: Any = None) -> str | None:
        path = Path(file_path)
        self.calls.append((path.suffix, key, path.read_bytes()))
        return "hola mundo"


class _FakePullRequests:
    def __init__(self) -> None:
        self.create_calls: list[tuple[Any, str, str | None]] = []

    def new_branch_name(self, title: str) -> str:
        return f"feature/{title.lower()}-1234"

    async def create(
        self,
        cid: ConversationKey,
        title: str,
        *,
        branch_name: str | None = None,
    ) -> PullRequestResult:
        self.create_calls.append((cid, title, branch_name))
        return PullRequestResult(
            branch=branch_name or "feature/test",
            title=title,
            url="https://github.com/acme/repo/pull/1",
            output="created",
        )


class _FakeHealth:
    async def snapshot(
        self, cid: object, *, connectivity_probe: object = None
    ) -> HealthSnapshot:
        del cid, connectivity_probe
        return HealthSnapshot(
            version="1.2.3",
            uptime_seconds=7,
            python="3.13",
            connected=None,
            bot_user="?",
            oc_session_count=2,
            workdir="C:/work",
            model="deepseek/deepseek-flash",
        )


class _SettingsStore:
    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = dict(values or {})

    async def get_chat_setting(self, cid: object, key: str, default: Any = None) -> Any:
        del cid
        return self.values.get(key, default)

    async def set_chat_setting(self, cid: object, key: str, value: Any) -> None:
        del cid
        self.values[key] = value


# ── Test-side Telegram doubles ─────────────────────────────────────────


class _RecordingSender:
    def __init__(self) -> None:
        self.plain: list[tuple[int, str]] = []
        self.formatted: list[tuple[int, str]] = []
        self.edits: list[tuple[int, int, str]] = []
        self._next_id = 1

    async def send_plain(self, chat_id: int, text: str) -> Any:
        self.plain.append((chat_id, text))
        message_id = self._next_id
        self._next_id += 1
        return SimpleNamespace(message_id=message_id)

    async def send_formatted(self, chat_id: int, text: str) -> list[Any]:
        self.formatted.append((chat_id, text))
        message_id = self._next_id
        self._next_id += 1
        return [SimpleNamespace(message_id=message_id)]

    async def edit_message(self, chat_id: int, message_id: int, text: str) -> Any:
        self.edits.append((chat_id, message_id, text))
        return SimpleNamespace(message_id=message_id)


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []

    async def get_me(self) -> dict[str, Any]:
        return {"username": "bot"}

    async def send_message(
        self, chat_id: int, text: str, reply_markup: Any = None
    ) -> Any:
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        )
        return SimpleNamespace(message_id=len(self.sent))

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: Any = None,
    ) -> Any:
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return SimpleNamespace(message_id=message_id)


class _FakePort:
    async def get_me(self) -> dict[str, Any]:
        return {"username": "bot"}


def _permission_request(request_id: str) -> PermissionRequest:
    return PermissionRequest(
        id=request_id,
        session_id="ses_a",
        permission="bash",
        patterns=("ls",),
        metadata={"command": "ls -la"},
        always=(),
        message_id=None,
        call_id=None,
    )


def _build(
    tmp_path: Path,
    *,
    prompt_service: _FakePromptService | None = None,
    permission_router: _FakePermissionRouter | None = None,
    include_prompt_services: bool = True,
    extra_core: dict[str, Any] | None = None,
) -> tuple[Any, EventBroker, dict[int, str], TokenStore, str]:
    settings = replace(make_settings(tmp_path), sse_heartbeat=0.05)
    token_store = TokenStore(settings.tokens_path)
    token_111, client_111 = token_store.issue(identity=_CID_111)
    token_222, client_222 = token_store.issue(identity=_CID_222)
    broker = EventBroker()
    services: dict[str, Any] = {
        "session_store": _FakeStore(),
        "prompt_service": prompt_service or _FakePromptService(),
        "permission_router": permission_router or _FakePermissionRouter(),
        "transcription_service": _FakeTranscription(),
        "pull_request_service": _FakePullRequests(),
        "health_service": _FakeHealth(),
    }
    if include_prompt_services:
        services["session_service"] = _FakeSessionService()
        services["conversations_service"] = _FakeConversations()
    if extra_core:
        services.update(extra_core)
    core = fake_core(**services)
    app = create_app(
        cast(Any, core),
        settings,
        broker=broker,
        token_store=token_store,
    )
    tokens = {
        _CHAT_111: token_111,
        _CHAT_222: token_222,
    }
    credentials = {
        _CHAT_111: ChatTokenCredentials(token_111, client_111, _CID_111),
        _CHAT_222: ChatTokenCredentials(token_222, client_222, _CID_222),
    }
    chat_store = ChatTokenStore(tmp_path / "telegram_tokens.json")
    chat_store.save(credentials)
    return app, broker, tokens, token_store, str(chat_store.path)


async def _wait_for(predicate: Any, *, attempts: int = 300) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was never met")


async def _wait_subscribed(broker: EventBroker, conversation: str) -> None:
    def subscribed() -> bool:
        sink = broker.peek(conversation)
        return sink is not None and sink.subscriber_count >= 1

    await _wait_for(subscribed)


async def _stop_pump(pipeline: Any, task: asyncio.Task[None]) -> None:
    pipeline.pump.stop()
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_handle_message_submits_over_http_and_sse_renders_the_turn(
    tmp_path: Path,
) -> None:
    prompts = _FakePromptService()
    app, broker, _tokens, _store, tokens_path = _build(
        tmp_path, prompt_service=prompts
    )
    chat_store = ChatTokenStore(tokens_path)
    async with httpx.AsyncClient(
        transport=_StreamingASGITransport(app), base_url="http://test"
    ) as client:
        sender = _RecordingSender()
        fake_bot = _FakeBot()
        container, pipelines = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=fake_bot)),
            message_sender=cast(Any, sender),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: None,
            allowed_chat_ids=[_CHAT_111, _CHAT_222],
            start_time=0.0,
        )
        pipeline = pipelines[_CHAT_111]
        pump_task = asyncio.create_task(pipeline.pump.run())
        try:
            await _wait_subscribed(broker, _CID_111)
            await handle_message(
                make_update(FakeMessage("hola")), make_context(container)
            )
            await _wait_for(
                lambda: len(sender.formatted) == 1
                and any(
                    text == TELEGRAM_STRINGS.completed for _chat, _mid, text in sender.edits
                )
            )
        finally:
            await _stop_pump(pipeline, pump_task)

    assert len(prompts.calls) == 1
    call = prompts.calls[0]
    assert str(call["cid"]) == _CID_111
    assert call["session"] == "chat-1"
    assert call["text"] == "hola"
    view = call["view"]
    assert view.source_label == "\U0001f4f1 Telegram"
    assert view.strings.cancelled == TELEGRAM_STRINGS.cancelled
    assert sender.plain == [(_CHAT_111, TELEGRAM_STRINGS.processing)]
    assert sender.formatted == [(_CHAT_111, "respuesta")]
    assert sender.edits[-1][0] == _CHAT_111
    assert sender.edits[-1][2] == TELEGRAM_STRINGS.completed


async def test_bot_restart_with_inflight_turn_reconciles_without_second_submit(
    tmp_path: Path,
) -> None:
    prompts = _FakePromptService(emit=False)
    app, broker, _tokens, _store, tokens_path = _build(
        tmp_path, prompt_service=prompts
    )
    chat_store = ChatTokenStore(tokens_path)
    async with httpx.AsyncClient(
        transport=_StreamingASGITransport(app), base_url="http://test"
    ) as client:
        sender_one = _RecordingSender()
        container_one, pipelines_one = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=_FakeBot())),
            message_sender=cast(Any, sender_one),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: None,
            allowed_chat_ids=[_CHAT_111],
            start_time=0.0,
        )
        pipeline_one = pipelines_one[_CHAT_111]
        pump_one = asyncio.create_task(pipeline_one.pump.run())
        sink = broker.sink_for(_CID_111)
        try:
            await _wait_subscribed(broker, _CID_111)
            await handle_message(
                make_update(FakeMessage("hola")), make_context(container_one)
            )
            prompts.busy = True
            sink.append(
                "turn.started",
                {},
                turn_id="t_inflight",
                session_id="ses_a",
                session_name="chat-1",
            )
            await _wait_for(
                lambda: sender_one.plain == [(_CHAT_111, TELEGRAM_STRINGS.processing)]
            )
        finally:
            await _stop_pump(pipeline_one, pump_one)
        assert len(prompts.calls) == 1

        sender_two = _RecordingSender()
        _container_two, pipelines_two = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=_FakeBot())),
            message_sender=cast(Any, sender_two),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: None,
            allowed_chat_ids=[_CHAT_111],
            start_time=0.0,
        )
        pipeline_two = pipelines_two[_CHAT_111]
        pump_two = asyncio.create_task(pipeline_two.pump.run())
        try:
            await _wait_subscribed(broker, _CID_111)
            await _wait_for(
                lambda: sender_two.plain == [(_CHAT_111, TELEGRAM_STRINGS.processing)]
            )
            sink.append(
                "turn.text",
                {"text": "respuesta"},
                turn_id="t_inflight",
                session_id="ses_a",
                session_name="chat-1",
            )
            sink.append(
                "turn.completed",
                {"text": TELEGRAM_STRINGS.completed},
                turn_id="t_inflight",
                session_id="ses_a",
                session_name="chat-1",
            )
            await _wait_for(
                lambda: sender_two.formatted == [(_CHAT_111, "respuesta")]
                and any(
                    text == TELEGRAM_STRINGS.completed
                    for _chat, _message_id, text in sender_two.edits
                )
            )
        finally:
            await _stop_pump(pipeline_two, pump_two)

    assert len(prompts.calls) == 1
    assert [call["text"] for call in prompts.calls] == ["hola"]


async def test_bot_restart_after_terminal_recovers_result_without_resend(
    tmp_path: Path,
) -> None:
    prompts = _FakePromptService(emit=False)
    conversations = _FakeConversations(
        [Message(id="m1", role="assistant", text="respuesta final", timestamp=0)]
    )
    app, broker, _tokens, _store, tokens_path = _build(
        tmp_path,
        prompt_service=prompts,
        extra_core={"conversations_service": conversations},
    )
    chat_store = ChatTokenStore(tokens_path)
    async with httpx.AsyncClient(
        transport=_StreamingASGITransport(app), base_url="http://test"
    ) as client:
        container_one, pipelines_one = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=_FakeBot())),
            message_sender=cast(Any, _RecordingSender()),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: None,
            allowed_chat_ids=[_CHAT_111],
            start_time=0.0,
        )
        pipeline_one = pipelines_one[_CHAT_111]
        pump_one = asyncio.create_task(pipeline_one.pump.run())
        sink = broker.sink_for(_CID_111)
        try:
            await _wait_subscribed(broker, _CID_111)
            await handle_message(
                make_update(FakeMessage("hola")), make_context(container_one)
            )
        finally:
            await _stop_pump(pipeline_one, pump_one)
        sink.append(
            "turn.started",
            {},
            turn_id="t_done",
            session_id="ses_a",
            session_name="chat-1",
        )
        sink.append(
            "turn.text",
            {"text": "respuesta"},
            turn_id="t_done",
            session_id="ses_a",
            session_name="chat-1",
        )
        sink.append(
            "turn.completed",
            {"text": TELEGRAM_STRINGS.completed},
            turn_id="t_done",
            session_id="ses_a",
            session_name="chat-1",
        )
        assert len(prompts.calls) == 1

        sender_two = _RecordingSender()
        _container_two, pipelines_two = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=_FakeBot())),
            message_sender=cast(Any, sender_two),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: None,
            allowed_chat_ids=[_CHAT_111],
            start_time=0.0,
        )
        pipeline_two = pipelines_two[_CHAT_111]
        pump_two = asyncio.create_task(pipeline_two.pump.run())
        try:
            await _wait_subscribed(broker, _CID_111)
            await _wait_for(
                lambda: sender_two.formatted == [(_CHAT_111, "respuesta final")]
            )
        finally:
            await _stop_pump(pipeline_two, pump_two)

    assert len(prompts.calls) == 1
    assert sender_two.plain == []


async def test_permissions_reach_only_the_owner_chat_and_resolve_via_http(
    tmp_path: Path,
) -> None:
    permission_router = _FakePermissionRouter((_permission_request("per_pending"),))
    prompts = _FakePromptService(emit=False)
    app, broker, _tokens, _store, tokens_path = _build(
        tmp_path,
        prompt_service=prompts,
        permission_router=permission_router,
    )
    chat_store = ChatTokenStore(tokens_path)
    app.state.session_conv_index.register(
        "ses_a", ConversationKey(_CID_111)
    )
    async with httpx.AsyncClient(
        transport=_StreamingASGITransport(app), base_url="http://test"
    ) as client:
        sender = _RecordingSender()
        fake_bot = _FakeBot()
        container, pipelines = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=fake_bot)),
            message_sender=cast(Any, sender),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: None,
            allowed_chat_ids=[_CHAT_111, _CHAT_222],
            start_time=0.0,
        )
        pump_111 = asyncio.create_task(pipelines[_CHAT_111].pump.run())
        pump_222 = asyncio.create_task(pipelines[_CHAT_222].pump.run())
        try:
            await _wait_subscribed(broker, _CID_111)
            await _wait_subscribed(broker, _CID_222)

            # Startup reconciliation recovers the pending permission for chat 111 only.
            await _wait_for(lambda: any(item["chat_id"] == _CHAT_111 for item in fake_bot.sent))
            assert all(item["chat_id"] == _CHAT_111 for item in fake_bot.sent)
            first = fake_bot.sent[0]
            assert first["chat_id"] == _CHAT_111
            assert "perm:per_pending:once" in (
                first["reply_markup"].inline_keyboard[0][0].callback_data
            )

            # A live SSE permission.asked also goes only to chat 111.
            sink = broker.sink_for(_CID_111)
            sink.append(
                "permission.asked",
                {
                    "request_id": "per_sse",
                    "permission": "bash",
                    "patterns": ["pwd"],
                    "metadata_summary": "pwd",
                },
                session_id="ses_a",
                session_name="chat-1",
            )
            await _wait_for(lambda: len(fake_bot.sent) == 2)
            assert [item["chat_id"] for item in fake_bot.sent] == [_CHAT_111, _CHAT_111]
            assert "perm:per_sse:once" in (
                fake_bot.sent[1]["reply_markup"].inline_keyboard[0][0].callback_data
            )

            gateway = container.gateway_for(_CHAT_111)
            assert isinstance(gateway, HttpGateway)
            response = await gateway.reply_permission("per_pending", "once")
            assert response.accepted is True
            assert permission_router.resolve_calls[0][0] == "per_pending"
            assert permission_router.resolve_calls[0][1].reply == "once"

            sink.append(
                "permission.resolved",
                {
                    "request_id": "per_pending",
                    "reply": "once",
                    "timed_out": False,
                    "via": "ui",
                },
                session_id="ses_a",
                session_name="chat-1",
            )
            await _wait_for(lambda: len(fake_bot.edits) == 1)
            edit = fake_bot.edits[0]
            assert edit["chat_id"] == _CHAT_111
            assert "Permitido" in edit["text"]
            assert not edit["reply_markup"].inline_keyboard
            assert all(item["chat_id"] != _CHAT_222 for item in fake_bot.sent)
            assert all(item["chat_id"] != _CHAT_222 for item in fake_bot.edits)
        finally:
            await _stop_pump(pipelines[_CHAT_111], pump_111)
            await _stop_pump(pipelines[_CHAT_222], pump_222)


async def test_http_extras_and_local_update_use_the_chat_identity(
    tmp_path: Path,
) -> None:
    projects = tmp_path / "projects"
    projects.mkdir()
    alpha = projects / "Alpha"
    alpha.mkdir()
    (alpha / ".git").mkdir()
    settings_store = _SettingsStore()
    workdir_service = WorkdirService(settings_store, root=projects)
    transcription = _FakeTranscription()
    pull_requests = _FakePullRequests()
    health = _FakeHealth()
    app, _broker, _tokens, _store, tokens_path = _build(
        tmp_path,
        include_prompt_services=False,
        extra_core={
            "transcription_service": transcription,
            "pull_request_service": pull_requests,
            "health_service": health,
            "workdir_service": workdir_service,
            "effective_workdir": SimpleNamespace(),
        },
    )
    chat_store = ChatTokenStore(tokens_path)
    restart_calls: list[bool] = []
    async with httpx.AsyncClient(
        transport=_StreamingASGITransport(app), base_url="http://test"
    ) as client:
        container, _pipelines = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=_FakeBot())),
            message_sender=cast(Any, _RecordingSender()),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: restart_calls.append(True),
            allowed_chat_ids=[_CHAT_111],
            start_time=0.0,
        )
        gateway = cast(HttpGateway, container.gateway_for(_CHAT_111))

        text = await gateway.transcribe(b"audio-bytes", "nota.ogg")
        assert text == "hola mundo"
        assert transcription.calls[0][1] == ConversationKey(_CID_111)
        assert transcription.calls[0][2] == b"audio-bytes"

        branch = await gateway.new_branch_name("Titulo")
        outcome = await gateway.create_pull_request("Titulo", branch)
        assert outcome.created is True
        assert pull_requests.create_calls[0][0] == ConversationKey(_CID_111)

        assert await gateway.reset_active_session() == "chat-1"
        assert app.state.core.session_store.reset_calls == [ConversationKey(_CID_111)]

        listing = await gateway.wdir_list()
        assert listing.root == str(projects)
        switched = await gateway.wdir_switch("alpha")
        assert switched.found is True

        snapshot = await gateway.health_probe()
        assert snapshot.model == "deepseek/deepseek-flash"
        assert snapshot.connected is True
        assert snapshot.bot_user == "bot"

        await gateway.trigger_update()
        assert restart_calls == [True]
        assert json.loads((tmp_path / "telegram_tokens.json").read_text(encoding="utf-8"))

async def test_turn_delta_streams_over_http_and_final_reconciles(
    tmp_path: Path,
) -> None:
    prompts = _FakePromptService(emit=False)
    app, broker, _tokens, _store, tokens_path = _build(
        tmp_path, prompt_service=prompts
    )
    chat_store = ChatTokenStore(tokens_path)
    async with httpx.AsyncClient(
        transport=_StreamingASGITransport(app), base_url="http://test"
    ) as client:
        sender = _RecordingSender()
        _container, pipelines = bot.build_bot_runtime(
            client=client,
            app=cast(Any, SimpleNamespace(bot=_FakeBot())),
            message_sender=cast(Any, sender),
            bot_port=cast(Any, _FakePort()),
            token_store=chat_store,
            request_restart=lambda: None,
            allowed_chat_ids=[_CHAT_111],
            start_time=0.0,
        )
        pipeline = pipelines[_CHAT_111]
        pump_task = asyncio.create_task(pipeline.pump.run())
        sink = broker.sink_for(_CID_111)
        try:
            await _wait_subscribed(broker, _CID_111)
            sink.append(
                "turn.started",
                {},
                turn_id="t_stream",
                session_id="ses_a",
                session_name="chat-1",
            )
            await _wait_for(
                lambda: sender.plain == [(_CHAT_111, TELEGRAM_STRINGS.processing)]
            )
            sink.emit_delta(
                {
                    "turn_id": "t_stream",
                    "seq": 1,
                    "delta": "Hola ",
                    "kind": "text",
                },
                turn_id="t_stream",
                session_id="ses_a",
                session_name="chat-1",
            )
            await _wait_for(lambda: len(sender.edits) >= 1)
            sink.append(
                "turn.text",
                {"text": "Hola mundo"},
                turn_id="t_stream",
                session_id="ses_a",
                session_name="chat-1",
            )
            sink.append(
                "turn.completed",
                {"text": TELEGRAM_STRINGS.completed},
                turn_id="t_stream",
                session_id="ses_a",
                session_name="chat-1",
            )
            await _wait_for(
                lambda: sender.formatted == [(_CHAT_111, "Hola mundo")]
                and any(
                    text == TELEGRAM_STRINGS.completed
                    for _chat, _mid, text in sender.edits
                )
            )
        finally:
            await _stop_pump(pipeline, pump_task)

    assert sender.edits[0] == (_CHAT_111, 1, "Hola ")
    assert sender.formatted == [(_CHAT_111, "Hola mundo")]
