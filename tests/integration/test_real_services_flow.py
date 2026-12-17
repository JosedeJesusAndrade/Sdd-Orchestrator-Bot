"""Integration flows over the real service stack (tasks 4.1 / 4.2).

Each test drives the REAL FastAPI app + real services + real ``HttpGateway``
through the in-process streaming ASGI transport, with only the engine backend
replaced by a deterministic scripted fake. No bot, no Flet, no network, no real
engine, all persisted state under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import cast

from api.sse import TERMINAL_EVENT_TYPES
from gateway.client import Event
from services.session_store import SessionStore
from tests.integration.real_service_stack import RealServiceStack


async def _next_event(events: AsyncIterator[Event], *, timeout: float = 5.0) -> Event:
    return await asyncio.wait_for(anext(events), timeout=timeout)


async def _until_terminal(
    events: AsyncIterator[Event], *, timeout: float = 5.0
) -> list[Event]:
    received: list[Event] = []
    while True:
        event = await _next_event(events, timeout=timeout)
        received.append(event)
        if event.type in TERMINAL_EVENT_TYPES:
            return received


async def _close(events: AsyncIterator[Event]) -> None:
    await cast(AsyncGenerator[Event, None], events).aclose()


async def test_prompt_submit_streams_to_a_terminal_event(
    real_service_stack: RealServiceStack,
) -> None:
    stack = real_service_stack
    stream = stack.gateway.events(session="default")
    try:
        hello = await _next_event(stream)
        assert hello.type == "hello"

        submitted = await stack.gateway.submit("hello world")

        received = await _until_terminal(stream)
    finally:
        await _close(stream)

    assert submitted.status == "running"
    assert submitted.session == "default"
    texts = [
        str(event.payload.get("text", ""))
        for event in received
        if event.type == "turn.text"
    ]
    assert any(stack.backend.stdout in text for text in texts)
    terminal = received[-1]
    assert terminal.type == "turn.completed"
    assert terminal.turn_id == submitted.turn_id

    session = await stack.store.get_session(stack.cid, "default")
    assert session is not None
    assert session.real_id == stack.backend.session_id
    assert session.prompt_count == 1
    details = await stack.gateway.session_details("default")
    assert details.real_id == stack.backend.session_id


async def test_session_switch_updates_and_persists_the_active_pointer(
    real_service_stack: RealServiceStack,
) -> None:
    stack = real_service_stack

    created_alpha = await stack.gateway.create_session("alpha")
    created_beta = await stack.gateway.create_session("beta")
    assert created_alpha.name == "alpha"
    assert created_beta.name == "beta"
    assert created_beta.is_active is True

    switched = await stack.gateway.switch_session("alpha")
    assert switched.name == "alpha"
    assert switched.is_active is True

    snapshot = await stack.gateway.list_sessions()
    assert [session.name for session in snapshot.sessions if session.is_active] == [
        "alpha"
    ]
    details = await stack.gateway.session_details()
    assert details.name == "alpha"

    active = await stack.store.get_active_session(stack.cid)
    assert active is not None and active.name == "alpha"
    reloaded = SessionStore(stack.session_path)
    persisted = await reloaded.get_active_session(stack.cid)
    assert persisted is not None and persisted.name == "alpha"


async def test_settings_and_workdir_updates_persist(
    real_service_stack: RealServiceStack,
) -> None:
    stack = real_service_stack

    timeout_response = await stack.gateway.set_setting("timeout", 120)
    assert timeout_response.key == "timeout"
    assert timeout_response.value == 120

    selected = await stack.gateway.select_workdir(str(stack.target_workdir))
    assert Path(selected.path) == stack.target_workdir

    settings = await stack.gateway.get_settings()
    assert settings.timeout == 120
    assert Path(settings.workdir) == stack.target_workdir

    summary = await stack.gateway.workdir()
    assert Path(summary.current) == stack.target_workdir
    assert Path(summary.workdir) == stack.target_workdir
    assert str(stack.target_workdir) in summary.recent

    assert await stack.store.get_chat_setting(stack.cid, "timeout") == 120
    assert Path(
        str(await stack.store.get_chat_setting(stack.cid, "workdir"))
    ) == stack.target_workdir
    reloaded = SessionStore(stack.session_path)
    assert await reloaded.get_chat_setting(stack.cid, "timeout") == 120
    assert Path(
        str(await reloaded.get_chat_setting(stack.cid, "workdir"))
    ) == stack.target_workdir


async def test_sse_replay_returns_the_terminal_event_after_last_event_id(
    real_service_stack: RealServiceStack,
) -> None:
    stack = real_service_stack
    stream = stack.gateway.events(session="default")
    try:
        hello = await _next_event(stream)
        assert hello.type == "hello"
        submitted = await stack.gateway.submit("replay me")
        received = await _until_terminal(stream)
    finally:
        await _close(stream)

    terminal = received[-1]
    assert terminal.type == "turn.completed"
    assert terminal.event_id > 0

    replay = stack.gateway.events(
        session="default", last_event_id=terminal.event_id - 1
    )
    try:
        first = await _next_event(replay)
        assert first.type == "hello"
        replayed = await _next_event(replay)
    finally:
        await _close(replay)

    assert replayed.type == terminal.type
    assert replayed.event_id == terminal.event_id
    assert replayed.turn_id == submitted.turn_id
