"""Disconnect survival (task 6.3 / R-TURN-08, R-RES-05).

A turn started through ``PromptService.submit(background=True)`` keeps running
after its SSE subscriber disconnects; reconnecting recovers the result via the
sink replay. Uses a fake engine/store plus the REAL broker/sink, so the proof is
that delivery is decoupled from the connection, not mocked away.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any, cast

from api.chat_view import ApiChatView
from api.sse import EventBroker, event_stream
from services.ai_backend import AIBackendResult
from services.conversation import ConversationKey, make_conversation_key
from services.prompt_service import PromptService
from services.session_store import SessionInfo

_CID = make_conversation_key("api", "dev1")
_SESSION = SessionInfo(
    name="chat-1",
    real_id="ses_demo",
    title="Demo",
    created="2026-05-19T00:00:00+00:00",
    last_used=None,
    prompt_count=0,
    is_active=True,
)


async def _wait_until(predicate: Callable[[], bool], *, attempts: int = 2000) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was never met")


class _FakeClock:
    """Deterministic monotonic clock; ``sleep`` advances time instantly."""

    def __init__(self) -> None:
        self.value = 0.0

    def time(self) -> float:
        return self.value

    async def sleep(self, delay: float) -> None:
        self.value += delay


def _event(frame: str) -> dict[str, Any] | None:
    for line in frame.splitlines():
        if line.startswith("data: "):
            return cast(dict[str, Any], json.loads(line[len("data: ") :]))
    return None


class FakeStore:
    """Minimal ``SessionStorePort`` for the prompt service."""

    def __init__(self, session: SessionInfo) -> None:
        self._session = session

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return "model-x"

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo:
        return self._session

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        return self._session if name == self._session.name else None

    async def get_chat_setting(
        self, conversation_id: ConversationKey, key: str, default: Any = None
    ) -> Any:
        return default

    async def increment_prompt_count(self, conversation_id: ConversationKey) -> int:
        return 0

    async def increment_prompt_count_for(
        self, conversation_id: ConversationKey, name: str
    ) -> int:
        return 0

    async def update_session_id(self, conversation_id: ConversationKey, real_id: str) -> None:
        return None

    async def update_session_id_for(
        self, conversation_id: ConversationKey, name: str, real_id: str
    ) -> bool:
        return True


class FakeBackend:
    """A live-progress engine that blocks mid-turn until the test releases it."""

    supports_live_progress = True

    def __init__(self, gate: asyncio.Event) -> None:
        self._gate = gate
        self.started = asyncio.Event()
        self.cancelled = False

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> AIBackendResult:
        if on_progress is not None:
            await on_progress("step 1")
        self.started.set()
        await self._gate.wait()
        if on_progress is not None:
            await on_progress("step 2")
        return AIBackendResult(stdout="final answer", session_id="ses_demo")

    def cancel(self) -> None:
        self.cancelled = True


class FakeFactory:
    """``ProviderFactoryPort`` returning one prepared backend."""

    def __init__(self, backend: FakeBackend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs: Any) -> FakeBackend:
        return self._backend


def _service(backend: FakeBackend) -> PromptService:
    return PromptService(
        session_store=FakeStore(_SESSION),
        provider_factory=FakeFactory(backend),
    )


async def test_turn_survives_subscriber_disconnect_and_replays_result() -> None:
    broker = EventBroker()
    sink = broker.sink_for(str(_CID))
    gate = asyncio.Event()
    backend = FakeBackend(gate)
    service = _service(backend)

    view = ApiChatView(_CID, "t-1", sink)
    result = await service.submit(_CID, "chat-1", "hello", view, background=True)
    assert result.accepted is True
    view.session_id = result.session_id

    _sink, subscription, _replay = broker.subscribe(str(_CID))
    await _wait_until(lambda: backend.started.is_set())
    started = next(event for event in sink.replay(0).events if event.type == "turn.started")

    # The SSE client goes away mid-turn: no abort, no cancellation.
    broker.unsubscribe(str(_CID), subscription)
    assert backend.cancelled is False

    gate.set()
    await _wait_until(lambda: not service.is_local_running(_CID, "chat-1"))

    # The turn ran to completion with no subscriber attached.
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.completed"

    # Reconnecting after the started event recovers the result via replay.
    _sink2, subscription2, replay = broker.subscribe(
        str(_CID), last_event_id=started.event_id
    )
    try:
        types = [event.type for event in replay.events]
        assert "turn.text" in types
        assert types[-1] == "turn.completed"
    finally:
        broker.unsubscribe(str(_CID), subscription2)


async def test_disconnect_does_not_end_the_turn_early() -> None:
    broker = EventBroker()
    sink = broker.sink_for(str(_CID))
    gate = asyncio.Event()
    backend = FakeBackend(gate)
    service = _service(backend)

    view = ApiChatView(_CID, "t-1", sink)
    result = await service.submit(_CID, "chat-1", "hello", view, background=True)
    assert result.accepted is True
    view.session_id = result.session_id

    _sink, subscription, _replay = broker.subscribe(str(_CID))
    await _wait_until(lambda: backend.started.is_set())
    broker.unsubscribe(str(_CID), subscription)

    # Still busy, no terminal yet: the turn did not stop when the subscriber left.
    assert service.is_local_running(_CID, "chat-1") is True
    assert sink.terminal is None

    gate.set()
    await _wait_until(lambda: not service.is_local_running(_CID, "chat-1"))
    assert sink.terminal is not None


async def test_telegram_chat_turn_survives_disconnect_and_replays_terminal() -> None:
    telegram_cid = ConversationKey("telegram:111")
    broker = EventBroker()
    sink = broker.sink_for(str(telegram_cid))
    gate = asyncio.Event()
    backend = FakeBackend(gate)
    service = _service(backend)

    view = ApiChatView(
        telegram_cid,
        "t-tg",
        sink,
        source_label="\U0001f4f1 Telegram",
    )
    result = await service.submit(telegram_cid, "chat-1", "hola", view, background=True)
    assert result.accepted is True
    view.session_id = result.session_id

    _sink, subscription, _replay = broker.subscribe(str(telegram_cid))
    await _wait_until(lambda: backend.started.is_set())
    started = next(
        event for event in sink.replay(0).events if event.type == "turn.started"
    )
    broker.unsubscribe(str(telegram_cid), subscription)
    assert backend.cancelled is False

    gate.set()
    await _wait_until(lambda: not service.is_local_running(telegram_cid, "chat-1"))
    assert sink.conversation == "telegram:111"
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.completed"

    _sink2, subscription2, replay = broker.subscribe(
        str(telegram_cid), last_event_id=started.event_id
    )
    try:
        types = [event.type for event in replay.events]
        assert "turn.text" in types
        assert types[-1] == "turn.completed"
        assert all(event.conversation == "telegram:111" for event in replay.events)
    finally:
        broker.unsubscribe(str(telegram_cid), subscription2)


async def test_sse_generator_disconnect_does_not_abort_and_replays_terminal() -> None:
    """Closing the real SSE generator mid-turn must not abort the turn.

    The subscriber's generator is closed while the backend is blocked (a genuine
    client disconnect). The turn keeps running; reconnecting with the id of the
    ``turn.started`` event replays the terminal event.
    """
    broker = EventBroker()
    sink = broker.sink_for(str(_CID))
    gate = asyncio.Event()
    backend = FakeBackend(gate)
    service = _service(backend)

    view = ApiChatView(_CID, "t-1", sink)
    result = await service.submit(_CID, "chat-1", "hello", view, background=True)
    assert result.accepted is True
    view.session_id = result.session_id

    _sink, subscription, _replay = broker.subscribe(str(_CID))
    # Let the turn reach its blocked point so ``turn.started`` is already queued;
    # the generator then drains it without racing the background task.
    await _wait_until(lambda: backend.started.is_set())

    clock = _FakeClock()
    agen = event_stream(
        sink,
        subscription,
        last_event_id=None,
        heartbeat=20.0,
        retry_ms=3000,
        clock=clock.time,
        sleep=clock.sleep,
    )

    started: dict[str, Any] | None = None
    try:
        for _ in range(20):
            envelope = _event(await anext(agen))
            if envelope is not None and envelope["type"] == "turn.started":
                started = envelope
                break
        assert started is not None
    finally:
        await agen.aclose()

    # The client is gone: the subscription closed and the turn was NOT aborted.
    assert subscription.closed is True
    assert backend.cancelled is False
    broker.unsubscribe(str(_CID), subscription)

    gate.set()
    await _wait_until(lambda: not service.is_local_running(_CID, "chat-1"))
    assert sink.terminal is not None
    assert sink.terminal.type == "turn.completed"

    # Reconnecting after the started event replays the terminal outcome.
    _sink2, subscription2, replay = broker.subscribe(
        str(_CID), last_event_id=started["event_id"]
    )
    try:
        types = [event.type for event in replay.events]
        assert "turn.completed" in types
        assert types[-1] == "turn.completed"
    finally:
        broker.unsubscribe(str(_CID), subscription2)
