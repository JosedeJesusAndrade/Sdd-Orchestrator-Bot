"""Tests for ``OpenCodeServerBackend`` — no live server.

A fake client plays a scripted v2 SSE sequence (normalized events) so every
edge of the streaming contract is deterministic: stream-before-prompt ordering,
model/agent configure on explicit sessions, visible text blocks keyed by
``(assistantMessageID, ordinal)``, authoritative ``text.ended``, reasoning/tool
exclusion, idle reconciliation, ``execution.*`` terminals, the
``get_messages`` fallback, cancellation, fail-closed permissions, event-id
deduplication, and reconnection with reconciliation.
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
    PERMISSION_GRACE,
    PHASE3_REJECT_MESSAGE,
    OpenCodeServerBackend,
    _PermissionBudget,
    _TurnState,
)
from services.permission_router import TIMEOUT_MESSAGE, TURN_ENDED_MESSAGE, PermissionRouter
from services.permissions import PermissionDecision, PermissionRequest
from tests.characterization_fixtures import (
    v2_execution,
    v2_execution_failed,
    v2_idle,
    v2_permission_asked,
    v2_reasoning_delta,
    v2_reasoning_ended,
    v2_server_event,
    v2_text_delta,
    v2_text_ended,
    v2_text_started,
    v2_tool_event,
)

SID = "ses_backend_test"
OTHER_SID = "ses_other"


def _delta(
    text: str,
    *,
    event_id: str = "",
    message_id: str = "m1",
    ordinal: int = 0,
    session_id: str = SID,
) -> dict[str, Any]:
    return v2_text_delta(
        text,
        message_id=message_id,
        ordinal=ordinal,
        session_id=session_id,
        event_id=event_id,
    )


def _ended(
    text: str,
    *,
    event_id: str = "",
    message_id: str = "m1",
    ordinal: int = 0,
    session_id: str = SID,
) -> dict[str, Any]:
    return v2_text_ended(
        text,
        message_id=message_id,
        ordinal=ordinal,
        session_id=session_id,
        event_id=event_id,
    )


def _started(
    *,
    message_id: str = "m1",
    ordinal: int = 0,
    session_id: str = SID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_text_started(
        message_id=message_id,
        ordinal=ordinal,
        session_id=session_id,
        event_id=event_id,
    )


def _idle(event_id: str = "", *, session_id: str = SID) -> dict[str, Any]:
    return v2_idle(session_id=session_id, event_id=event_id)


def _succeeded(*, session_id: str = SID, event_id: str = "") -> dict[str, Any]:
    return v2_execution("session.execution.succeeded", session_id=session_id, event_id=event_id)


def _interrupted(*, session_id: str = SID) -> dict[str, Any]:
    return v2_execution("session.execution.interrupted", session_id=session_id)


def _failed(message: str, *, error_type: str = "ProviderError") -> dict[str, Any]:
    return v2_execution_failed(message, error_type=error_type, session_id=SID)


def _reasoning_delta(
    text: str,
    *,
    message_id: str = "m1",
    ordinal: int = 0,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_reasoning_delta(
        text,
        message_id=message_id,
        ordinal=ordinal,
        session_id=SID,
        event_id=event_id,
    )


def _reasoning_ended(
    text: str,
    *,
    message_id: str = "m1",
    ordinal: int = 0,
) -> dict[str, Any]:
    return v2_reasoning_ended(
        text,
        message_id=message_id,
        ordinal=ordinal,
        session_id=SID,
    )


def _permission(
    request_id: str = "per_1",
    *,
    session_id: str | None = SID,
    event_id: str = "",
) -> dict[str, Any]:
    return v2_permission_asked(
        request_id,
        session_id=session_id,
        message="¿Permitir?",
        event_id=event_id,
    )


class _Hang:
    """Script marker: block the stream until the fake is released."""


class FakeClient:
    """Minimal scripted v2 ``OpenCodeServerClient`` double."""

    def __init__(
        self,
        *,
        session_id: str = SID,
        streams: list[Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
        permissions: list[PermissionRequest] | None = None,
        status: str | None = None,
        reply_results: list[Any] | None = None,
        configure_error: Exception | None = None,
    ) -> None:
        self.session_id = session_id
        self.streams = list(streams or [])
        self.messages = messages or []
        self.permissions = permissions or []
        self.status = status
        self.reply_results = list(reply_results or [])
        self.configure_error = configure_error
        self.order: list[str] = []
        self.created_titles: list[str] = []
        self.created: list[dict[str, Any]] = []
        self.configured: list[dict[str, Any]] = []
        self.prompts: list[tuple[str, str, str | None]] = []
        self.replies: list[tuple[str, str, str | None]] = []
        self.reply_calls: list[tuple[str, str, str | None]] = []
        self.reply_sessions: list[str] = []
        self.message_requests: list[str] = []
        self.message_limits: list[int] = []
        self.permission_list_calls = 0
        self.permission_list_sessions: list[str | None] = []
        self.status_calls: list[str] = []
        self.aborted: list[str] = []
        self.stream_count = 0
        self.directory = "C:/fake"
        self.directories: dict[str, list[str | None]] = {
            "create": [],
            "configure": [],
            "stream": [],
            "prompt": [],
            "messages": [],
            "permissions": [],
            "reply": [],
            "abort": [],
            "status": [],
        }
        self._release = asyncio.Event()
        self.stream_started = asyncio.Event()
        self.reply_event = asyncio.Event()

    def release(self) -> None:
        self._release.set()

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
        self.message_limits.append(limit)
        self.directories["messages"].append(directory)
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
        self.permission_list_calls += 1
        self.permission_list_sessions.append(session_id)
        self.directories["permissions"].append(directory)
        return self.permissions

    async def reply_permission(
        self,
        request_id: str,
        reply: str,
        message: str | None = None,
        *,
        session_id: str = "",
        directory: str | None = None,
    ) -> bool:
        self.reply_calls.append((request_id, reply, message))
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

    async def reply_permission(
        self,
        request_id: str,
        reply: str,
        message: str | None = None,
        *,
        session_id: str = "",
        directory: str | None = None,
    ) -> bool:
        self.reply_calls.append((request_id, reply, message))
        self.reply_sessions.append(session_id)
        self.directories["reply"].append(directory)
        self.reply_event.set()
        if self._failures:
            raise self._failures.pop(0)
        self.replies.append((request_id, reply, message))
        return True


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
    assert client.created[0]["model"] == "openai/gpt"
    assert client.created[0]["agent"] is None


async def test_explicit_session_id_is_used_without_creating_one() -> None:
    client = FakeClient(streams=[[_delta("ok"), _idle()]])

    result = await _backend(client).execute(
        prompt="hola",
        model="openai/gpt",
        session_id=SID,
        agent="build",
        workdir="C:/conv/project",
    )

    assert "create" not in client.order
    assert client.order[:3] == ["stream", "configure", "prompt"]
    assert client.configured == [
        {
            "session_id": SID,
            "model": "openai/gpt",
            "agent": "build",
            "directory": "C:/conv/project",
        }
    ]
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


async def test_deltas_append_and_ended_replaces_block_authoritatively() -> None:
    client = FakeClient(
        streams=[
            [
                _started(),
                _delta("Hola "),
                _delta("mun"),
                _ended("Hola mundo!"),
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
    """Only assistant visible text family feeds stdout/progress/deltas."""
    client = FakeClient(
        streams=[
            [
                _reasoning_delta("pensando paso a paso..."),
                _reasoning_ended("pensando paso a paso..."),
                v2_tool_event("session.tool.called", session_id=SID),
                v2_tool_event("session.tool.succeeded", session_id=SID),
                v2_server_event("session.step.started", {}, session_id=SID),
                _started(),
                _delta("Listo"),
                _ended("Listo"),
                v2_server_event("session.step.ended", {}, session_id=SID),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Listo"


async def test_progress_uses_visible_text_only_and_never_reasoning() -> None:
    seen: list[str] = []

    async def progress(text: str) -> None:
        seen.append(text)

    client = FakeClient(
        streams=[
            [
                _reasoning_delta("pensando"),
                _started(),
                _delta("Respuesta"),
                _ended("Respuesta"),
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

    assert seen == ["Respuesta"]
    assert all("pensando" not in text for text in seen)
    assert result.stdout == "Respuesta"


async def test_reasoning_clock_before_text_never_enters_turn() -> None:
    client = FakeClient(
        streams=[
            [
                _reasoning_delta("pensando paso a paso"),
                _reasoning_ended("pensando paso a paso"),
                _started(),
                _delta("Listo"),
                _ended("Listo"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Listo"
    assert "pensando" not in result.stdout


async def test_reasoning_between_text_deltas_never_alters_text() -> None:
    client = FakeClient(
        streams=[
            [
                _started(),
                _delta("Res"),
                _reasoning_delta("cadena de pensamiento"),
                _delta("puesta"),
                _reasoning_ended("cadena de pensamiento"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Respuesta"
    assert "cadena" not in result.stdout


async def test_final_text_is_disjoint_from_reasoning_in_a_mixed_sequence() -> None:
    client = FakeClient(
        streams=[
            [
                v2_tool_event("session.tool.called", session_id=SID),
                _reasoning_delta("CHAIN-OF-THOUGHT"),
                _reasoning_ended("CHAIN-OF-THOUGHT"),
                v2_server_event("session.step.started", {}, session_id=SID),
                _started(),
                _delta("FINAL-ANSWER"),
                _ended("FINAL-ANSWER"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "FINAL-ANSWER"
    assert "CHAIN-OF-THOUGHT" not in result.stdout


async def test_other_session_and_malformed_text_events_are_ignored() -> None:
    client = FakeClient(
        streams=[
            [
                _delta("OTRA-SESION", session_id=OTHER_SID),
                v2_server_event(
                    "session.text.delta",
                    {"assistantMessageID": "", "ordinal": 0, "delta": "sin-mensaje"},
                    session_id=SID,
                ),
                v2_server_event(
                    "session.text.delta",
                    {"assistantMessageID": "m1", "ordinal": True, "delta": "ordinal-bool"},
                    session_id=SID,
                ),
                v2_server_event(
                    "session.text.delta",
                    {"assistantMessageID": "m1", "ordinal": 0, "delta": ""},
                    session_id=SID,
                ),
                _started(),
                _delta("Listo"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Listo"
    assert "OTRA-SESION" not in result.stdout


def test_turn_state_blocks_ended_and_recovery_are_disjoint() -> None:
    turn = _TurnState()
    assert turn.append_text(("m1", 0), "A")
    assert turn.append_text(("m2", 0), "B")
    assert turn.text == "A\n\nB"
    assert turn.end_block(("m1", 0), "AA")
    assert not turn.end_block(("m1", 0), "ZZ")
    assert not turn.append_text(("m1", 0), "late")
    assert turn.text == "AA\n\nB"
    assert turn.needs_recovery()
    assert turn.recover("Recovered")
    assert turn.text == "Recovered"
    assert not turn.needs_recovery()
    assert not turn.recover("Other")


def test_turn_state_separates_blocks_without_duplicating_newlines() -> None:
    turn = _TurnState()
    assert turn.append_text(("m1", 0), "pruebas:")
    assert turn.append_text(("m1", 0), "Ya mandé")
    assert turn.append_text(("m1", 1), "siguiente")
    assert turn.text == "pruebas:Ya mandé\n\nsiguiente"
    assert turn.separator_before(("m1", 1), "otro") == ""
    assert turn.separator_before(("m2", 0), "final") == "\n\n"
    trailing = _TurnState()
    trailing.append_text(("m1", 0), "Uno\n")
    trailing.append_text(("m1", 1), "\nDos")
    assert trailing.text == "Uno\n\nDos"


async def test_distinct_text_blocks_stream_and_finalize_with_paragraph_separator() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _reasoning_delta("SECRETO"),
                v2_tool_event("session.tool.called", session_id=SID),
                _started(message_id="m1", ordinal=0),
                _delta("primer ", message_id="m1", ordinal=0),
                _delta("bloque", message_id="m1", ordinal=0),
                _ended("primer bloque", message_id="m1", ordinal=0),
                _reasoning_delta("CADENA"),
                _started(message_id="m2", ordinal=0),
                _delta("segundo", message_id="m2", ordinal=0),
                _delta(" bloque", message_id="m2", ordinal=0),
                _ended("segundo bloque", message_id="m2", ordinal=0),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert result.stdout == "primer bloque\n\nsegundo bloque"
    assert seen == ["primer ", "bloque", "\n\nsegundo", " bloque"]
    assert "".join(seen) == result.stdout
    assert "SECRETO" not in result.stdout
    assert "CADENA" not in result.stdout


async def test_execution_succeeded_terminates_and_ignores_late_events() -> None:
    client = FakeClient(streams=[[_delta("Hola"), _succeeded(), _delta("tarde"), _idle()]])

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Hola"


async def test_idle_reconciles_active_map_and_ignores_busy_then_succeeds() -> None:
    client = FakeClient(
        streams=[[_delta("Hola"), _idle(), _delta(" mundo"), _succeeded()]],
        status="busy",
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Hola mundo"
    assert client.status_calls
    assert client.status_calls[0] == SID


async def test_idle_with_idle_active_status_terminates() -> None:
    client = FakeClient(streams=[[_delta("Hola"), _idle()]], status="idle")

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Hola"
    assert client.status_calls
    assert client.status_calls[0] == SID


async def test_non_visible_families_and_execution_started_are_not_terminal() -> None:
    client = FakeClient(
        streams=[
            [
                v2_execution("session.execution.started", session_id=SID),
                v2_tool_event("session.tool.called", session_id=SID),
                v2_tool_event("session.tool.succeeded", session_id=SID),
                v2_server_event("session.step.started", {}, session_id=SID),
                _delta("Paso 1", message_id="p1", ordinal=0),
                v2_server_event("session.step.ended", {}, session_id=SID),
                _delta(" y 2", message_id="p2", ordinal=0),
                _succeeded(),
            ]
        ]
    )

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.stdout == "Paso 1\n\n y 2"


async def test_execution_failed_raises_a_typed_error_with_message() -> None:
    client = FakeClient(streams=[[_failed("proveedor caído")]])

    with pytest.raises(OpenCodeStreamError, match="proveedor caído"):
        await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    quota = FakeClient(streams=[[_failed("quota exceeded", error_type="QuotaExceeded")]])
    with pytest.raises(OpenCodeStreamError, match="quota exceeded"):
        await _backend(quota).execute(prompt="x", model="openai/gpt", session_id=None)

    typed = FakeClient(
        streams=[
            [
                v2_server_event(
                    "session.execution.failed",
                    {"error": {"type": "ProviderDown"}},
                    session_id=SID,
                )
            ]
        ]
    )
    with pytest.raises(OpenCodeStreamError, match="ProviderDown"):
        await _backend(typed).execute(prompt="x", model="openai/gpt", session_id=None)


async def test_execution_interrupted_returns_cancelled_without_interrupt() -> None:
    client = FakeClient(streams=[[_delta("parcial"), _interrupted()]])

    result = await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert result.cancelled is True
    assert client.aborted == []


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
    assert client.reply_sessions == [SID]
    assert any(
        getattr(record, "event", "") == "permission_fail_closed" for record in caplog.records
    )


async def test_permission_handler_receives_request_and_replies() -> None:
    requests: list[PermissionRequest] = []

    async def handler(request: PermissionRequest) -> PermissionDecision:
        requests.append(request)
        return PermissionDecision(reply="once")

    client = FakeClient(streams=[[_permission()]])
    client.streams[0].extend([client.reply_event, _succeeded()])

    result = await _backend(client, permission_handler=handler).execute(
        prompt="x",
        model="openai/gpt",
        session_id=None,
    )

    assert len(requests) == 1
    assert requests[0].permission == "bash"
    assert requests[0].patterns == ("git commit *",)
    assert requests[0].message == "¿Permitir?"
    assert client.replies == [("per_1", "once", None)]
    assert client.reply_sessions == [SID]
    assert result.permission_reply_not_accepted is False


async def test_permission_for_another_session_is_ignored() -> None:
    client = FakeClient(streams=[[_permission(session_id=OTHER_SID), _idle()]])

    await _backend(client).execute(prompt="x", model="openai/gpt", session_id=None)

    assert client.replies == []


async def test_connect_failure_retries_the_permission_reply_once_then_succeeds() -> None:
    """#12 / D7: retry ONCE when the reply never reached the server."""

    async def handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    client = _FailingReplyClient(
        [OpenCodeUnavailableError("sin conexión", retryable=True)],
        streams=[[_permission(), _Hang(), _succeeded()]],
    )
    backend = _backend(
        client,
        permission_handler=handler,
        reply_retry_delay=0.0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_replies(client, lambda: client.replies == [("per_1", "once", None)])
        client.release()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert client.reply_calls == [
        ("per_1", "once", None),
        ("per_1", "once", None),
    ]
    assert client.replies == [("per_1", "once", None)]
    assert result.permission_reply_not_accepted is False


async def test_connect_failure_twice_reports_the_explicit_not_accepted_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The decision was NOT applied: the result says so and logs ERROR."""

    async def handler(request: PermissionRequest) -> PermissionDecision:
        return PermissionDecision(reply="once")

    client = _FailingReplyClient(
        [
            OpenCodeUnavailableError("sin conexión", retryable=True),
            OpenCodeUnavailableError("sigue sin conexión", retryable=True),
        ],
        streams=[[_permission(), _Hang(), _succeeded()]],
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
            client.release()
            result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert len(client.reply_calls) == 2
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

    client = _FailingReplyClient(
        [OpenCodeUnavailableError("read timeout", retryable=False)],
        streams=[[_permission(), _Hang(), _succeeded()]],
    )
    backend = _backend(
        client,
        permission_handler=handler,
        reply_retry_delay=0.0,
    )

    task = asyncio.create_task(backend.execute(prompt="x", model="openai/gpt", session_id=None))
    try:
        await _wait_for_replies(client, lambda: len(client.reply_calls) == 1)
        client.release()
        result = await asyncio.wait_for(task, timeout=1.0)
    finally:
        await _cancel_task(backend, task)

    assert len(client.reply_calls) == 1
    assert client.replies == []
    assert result.permission_reply_not_accepted is True


async def test_permission_pauses_the_prompt_deadline() -> None:
    """A human wait must not consume ``OPENCODE_TIMEOUT`` (#2)."""
    clock = _FakeClock()
    asked = asyncio.Event()
    answer = asyncio.Event()
    stream_gate = asyncio.Event()

    async def handler(request: PermissionRequest) -> PermissionDecision:
        asked.set()
        await answer.wait()
        return PermissionDecision(reply="once")

    client = FakeClient(streams=[[_permission(), stream_gate, _succeeded()]])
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

    client = FakeClient(streams=[[_permission(), stream_gate, _succeeded()]])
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
    client = FakeClient(streams=[[_permission(), stream_gate, _succeeded()]])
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
    client = FakeClient(streams=[[_permission("per_1"), _Hang(), _succeeded()]])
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
                _succeeded(),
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
    """The real scenario: four dialogs open at once, answered out of order."""
    presenter = _RecordingPresenter()
    router = PermissionRouter(presenters=[presenter], timeout=0)
    request_ids = ["per_1", "per_2", "per_3", "per_4"]
    client = FakeClient(
        streams=[
            [
                *(_permission(request_id) for request_id in request_ids),
                _Hang(),
                _succeeded(),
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
    """N3: an SSE item that lands the same tick a permission settles survives."""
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
    """End-to-end: backend ``_finish_permissions(cancelled=True)`` → UI notice."""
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
        streams=[OpenCodeUnavailableError("stream dropped")],
        permissions=[pending],
    )
    # Wait for the handler's reply before the terminal so the assertion is
    # deterministic (the reply sets ``reply_event``).
    client.streams.append([_delta("recuperado"), client.reply_event, _succeeded()])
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
    assert client.permission_list_sessions
    assert all(session == SID for session in client.permission_list_sessions)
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

    client = FakeClient(streams=[[_permission()]], messages=[])
    client.streams[0].extend([client.reply_event, _succeeded()])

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
    async def create_session(
        self,
        title: str,
        *,
        directory: str | None = None,
        agent: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
    ) -> str:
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


# ── F4: on_delta streams visible text only ────────────────────────────────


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
                _started(),
                _delta(large),
                _delta("tail"),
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
                _reasoning_delta("SECRET-THOUGHT"),
                _reasoning_ended("SECRET-THOUGHT"),
                _started(),
                _delta("VISIBLE"),
                _ended("VISIBLE"),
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


async def test_reasoning_tool_and_step_events_emit_no_deltas() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _reasoning_delta("CHAIN-OF-THOUGHT"),
                _reasoning_ended("CHAIN-OF-THOUGHT"),
                v2_tool_event("session.tool.called", session_id=SID),
                v2_server_event("session.step.started", {}, session_id=SID),
                _started(),
                _delta("ANSWER"),
                _ended("ANSWER"),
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


async def test_other_session_delta_is_never_streamed() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _delta("OTHER", session_id=OTHER_SID),
                _started(),
                _delta("ANSWER"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["ANSWER"]
    assert "OTHER" not in "".join(seen)
    assert result.stdout == "ANSWER"


async def test_deltas_emit_immediately_in_arrival_order() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(streams=[[_delta("uno "), _delta("dos"), _idle()]])

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["uno ", "dos"]
    assert result.stdout == "uno dos"


async def test_text_events_without_message_id_or_ordinal_are_ignored() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                v2_server_event(
                    "session.text.delta",
                    {"assistantMessageID": "m1", "delta": "x"},
                    session_id=SID,
                ),
                v2_server_event(
                    "session.text.delta",
                    {"ordinal": 0, "delta": "y"},
                    session_id=SID,
                ),
                v2_server_event(
                    "session.text.ended",
                    {"assistantMessageID": "m1", "text": "z"},
                    session_id=SID,
                ),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == []
    assert result.stdout == ""


async def test_text_ended_authoritative_suppresses_late_and_duplicate_events() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _started(),
                _delta("Hel"),
                _ended("Hello world"),
                _delta("!!"),
                _ended("OTRO"),
                _idle(),
            ]
        ]
    )

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_delta=on_delta
    )

    assert seen == ["Hel"]
    assert result.stdout == "Hello world"


async def test_authoritative_text_ended_does_not_emit_an_extra_delta() -> None:
    seen, on_delta = _collect_deltas()
    client = FakeClient(
        streams=[
            [
                _started(),
                _delta("Hel"),
                _ended("Hello world"),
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

    client = FakeClient(streams=[[_started(), _delta("Hola"), _idle()]])

    result = await _backend(client).execute(
        prompt="x", model="openai/gpt", session_id=None, on_progress=progress
    )

    assert result.stdout == "Hola"
    assert seen_progress == ["Hola"]
