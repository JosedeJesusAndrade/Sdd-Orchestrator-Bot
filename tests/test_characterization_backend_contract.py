"""Characterization: OpenCodeServerBackend domain contract (v1 events).

Complements the existing backend suite with behavior gaps likely touched by the
v2 migration: prompt/model/agent forwarding at the client seam, session title
prefix, early session-id sink, multi-part final text, error-message extraction,
fallback text selection, full permission mapping + reconnect scoping, and
manager readiness reset.

All wire payloads come from ``tests/characterization_fixtures.py`` (v1 SSE).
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
    V1_OTHER_SESSION_ID,
    V1_SESSION_ID,
    V1_WORKDIR,
    v1_delta,
    v1_event,
    v1_idle,
    v1_message_updated,
    v1_part_updated,
    v1_permission_event,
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
        self.session_id = V1_SESSION_ID
        self.streams = list(streams or [])
        self.messages = list(messages or [])
        self.permissions = list(permissions or [])
        self.order: list[str] = []
        self.created_titles: list[str] = []
        self.prompts: list[dict[str, Any]] = []
        self.replies: list[tuple[str, str, str | None]] = []
        self.aborted: list[str] = []
        self.permission_list_calls = 0
        self.stream_count = 0
        self.directory = "C:/default"

    async def create_session(self, title: str, *, directory: str | None = None) -> str:
        self.order.append("create")
        self.created_titles.append(title)
        return self.session_id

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

    async def list_permissions(
        self,
        *,
        directory: str | None = None,
    ) -> list[PermissionRequest]:
        self.permission_list_calls += 1
        return list(self.permissions)

    async def reply_permission(
        self,
        request_id: str,
        reply: str,
        message: str | None = None,
        *,
        directory: str | None = None,
    ) -> bool:
        self.replies.append((request_id, reply, message))
        return True

    async def abort(self, session_id: str, *, directory: str | None = None) -> bool:
        self.aborted.append(session_id)
        return True


def _backend(client: _Client, **kwargs: Any) -> OpenCodeServerBackend:
    kwargs.setdefault("progress_interval", 0.0)
    return OpenCodeServerBackend(client, **kwargs)  # type: ignore[arg-type]


async def test_new_session_uses_prompt_prefix_title_and_forwards_model_agent() -> None:
    prompt = "P" * 80
    client = _Client(streams=[[v1_delta("ok"), v1_idle()]])

    result = await _backend(client).execute(
        prompt=prompt,
        model="deepseek/deepseek-flash",
        session_id=None,
        agent="sdd-orchestrator",
        workdir=V1_WORKDIR,
    )

    assert client.created_titles == [prompt[:60]]
    assert len(client.created_titles[0]) == 60
    assert client.order[:3] == ["create", "stream", "prompt"]
    assert client.prompts == [
        {
            "session_id": V1_SESSION_ID,
            "prompt": prompt,
            "model": "deepseek/deepseek-flash",
            "agent": "sdd-orchestrator",
            "directory": V1_WORKDIR,
        }
    ]
    assert result.stdout == "ok"
    assert result.session_id == V1_SESSION_ID


async def test_explicit_session_forwards_model_without_agent_and_skips_create() -> None:
    client = _Client(streams=[[v1_delta("ok"), v1_idle()]])

    result = await _backend(client).execute(
        prompt="hola",
        model="openai/gpt-5",
        session_id=V1_SESSION_ID,
        agent=None,
    )

    assert client.created_titles == []
    assert "create" not in client.order
    assert client.prompts[0]["session_id"] == V1_SESSION_ID
    assert client.prompts[0]["model"] == "openai/gpt-5"
    assert client.prompts[0]["agent"] is None
    assert result.session_id == V1_SESSION_ID


async def test_session_id_sink_fires_after_create_and_before_prompt() -> None:
    order: list[str] = []
    seen: list[str] = []
    client = _Client(streams=[[v1_delta("ok"), v1_idle()]])
    backend = _backend(client)

    async def sink(session_id: str) -> None:
        order.append("sink")
        seen.append(session_id)

    # ``client.order`` records create/stream/prompt; mirror them into one list.
    original_create = client.create_session
    original_prompt = client.send_prompt

    async def create_session(title: str, *, directory: str | None = None) -> str:
        result = await original_create(title, directory=directory)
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
    assert seen == [V1_SESSION_ID]
    assert order.index("create") < order.index("sink") < order.index("prompt")
    # The stream must still be opened before prompt (existing invariant).
    assert client.order[:3] == ["create", "stream", "prompt"]


async def test_session_id_sink_failure_does_not_break_the_turn() -> None:
    async def failing_sink(session_id: str) -> None:
        raise RuntimeError("disk full")

    client = _Client(streams=[[v1_delta("ok"), v1_idle()]])
    backend = _backend(client)
    backend.set_session_id_sink(failing_sink)

    result = await backend.execute(prompt="hola", model="m/n", session_id=None)

    assert result.stdout == "ok"
    assert result.session_id == V1_SESSION_ID


async def test_multiple_assistant_text_parts_concatenate_in_arrival_order() -> None:
    client = _Client(
        streams=[
            [
                v1_message_updated("msg_a", "assistant"),
                v1_part_updated("p1", "text", "", message_id="msg_a"),
                v1_delta("A", part_id="p1"),
                v1_delta("B", part_id="p1"),
                v1_part_updated("p2", "text", "C", message_id="msg_a"),
                v1_idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="hola", model="m/n", session_id=None)

    assert result.stdout == "ABC"


async def test_session_error_variants_surface_human_message() -> None:
    nested = _Client(
        streams=[
            [
                v1_event(
                    "session.error",
                    {
                        "sessionID": V1_SESSION_ID,
                        "error": {"data": {"message": "cuota agotada"}},
                    },
                )
            ]
        ]
    )
    with pytest.raises(OpenCodeStreamError, match="cuota agotada"):
        await _backend(nested).execute(prompt="x", model="m/n", session_id=V1_SESSION_ID)

    status_error = _Client(
        streams=[
            [
                v1_event(
                    "session.status",
                    {
                        "sessionID": V1_SESSION_ID,
                        "status": {"type": "error", "error": {"message": "fallo de turno"}},
                    },
                )
            ]
        ]
    )
    with pytest.raises(OpenCodeStreamError, match="fallo de turno"):
        await _backend(status_error).execute(prompt="x", model="m/n", session_id=V1_SESSION_ID)


async def test_fallback_joins_visible_text_and_skips_reasoning_only_later_message() -> None:
    client = _Client(
        streams=[[v1_idle()]],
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

    result = await _backend(client).execute(prompt="x", model="m/n", session_id=V1_SESSION_ID)

    assert result.stdout == "Uno\nDos"


async def test_fallback_with_empty_messages_returns_empty_success() -> None:
    client = _Client(streams=[[v1_idle()]], messages=[])

    result = await _backend(client).execute(prompt="x", model="m/n", session_id=V1_SESSION_ID)

    assert result.stdout == ""
    assert result.stderr == ""
    assert result.returncode == 0


async def test_permission_event_maps_full_v1_request_including_session_fallback() -> None:
    requests: list[PermissionRequest] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        requests.append(request)
        return PermissionDecision(reply="once")

    client = _Client(streams=[[v1_permission_event("per_1", session_id=None), v1_idle()]])

    result = await _backend(client, permission_handler=handler).execute(
        prompt="x", model="m/n", session_id=V1_SESSION_ID
    )

    assert requests == [
        PermissionRequest(
            id="per_1",
            session_id=V1_SESSION_ID,
            permission="bash",
            patterns=("git commit *",),
            metadata={"command": "git commit -m x"},
            always=("git commit *",),
            message_id="msg_1",
            call_id="call_1",
        )
    ]
    assert client.replies == [("per_1", "once", None)]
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
            [v1_delta("recuperado"), v1_idle()],
        ],
        permissions=[
            pending("per_match", V1_SESSION_ID),
            pending("per_other", V1_OTHER_SESSION_ID),
            pending("per_global", ""),
        ],
    )

    result = await _backend(
        client,
        permission_handler=handler,
        reconnect_initial=0.0,
        reconnect_max=0.0,
    ).execute(prompt="x", model="m/n", session_id=V1_SESSION_ID)

    assert result.stdout == "recuperado"
    assert client.stream_count >= 2
    assert client.permission_list_calls >= 1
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
            [v1_delta("a"), v1_idle()],
            [v1_delta("b"), v1_idle()],
        ]
    )
    backend = _backend(client, manager=manager)

    with pytest.raises(OpenCodeUnavailableError):
        await backend.execute(prompt="x", model="m/n", session_id=V1_SESSION_ID, workdir=V1_WORKDIR)

    first = await backend.execute(
        prompt="x", model="m/n", session_id=V1_SESSION_ID, workdir=V1_WORKDIR
    )
    second = await backend.execute(
        prompt="x", model="m/n", session_id=V1_SESSION_ID, workdir=V1_WORKDIR
    )

    assert first.stdout == "a"
    assert second.stdout == "b"
    assert manager.calls == [V1_WORKDIR, V1_WORKDIR]


async def test_cancel_during_hung_stream_returns_cancelled_and_aborts() -> None:
    release = asyncio.Event()
    client = _Client()
    backend = _backend(client)

    async def slow_stream(on_connect: Any = None) -> AsyncIterator[dict[str, Any]]:
        client.order.append("stream")
        client.stream_count += 1
        if on_connect is not None:
            on_connect()
        yield v1_delta("parcial")
        await release.wait()
        yield v1_idle()

    client.stream_events = lambda *, on_connect=None, directory=None: slow_stream(on_connect)  # type: ignore[method-assign]
    started = asyncio.Event()
    original_send = client.send_prompt

    async def send_prompt(*args: Any, **kwargs: Any) -> None:
        await original_send(*args, **kwargs)
        started.set()

    client.send_prompt = send_prompt  # type: ignore[method-assign]

    task = asyncio.create_task(
        backend.execute(prompt="x", model="m/n", session_id=V1_SESSION_ID, workdir=V1_WORKDIR)
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)
    backend.cancel()
    result = await asyncio.wait_for(task, timeout=1.0)
    release.set()

    assert result.cancelled is True
    assert client.aborted == [V1_SESSION_ID]
