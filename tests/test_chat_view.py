"""Tests for the ChatView seam.

A pure in-memory ChatView drives PromptService end-to-end with NO PTB
object anywhere on the core path. TelegramChatView is tested separately
against a fake MessageSender to prove it delegates (no re-implemented
formatting/fallback logic).
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import weakref
from types import SimpleNamespace
from typing import Any, cast

from frontends.telegram.bot_port import MessageInfo
from frontends.telegram.chat_view import TelegramChatView
from frontends.telegram.strings import TELEGRAM_STRINGS
from services.ai_backend import AIBackendResult
from services.chat_view import ChatView, ConversationKey, CoreStrings, ProgressHandle
from services.prompt_service import PromptService
from services.session_service import SessionService
from services.session_store import SessionInfo, SessionStore
from tests.conversation_keys import conv

# ── Fakes (core, frontend-agnostic) ────────────────────────────────────


class FakeStore:
    def __init__(self, settings: dict | None = None) -> None:
        self.increments = 0
        self._settings = settings or {}

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return "test/model"

    async def get_active_session(self, conversation_id: ConversationKey) -> SessionInfo | None:
        return self._session()

    async def get_session(
        self, conversation_id: ConversationKey, name: str
    ) -> SessionInfo | None:
        return self._session() if name == "default" else None

    @staticmethod
    def _session() -> SessionInfo:
        return SessionInfo(
            name="default",
            real_id=None,
            title="default",
            created="",
            last_used=None,
            prompt_count=0,
        )

    async def get_chat_setting(
        self, conversation_id: ConversationKey, key: str, default: Any = None
    ) -> Any:
        return self._settings.get(key, default)

    async def increment_prompt_count(self, conversation_id: ConversationKey) -> int:
        self.increments += 1
        return self.increments

    async def increment_prompt_count_for(
        self, conversation_id: ConversationKey, name: str
    ) -> int:
        self.increments += 1
        return self.increments

    async def update_session_id(self, conversation_id: ConversationKey, real_id: str) -> None:
        return None

    async def update_session_id_for(
        self, conversation_id: ConversationKey, name: str, real_id: str
    ) -> bool:
        return False


class FakeBackend:
    def __init__(self, result: AIBackendResult, gate: asyncio.Event | None = None) -> None:
        self._result = result
        self._gate = gate
        self.source_label: str | None = None
        self.timeout: float | None = None

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
    ) -> AIBackendResult:
        self.source_label = source_label
        self.timeout = timeout
        if self._gate is not None:
            await self._gate.wait()
        return self._result

    def cancel(self) -> None:
        return None


class FakeFactory:
    def __init__(self, backend: FakeBackend) -> None:
        self._backend = backend

    def create(self, provider: str | None = None, **kwargs):
        return self._backend


class FakeProgress:
    def __init__(self, view: FakeChatView, text: str) -> None:
        self._view = view
        self.opening_text = text
        self.updates: list[str] = []
        self.finished: list[str] = []
        self.errors: list[str] = []
        self.finished_event = asyncio.Event()
        self.errored_event = asyncio.Event()

    async def update(self, text: str) -> None:
        self.updates.append(text)
        self._view.first_update.set()

    async def finish(self, text: str) -> None:
        self.finished.append(text)
        self.finished_event.set()

    async def error(self, text: str) -> None:
        self.errors.append(text)
        self.errored_event.set()


class FakeChatView:
    source_label = "\U0001f9ea fake"  # "🧪 fake"
    strings = TELEGRAM_STRINGS

    def __init__(self, deliver: bool = True, strings: CoreStrings | None = None) -> None:
        self.deliver = deliver
        if strings is not None:
            self.strings = strings
        self.started: list[str] = []
        self.sent: list[str] = []
        self.handles: list[FakeProgress] = []
        self.first_update = asyncio.Event()
        self.progress_started = asyncio.Event()

    async def send(self, text: str) -> bool:
        self.sent.append(text)
        return self.deliver

    async def start_progress(self) -> ProgressHandle:
        text = self.strings.processing
        self.started.append(text)
        handle = FakeProgress(self, text)
        self.handles.append(handle)
        self.progress_started.set()
        return handle


_WAIT_TIMEOUT = 1.0
_NO_TICK_TIMEOUT = 0.05


async def _wait_event(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), timeout=_WAIT_TIMEOUT)


async def _yield_to_loop() -> None:
    loop = asyncio.get_running_loop()
    tick = asyncio.Event()
    loop.call_soon(tick.set)
    await tick.wait()


async def _execute(service: PromptService, cid: ConversationKey, text: str, view: Any) -> None:
    """Submit through the public active-session pipeline, then execute the turn."""
    submission = await service.submit_active(cid, text, view)
    assert submission.accepted is True


# ── P1a tracer: Telegram text enters via submit_active -> submit ───────


async def test_p1a_telegram_text_enters_the_single_pipeline(monkeypatch) -> None:
    """T1.3: the Telegram text handler goes ``submit_active`` -> ``submit``.

    It must NOT bypass ``submit`` by calling ``execute`` directly: the spy order
    proves reconcile/guard (inside ``submit``) run before the turn executes.
    """
    from frontends.telegram.keys import telegram_key
    from tests.handler_fakes import (
        CHAT_ID,
        FakeMessage,
        gateway_container,
        make_context,
        make_update,
    )
    from tests.handler_fakes import FakeSender as HandlerFakeSender

    backend = FakeBackend(AIBackendResult(stdout="ok", returncode=0))
    service = PromptService(session_store=FakeStore(), provider_factory=FakeFactory(backend))
    order: list[str] = []

    real_submit = service.submit
    real_execute = service.execute

    async def spy_submit(*args: Any, **kwargs: Any):
        order.append("submit")
        return await real_submit(*args, **kwargs)

    async def spy_execute(ctx, text, view):
        order.append("execute")
        return await real_execute(ctx, text, view)

    monkeypatch.setattr(service, "submit", spy_submit)
    monkeypatch.setattr(service, "execute", spy_execute)

    from handlers.messages import handle_message

    container = gateway_container(
        SimpleNamespace(prompt_service=service), message_sender=HandlerFakeSender()
    )
    msg = FakeMessage("hola")

    await handle_message(make_update(msg), make_context(container))

    assert order[0] == "submit" and "execute" in order
    assert service.is_local_running(telegram_key(CHAT_ID), "default") is False


# ── PromptService lifecycle (no PTB anywhere) ─────────────────────────


async def test_success_lifecycle_start_update_send_finish(monkeypatch) -> None:
    monkeypatch.setattr("services.prompt_service.PROGRESS_UPDATE_INTERVAL", 0.01)

    view = FakeChatView()
    backend = FakeBackend(
        AIBackendResult(stdout="Hello from the engine", returncode=0),
        gate=view.first_update,
    )
    service = PromptService(session_store=FakeStore(), provider_factory=FakeFactory(backend))

    await _execute(service, conv(123), "hi", view)

    assert any("Hello from the engine" in text for text in view.sent)
    assert view.started == ["\u23f3 OpenCode procesando..."]

    handle = view.handles[0]
    assert len(handle.updates) >= 1
    assert handle.updates[0] == "\u23f3 OpenCode procesando... (0s)"
    assert handle.finished == ["\u2705 Completado."]
    assert handle.errors == []

    assert view.sent, "final response must be delivered via the view"
    assert backend.source_label == view.source_label


async def test_failure_lifecycle_errors_without_send_or_finish() -> None:
    view = FakeChatView()
    backend = FakeBackend(
        AIBackendResult(stdout="", stderr="boom", returncode=1),
    )
    service = PromptService(session_store=FakeStore(), provider_factory=FakeFactory(backend))

    await _execute(service, conv(1), "x", view)

    handle = view.handles[0]
    assert handle.errors and handle.errors[0].startswith("\u274c Error:")
    assert handle.finished == []
    assert view.sent == []


async def test_cancel_before_execution_calls_error_cancelado() -> None:
    view = FakeChatView()
    backend = FakeBackend(AIBackendResult(stdout="should not run", returncode=0))
    service = PromptService(session_store=FakeStore(), provider_factory=FakeFactory(backend))
    submission = await service.submit(conv(7), "default", "x", view, background=True)
    assert submission.accepted is True
    assert service.cancel(conv(7), "default") is True
    await _wait_event(view.progress_started)
    handle = view.handles[0]
    await _wait_event(handle.errored_event)
    await _yield_to_loop()
    assert service.total_active_turns() == 0

    assert handle.errors == ["\u23f9\ufe0f Cancelado."]
    assert view.sent == []


async def test_cancel_before_execution_stops_progress_task(monkeypatch) -> None:
    """F2 regression: a pre-execution cancel must NOT leak the periodic updater.

    Before the fix, the early return skipped ``progress_task.cancel()``, so
    the leaked task kept calling ``update()`` and overwrote the terminal
    "⏹️ Cancelado." message with "⏳ OpenCode procesando... (Ns)".
    """
    monkeypatch.setattr("services.prompt_service.PROGRESS_UPDATE_INTERVAL", 0.01)

    view = FakeChatView()
    backend = FakeBackend(AIBackendResult(stdout="must not run", returncode=0))
    service = PromptService(session_store=FakeStore(), provider_factory=FakeFactory(backend))
    submission = await service.submit(conv(7), "default", "x", view, background=True)
    assert submission.accepted is True
    assert service.cancel(conv(7), "default") is True
    await _wait_event(view.progress_started)
    handle = view.handles[0]
    await _wait_event(handle.errored_event)
    await _yield_to_loop()
    assert service.total_active_turns() == 0

    handle = view.handles[0]
    assert handle.errors == ["\u23f9\ufe0f Cancelado."]

    # If the updater had leaked, it would set the update event in this window.
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(view.first_update.wait(), timeout=_NO_TICK_TIMEOUT)
    assert not view.first_update.is_set(), "no phantom progress ticks after cancel"
    assert handle.updates == [], "no phantom progress ticks after cancel"


async def test_no_finish_when_delivery_fails() -> None:
    view = FakeChatView(deliver=False)
    backend = FakeBackend(AIBackendResult(stdout="content", returncode=0))
    service = PromptService(session_store=FakeStore(), provider_factory=FakeFactory(backend))

    await _execute(service, conv(1), "x", view)

    handle = view.handles[0]
    assert view.sent, "send must still be attempted"
    assert handle.finished == [], "completion marker only after a delivered success"


def test_fakes_conform_to_protocols() -> None:
    view = FakeChatView()
    handle = FakeProgress(view, "x")
    assert isinstance(view, ChatView)
    assert isinstance(handle, ProgressHandle)


async def test_string_conversation_id_end_to_end(tmp_path) -> None:
    """F6: the core must not assume ``int`` conversation ids.

    A Flet-shaped synthetic string id drives PromptService through the REAL
    SessionStore end to end, with no int coercion anywhere on the core path.
    """
    store = SessionStore(tmp_path / "sessions.json")
    view = FakeChatView()
    backend = FakeBackend(AIBackendResult(stdout="ok", returncode=0))
    service = PromptService(
        session_store=store,
        provider_factory=FakeFactory(backend),
        session_service=SessionService(store),
    )

    await _execute(service, conv("flet-user-42"), "hi", view)

    assert any("ok" in text for text in view.sent), "response delivered via the view"

    # The string id round-tripped through SessionStore with no int coercion
    # and was persisted under its own key.
    persisted = json.loads((tmp_path / "sessions.json").read_text(encoding="utf-8"))
    assert "flet-user-42" in persisted
    assert await store.get_model(conv("flet-user-42"))  # default model read back by string id
    assert persisted["flet-user-42"]["sessions"]["default"]["prompt_count"] == 1


# ── F10: per-chat timeout is passed through to the backend ────────────


async def test_per_chat_timeout_is_passed_to_backend() -> None:
    """F10: the per-chat ``/config timeout`` setting must reach the backend.

    Before the fix, ``_execute_prompt`` computed ``timeout_val`` and dropped
    it on the floor, so the setting was advertised by ``/config`` but had
    zero effect (the backend always used its constructor timeout).
    """
    view = FakeChatView()
    backend = FakeBackend(AIBackendResult(stdout="ok", returncode=0))
    service = PromptService(
        session_store=FakeStore(settings={"timeout": 42}),
        provider_factory=FakeFactory(backend),
    )

    await _execute(service, conv(1), "x", view)

    assert backend.timeout == 42


async def test_timeout_falls_back_to_global_when_unset() -> None:
    """With no per-chat setting, the global OPENCODE_TIMEOUT must be used."""
    from core_config import OPENCODE_TIMEOUT

    view = FakeChatView()
    backend = FakeBackend(AIBackendResult(stdout="ok", returncode=0))
    service = PromptService(
        session_store=FakeStore(),
        provider_factory=FakeFactory(backend),
    )

    await _execute(service, conv(1), "x", view)

    assert backend.timeout == OPENCODE_TIMEOUT


# ── TelegramChatView adapter (delegation only) ────────────────────────


class FakeSender:
    def __init__(self, formatted_result: list[MessageInfo] | None = None) -> None:
        self.plain: list[tuple[int, str]] = []
        self.edits: list[tuple[int, int, str]] = []
        self.formatted: list[tuple[int, str]] = []
        self._formatted_result = (
            formatted_result
            if formatted_result is not None
            else [MessageInfo(chat_id=1, message_id=2, text="x")]
        )

    async def send_plain(self, chat_id: int, text: str) -> MessageInfo:
        self.plain.append((chat_id, text))
        return MessageInfo(chat_id=chat_id, message_id=99, text=text)

    async def edit_message(self, chat_id: int, message_id: int, text: str) -> MessageInfo:
        self.edits.append((chat_id, message_id, text))
        return MessageInfo(chat_id=chat_id, message_id=message_id, text=text)

    async def send_formatted(self, chat_id: int, text: str) -> list[MessageInfo]:
        self.formatted.append((chat_id, text))
        return self._formatted_result


async def test_telegram_chat_view_delegates_to_sender() -> None:
    sender = FakeSender()
    view = TelegramChatView(sender, 42)

    assert view.source_label == "\U0001f4f1 Telegram"
    assert await view.send("resp") is True

    handle = await view.start_progress()
    await handle.update("tick")
    await handle.finish("\u2705 Completado.")
    await handle.error("\u274c Error: x")

    assert sender.plain == [(42, "\u23f3 OpenCode procesando...")]
    assert sender.edits == [
        (42, 99, "tick"),
        (42, 99, "\u2705 Completado."),
        (42, 99, "\u274c Error: x"),
    ]
    assert sender.formatted == [(42, "resp")]
    assert isinstance(view, ChatView)
    assert isinstance(handle, ProgressHandle)


async def test_telegram_chat_view_send_false_when_nothing_delivered() -> None:
    sender = FakeSender(formatted_result=[])
    view = TelegramChatView(sender, 42)
    assert await view.send("resp") is False


async def test_telegram_progress_handle_noop_when_placeholder_failed() -> None:
    class _FailingSender(FakeSender):
        async def send_plain(self, chat_id: int, text: str) -> None:  # type: ignore[override]
            return None

    sender = _FailingSender()
    view = TelegramChatView(sender, 42)
    handle = await view.start_progress()

    await handle.update("tick")
    await handle.finish("done")
    await handle.error("boom")

    assert sender.edits == []


async def test_telegram_progress_placeholder_failure_logs_warning() -> None:
    """F9: a failed placeholder must not be silent.

    The handle is correctly a no-op (the prompt still runs), but the operator
    needs a distinct signal that the *progress surface* is dark — not just
    that one transport message failed.
    """
    import logging

    class _FailingSender(FakeSender):
        async def send_plain(self, chat_id: int, text: str) -> None:  # type: ignore[override]
            return None

    class _Probe(logging.Handler):
        def __init__(self) -> None:
            super().__init__(level=logging.DEBUG)
            self.records: list[logging.LogRecord] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.records.append(record)

    logger = logging.getLogger("opencode_bot.frontends.telegram.chat_view")
    original_level = logger.level
    logger.setLevel(logging.DEBUG)
    probe = _Probe()
    logger.addHandler(probe)
    try:
        sender = _FailingSender()
        view = TelegramChatView(sender, 42)
        await view.start_progress()
    finally:
        logger.removeHandler(probe)
        logger.setLevel(original_level)

    assert len(probe.records) == 1, "placeholder failure must be logged once"
    record = probe.records[0]
    assert record.levelno == logging.WARNING
    assert record.__dict__["event"] == "progress_placeholder_unavailable"
    assert record.__dict__["chat_id"] == 42


# ── F3: per-conversation backend isolation ────────────────────────────


class _RecordingBackend:
    """Backend registered in the REAL factory; records cancel() targeting.

    It blocks in ``execute`` until ``release`` is set so two conversations
    are provably in flight at the same time.
    """

    instances: list[_RecordingBackend] = []
    block: bool = False
    expected: int = 0
    all_started: asyncio.Event = asyncio.Event()

    def __init__(self, **_kwargs: object) -> None:
        self.cancelled = False
        self.prompt: str | None = None
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        if not _RecordingBackend.block:
            self.release.set()
        _RecordingBackend.instances.append(self)

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
    ) -> AIBackendResult:
        self.prompt = prompt
        self.started.set()
        if (
            _RecordingBackend.expected > 0
            and len(_RecordingBackend.instances) == _RecordingBackend.expected
            and all(b.started.is_set() for b in _RecordingBackend.instances)
        ):
            _RecordingBackend.all_started.set()
        await self.release.wait()
        return AIBackendResult(stdout=f"ok:{prompt}", returncode=0)

    def cancel(self) -> None:
        self.cancelled = True


async def test_f3_each_conversation_gets_own_backend_and_isolated_cancel() -> None:
    """F3 (a): cancelling one conversation must never touch another's backend.

    Before: the factory cached ONE shared backend whose single
    ``_current_process`` field made ``cancel()`` kill whichever conversation
    happened to own it. Now each conversation owns an independent instance.
    """
    from services.ai_provider_factory import AIProviderFactory

    _RecordingBackend.instances = []
    _RecordingBackend.block = True
    _RecordingBackend.expected = 2
    _RecordingBackend.all_started = asyncio.Event()
    factory = AIProviderFactory(default_provider="opencode")
    factory.register("opencode", _RecordingBackend)
    service = PromptService(
        session_store=FakeStore(),
        provider_factory=factory,
        max_concurrent_turns=2,
        parallel_enabled=True,
    )

    view_a = FakeChatView()
    view_b = FakeChatView()
    first = await service.submit(conv(101), "default", "alpha", view_a, background=True)
    second = await service.submit(conv(202), "default", "beta", view_b, background=True)
    assert first.accepted is True
    assert second.accepted is True

    try:
        # Wait until BOTH conversations have their own started backend in flight.
        await _wait_event(_RecordingBackend.all_started)

        backend_a = next(b for b in _RecordingBackend.instances if b.prompt == "alpha")
        backend_b = next(b for b in _RecordingBackend.instances if b.prompt == "beta")
        assert backend_a is not backend_b, "each conversation must own its backend instance"
        assert isinstance(backend_a, _RecordingBackend)
        assert isinstance(backend_b, _RecordingBackend)
        weak_a = weakref.ref(backend_a)
        weak_b = weakref.ref(backend_b)

        # Cancel ONLY conversation 101.
        assert service.cancel(conv(101), "default") is True

        assert backend_a.cancelled is True, "the cancelled conversation's backend must be hit"
        assert backend_b.cancelled is False, "the OTHER conversation's backend must be untouched"

        # Let both finish; A is marked cancelled, B completes normally.
        backend_a.release.set()
        backend_b.release.set()
        await _wait_event(view_a.handles[0].errored_event)
        await _wait_event(view_b.handles[0].finished_event)
        await _yield_to_loop()
        assert service.total_active_turns() == 0
    finally:
        _RecordingBackend.block = False
        _RecordingBackend.expected = 0

    assert view_a.handles[0].errors == ["\u23f9\ufe0f Cancelado."]
    assert view_a.sent == []
    assert view_b.sent, "the untouched conversation must still deliver"
    assert view_b.handles[0].finished == ["\u2705 Completado."]

    _RecordingBackend.instances = []
    del backend_a, backend_b
    await _yield_to_loop()
    gc.collect()
    assert weak_a() is None, "per-conversation backends must be released"
    assert weak_b() is None, "per-conversation backends must be released"


async def test_f3_backend_released_after_execution() -> None:
    """The per-conversation backend must not outlive its prompt (no leak)."""
    from services.ai_provider_factory import AIProviderFactory

    _RecordingBackend.instances = []
    _RecordingBackend.block = False
    factory = AIProviderFactory(default_provider="opencode")
    factory.register("opencode", _RecordingBackend)
    service = PromptService(session_store=FakeStore(), provider_factory=factory)

    view = FakeChatView()
    await _execute(service, conv(1), "x", view)

    assert len(_RecordingBackend.instances) == 1
    backend_ref = weakref.ref(_RecordingBackend.instances[0])
    _RecordingBackend.instances = []
    await _yield_to_loop()
    gc.collect()
    assert backend_ref() is None, "the backend must be released after the prompt"


# ── F8: partial delivery is a failure + placeholder never sticks ──────


class _PartialDeliveryBot:
    """BotPort fake: delivers the first fragment, fails the second one.

    The long text passed by the tests splits into 2 fragments; fragment 2
    fails BOTH the MDV2 attempt and the plain retry, so ``send_formatted``
    returns 1 of 2.
    """

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.edits: list[str] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = None,
    ) -> MessageInfo:
        if "parte 2/2" in text:
            raise RuntimeError("transport failure")
        self.sent.append(text)
        return MessageInfo(chat_id=chat_id, message_id=len(self.sent), text=text)

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
    ) -> MessageInfo:
        self.edits.append(text)
        return MessageInfo(chat_id=chat_id, message_id=message_id, text=text)

    async def delete_message(self, chat_id: int, message_id: int) -> bool:
        return True

    async def get_me(self) -> dict:
        return {"id": 1}


def _two_fragment_text() -> str:
    from frontends.telegram.formatting import split_message
    from telegram_config import TELEGRAM_MAX_MESSAGE_LENGTH

    text = "x" * (TELEGRAM_MAX_MESSAGE_LENGTH + 50)
    assert len(split_message(text, TELEGRAM_MAX_MESSAGE_LENGTH)) == 2
    return text


async def test_f8_partial_delivery_reports_failure_and_logs() -> None:
    """F8 (a): ``send`` means WHOLE delivery; partial emits delivery_partial."""
    import logging

    from frontends.telegram.message_sender import MessageSender
    from telegram_config import TELEGRAM_MAX_MESSAGE_LENGTH

    text = _two_fragment_text()
    bot = _PartialDeliveryBot()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)
    view = TelegramChatView(sender, 7)

    class _Probe(logging.Handler):
        def __init__(self) -> None:
            super().__init__(level=logging.DEBUG)
            self.records: list[logging.LogRecord] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.records.append(record)

    logger = logging.getLogger("opencode_bot.frontends.telegram.message_sender")
    probe = _Probe()
    logger.addHandler(probe)
    try:
        ok = await view.send(text)
    finally:
        logger.removeHandler(probe)

    assert ok is False, "a partially delivered response must NOT report success"

    partial = [r for r in probe.records if r.__dict__.get("event") == "delivery_partial"]
    assert len(partial) == 1, "partial delivery must emit exactly one event"
    assert partial[0].__dict__["sent"] == 1
    assert partial[0].__dict__["total"] == 2
    assert partial[0].levelno == logging.WARNING


async def test_f8_partial_delivery_leaves_placeholder_in_error_state() -> None:
    """F8: an undelivered response must end the placeholder, not leave "⏳".

    Before: ``_deliver_response`` called NEITHER finish NOR error when
    ``response_sent`` was False, so "⏳ OpenCode procesando..." stuck forever.
    """
    from frontends.telegram.message_sender import MessageSender
    from telegram_config import TELEGRAM_MAX_MESSAGE_LENGTH

    text = _two_fragment_text()
    bot = _PartialDeliveryBot()
    sender = MessageSender(bot, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)
    view = TelegramChatView(sender, 7)

    backend = FakeBackend(AIBackendResult(stdout=text, returncode=0))
    service = PromptService(
        session_store=FakeStore(),
        provider_factory=FakeFactory(backend),
    )

    await _execute(service, conv(7), "hi", view)

    assert bot.edits, "the placeholder must be edited to a terminal state"
    assert bot.edits[-1].startswith("\u26a0\ufe0f"), bot.edits[-1]
    assert all("OpenCode procesando" not in e for e in bot.edits), (
        "placeholder must not remain in the processing state"
    )

# -- Phase 3B: HTTP/SSE container wiring -------------------------------


class _RecordingGateway:
    def __init__(self) -> None:
        self.submits: list[tuple[str, Any]] = []

    async def submit(self, text: str, *, view: Any = None) -> Any:
        self.submits.append((text, view))
        return SimpleNamespace(turn_id="t_1", status="running", session="default")


async def test_text_handler_submits_container_metadata_view() -> None:
    from frontends.telegram.turn_renderer import TelegramTurnView
    from handlers.messages import handle_message
    from tests.handler_fakes import (
        FakeMessage,
        make_context,
        make_update,
    )
    from tests.handler_fakes import (
        FakeSender as HandlerFakeSender,
    )

    gateway = _RecordingGateway()
    view = TelegramTurnView()
    container = SimpleNamespace(
        gateway_for=lambda _chat_id: gateway,
        message_sender=HandlerFakeSender(),
        turn_view_for=lambda _chat_id: view,
    )

    await handle_message(
        make_update(FakeMessage("hola")), make_context(container)
    )

    assert len(gateway.submits) == 1
    text, submitted_view = gateway.submits[0]
    assert text == "hola"
    assert submitted_view is view
    assert submitted_view.source_label == "\U0001f4f1 Telegram"
    assert not isinstance(submitted_view, TelegramChatView)


def test_resolve_turn_view_falls_back_for_legacy_containers() -> None:
    from frontends.telegram.container import resolve_turn_view

    sender = FakeSender()
    view = resolve_turn_view(SimpleNamespace(message_sender=sender), 42)
    assert isinstance(view, TelegramChatView)


class _PipelineGateway:
    def __init__(self, stream: list[Any]) -> None:
        self._stream = stream

    async def state(self) -> Any:
        return SimpleNamespace(busy=False, session=None, session_id=None)

    async def list_sessions(self) -> Any:
        return SimpleNamespace(sessions=[])

    async def messages(self, handle: str, limit: int = 50, before: int | None = None) -> Any:
        del handle, limit, before
        return []

    async def list_permissions(self) -> Any:
        return []

    def events(self, session: str | None = None, last_event_id: int | None = None) -> Any:
        del session, last_event_id
        items = list(self._stream)

        async def _iterate() -> Any:
            for item in items:
                yield item

        return _iterate()


class _PipelineBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []

    async def send_message(
        self, chat_id: int, text: str, reply_markup: Any = None
    ) -> Any:
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return SimpleNamespace(message_id=len(self.sent))

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, reply_markup: Any = None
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


async def test_http_container_pipeline_renders_sse_and_routes_permissions() -> None:
    from frontends.telegram.container import build_chat_pipeline
    from frontends.telegram.strings import TELEGRAM_STRINGS
    from gateway.client import Event, GatewayClient

    stream = [
        Event(1, "turn.started", 1, "telegram:111", "t_1", "ses_a", "", {}, "chat-1"),
        Event(
            1,
            "turn.text",
            2,
            "telegram:111",
            "t_1",
            "ses_a",
            "",
            {"text": "respuesta"},
            "chat-1",
        ),
        Event(
            1,
            "turn.completed",
            3,
            "telegram:111",
            "t_1",
            "ses_a",
            "",
            {"text": TELEGRAM_STRINGS.completed},
            "chat-1",
        ),
        Event(
            1,
            "permission.asked",
            4,
            "telegram:111",
            None,
            "ses_a",
            "",
            {
                "request_id": "per_1",
                "permission": "bash",
                "patterns": ["ls"],
                "metadata_summary": "ls",
            },
            "chat-1",
        ),
    ]
    gateway = _PipelineGateway(stream)
    sender = FakeSender()
    bot = _PipelineBot()
    pipeline = build_chat_pipeline(
        chat_id=111,
        gateway=cast(GatewayClient, gateway),
        message_sender=sender,
        bot=cast(Any, bot),
    )

    await pipeline.pump.run(max_cycles=1)

    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]
    assert sender.formatted == [(111, "respuesta")]
    assert sender.edits == [(111, 99, TELEGRAM_STRINGS.completed)]
    assert [call["chat_id"] for call in bot.sent] == [111]
    assert "Permiso requerido" in bot.sent[0]["text"]
    assert "perm:per_1:once" in (
        bot.sent[0]["reply_markup"].inline_keyboard[0][0].callback_data
    )
    assert all(call["chat_id"] != 222 for call in bot.sent)


async def test_http_gateway_factory_binds_each_chat_token() -> None:
    import httpx

    from frontends.telegram.container import http_gateway_factory
    from gateway.http import HttpGateway

    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers.get("Authorization")))
        return httpx.Response(200, json={"cancelled": False})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    ) as client:
        factory = http_gateway_factory(
            client, lambda chat_id: (lambda: f"token-{chat_id}")
        )
        gateway_111 = factory(111)
        gateway_222 = factory(222)
        assert isinstance(gateway_111, HttpGateway)
        assert isinstance(gateway_222, HttpGateway)
        await gateway_111.cancel()
        await gateway_222.cancel()

    assert seen == [
        ("/v1/prompts/cancel", "Bearer token-111"),
        ("/v1/prompts/cancel", "Bearer token-222"),
    ]
