"""Characterization: OpenCodeServerBackend domain contract (v2 events).

Complements the existing backend suite with behavior gaps likely touched by the
v2 migration: create/configure model/agent forwarding at the client seam,
session title prefix, early session-id sink, multi-block final text,
error-message extraction, fallback text selection, full v2 permission mapping +
reconnect scoping, and manager readiness reset.

All wire payloads come from ``tests/characterization_fixtures.py`` (v2 SSE).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from services.opencode_server.errors import OpenCodeStreamError, OpenCodeUnavailableError
from services.opencode_server_backend import OpenCodeServerBackend
from services.permissions import PermissionDecision, PermissionRequest
from tests.characterization_fixtures import (
    V2_OTHER_SESSION_ID,
    V2_SESSION_ID,
    V2_WORKDIR,
    v2_execution,
    v2_execution_failed,
    v2_idle,
    v2_permission_asked,
    v2_text_delta,
)


class _Client:
    """Scripted transport double recording every client-seam call."""

    def __init__(
        self,
        *,
        streams: list[Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
        permissions: list[PermissionRequest] | None = None,
    ) -> None:
        self.session_id = V2_SESSION_ID
        self.streams = list(streams or [])
        self.messages = list(messages or [])
        self.permissions = list(permissions or [])
        self.order: list[str] = []
        self.created_titles: list[str] = []
        self.prompts: list[dict[str, Any]] = []
        self.replies: list[tuple[str, str, str | None]] = []
        self.reply_sessions: list[str] = []
        self.aborted: list[str] = []
        self.permission_list_calls = 0
        self.permission_list_sessions: list[str | None] = []
        self.stream_count = 0
        self.directory = "C:/default"
        self.created: list[dict[str, Any]] = []
        self.configured: list[dict[str, Any]] = []
        self.settle_event = asyncio.Event()
        self.expected_replies: int | None = None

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
        self.created_titles.append(title)
        self.created.append(
            {
                "title": title,
                "directory": directory,
                "agent": agent,
                "model": model,
                "session_id": session_id,
            }
        )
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

    def stream_events(
        self,
        *,
        on_connect: Any = None,
        directory: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        return self._stream(on_connect)

    async def _stream(self, on_connect: Any) -> AsyncIterator[dict[str, Any]]:
        self.order.append("stream")
        self.stream_count += 1
        script = self.streams.pop(0) if self.streams else []
        if on_connect is not None:
            on_connect()
        if isinstance(script, Exception):
            raise script
        for item in script:
            if isinstance(item, asyncio.Event):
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
        self.prompts.append(
            {
                "session_id": session_id,
                "prompt": prompt,
                "model": model,
                "agent": agent,
                "directory": directory,
            }
        )

    async def get_messages(
        self,
        session_id: str,
        limit: int = 50,
        *,
        directory: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.messages

    async def get_session_status(
        self,
        session_id: str,
        *,
        directory: str | None = None,
    ) -> str | None:
        return None

    async def list_permissions(
        self,
        *,
        session_id: str | None = None,
        directory: str | None = None,
    ) -> list[PermissionRequest]:
        self.permission_list_calls += 1
        self.permission_list_sessions.append(session_id)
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
        self.replies.append((request_id, reply, message))
        self.reply_sessions.append(session_id)
        if self.expected_replies is not None and len(self.replies) >= self.expected_replies:
            self.settle_event.set()
        return True

    async def abort(self, session_id: str, *, directory: str | None = None) -> bool:
        self.aborted.append(session_id)
        return True


def _backend(client: _Client, **kwargs: Any) -> OpenCodeServerBackend:
    kwargs.setdefault("progress_interval", 0.0)
    return OpenCodeServerBackend(client, **kwargs)  # type: ignore[arg-type]


async def test_new_session_uses_prompt_prefix_title_and_forwards_model_agent() -> None:
    prompt = "P" * 80
    client = _Client(streams=[[v2_text_delta("ok"), v2_idle()]])

    result = await _backend(client).execute(
        prompt=prompt,
        model="deepseek/deepseek-flash",
        session_id=None,
        agent="sdd-orchestrator",
        workdir=V2_WORKDIR,
    )

    assert client.created_titles == [prompt[:60]]
    assert len(client.created_titles[0]) == 60
    assert client.created == [
        {
            "title": prompt[:60],
            "directory": V2_WORKDIR,
            "agent": "sdd-orchestrator",
            "model": "deepseek/deepseek-flash",
            "session_id": None,
        }
    ]
    assert client.order[:3] == ["create", "stream", "prompt"]
    assert client.prompts == [
        {
            "session_id": V2_SESSION_ID,
            "prompt": prompt,
            "model": "deepseek/deepseek-flash",
            "agent": "sdd-orchestrator",
            "directory": V2_WORKDIR,
        }
    ]
    assert result.stdout == "ok"
    assert result.session_id == V2_SESSION_ID


async def test_explicit_session_forwards_model_without_agent_and_skips_create() -> None:
    client = _Client(streams=[[v2_text_delta("ok"), v2_idle()]])

    result = await _backend(client).execute(
        prompt="hola",
        model="openai/gpt-5",
        session_id=V2_SESSION_ID,
        agent=None,
    )

    assert client.created_titles == []
    assert "create" not in client.order
    assert client.order[:3] == ["stream", "configure", "prompt"]
    assert client.configured == [
        {
            "session_id": V2_SESSION_ID,
            "model": "openai/gpt-5",
            "agent": None,
            "directory": None,
        }
    ]
    assert client.prompts[0]["session_id"] == V2_SESSION_ID
    assert client.prompts[0]["model"] == "openai/gpt-5"
    assert client.prompts[0]["agent"] is None
    assert result.session_id == V2_SESSION_ID


async def test_session_id_sink_fires_after_create_and_before_prompt() -> None:
    order: list[str] = []
    seen: list[str] = []
    client = _Client(streams=[[v2_text_delta("ok"), v2_idle()]])
    backend = _backend(client)

    async def sink(session_id: str) -> None:
        order.append("sink")
        seen.append(session_id)

    # ``client.order`` records create/stream/prompt; mirror them into one list.
    original_create = client.create_session
    original_prompt = client.send_prompt

    async def create_session(
        title: str,
        *,
        directory: str | None = None,
        agent: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
    ) -> str:
        result = await original_create(
            title,
            directory=directory,
            agent=agent,
            model=model,
            session_id=session_id,
        )
        order.append("create")
        return result

    async def send_prompt(
        session_id: str,
        prompt: str,
        *,
        model: str,
        agent: str | None = None,
        directory: str | None = None,
    ) -> None:
        order.append("prompt")
        await original_prompt(session_id, prompt, model=model, agent=agent, directory=directory)

    client.create_session = create_session  # type: ignore[method-assign]
    client.send_prompt = send_prompt  # type: ignore[method-assign]
    backend.set_session_id_sink(sink)

    result = await backend.execute(prompt="hola", model="m/n", session_id=None)

    assert result.stdout == "ok"
    assert seen == [V2_SESSION_ID]
    assert order.index("create") < order.index("sink") < order.index("prompt")
    # The stream must still be opened before prompt (existing invariant).
    assert client.order[:3] == ["create", "stream", "prompt"]


async def test_session_id_sink_failure_does_not_break_the_turn() -> None:
    async def failing_sink(session_id: str) -> None:
        raise RuntimeError("disk full")

    client = _Client(streams=[[v2_text_delta("ok"), v2_idle()]])
    backend = _backend(client)
    backend.set_session_id_sink(failing_sink)

    result = await backend.execute(prompt="hola", model="m/n", session_id=None)

    assert result.stdout == "ok"
    assert result.session_id == V2_SESSION_ID


async def test_multiple_assistant_text_parts_preserve_block_separation() -> None:
    client = _Client(
        streams=[
            [
                v2_text_delta("A", message_id="msg_a", ordinal=0),
                v2_text_delta("B", message_id="msg_a", ordinal=0),
                v2_text_delta("C", message_id="msg_a", ordinal=1),
                v2_idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="hola", model="m/n", session_id=None)

    assert result.stdout == "AB\n\nC"


async def test_session_error_variants_surface_human_message() -> None:
    nested = _Client(streams=[[v2_execution_failed("cuota agotada")]])
    with pytest.raises(OpenCodeStreamError, match="cuota agotada"):
        await _backend(nested).execute(prompt="x", model="m/n", session_id=V2_SESSION_ID)

    structured = _Client(streams=[[v2_execution_failed("fallo de turno", error_type="TurnFailed")]])
    with pytest.raises(OpenCodeStreamError, match="fallo de turno"):
        await _backend(structured).execute(prompt="x", model="m/n", session_id=V2_SESSION_ID)


async def test_fallback_joins_visible_text_and_skips_reasoning_only_later_message() -> None:
    client = _Client(
        streams=[[v2_idle()]],
        messages=[
            {
                "info": {"role": "assistant"},
                "parts": [
                    {"type": "text", "text": "Uno"},
                    {"type": "tool", "text": "ruido"},
                    {"type": "text", "text": "Dos"},
                ],
            },
            {
                "info": {"role": "assistant"},
                "parts": [{"type": "reasoning", "text": "pensando"}],
            },
        ],
    )

    result = await _backend(client).execute(prompt="x", model="m/n", session_id=V2_SESSION_ID)

    assert result.stdout == "Uno\n\nDos"


async def test_fallback_with_empty_messages_returns_empty_success() -> None:
    client = _Client(streams=[[v2_idle()]], messages=[])

    result = await _backend(client).execute(prompt="x", model="m/n", session_id=V2_SESSION_ID)

    assert result.stdout == ""
    assert result.stderr == ""
    assert result.returncode == 0


async def test_permission_event_maps_full_v1_request_including_session_fallback() -> None:
    requests: list[PermissionRequest] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        requests.append(request)
        return PermissionDecision(reply="once")

    client = _Client(
        streams=[[v2_permission_asked("per_1", session_id=None, message="¿Permitir?")]]
    )
    client.expected_replies = 1
    client.streams[0].extend(
        [
            client.settle_event,
            v2_execution("session.execution.succeeded", session_id=V2_SESSION_ID),
        ]
    )

    result = await _backend(client, permission_handler=handler).execute(
        prompt="x", model="m/n", session_id=V2_SESSION_ID
    )

    assert requests == [
        PermissionRequest(
            id="per_1",
            session_id=V2_SESSION_ID,
            permission="bash",
            patterns=("git commit *",),
            metadata={"command": "git commit -m x"},
            always=("git commit *",),
            message_id="msg_1",
            call_id="call_1",
            message="¿Permitir?",
        )
    ]
    assert client.replies == [("per_1", "once", None)]
    assert client.reply_sessions == [V2_SESSION_ID]
    assert result.permission_reply_not_accepted is False


async def test_reconnect_reconciles_only_matching_or_unscoped_permissions() -> None:
    requests: list[str] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        requests.append(request.id)
        return PermissionDecision(reply="once")

    def pending(request_id: str, session_id: str) -> PermissionRequest:
        return PermissionRequest(
            id=request_id,
            session_id=session_id,
            permission="bash",
            patterns=("git push *",),
            metadata={},
            always=(),
            message_id=None,
            call_id=None,
        )

    client = _Client(
        streams=[
            OpenCodeUnavailableError("stream dropped"),
            [v2_text_delta("recuperado"), v2_idle()],
        ],
        permissions=[
            pending("per_match", V2_SESSION_ID),
            pending("per_other", V2_OTHER_SESSION_ID),
            pending("per_global", ""),
        ],
    )
    client.expected_replies = 2
    client.streams[1] = [
        v2_text_delta("recuperado"),
        client.settle_event,
        v2_execution("session.execution.succeeded", session_id=V2_SESSION_ID),
    ]

    result = await _backend(
        client,
        permission_handler=handler,
        reconnect_initial=0.0,
        reconnect_max=0.0,
    ).execute(prompt="x", model="m/n", session_id=V2_SESSION_ID)

    assert result.stdout == "recuperado"
    assert client.stream_count >= 2
    assert client.permission_list_calls >= 1
    assert client.permission_list_sessions
    assert all(session == V2_SESSION_ID for session in client.permission_list_sessions)
    assert requests == ["per_match", "per_global"]
    assert sorted(client.replies) == [
        ("per_global", "once", None),
        ("per_match", "once", None),
    ]


async def test_manager_readiness_resets_after_unavailable_error() -> None:
    class _Manager:
        def __init__(self) -> None:
            self.calls: list[str | None] = []

        async def ensure_running(self, *, directory: str | None = None) -> None:
            self.calls.append(directory)
            if len(self.calls) == 1:
                raise OpenCodeUnavailableError("server down")

    manager = _Manager()
    client = _Client(
        streams=[
            [v2_text_delta("a"), v2_idle()],
            [v2_text_delta("b"), v2_idle()],
        ]
    )
    backend = _backend(client, manager=manager)

    with pytest.raises(OpenCodeUnavailableError):
        await backend.execute(prompt="x", model="m/n", session_id=V2_SESSION_ID, workdir=V2_WORKDIR)

    first = await backend.execute(
        prompt="x", model="m/n", session_id=V2_SESSION_ID, workdir=V2_WORKDIR
    )
    second = await backend.execute(
        prompt="x", model="m/n", session_id=V2_SESSION_ID, workdir=V2_WORKDIR
    )

    assert first.stdout == "a"
    assert second.stdout == "b"
    assert manager.calls == [V2_WORKDIR, V2_WORKDIR]


async def test_cancel_during_hung_stream_returns_cancelled_and_aborts() -> None:
    release = asyncio.Event()
    client = _Client()
    backend = _backend(client)

    async def slow_stream(on_connect: Any = None) -> AsyncIterator[dict[str, Any]]:
        client.order.append("stream")
        client.stream_count += 1
        if on_connect is not None:
            on_connect()
        yield v2_text_delta("parcial")
        await release.wait()
        yield v2_idle()

    client.stream_events = lambda *, on_connect=None, directory=None: slow_stream(on_connect)  # type: ignore[method-assign]
    started = asyncio.Event()
    original_send = client.send_prompt

    async def send_prompt(*args: Any, **kwargs: Any) -> None:
        await original_send(*args, **kwargs)
        started.set()

    client.send_prompt = send_prompt  # type: ignore[method-assign]

    task = asyncio.create_task(
        backend.execute(prompt="x", model="m/n", session_id=V2_SESSION_ID, workdir=V2_WORKDIR)
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)
    backend.cancel()
    result = await asyncio.wait_for(task, timeout=1.0)
    release.set()

    assert result.cancelled is True
    assert client.aborted == [V2_SESSION_ID]
