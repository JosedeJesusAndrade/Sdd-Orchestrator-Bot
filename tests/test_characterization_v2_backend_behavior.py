"""Characterization: OpenCodeServerBackend v2 behavior (normalized events).

Component/unit coverage of the v2 state machine with a scripted semantic
client: session create/configure ordering, visible text blocks keyed by
``(assistantMessageID, ordinal)``, authoritative ``text.ended``, reasoning/tool
exclusion, ``execution.*``/``idle`` terminals, permission mapping/fail-closed
and reply outcome handling, reconnect reconciliation, and location scoping.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from services.opencode_server.errors import (
    OpenCodeRequestError,
    OpenCodeStreamError,
    OpenCodeUnavailableError,
)
from services.opencode_server_backend import (
    PHASE3_REJECT_MESSAGE,
    OpenCodeServerBackend,
)
from services.permission_router import TURN_ENDED_MESSAGE, PermissionRouter
from services.permissions import PermissionDecision, PermissionRequest
from tests.characterization_fixtures import (
    V2_OTHER_SESSION_ID,
    V2_SESSION_ID,
    V2_WORKDIR,
    v2_execution,
    v2_execution_failed,
    v2_idle,
    v2_permission_asked,
    v2_permission_replied,
    v2_reasoning_delta,
    v2_reasoning_ended,
    v2_server_event,
    v2_text_delta,
    v2_text_ended,
    v2_text_started,
    v2_tool_event,
)

SID = V2_SESSION_ID
OTHER = V2_OTHER_SESSION_ID
WORKDIR = V2_WORKDIR


class _Hang:
    pass


class _Client:
    def __init__(
        self,
        *,
        streams: list[Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
        permissions: list[PermissionRequest] | None = None,
        status: str | None = None,
        reply_results: list[Any] | None = None,
        configure_error: Exception | None = None,
        messages_error: Exception | None = None,
        hang_configure: bool = False,
        session_id: str = SID,
    ) -> None:
        self.session_id = session_id
        self.streams = list(streams or [])
        self.messages = messages if messages is not None else []
        self.permissions = list(permissions or [])
        self.status = status
        self.reply_results = list(reply_results or [])
        self.configure_error = configure_error
        self.messages_error = messages_error
        self.hang_configure = hang_configure
        self.order: list[str] = []
        self.created: list[dict[str, Any]] = []
        self.configured: list[dict[str, Any]] = []
        self.prompts: list[dict[str, Any]] = []
        self.reply_attempts: list[dict[str, Any]] = []
        self.replies: list[tuple[str, str, str | None]] = []
        self.reply_sessions: list[str] = []
        self.aborted: list[str] = []
        self.permission_list_sessions: list[str | None] = []
        self.message_requests: list[dict[str, Any]] = []
        self.status_calls: list[str] = []
        self.stream_count = 0
        self.directory = "C:/default"
        self.directories: dict[str, list[str | None]] = {
            key: []
            for key in (
                "create",
                "configure",
                "stream",
                "prompt",
                "messages",
                "permissions",
                "reply",
                "abort",
                "status",
            )
        }
        self.release_event = asyncio.Event()
        self.reply_event = asyncio.Event()
        self.settle_event = asyncio.Event()
        self.expected_replies: int | None = None
        self.stream_started = asyncio.Event()

    def release(self) -> None:
        self.release_event.set()

    async def create_session(
        self,
        title: str,
        *,
        directory: str | None = None,
        agent: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
    ) -> str:
        self.order.append("create")
        self.created.append(
            {
                "title": title,
                "directory": directory,
                "agent": agent,
                "model": model,
                "session_id": session_id,
            }
        )
        self.directories["create"].append(directory)
        return self.session_id

    async def configure_session(
        self,
        session_id: str,
        *,
        model: str,
        agent: str | None = None,
        directory: str | None = None,
    ) -> None:
        self.order.append("configure")
        self.configured.append(
            {
                "session_id": session_id,
                "model": model,
                "agent": agent,
                "directory": directory,
            }
        )
        self.directories["configure"].append(directory)
        if self.hang_configure:
            await asyncio.Event().wait()
        if self.configure_error is not None:
            raise self.configure_error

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
                await self.release_event.wait()
            elif isinstance(item, asyncio.Event):
                await item.wait()
            elif isinstance(item, Exception):
                raise item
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
        self.prompts.append(
            {
                "session_id": session_id,
                "prompt": prompt,
                "model": model,
                "agent": agent,
                "directory": directory,
            }
        )
        self.directories["prompt"].append(directory)

    async def get_messages(
        self,
        session_id: str,
        limit: int = 50,
        *,
        directory: str | None = None,
    ) -> list[dict[str, Any]]:
        self.message_requests.append(
            {"session_id": session_id, "limit": limit, "directory": directory}
        )
        self.directories["messages"].append(directory)
        if self.messages_error is not None:
            raise self.messages_error
        return self.messages

    async def get_session_status(
        self,
        session_id: str,
        *,
        directory: str | None = None,
    ) -> str | None:
        self.status_calls.append(session_id)
        self.directories["status"].append(directory)
        return self.status

    async def list_permissions(
        self,
        *,
        session_id: str | None = None,
        directory: str | None = None,
    ) -> list[PermissionRequest]:
        self.permission_list_sessions.append(session_id)
        self.directories["permissions"].append(directory)
        return list(self.permissions)

    async def reply_permission(
        self,
        request_id: str,
        reply: str,
        message: str | None = None,
        *,
        session_id: str = "",
        directory: str | None = None,
    ) -> bool:
        attempt = {
            "request_id": request_id,
            "reply": reply,
            "message": message,
            "session_id": session_id,
            "directory": directory,
        }
        self.reply_attempts.append(attempt)
        self.reply_sessions.append(session_id)
        self.directories["reply"].append(directory)
        self.reply_event.set()
        if self.reply_results:
            outcome = self.reply_results.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            if not outcome:
                return False
        self.replies.append((request_id, reply, message))
        if self.expected_replies is not None and len(self.replies) >= self.expected_replies:
            self.settle_event.set()
        return True

    async def abort(self, session_id: str, *, directory: str | None = None) -> bool:
        self.aborted.append(session_id)
        self.directories["abort"].append(directory)
        return True


def _backend(client: _Client, **kwargs: Any) -> OpenCodeServerBackend:
    kwargs.setdefault("progress_interval", 0.0)
    return OpenCodeServerBackend(client, **kwargs)  # type: ignore[arg-type]


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0
        self._gate = asyncio.Event()

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        del seconds
        await self._gate.wait()

    def expire(self) -> None:
        self._gate.set()


async def _wait_until(predicate: Any, *, timeout: float = 1.0) -> None:
    async def waiter() -> None:
        while not predicate():
            await asyncio.sleep(0)

    await asyncio.wait_for(waiter(), timeout=timeout)


async def _cancel(backend: OpenCodeServerBackend, task: asyncio.Task[Any]) -> None:
    if task.done():
        return
    backend.cancel()
    with contextlib.suppress(BaseException):
        await asyncio.wait_for(task, timeout=1.0)


async def test_new_session_create_carries_title_location_model_agent_and_order() -> None:
    client = _Client(streams=[[v2_text_delta("ok"), v2_idle()]])

    result = await _backend(client).execute(
        prompt="P" * 90,
        model="deepseek/deepseek-flash",
        session_id=None,
        agent="sdd-orchestrator",
        workdir=WORKDIR,
    )

    assert client.order[:3] == ["create", "stream", "prompt"]
    assert client.created == [
        {
            "title": "P" * 60,
            "directory": WORKDIR,
            "agent": "sdd-orchestrator",
            "model": "deepseek/deepseek-flash",
            "session_id": None,
        }
    ]
    assert "configure" not in client.order
    assert result.stdout == "ok"
    assert result.session_id == SID


async def test_explicit_configure_failure_is_fatal_and_never_prompts() -> None:
    client = _Client(
        streams=[[v2_text_delta("nunca"), v2_idle()]],
        configure_error=OpenCodeRequestError("switch failed", status_code=400),
    )

    with pytest.raises(OpenCodeRequestError):
        await _backend(client).execute(
            prompt="hola",
            model="openai/gpt-5",
            session_id=SID,
            agent="build",
        )

    assert client.order[:2] == ["stream", "configure"]
    assert client.prompts == []
    assert client.stream_count == 1


async def test_explicit_configure_timeout_is_typed_and_never_prompts() -> None:
    clock = _FakeClock()
    clock.expire()
    client = _Client(hang_configure=True)
    backend = _backend(client, request_timeout=0.05, clock=clock, sleep=clock.sleep)

    with pytest.raises(OpenCodeUnavailableError, match="0.05s"):
        await backend.execute(prompt="hola", model="openai/gpt-5", session_id=SID)

    assert client.prompts == []


async def test_visible_blocks_keyed_by_message_and_ordinal_with_authoritative_ended() -> None:
    deltas: list[str] = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    client = _Client(
        streams=[
            [
                v2_text_started(message_id="m1", ordinal=0),
                v2_text_delta("Hel", message_id="m1", ordinal=0),
                v2_text_delta("Ex", message_id="m2", ordinal=0),
                v2_text_delta("lo", message_id="m1", ordinal=0),
                v2_text_ended("Hello", message_id="m1", ordinal=0),
                v2_text_delta("LATE", message_id="m1", ordinal=0),
                v2_text_ended("OTRO", message_id="m1", ordinal=0),
                v2_text_delta("!", message_id="m2", ordinal=1),
                v2_execution("session.execution.succeeded", session_id=SID),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x",
        model="openai/gpt",
        session_id=SID,
        on_delta=on_delta,
    )

    assert deltas == ["Hel", "\n\nEx", "lo", "\n\n!"]
    assert result.stdout == "Hello\n\nEx\n\n!"


async def test_reasoning_tool_step_never_reach_text_deltas_or_progress() -> None:
    deltas: list[str] = []
    progress: list[str] = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    async def on_progress(text: str) -> None:
        progress.append(text)

    client = _Client(
        streams=[
            [
                v2_reasoning_delta("SECRET", message_id="m1", ordinal=0),
                v2_reasoning_ended("SECRET", message_id="m1", ordinal=0),
                v2_tool_event("session.tool.called", session_id=SID),
                v2_tool_event("session.tool.succeeded", session_id=SID),
                v2_server_event("session.step.started", {}, session_id=SID),
                v2_server_event("session.shell.started", {}, session_id=SID),
                v2_server_event("session.inbox.delivered", {}, session_id=SID),
                v2_server_event("session.compaction.started", {}, session_id=SID),
                v2_text_started(message_id="m1", ordinal=0),
                v2_text_delta("VISIBLE", message_id="m1", ordinal=0),
                v2_text_ended("VISIBLE", message_id="m1", ordinal=0),
                v2_execution("session.execution.succeeded", session_id=SID),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x",
        model="openai/gpt",
        session_id=SID,
        on_delta=on_delta,
        on_progress=on_progress,
    )

    assert deltas == ["VISIBLE"]
    assert progress == ["VISIBLE"]
    assert result.stdout == "VISIBLE"
    assert "SECRET" not in result.stdout
    assert "ruido" not in result.stdout


async def test_execution_error_interrupted_and_late_events() -> None:
    failed = _Client(streams=[[v2_execution_failed("quota exceeded", session_id=SID)]])
    with pytest.raises(OpenCodeStreamError, match="quota exceeded"):
        await _backend(failed).execute(prompt="x", model="m/n", session_id=SID)

    structured = _Client(
        streams=[
            [
                v2_server_event(
                    "session.execution.failed",
                    {"error": {"data": {"message": "fallo estructurado"}}},
                    session_id=SID,
                )
            ]
        ]
    )
    with pytest.raises(OpenCodeStreamError, match="fallo estructurado"):
        await _backend(structured).execute(prompt="x", model="m/n", session_id=SID)

    interrupted = _Client(
        streams=[
            [
                v2_text_delta("parcial", session_id=SID),
                v2_execution("session.execution.interrupted", session_id=SID),
            ]
        ]
    )
    result = await _backend(interrupted).execute(prompt="x", model="m/n", session_id=SID)
    assert result.cancelled is True
    assert interrupted.aborted == []

    late = _Client(
        streams=[
            [
                v2_text_delta("ok", session_id=SID),
                v2_execution("session.execution.succeeded", session_id=SID),
                v2_text_delta("tarde", session_id=SID),
                v2_execution_failed("tarde", session_id=SID),
                v2_idle(session_id=SID),
            ]
        ]
    )
    result = await _backend(late).execute(prompt="x", model="m/n", session_id=SID)
    assert result.stdout == "ok"


async def test_session_filtering_and_unknown_events_are_tolerated() -> None:
    client = _Client(
        streams=[
            [
                v2_text_delta("AJENO", session_id=OTHER),
                v2_execution("session.execution.succeeded", session_id=OTHER),
                v2_permission_asked("per_other", session_id=OTHER),
                v2_server_event("session.custom.unknown", {"x": 1}, session_id=SID),
                v2_server_event("session.text.delta", {"assistantMessageID": "m1"}, session_id=SID),
                v2_text_delta("propio", session_id=SID),
                v2_execution("session.execution.succeeded", session_id=SID),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="m/n", session_id=SID)

    assert result.stdout == "propio"
    assert client.reply_attempts == []
    assert "AJENO" not in result.stdout


async def test_permission_maps_v2_fields_and_replies_with_session_id() -> None:
    seen: list[PermissionRequest] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        seen.append(request)
        return PermissionDecision(reply="always", message="ok")

    client = _Client(
        streams=[[v2_permission_asked("per_1", session_id=None, message="¿Permitir?")]]
    )
    client.expected_replies = 1
    client.streams[0].extend(
        [
            client.settle_event,
            v2_execution("session.execution.succeeded", session_id=SID),
        ]
    )

    result = await _backend(client, permission_handler=handler).execute(
        prompt="x",
        model="m/n",
        session_id=SID,
        workdir=WORKDIR,
    )

    assert seen == [
        PermissionRequest(
            id="per_1",
            session_id=SID,
            permission="bash",
            patterns=("git commit *",),
            metadata={"command": "git commit -m x"},
            always=("git commit *",),
            message_id="msg_1",
            call_id="call_1",
            message="¿Permitir?",
        )
    ]
    assert client.reply_attempts == [
        {
            "request_id": "per_1",
            "reply": "always",
            "message": "ok",
            "session_id": SID,
            "directory": WORKDIR,
        }
    ]
    assert result.permission_reply_not_accepted is False


async def test_permission_fail_closed_and_wire_false_is_not_accepted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # No handler -> reject immediately (fail closed).
    class _RejectingClient(_Client):
        async def reply_permission(
            self,
            request_id: str,
            reply: str,
            message: str | None = None,
            *,
            session_id: str = "",
            directory: str | None = None,
        ) -> bool:
            # For no-handler path, record only the explicit reject.
            self.reply_attempts.append(
                {
                    "request_id": request_id,
                    "reply": reply,
                    "message": message,
                    "session_id": session_id,
                    "directory": directory,
                }
            )
            return True

    no_handler = _RejectingClient(
        streams=[[v2_permission_asked("per_1", session_id=SID), v2_idle()]]
    )
    result = await _backend(no_handler).execute(prompt="x", model="m/n", session_id=SID)
    assert result.stdout == ""
    assert [(a["request_id"], a["reply"], a["message"]) for a in no_handler.reply_attempts] == [
        ("per_1", "reject", PHASE3_REJECT_MESSAGE)
    ]

    async def raising_handler(request: PermissionRequest) -> PermissionDecision:
        raise RuntimeError("boom")

    error_client = _Client(streams=[[v2_permission_asked("per_1", session_id=SID)]])
    error_client.streams[0].extend(
        [error_client.reply_event, v2_execution("session.execution.succeeded", session_id=SID)]
    )
    result = await _backend(error_client, permission_handler=raising_handler).execute(
        prompt="x", model="m/n", session_id=SID
    )
    assert [(r[0], r[1]) for r in error_client.replies] == [("per_1", "reject")]
    assert result.permission_reply_not_accepted is False

    async def approving_handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    false_client = _Client(
        streams=[[v2_permission_asked("per_1", session_id=SID)]],
        reply_results=[False],
    )
    false_client.streams[0].extend(
        [false_client.reply_event, v2_execution("session.execution.succeeded", session_id=SID)]
    )
    with caplog.at_level(logging.ERROR):
        result = await _backend(false_client, permission_handler=approving_handler).execute(
            prompt="x", model="m/n", session_id=SID
        )
    assert false_client.replies == []
    assert len(false_client.reply_attempts) == 1
    assert result.permission_reply_not_accepted is True
    assert any(
        getattr(record, "event", "") == "permission_reply_not_accepted" for record in caplog.records
    )


async def test_reconnect_redispatches_permission_after_definitive_non_accepted_reply() -> None:
    handler_calls: list[str] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        handler_calls.append(request.id)
        return PermissionDecision(reply="once")

    pending = PermissionRequest(
        id="per_retry",
        session_id=SID,
        permission="bash",
        patterns=("rm *",),
        metadata={},
        always=(),
        message_id=None,
        call_id=None,
    )
    client = _Client(
        streams=[[OpenCodeUnavailableError("gap1")], None, None],
        permissions=[pending],
        reply_results=[False, True],
        status="busy",
    )
    client.expected_replies = 1
    client.streams[1] = [client.reply_event, OpenCodeUnavailableError("gap2")]
    client.streams[2] = [
        client.settle_event,
        v2_execution("session.execution.succeeded", session_id=SID),
    ]

    result = await asyncio.wait_for(
        _backend(
            client,
            permission_handler=handler,
            reconnect_initial=0.0,
            reconnect_max=0.0,
        ).execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR, timeout=1.5),
        timeout=5.0,
    )

    assert handler_calls == ["per_retry", "per_retry"]
    assert len(client.reply_attempts) == 2
    assert client.replies == [("per_retry", "once", None)]
    assert result.permission_reply_not_accepted is True


async def test_permission_replied_cancels_pending_without_approving_and_duplicates_are_idempotent() -> (
    None
):
    shown: list[PermissionRequest] = []
    resolved: list[tuple[str, PermissionDecision]] = []
    shown_event = asyncio.Event()

    class _Presenter:
        async def show(self, request: PermissionRequest) -> None:
            shown.append(request)
            shown_event.set()

        async def resolve(self, request_id: str, decision: PermissionDecision) -> None:
            resolved.append((request_id, decision))

    router = PermissionRouter(presenters=[_Presenter()], timeout=0)
    gate = asyncio.Event()
    client = _Client(
        streams=[
            [
                v2_permission_asked("per_1", session_id=SID),
                v2_permission_asked("per_1", session_id=SID),
                gate,
                v2_permission_replied("per_1", session_id=SID),
                v2_execution("session.execution.succeeded", session_id=SID),
            ]
        ]
    )
    backend = _backend(client, permission_handler=router.request_permission)

    task = asyncio.create_task(
        backend.execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR)
    )
    try:
        await asyncio.wait_for(shown_event.wait(), timeout=1.0)
        await _wait_until(lambda: len(shown) == 1)
        gate.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel(backend, task)

    await _wait_until(lambda: router.pending_count == 0 and len(resolved) == 1)
    assert len(shown) == 1
    assert client.replies == []
    assert client.reply_attempts == []
    assert len(resolved) == 1
    assert resolved[0][0] == "per_1"
    assert resolved[0][1].reply == "reject"
    assert resolved[0][1].message == TURN_ENDED_MESSAGE
    assert result.cancelled is False


async def test_idle_ignored_with_pending_permission_and_active_busy() -> None:
    shown = asyncio.Event()
    answer = asyncio.Event()

    async def handler(request: PermissionRequest) -> PermissionDecision:
        shown.set()
        await answer.wait()
        return PermissionDecision(reply="once")

    release = asyncio.Event()
    client = _Client(
        streams=[
            [
                v2_permission_asked("per_1", session_id=SID),
                v2_idle(session_id=SID),
                release,
                v2_execution("session.execution.succeeded", session_id=SID),
            ]
        ],
        status="busy",
    )
    backend = _backend(client, permission_handler=handler)
    task = asyncio.create_task(
        backend.execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR)
    )
    try:
        await asyncio.wait_for(shown.wait(), timeout=1.0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not task.done()
        answer.set()
        await _wait_until(lambda: client.replies == [("per_1", "once", None)])
        release.set()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel(backend, task)

    assert result.stdout == ""
    assert result.cancelled is False
    assert client.aborted == []


async def test_idle_terminal_only_after_active_probe_not_busy() -> None:
    busy = _Client(
        streams=[[v2_text_delta("a", session_id=SID), v2_idle(session_id=SID)]],
        status="busy",
    )
    busy_backend = _backend(busy)
    task = asyncio.create_task(
        busy_backend.execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR)
    )
    try:
        await _wait_until(lambda: bool(busy.status_calls), timeout=1.0)
        assert busy.status_calls[0] == SID
        # Busy active map keeps the turn open (no terminal yet).
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        await _cancel(busy_backend, task)

    idle = _Client(
        streams=[[v2_text_delta("a", session_id=SID), v2_idle(session_id=SID)]],
        status="idle",
    )
    result = await _backend(idle).execute(prompt="x", model="m/n", session_id=SID)
    assert result.stdout == "a"
    assert idle.status_calls
    assert all(call == SID for call in idle.status_calls)


async def test_reconnect_gap_busy_keeps_turn_and_recovers_permissions_and_text() -> None:
    deltas: list[str] = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    seen_permissions: list[str] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        seen_permissions.append(request.id)
        return PermissionDecision(reply="once")

    pending_match = PermissionRequest(
        id="per_match",
        session_id=SID,
        permission="bash",
        patterns=("git push *",),
        metadata={},
        always=(),
        message_id=None,
        call_id=None,
    )
    pending_other = PermissionRequest(
        id="per_other",
        session_id=OTHER,
        permission="bash",
        patterns=("rm *",),
        metadata={},
        always=(),
        message_id=None,
        call_id=None,
    )
    client = _Client(
        streams=[
            [v2_text_delta("Parcial", session_id=SID), OpenCodeUnavailableError("gap")],
            [
                v2_text_delta(" final", session_id=SID),
                v2_text_ended("Parcial final", session_id=SID),
            ],
        ],
        permissions=[pending_match, pending_other],
        status="busy",
    )
    client.expected_replies = 1
    client.streams[1].extend(
        [
            client.settle_event,
            v2_execution("session.execution.succeeded", session_id=SID),
        ]
    )

    result = await _backend(
        client,
        permission_handler=handler,
        reconnect_initial=0.0,
        reconnect_max=0.0,
    ).execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR, on_delta=on_delta)

    assert result.stdout == "Parcial final"
    assert result.cancelled is False
    assert deltas == ["Parcial", " final"]
    assert client.stream_count >= 2
    assert client.aborted == []
    assert seen_permissions == ["per_match"]
    assert client.reply_attempts[0]["session_id"] == SID
    assert client.permission_list_sessions
    assert all(session == SID for session in client.permission_list_sessions)
    assert client.directories["permissions"] == [WORKDIR] * len(client.permission_list_sessions)


async def test_reconnect_idle_recovers_final_text_without_emitting_deltas() -> None:
    deltas: list[str] = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    client = _Client(
        streams=[[v2_text_delta("Parcial", session_id=SID), OpenCodeUnavailableError("gap")]],
        status="idle",
        messages=[
            {
                "info": {"id": "m1", "role": "assistant", "time": {"created": 5}},
                "parts": [{"type": "text", "text": "Recuperado completo"}],
            }
        ],
    )

    result = await _backend(
        client,
        reconnect_initial=0.0,
        reconnect_max=0.0,
    ).execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR, on_delta=on_delta)

    assert result.stdout == "Recuperado completo"
    assert deltas == ["Parcial"]
    assert client.aborted == []
    assert client.message_requests
    assert all(req["limit"] == 50 for req in client.message_requests)
    assert all(req["directory"] == WORKDIR for req in client.message_requests)


async def test_reconnect_idle_with_messages_failure_does_not_fabricate_text() -> None:
    client = _Client(
        streams=[OpenCodeUnavailableError("stream died")],
        status="idle",
        messages_error=OpenCodeUnavailableError("messages unavailable"),
    )

    result = await _backend(
        client,
        reconnect_initial=0.0,
        reconnect_max=0.0,
        first_event_timeout=5.0,
    ).execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR)

    assert result.stdout == ""
    assert result.returncode == 1
    assert "stream died" in result.stderr


async def test_location_scoping_for_configure_prompt_permissions_messages_and_reply() -> None:
    async def handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    client = _Client(streams=[[v2_permission_asked("per_1", session_id=SID)]])
    client.streams[0].extend(
        [
            client.reply_event,
            v2_execution("session.execution.succeeded", session_id=SID),
        ]
    )
    result = await _backend(client, permission_handler=handler).execute(
        prompt="x",
        model="m/n",
        session_id=SID,
        agent="build",
        workdir=WORKDIR,
    )

    assert result.stdout == ""
    assert client.directories["configure"] == [WORKDIR]
    assert client.directories["prompt"] == [WORKDIR]
    assert client.directories["stream"] == [WORKDIR]
    assert client.directories["reply"] == [WORKDIR]
    assert client.directories["messages"] == [WORKDIR]

    idle_client = _Client(streams=[[v2_text_delta("ok", session_id=SID), v2_idle(session_id=SID)]])
    idle_result = await _backend(idle_client).execute(
        prompt="x",
        model="m/n",
        session_id=SID,
        workdir=WORKDIR,
    )
    assert idle_result.stdout == "ok"
    assert idle_client.directories["status"]
    assert all(entry == WORKDIR for entry in idle_client.directories["status"])


async def test_cancel_is_idempotent_and_interrupts_with_workdir() -> None:
    client = _Client(streams=[[v2_text_delta("parcial", session_id=SID), _Hang()]])
    backend = _backend(client)
    task = asyncio.create_task(
        backend.execute(prompt="x", model="m/n", session_id=SID, workdir=WORKDIR)
    )
    try:
        await asyncio.wait_for(client.stream_started.wait(), timeout=1.0)
        backend.cancel()
        backend.cancel()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel(backend, task)

    assert result.cancelled is True
    assert client.aborted == [SID]
    assert client.directories["abort"] == [WORKDIR]
