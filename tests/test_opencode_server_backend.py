"""Tests for ``OpenCodeServerBackend`` — no live server.

A fake client plays a scripted SSE sequence so every edge of the streaming
contract is deterministic: stream-before-prompt ordering, text accumulation,
progress throttling, idle termination, the ``get_messages`` fallback, the
idle-reset timeout, cancellation, the fail-closed permission stub, event-id
deduplication, and reconnection with permission reconciliation.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from services.opencode_server.errors import OpenCodeStreamError, OpenCodeUnavailableError
from services.opencode_server_backend import (
    PENDING_DELTA_MAX_CHARS,
    PERMISSION_GRACE,
    PHASE3_REJECT_MESSAGE,
    OpenCodeServerBackend,
    _PermissionBudget,
    _TurnState,
)
from services.permission_router import TIMEOUT_MESSAGE, TURN_ENDED_MESSAGE, PermissionRouter
from services.permissions import PermissionDecision, PermissionRequest

SID = "ses_backend_test"
OTHER_SID = "ses_other"


def _event(event_type: str, properties: dict[str, Any], event_id: str = "") -> dict[str, Any]:
    return {"id": event_id, "type": event_type, "properties": properties}


def _delta(text: str, *, event_id: str = "", part_id: str = "p1") -> dict[str, Any]:
    return _event(
        "message.part.delta",
        {"sessionID": SID, "partID": part_id, "field": "text", "delta": text},
        event_id,
    )


def _updated(text: str, *, event_id: str = "", part_id: str = "p1") -> dict[str, Any]:
    return _event(
        "message.part.updated",
        {"sessionID": SID, "part": {"id": part_id, "type": "text", "text": text}},
        event_id,
    )


def _idle(event_id: str = "") -> dict[str, Any]:
    return _event("session.idle", {"sessionID": SID}, event_id)


def _status(status_type: str) -> dict[str, Any]:
    return _event("session.status", {"sessionID": SID, "status": {"type": status_type}})


def _message_updated(
    message_id: str,
    role: str,
    *,
    completed: bool = False,
    finish: str | None = None,
    event_id: str = "",
) -> dict[str, Any]:
    info: dict[str, Any] = {"id": message_id, "role": role, "sessionID": SID}
    if completed:
        info["time"] = {"created": 1, "completed": 2}
    if finish is not None:
        info["finish"] = finish
    return _event("message.updated", {"sessionID": SID, "info": info}, event_id)


def _part(
    part_id: str,
    part_type: str,
    text: str = "",
    *,
    message_id: str | None = None,
    event_id: str = "",
) -> dict[str, Any]:
    part: dict[str, Any] = {
        "id": part_id,
        "type": part_type,
        "text": text,
        "sessionID": SID,
    }
    if message_id is not None:
        part["messageID"] = message_id
    return _event("message.part.updated", {"sessionID": SID, "part": part}, event_id)


def _reasoning_delta(text: str, *, part_id: str = "p_r", event_id: str = "") -> dict[str, Any]:
    """Live 1.19.1 sends ``field="text"`` for reasoning deltas too."""
    return _event(
        "message.part.delta",
        {"sessionID": SID, "partID": part_id, "field": "text", "delta": text},
        event_id,
    )


def _permission(
    request_id: str = "per_1",
    *,
    session_id: str = SID,
    event_id: str = "",
) -> dict[str, Any]:
    return _event(
        "permission.asked",
        {
            "id": request_id,
            "sessionID": session_id,
            "permission": "bash",
            "patterns": ["git commit *"],
            "metadata": {"command": "git commit -m x"},
            "always": ["git commit *"],
            "tool": {"messageID": "msg_1", "callID": "call_1"},
        },
        event_id,
    )


class _Hang:
    """Script marker: block the stream until the fake is released."""


class FakeClient:
    """Minimal scripted ``OpenCodeServerClient`` double."""

    def __init__(
        self,
        *,
        session_id: str = SID,
        streams: list[Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
        permissions: list[PermissionRequest] | None = None,
    ) -> None:
        self.session_id = session_id
        self.streams = list(streams or [])
        self.messages = messages or []
        self.permissions = permissions or []
        self.order: list[str] = []
        self.created_titles: list[str] = []
        self.prompts: list[tuple[str, str, str | None]] = []
        self.replies: list[tuple[str, str, str | None]] = []
        self.message_requests: list[str] = []
        self.permission_list_calls = 0
        self.aborted: list[str] = []
        self.stream_count = 0
        self.directory = "C:/fake"
        self.directories: dict[str, list[str | None]] = {
            "create": [],
            "stream": [],
            "prompt": [],
            "messages": [],
            "permissions": [],
            "reply": [],
            "abort": [],
        }
        self._release = asyncio.Event()
        self.stream_started = asyncio.Event()
        self.reply_event = asyncio.Event()

    def release(self) -> None:
        self._release.set()

    async def create_session(self, title: str, *, directory: str | None = None) -> str:
        self.order.append("create")
        self.created_titles.append(title)
        self.directories["create"].append(directory)
        return self.session_id

    def stream_events(
        self,
        *,
        on_connect: Any = None,
        directory: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.directories["stream"].append(directory)
        return self._stream(on_connect)

    async def _stream(self, on_connect: Any) -> AsyncIterator[dict[str, Any]]:
        self.order.append("stream")
        self.stream_count += 1
        self.stream_started.set()
        script = self.streams.pop(0) if self.streams else []
        if on_connect is not None:
            on_connect()
        if isinstance(script, Exception):
            raise script
        for item in script:
            if isinstance(item, _Hang):
                await self._release.wait()
            elif isinstance(item, asyncio.Event):
                await item.wait()
            else:
                yield item

    async def send_prompt(
        self,
        session_id: str,
        prompt: str,
        *,
        model: str,
        agent: str | None = None,
        directory: str | None = None,
    ) -> None:
        self.order.append("prompt")
        self.prompts.append((session_id, prompt, agent))
        self.directories["prompt"].append(directory)

    async def get_messages(
        self,
        session_id: str,
        limit: int = 50,
        *,
        directory: str | None = None,
    ) -> list[dict[str, Any]]:
        self.message_requests.append(session_id)
        self.directories["messages"].append(directory)
        return self.messages

    async def list_permissions(
        self,
        *,
        directory: str | None = None,
    ) -> list[PermissionRequest]:
        self.permission_list_calls += 1
        self.directories["permissions"].append(directory)
        return self.permissions

    async def reply_permission(
        self,
        request_id: str,
        reply: str,
        message: str | None = None,
        *,
        directory: str | None = None,
    ) -> bool:
        self.replies.append((request_id, reply, message))
        self.directories["reply"].append(directory)
        self.reply_event.set()
        return True

    async def abort(self, session_id: str, *, directory: str | None = None) -> bool:
        self.aborted.append(session_id)
        self.directories["abort"].append(directory)
        return True

    async def close(self) -> None:
        return None


class _FailingReplyClient(FakeClient):
    """``FakeClient`` whose permission replies fail a scripted number of times."""

    def __init__(self, failures: list[Exception], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._failures = list(failures)
        self.reply_calls: list[str] = []

    async def reply_permission(
        self,
        request_id: str,
        reply: str,
        message: str | None = None,
        *,
        directory: str | None = None,
    ) -> bool:
        self.reply_calls.append(request_id)
        self.directories["reply"].append(directory)
        self.reply_event.set()
        if self._failures:
            raise self._failures.pop(0)
        return await super().reply_permission(
            request_id,
            reply,
            message,
            directory=directory,
        )


def _backend(client: FakeClient, **kwargs: Any) -> OpenCodeServerBackend:
    kwargs.setdefault("progress_interval", 0.0)
    return OpenCodeServerBackend(client, **kwargs)  # type: ignore[arg-type]


# ── Session + ordering ────────────────────────────────────────────────────


async def test_stream_is_opened_before_the_prompt() -> None:
    client = FakeClient(streams=[[_delta("Hola"), _idle()]])

    result = await _backend(client).execute(prompt="hola", model="openai/gpt", session_id=None)

    assert client.order[:3] == ["create", "stream", "prompt"]
    assert result.stdout == "Hola"
    assert result.session_id == SID
    assert client.created_titles == ["hola"]


async def test_explicit_session_id_is_used_without_creating_one() -> None:
    client = FakeClient(streams=[[_delta("ok"), _idle()]])

    result = await _backend(client).execute(
        prompt="hola",
        model="openai/gpt",
        session_id=SID,
    )

    assert "create" not in client.order
    assert result.session_id == SID
    assert client.prompts[0][0] == SID


async def test_manager_ensure_running_is_lazy_and_runs_once() -> None:
    class FakeManager:
        def __init__(self) -> None:
            self.calls = 0
            self.directories: list[str | None] = []

        async def ensure_running(self, *, directory: str | None = None) -> None:
            self.calls += 1
            self.directories.append(directory)

    manager = FakeManager()
    client = FakeClient(streams=[[_delta("a"), _idle()], [_delta("b"), _idle()]])
    backend = _backend(client, manager=manager)

    assert manager.calls == 0
    await backend.execute(
        prompt="a", model="openai/gpt", session_id=None, workdir="C:/conv/project"
    )
    await backend.execute(prompt="b", model="openai/gpt", session_id=None)

    assert manager.calls == 1
    assert manager.directories == ["C:/conv/project"]


# ── Text accumulation + progress ──────────────────────────────────────────


async def test_deltas_append_and_updates_replace_by_part() -> None:
    client = FakeClient(
        streams=[
            [
                _delta("Hola "),
                _delta("mun"),
                _updated("Hola mundo!"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Hola mundo!"


async def test_on_progress_receives_throttled_tail() -> None:
    seen: list[str] = []

    async def progress(text: str) -> None:
        seen.append(text)

    client = FakeClient(streams=[[_delta("123456"), _delta("7890"), _delta("abc"), _idle()]])

    result = await _backend(client, progress_tail=5).execute(
        prompt="x",
        model="openai/gpt",
        session_id=None,
        on_progress=progress,
    )

    assert result.stdout == "1234567890abc"
    assert seen == ["23456", "67890", "90abc"]
    assert all(len(text) <= 5 for text in seen)


async def test_idle_stops_consuming_the_stream() -> None:
    client = FakeClient(streams=[[_delta("antes"), _idle(), _delta("despues")]])

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "antes"


async def test_prompt_and_reasoning_are_excluded_from_the_final_text() -> None:
    """Regression: the user prompt and chain of thought leaked into stdout.

    Live evidence: ``message.part.delta`` uses ``field="text"`` for reasoning
    parts, and the user's prompt is a ``text`` part too. Only assistant text
    parts may reach ``AIBackendResult.stdout``.
    """
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_u", "user"),
                _part("p_u", "text", "haz un commit", message_id="msg_u"),
                _message_updated("msg_a", "assistant"),
                _part("p_r", "reasoning", ""),
                _reasoning_delta("pensando paso a paso...", part_id="p_r"),
                _part("p_r", "reasoning", "pensando paso a paso..."),
                _part("p_t", "text", ""),
                _delta("Listo", part_id="p_t"),
                _part("p_t", "text", "Listo", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Listo"


async def test_progress_uses_reasoning_then_text_but_final_is_text_only() -> None:
    seen: list[str] = []

    async def progress(text: str) -> None:
        seen.append(text)

    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _part("p_r", "reasoning", ""),
                _reasoning_delta("pensando", part_id="p_r"),
                _part("p_t", "text", ""),
                _delta("Respuesta", part_id="p_t"),
                _part("p_t", "text", "Respuesta", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x",
        model="openai/gpt",
        session_id=None,
        on_progress=progress,
    )

    assert seen[0] == "pensando"
    assert seen[-1] == "Respuesta"
    assert result.stdout == "Respuesta"
    assert "pensando" not in result.stdout


async def test_late_reasoning_metadata_reclassifies_an_early_delta() -> None:
    """#8: a reasoning delta that beats its metadata must leave the text.

    When ``message.part.delta`` arrives before ``message.part.updated``, the
    part type is unknown and the delta is buffered as visible text. The late
    metadata must MOVE it to the reasoning bucket so it never reaches stdout.
    """
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _reasoning_delta("pensando paso a paso", part_id="p_r"),
                _part("p_r", "reasoning", "pensando paso a paso", message_id="msg_a"),
                _part("p_t", "text", ""),
                _delta("Listo", part_id="p_t"),
                _part("p_t", "text", "Listo", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Listo"
    assert "pensando" not in result.stdout


async def test_late_reasoning_metadata_without_full_text_still_moves_the_delta() -> None:
    """The metadata may arrive with an empty ``text``; the delta still moves."""
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _reasoning_delta("cadena de pensamiento", part_id="p_r"),
                _part("p_r", "reasoning", "", message_id="msg_a"),
                _delta("Respuesta", part_id="p_t"),
                _part("p_t", "text", "Respuesta", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Respuesta"
    assert "cadena" not in result.stdout


async def test_final_text_is_disjoint_from_reasoning_in_a_mixed_sequence() -> None:
    """#8 dedicated proof: the final delivered text contains ZERO reasoning.

    The sequence mixes a prompt part, a reasoning part whose delta arrives
    FIRST, and the assistant answer whose delta also arrives first. Only the
    answer may survive.
    """
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_u", "user"),
                _part("p_u", "text", "haz un commit", message_id="msg_u"),
                _delta("haz un commit", part_id="p_u"),
                _message_updated("msg_a", "assistant"),
                _reasoning_delta("CHAIN-OF-THOUGHT", part_id="p_r"),
                _part("p_r", "reasoning", "CHAIN-OF-THOUGHT", message_id="msg_a"),
                _delta("FINAL-ANSWER", part_id="p_t"),
                _part("p_t", "text", "FINAL-ANSWER", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "FINAL-ANSWER"
    assert "CHAIN-OF-THOUGHT" not in result.stdout
    assert "haz un commit" not in result.stdout


async def test_user_delta_before_the_role_is_dropped() -> None:
    """#8: the user's prompt text can also arrive before ``role=user``."""
    client = FakeClient(
        streams=[
            [
                _delta("haz un commit", part_id="p_u"),
                _part("p_u", "text", "haz un commit", message_id="msg_u"),
                _message_updated("msg_u", "user"),
                _part("p_t", "text", ""),
                _delta("Listo", part_id="p_t"),
                _part("p_t", "text", "Listo", message_id="msg_a"),
                _message_updated("msg_a", "assistant"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Listo"
    assert "haz un commit" not in result.stdout


def test_reclassification_keeps_the_two_buckets_disjoint() -> None:
    """Vice versa: the reasoning bucket never contains the visible answer."""
    turn = _TurnState()
    turn.append_text("p_r", "CHAIN-OF-THOUGHT")
    turn.reclassify_as_reasoning("p_r")
    turn.set_text("p_t", "FINAL-ANSWER")

    assert turn.text == "FINAL-ANSWER"
    assert turn.reasoning == "CHAIN-OF-THOUGHT"
    assert "FINAL-ANSWER" not in turn.reasoning


async def test_session_status_idle_terminates_without_session_idle() -> None:
    client = FakeClient(streams=[[_delta("Hola"), _status("idle")]])

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Hola"


async def test_completed_assistant_message_terminates_without_session_idle() -> None:
    """Missing ``session.idle`` must not hang: a final completed message ends it."""
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _delta("Hola", part_id="p1"),
                _part("p1", "text", "Hola", message_id="msg_a"),
                _message_updated("msg_a", "assistant", completed=True, finish="stop"),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Hola"


async def test_tool_calls_finish_is_not_terminal() -> None:
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _delta("Paso 1", part_id="p1"),
                _message_updated("msg_a", "assistant", completed=True, finish="tool-calls"),
                _delta(" y 2", part_id="p2"),
                _part("p2", "text", " y 2", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Paso 1 y 2"


async def test_session_error_raises_a_typed_error() -> None:
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _event(
                    "session.error",
                    {"sessionID": SID, "error": {"message": "proveedor caído"}},
                ),
            ]
        ]
    )

    with pytest.raises(OpenCodeStreamError, match="proveedor caído"):
        await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)


# ── Fallback ──────────────────────────────────────────────────────────────


async def test_fallback_reads_last_assistant_message() -> None:
    client = FakeClient(
        streams=[[_idle()]],
        messages=[
            {"info": {"role": "user"}, "parts": [{"type": "text", "text": "pregunta"}]},
            {
                "info": {"role": "assistant"},
                "parts": [
                    {"type": "reasoning", "text": "pensando"},
                    {"type": "text", "text": "Respuesta final"},
                ],
            },
        ],
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Respuesta final"
    assert client.message_requests == [SID]


# ── Timeout semantics ─────────────────────────────────────────────────────


class _FakeClock:
    """Deterministic clock/sleep seam for deadline tests (no real waiting)."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start
        self.sleep_calls: list[float] = []
        self._call_event = asyncio.Event()
        self._timeout_gate = asyncio.Event()

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleep_calls.append(seconds)
        self._call_event.set()
        await self._timeout_gate.wait()

    async def wait_for_call(self, count: int, *, timeout: float = 1.0) -> None:
        async def waiter() -> None:
            while len(self.sleep_calls) < count:
                self._call_event.clear()
                if len(self.sleep_calls) >= count:
                    return
                await self._call_event.wait()

        await asyncio.wait_for(waiter(), timeout=timeout)

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def expire(self) -> None:
        self._timeout_gate.set()


async def _yield_to_loop() -> None:
    """Let the loop run a turn without using a real-time sleep."""
    loop = asyncio.get_running_loop()
    reached = asyncio.Event()
    loop.call_soon(reached.set)
    await reached.wait()


async def _cancel_task(backend: OpenCodeServerBackend, task: asyncio.Task[Any]) -> None:
    if task.done():
        return
    backend.cancel()
    with contextlib.suppress(BaseException):
        await asyncio.wait_for(task, timeout=1.0)


async def test_timeout_is_reset_by_every_event() -> None:
    clock = _FakeClock()
    gate_a = asyncio.Event()
    gate_b = asyncio.Event()
    client = FakeClient(streams=[[_delta("a"), gate_a, _delta("b"), gate_b, _idle()]])
    backend = _backend(client, timeout=1, clock=clock, sleep=clock.sleep)

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await clock.wait_for_call(2)
        assert clock.sleep_calls[1] == pytest.approx(1.0)
        clock.advance(0.6)
        gate_a.set()
        await clock.wait_for_call(3)
        assert clock.sleep_calls[2] == pytest.approx(1.0)
        clock.advance(0.6)
        gate_b.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert result.timed_out is False
    assert result.stdout == "ab"


async def test_idle_timeout_without_terminal_event_raises_and_aborts() -> None:
    """A silent turn must raise a typed error, never look frozen forever."""
    clock = _FakeClock()
    clock.expire()
    client = FakeClient(streams=[[_delta("a"), _Hang()]])
    backend = _backend(client, timeout=1, clock=clock, sleep=clock.sleep)

    with pytest.raises(OpenCodeStreamError, match="no terminó"):
        await backend.execute(
            prompt="x",
            model="openai/gpt",
            session_id=None,
            timeout=1,
        )

    assert client.aborted == [SID]


# ── Cancel ────────────────────────────────────────────────────────────────


async def test_cancel_returns_cancelled_and_aborts() -> None:
    client = FakeClient(streams=[[_delta("a"), _Hang()]])
    backend = _backend(client)

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    await asyncio.wait_for(client.stream_started.wait(), timeout=1.0)
    backend.cancel()
    result = await asyncio.wait_for(task, timeout=2)

    assert result.cancelled is True
    assert client.aborted == [SID]


# ── Permissions ───────────────────────────────────────────────────────────


async def test_permission_without_handler_fails_closed(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeClient(streams=[[_permission(), _idle()]])

    with caplog.at_level(logging.WARNING):
        result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == ""
    assert client.replies == [("per_1", "reject", PHASE3_REJECT_MESSAGE)]
    assert any(
        getattr(record, "event", "") == "permission_fail_closed" for record in caplog.records
    )


async def test_permission_handler_receives_request_and_replies() -> None:
    requests: list[PermissionRequest] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        requests.append(request)
        return PermissionDecision(reply="once")

    client = FakeClient(streams=[[_permission(), _idle()]])

    result = await _backend(client, permission_handler=handler).execute(
        prompt="x",
        model="openai/gpt",
        session_id=None,
    )

    assert len(requests) == 1
    assert requests[0].permission == "bash"
    assert requests[0].patterns == ("git commit *",)
    assert client.replies == [("per_1", "once", None)]
    assert result.permission_reply_not_accepted is False


async def test_permission_for_another_session_is_ignored() -> None:
    client = FakeClient(streams=[[_permission(session_id=OTHER_SID), _idle()]])

    await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert client.replies == []


async def test_connect_failure_retries_the_permission_reply_once_then_succeeds() -> None:
    """#12 / D7: retry ONCE when the reply never reached the server."""

    async def handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    gate = asyncio.Event()
    client = _FailingReplyClient(
        [OpenCodeUnavailableError("sin conexión", retryable=True)],
        streams=[[_permission(), gate, _idle()]],
    )
    backend = _backend(
        client,
        permission_handler=handler,
        reply_retry_delay=0.0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_replies(client, lambda: client.replies == [("per_1", "once", None)])
        gate.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert client.reply_calls == ["per_1", "per_1"]
    assert client.replies == [("per_1", "once", None)]
    assert result.permission_reply_not_accepted is False


async def test_connect_failure_twice_reports_the_explicit_not_accepted_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The decision was NOT applied: the result says so and logs ERROR."""

    async def handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    gate = asyncio.Event()
    client = _FailingReplyClient(
        [
            OpenCodeUnavailableError("sin conexión", retryable=True),
            OpenCodeUnavailableError("sigue sin conexión", retryable=True),
        ],
        streams=[[_permission(), gate, _idle()]],
    )
    backend = _backend(
        client,
        permission_handler=handler,
        reply_retry_delay=0.0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        with caplog.at_level(logging.ERROR):
            await _wait_for_replies(client, lambda: len(client.reply_calls) == 2)
            gate.set()
            result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert client.reply_calls == ["per_1", "per_1"]
    assert client.replies == []
    assert result.permission_reply_not_accepted is True
    not_accepted = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "permission_reply_not_accepted"
    ]
    assert len(not_accepted) == 1
    assert getattr(not_accepted[0], "retried", None) is True


async def test_read_timeout_is_never_retried_and_reports_not_accepted() -> None:
    """A read timeout is ambiguous: resending could duplicate the reply."""

    async def handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    gate = asyncio.Event()
    client = _FailingReplyClient(
        [OpenCodeUnavailableError("read timeout", retryable=False)],
        streams=[[_permission(), gate, _idle()]],
    )
    backend = _backend(
        client,
        permission_handler=handler,
        reply_retry_delay=0.0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_replies(client, lambda: len(client.reply_calls) == 1)
        gate.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert client.reply_calls == ["per_1"]
    assert client.replies == []
    assert result.permission_reply_not_accepted is True


async def test_permission_pauses_the_prompt_deadline() -> None:
    """A human wait must not consume ``OPENCODE_TIMEOUT`` (#2).

    While the handler waits, the fake clock advances past the prompt timeout
    (0.15s); the deadline is suspended while the permission is pending and is
    restarted (fresh 0.15s) once the human answers.
    """
    clock = _FakeClock()
    asked = asyncio.Event()
    answer = asyncio.Event()
    stream_gate = asyncio.Event()

    async def handler(request: PermissionRequest) -> PermissionDecision:
        asked.set()
        await answer.wait()
        return PermissionDecision(reply="once")

    client = FakeClient(streams=[[_permission(), stream_gate, _idle()]])
    backend = _backend(
        client,
        permission_handler=handler,
        timeout=0.15,
        permission_timeout=0.5,
        clock=clock,
        sleep=clock.sleep,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await asyncio.wait_for(asked.wait(), timeout=1.0)
        await clock.wait_for_call(2)
        assert clock.sleep_calls[1] == pytest.approx(0.5 + PERMISSION_GRACE)
        clock.advance(1.0)  # > prompt timeout, < permission budget
        answer.set()
        await clock.wait_for_call(3)
        assert clock.sleep_calls[2] == pytest.approx(0.15)
        stream_gate.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert result.cancelled is False
    assert result.stdout == ""
    assert client.replies == [("per_1", "once", None)]
    assert client.aborted == []


async def test_zero_permission_timeout_never_auto_rejects() -> None:
    """``0`` means the human has no deadline inside the turn (#2 / D4)."""
    clock = _FakeClock()
    asked = asyncio.Event()
    answer = asyncio.Event()
    stream_gate = asyncio.Event()

    async def handler(request: PermissionRequest) -> PermissionDecision:
        asked.set()
        await answer.wait()
        return PermissionDecision(reply="once")

    client = FakeClient(streams=[[_permission(), stream_gate, _idle()]])
    backend = _backend(
        client,
        permission_handler=handler,
        timeout=0.15,
        permission_timeout=0,
        clock=clock,
        sleep=clock.sleep,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await asyncio.wait_for(asked.wait(), timeout=1.0)
        clock.advance(10.0)
        await _yield_to_loop()
        await _yield_to_loop()
        assert not task.done()
        assert client.replies == []
        assert len(clock.sleep_calls) == 1
        assert clock.sleep_calls[0] == pytest.approx(0.15)

        answer.set()
        await _wait_for_replies(client, lambda: client.replies == [("per_1", "once", None)])
        stream_gate.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert result.cancelled is False
    assert client.replies == [("per_1", "once", None)]


async def test_permission_timeout_expiry_rejects_and_notifies_presenters() -> None:
    """The safety net still fires: reject the request and close the dialog."""
    resolved: list[tuple[str, PermissionDecision]] = []

    class _Presenter:
        async def show(self, request: PermissionRequest) -> None:
            return None

        async def resolve(self, request_id: str, decision: PermissionDecision) -> None:
            resolved.append((request_id, decision))

    async def expire_immediately(_: float) -> None:
        return None

    clock = _FakeClock()
    stream_gate = asyncio.Event()
    router = PermissionRouter(
        presenters=[_Presenter()],
        timeout=0.1,
        sleep=expire_immediately,
    )
    client = FakeClient(streams=[[_permission(), stream_gate, _idle()]])
    backend = _backend(
        client,
        permission_handler=router.request_permission,
        timeout=0.5,
        permission_timeout=0.1,
        clock=clock,
        sleep=clock.sleep,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_replies(
            client,
            lambda: client.replies == [("per_1", "reject", TIMEOUT_MESSAGE)],
        )
        stream_gate.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert result.stdout == ""
    assert client.replies == [("per_1", "reject", TIMEOUT_MESSAGE)]
    assert len(resolved) == 1
    assert resolved[0][0] == "per_1"
    assert resolved[0][1].timed_out is True
    assert resolved[0][1].cancelled is False


async def _noop() -> None:
    return None


class _RecordingPresenter:
    """Presenter double that records every request and resolution."""

    def __init__(self) -> None:
        self.shown: list[PermissionRequest] = []
        self.resolved: list[tuple[str, PermissionDecision]] = []
        self.shown_event = asyncio.Event()

    async def show(self, request: PermissionRequest) -> None:
        self.shown.append(request)
        self.shown_event.set()

    async def resolve(self, request_id: str, decision: PermissionDecision) -> None:
        self.resolved.append((request_id, decision))


async def _wait_for_shown(
    presenter: _RecordingPresenter,
    count: int,
    *,
    timeout: float = 1.0,
) -> None:
    async def waiter() -> None:
        while len(presenter.shown) < count:
            presenter.shown_event.clear()
            if len(presenter.shown) >= count:
                return
            await presenter.shown_event.wait()

    await asyncio.wait_for(waiter(), timeout=timeout)


async def _wait_for_replies(
    client: FakeClient,
    predicate: Callable[[], bool],
    *,
    timeout: float = 1.0,
) -> None:
    async def waiter() -> None:
        while not predicate():
            client.reply_event.clear()
            if predicate():
                return
            await client.reply_event.wait()

    await asyncio.wait_for(waiter(), timeout=timeout)


async def _settle_pending_for_cleanup(
    router: PermissionRouter, presenter: _RecordingPresenter
) -> None:
    """Unblock any dialog left open so a failing test never leaks a task."""
    for request in presenter.shown:
        await router.resolve_from_ui(request.id, PermissionDecision(reply="reject"))


async def test_terminal_event_with_one_pending_permission_ends_the_turn() -> None:
    """N4: a terminal event must end the turn, not wait for an answer forever."""
    presenter = _RecordingPresenter()
    router = PermissionRouter(presenters=[presenter], timeout=0)
    client = FakeClient(streams=[[_permission("per_1"), _Hang(), _idle()]])
    backend = _backend(
        client,
        permission_handler=router.request_permission,
        timeout=5,
        permission_timeout=0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_shown(presenter, 1)
        started = asyncio.get_running_loop().time()
        client.release()
        result = await asyncio.wait_for(task, timeout=1)
        elapsed = asyncio.get_running_loop().time() - started
    finally:
        await _settle_pending_for_cleanup(router, presenter)
        if not task.done():
            backend.cancel()
            with contextlib.suppress(BaseException):
                await task

    assert elapsed < 1.0
    assert result.cancelled is False
    assert client.aborted == []
    assert router.pending_count == 0
    assert len(presenter.resolved) == 1
    request_id, decision = presenter.resolved[0]
    assert request_id == "per_1"
    assert decision.reply == "reject"
    assert decision.message == TURN_ENDED_MESSAGE
    assert decision.cancelled is True
    assert decision.turn_ended is True
    assert decision.timed_out is False


async def test_terminal_event_with_four_pending_permissions_ends_the_turn() -> None:
    """N4: four open dialogs must all settle when the turn terminates."""
    presenter = _RecordingPresenter()
    router = PermissionRouter(presenters=[presenter], timeout=0)
    request_ids = ["per_1", "per_2", "per_3", "per_4"]
    client = FakeClient(
        streams=[
            [
                *(_permission(request_id) for request_id in request_ids),
                _Hang(),
                _idle(),
            ]
        ]
    )
    backend = _backend(
        client,
        permission_handler=router.request_permission,
        timeout=5,
        permission_timeout=0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_shown(presenter, len(request_ids))
        started = asyncio.get_running_loop().time()
        client.release()
        result = await asyncio.wait_for(task, timeout=1)
        elapsed = asyncio.get_running_loop().time() - started
    finally:
        await _settle_pending_for_cleanup(router, presenter)
        if not task.done():
            backend.cancel()
            with contextlib.suppress(BaseException):
                await task

    assert elapsed < 1.0
    assert result.cancelled is False
    assert client.aborted == []
    assert router.pending_count == 0
    assert {request_id for request_id, _ in presenter.resolved} == set(request_ids)
    assert len(presenter.resolved) == len(request_ids)
    for _, decision in presenter.resolved:
        assert decision.reply == "reject"
        assert decision.message == TURN_ENDED_MESSAGE
        assert decision.cancelled is True
        assert decision.turn_ended is True
        assert decision.timed_out is False


async def test_four_concurrent_permissions_are_all_resolved() -> None:
    """The real scenario: four dialogs open at once, answered out of order.

    Drives the backend's real dispatch through the real ``PermissionRouter``
    with fake presenters. The answers arrive mixed — one alone, then two in the
    same tick, then the last — so it also exercises the multi-settle branch.
    Every request gets its own reply, the router ends empty, and the turn
    completes without an abort or a hang.
    """
    presenter = _RecordingPresenter()
    router = PermissionRouter(presenters=[presenter], timeout=0)
    request_ids = ["per_1", "per_2", "per_3", "per_4"]
    client = FakeClient(
        streams=[
            [
                *(_permission(request_id) for request_id in request_ids),
                _Hang(),
                _idle(),
            ]
        ]
    )
    backend = _backend(
        client,
        permission_handler=router.request_permission,
        timeout=5,
        permission_timeout=0,
    )
    decisions = {
        "per_1": PermissionDecision(reply="always"),
        "per_2": PermissionDecision(reply="once"),
        "per_3": PermissionDecision(reply="reject"),
        "per_4": PermissionDecision(reply="once"),
    }

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_shown(presenter, len(request_ids))

        # 1) Answer one dialog on its own.
        assert await router.resolve_from_ui("per_2", decisions["per_2"]) is True
        await _wait_for_replies(client, lambda: ("per_2", "once", None) in client.replies)
        assert not task.done(), "the turn must survive with dialogs still pending"

        # 2) Answer two dialogs in the same tick.
        resolved = await asyncio.gather(
            router.resolve_from_ui("per_4", decisions["per_4"]),
            router.resolve_from_ui("per_1", decisions["per_1"]),
        )
        assert list(resolved) == [True, True]
        await _wait_for_replies(
            client,
            lambda: (
                ("per_1", "always", None) in client.replies
                and ("per_4", "once", None) in client.replies
            ),
        )
        assert not task.done(), "the turn must survive while per_3 is still pending"

        # 3) Answer the last one.
        assert await router.resolve_from_ui("per_3", decisions["per_3"]) is True
        await _wait_for_replies(client, lambda: ("per_3", "reject", None) in client.replies)

        client.release()
        result = await asyncio.wait_for(task, timeout=2)
    finally:
        await _settle_pending_for_cleanup(router, presenter)
        if not task.done():
            backend.cancel()
            with contextlib.suppress(BaseException):
                await task

    assert result.cancelled is False
    assert client.aborted == []
    assert router.pending_count == 0
    assert sorted(client.replies) == sorted(
        (request_id, decision.reply, None) for request_id, decision in decisions.items()
    )
    assert [request.id for request in presenter.shown] == request_ids
    assert {request_id for request_id, _ in presenter.resolved} == set(request_ids)
    assert len(presenter.resolved) == len(request_ids)


async def test_same_tick_sse_item_is_returned_instead_of_lost() -> None:
    """N3: an SSE item that lands the same tick a permission settles survives.

    ``_wait_with_permission`` cancels the ``queue.get`` getter; if the item
    already arrived, the getter completed before cancellation and its result
    must be returned instead of ``_PERMISSION_SETTLED``.
    """
    backend = _backend(FakeClient())
    queue: asyncio.Queue[object] = asyncio.Queue()
    item = _idle()
    await queue.put(item)
    settled: asyncio.Task[None] = asyncio.create_task(_noop())
    await settled
    pending = {settled}

    result = await backend._wait_with_permission(queue, pending, timeout=1)

    assert result is item
    assert pending == set()


async def test_backend_cancel_notifies_the_router_presenters() -> None:
    """End-to-end: backend ``_finish_permissions(cancelled=True)`` → UI notice.

    The original bug was the backend cancelling the handler task and nobody
    telling the presenters. This drives the real chain (backend -> router ->
    ``_resolve_all``) with only a fake client, no live server.
    """
    presenter = _RecordingPresenter()
    router = PermissionRouter(presenters=[presenter], timeout=0)
    client = FakeClient(streams=[[_permission(), _Hang()]])
    backend = _backend(
        client,
        permission_handler=router.request_permission,
        timeout=5,
        permission_timeout=0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    await _wait_for_shown(presenter, 1)

    backend.cancel()
    result = await asyncio.wait_for(task, timeout=2)

    assert result.cancelled is True
    assert router.pending_count == 0
    assert len(presenter.resolved) == 1
    request_id, decision = presenter.resolved[0]
    assert request_id == "per_1"
    assert decision.cancelled is True
    assert decision.timed_out is False


async def test_backend_permission_budget_expiry_is_reported_as_expired(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Defense-in-depth expiry must read as "expired", not "turn interrupted"."""
    presenter = _RecordingPresenter()
    # The router waits forever: only the backend's own budget can fire.
    router = PermissionRouter(presenters=[presenter], timeout=0)
    client = FakeClient(streams=[[_permission(), _Hang()]])
    clock = _FakeClock()
    clock.expire()
    backend = _backend(
        client,
        permission_handler=router.request_permission,
        timeout=5,
        permission_timeout=0.1,
        clock=clock,
        sleep=clock.sleep,
    )

    with (
        caplog.at_level(logging.ERROR),
        pytest.raises(OpenCodeStreamError, match="permiso") as exc_info,
    ):
        await backend.execute(prompt="x", model="openai/gpt", session_id=None)

    # N2: the report must name what the budget actually waited (timeout+grace).
    waited = 0.1 + PERMISSION_GRACE
    assert f"{waited:g}s" in str(exc_info.value)
    timeout_records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "opencode_prompt_timeout"
    ]
    assert len(timeout_records) == 1
    assert vars(timeout_records[0]).get("timeout_s") == pytest.approx(waited)

    assert router.pending_count == 0
    assert len(presenter.resolved) == 1
    _, decision = presenter.resolved[0]
    assert decision.cancelled is True
    assert decision.timed_out is True
    assert decision.turn_ended is False


# ── Permission budget is absolute, not per-wait ────────────────────────────


def test_permission_budget_deadline_arms_once() -> None:
    """The budget must not restart every time a permission settles (#6)."""
    budget = _PermissionBudget(timeout=10.0)

    assert budget.remaining(100.0) == pytest.approx(11.0)  # 10 + grace
    assert budget.remaining(105.0) == pytest.approx(6.0)
    assert budget.remaining(105.5) == pytest.approx(5.5)  # NOT re-armed to 11


def test_permission_budget_is_rearmed_after_the_spell_ends() -> None:
    budget = _PermissionBudget(timeout=10.0)

    assert budget.remaining(100.0) == pytest.approx(11.0)
    budget.clear()
    assert budget.remaining(200.0) == pytest.approx(11.0)


def test_zero_permission_budget_is_infinite() -> None:
    budget = _PermissionBudget(timeout=0)

    assert budget.remaining(100.0) is None
    assert budget.remaining(1_000_000.0) is None


# ── Dedup + reconnect ─────────────────────────────────────────────────────


async def test_repeated_event_ids_are_applied_once() -> None:
    client = FakeClient(
        streams=[[_delta("X", event_id="evt_1"), _delta("X", event_id="evt_1"), _idle()]]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "X"


async def test_reconnect_backoff_reconciles_pending_permissions() -> None:
    requests: list[PermissionRequest] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        requests.append(request)
        return PermissionDecision(reply="once")

    pending = PermissionRequest(
        id="per_reconciled",
        session_id=SID,
        permission="bash",
        patterns=("git push *",),
        metadata={},
        always=(),
        message_id=None,
        call_id=None,
    )
    client = FakeClient(
        streams=[
            OpenCodeUnavailableError("stream dropped"),
            [_delta("recuperado"), _idle()],
        ],
        permissions=[pending],
    )

    reconnect_delays = 0

    async def backoff_sleep(seconds: float) -> None:
        """Let one reconnect backoff elapse; later waits park until cancelled."""
        nonlocal reconnect_delays
        if seconds <= 0.02 and reconnect_delays == 0:
            reconnect_delays += 1
            return
        await asyncio.Event().wait()

    result = await _backend(
        client,
        permission_handler=handler,
        reconnect_initial=0.01,
        reconnect_max=0.02,
        sleep=backoff_sleep,
    ).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "recuperado"
    assert client.stream_count == 2
    assert client.permission_list_calls >= 1
    assert [request.id for request in requests] == ["per_reconciled"]
    assert client.replies == [("per_reconciled", "once", None)]


# -- Directory scoping (regression: silent hang on the wrong workdir) ------

WORKDIR = "C:/conv/project"


async def test_workdir_is_forwarded_to_session_stream_and_prompt() -> None:
    client = FakeClient(streams=[[_delta("ok"), _idle()]])

    result = await _backend(client).execute(
        prompt="x",
        model="openai/gpt",
        session_id=None,
        workdir=WORKDIR,
    )

    assert result.stdout == "ok"
    assert client.directories["create"] == [WORKDIR]
    assert client.directories["stream"] == [WORKDIR]
    assert client.directories["prompt"] == [WORKDIR]


async def test_fallback_and_permission_reply_use_the_same_workdir() -> None:
    async def handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    client = FakeClient(streams=[[_permission(), _idle()]], messages=[])

    result = await _backend(client, permission_handler=handler).execute(
        prompt="x",
        model="openai/gpt",
        session_id=None,
        workdir=WORKDIR,
    )

    assert result.stdout == ""
    assert client.directories["reply"] == [WORKDIR]
    assert client.directories["messages"] == [WORKDIR]


async def test_abort_uses_the_workdir() -> None:
    client = FakeClient(streams=[[_delta("a"), _Hang()]])
    clock = _FakeClock()
    clock.expire()

    with pytest.raises(OpenCodeStreamError):
        await _backend(
            client,
            first_event_timeout=5.0,
            clock=clock,
            sleep=clock.sleep,
        ).execute(
            prompt="x",
            model="openai/gpt",
            session_id=None,
            workdir=WORKDIR,
            timeout=1,
        )

    assert client.directories["abort"] == [WORKDIR]


# -- Bounded setup: never hang silently -----------------------------------


class _NeverConnectClient(FakeClient):
    def stream_events(
        self,
        *,
        on_connect: Any = None,
        directory: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        self.directories["stream"].append(directory)
        return self._never(on_connect)

    async def _never(self, on_connect: Any) -> AsyncIterator[dict[str, Any]]:
        await asyncio.Event().wait()
        yield {}  # pragma: no cover


async def test_sse_connect_timeout_raises_instead_of_hanging() -> None:
    client = _NeverConnectClient()
    clock = _FakeClock()
    clock.expire()
    backend = _backend(client, connect_timeout=0.05, clock=clock, sleep=clock.sleep)

    started = asyncio.get_running_loop().time()
    with pytest.raises(OpenCodeStreamError):
        await backend.execute(prompt="x", model="openai/gpt", session_id=None, workdir=WORKDIR)
    elapsed = asyncio.get_running_loop().time() - started

    assert elapsed < 1.0
    assert client.prompts == []


class _HangingCreateClient(FakeClient):
    async def create_session(self, title: str, *, directory: str | None = None) -> str:
        await asyncio.Event().wait()
        return SID  # pragma: no cover


async def test_create_session_timeout_raises_typed_error() -> None:
    client = _HangingCreateClient()
    clock = _FakeClock()
    clock.expire()
    backend = _backend(client, request_timeout=0.05, clock=clock, sleep=clock.sleep)

    with pytest.raises(OpenCodeUnavailableError) as exc_info:
        await backend.execute(prompt="x", model="openai/gpt", session_id=None)

    assert "0.05s" in str(exc_info.value)


class _HangingPromptClient(FakeClient):
    async def send_prompt(
        self,
        session_id: str,
        prompt: str,
        *,
        model: str,
        agent: str | None = None,
        directory: str | None = None,
    ) -> None:
        self.directories["prompt"].append(directory)
        await asyncio.Event().wait()


async def test_send_prompt_timeout_raises_typed_error() -> None:
    client = _HangingPromptClient(streams=[[_Hang()]])
    clock = _FakeClock()
    clock.expire()
    backend = _backend(client, request_timeout=0.05, clock=clock, sleep=clock.sleep)

    with pytest.raises(OpenCodeUnavailableError) as exc_info:
        await backend.execute(prompt="x", model="openai/gpt", session_id=None, workdir=WORKDIR)

    assert "0.05s" in str(exc_info.value)


async def test_no_event_after_prompt_raises_stream_error() -> None:
    """The old backend waited the full idle timeout (1200s) in silence."""
    client = FakeClient(streams=[[_Hang()]])
    clock = _FakeClock()
    clock.expire()
    backend = _backend(client, first_event_timeout=0.05, clock=clock, sleep=clock.sleep)

    started = asyncio.get_running_loop().time()
    with pytest.raises(OpenCodeStreamError):
        await backend.execute(
            prompt="x",
            model="openai/gpt",
            session_id=None,
            workdir=WORKDIR,
            timeout=5,
        )
    elapsed = asyncio.get_running_loop().time() - started

    assert elapsed < 1.0
    assert client.directories["stream"] == [WORKDIR]
    assert client.directories["prompt"] == [WORKDIR]


# ── F4: on_delta streams confirmed visible text only ──────────────────────


def _collect_deltas() -> tuple[list[str], Any]:
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    return seen, on_delta


async def test_on_delta_streams_confirmed_text_without_tail_truncation() -> None:
    seen, on_delta = _collect_deltas()
    large = "x" * 1000
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _part("p_t", "text", "", message_id="msg_a"),
                _delta(large, part_id="p_t"),
                _delta("tail", part_id="p_t"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == [large, "tail"]
    assert len(seen[0]) == 1000
    assert result.stdout == large + "tail"


async def test_on_delta_never_emits_reasoning_text() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _part("p_r", "reasoning", ""),
                _reasoning_delta("SECRET-THOUGHT", part_id="p_r"),
                _part("p_r", "reasoning", "SECRET-THOUGHT", message_id="msg_a"),
                _part("p_t", "text", "", message_id="msg_a"),
                _delta("VISIBLE", part_id="p_t"),
                _part("p_t", "text", "VISIBLE", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["VISIBLE"]
    assert "SECRET-THOUGHT" not in "".join(seen)
    assert result.stdout == "VISIBLE"


async def test_late_reasoning_metadata_discards_pending_deltas() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _message_updated("msg_a", "assistant"),
                _reasoning_delta("CHAIN-OF-THOUGHT", part_id="p_r"),
                _part("p_r", "reasoning", "", message_id="msg_a"),
                _part("p_t", "text", "", message_id="msg_a"),
                _delta("ANSWER", part_id="p_t"),
                _part("p_t", "text", "ANSWER", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["ANSWER"]
    assert "CHAIN-OF-THOUGHT" not in "".join(seen)
    assert result.stdout == "ANSWER"


async def test_user_prompt_delta_is_never_streamed_even_before_role() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _delta("PROMPT", part_id="p_u"),
                _part("p_u", "text", "PROMPT", message_id="msg_u"),
                _message_updated("msg_u", "user"),
                _part("p_u2", "text", "PROMPT2", message_id="msg_u"),
                _delta("PROMPT2", part_id="p_u2"),
                _message_updated("msg_a", "assistant"),
                _part("p_t", "text", "", message_id="msg_a"),
                _delta("ANSWER", part_id="p_t"),
                _part("p_t", "text", "ANSWER", message_id="msg_a"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["ANSWER"]
    assert "PROMPT" not in "".join(seen)
    assert result.stdout == "ANSWER"


async def test_pending_deltas_flush_in_order_once_part_confirmed_text() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _delta("uno ", part_id="p_t"),
                _delta("dos", part_id="p_t"),
                _part("p_t", "text", ""),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["uno ", "dos"]
    assert result.stdout == "uno dos"


async def test_pending_flush_waits_for_assistant_role_when_message_is_known() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _delta("Hola", part_id="p_t"),
                _part("p_t", "text", "Hola", message_id="msg_a"),
                _message_updated("msg_a", "assistant"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["Hola"]
    assert result.stdout == "Hola"


async def test_pending_delta_buffer_is_bounded_but_final_text_is_intact() -> None:
    seen, on_delta = _collect_deltas()
    big_a = "a" * 10000
    big_b = "b" * 10000
    client = FakeClient(
        streams=[
            [
                _delta(big_a, part_id="p_t"),
                _delta(big_b, part_id="p_t"),
                _part("p_t", "text", ""),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    streamed = "".join(seen)
    assert len(streamed) == PENDING_DELTA_MAX_CHARS
    assert streamed == (big_a + big_b)[:PENDING_DELTA_MAX_CHARS]
    assert result.stdout == big_a + big_b


async def test_authoritative_part_updated_does_not_emit_an_extra_delta() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _part("p_t", "text", ""),
                _delta("Hel", part_id="p_t"),
                _part("p_t", "text", "Hello world"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["Hel"]
    assert result.stdout == "Hello world"


async def test_without_on_delta_text_and_progress_are_unchanged() -> None:
    seen_progress: list[str] = []

    async def progress(text: str) -> None:
        seen_progress.append(text)

    client = FakeClient(streams=[[_part("p_t", "text", ""), _delta("Hola"), _idle()]])

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_progress=progress
    )

    assert result.stdout == "Hola"
    assert seen_progress == ["Hola"]
