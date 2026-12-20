"""Async effect scheduler / non-blocking SSE dispatch tests (R-STO-04; D7)."""

from __future__ import annotations

import ast
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, cast

from flet_app.data.effects import SerialEffectScheduler
from flet_app.data.event_pump import FletEventPump
from gateway.client import Event, GatewayClient
from gateway.errors import GatewayAuthError

_MAIN = Path(__file__).resolve().parent.parent / "flet_app" / "main.py"


def _event(event_type: str, event_id: int, **payload: object) -> Event:
    return Event(
        v=1,
        type=event_type,
        event_id=event_id,
        conversation="api:client-1",
        turn_id="t-1",
        session_id="ses_a",
        ts="2026-01-01T00:00:00Z",
        payload=dict(payload),
        session_name="chat-1",
    )


class _FakeGateway:
    def __init__(self, streams: list[list[Event | BaseException]]) -> None:
        self._streams = list(streams)
        self.calls: list[tuple[str | None, int | None]] = []

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        self.calls.append((session, last_event_id))
        stream = self._streams.pop(0) if self._streams else []

        async def _iterate() -> AsyncIterator[Event]:
            for item in stream:
                if isinstance(item, BaseException):
                    raise item
                yield item

        return _iterate()


def _appender(seen: list[str], label: str) -> Callable[[], Awaitable[None]]:
    async def effect() -> None:
        seen.append(label)

    return effect


async def test_scheduler_runs_fifo_and_coalesces_in_place() -> None:
    seen: list[str] = []
    scheduler = SerialEffectScheduler()
    scheduler.start()
    scheduler.submit("a", _appender(seen, "a1"))
    scheduler.submit("b", _appender(seen, "b1"))
    scheduler.submit("a", _appender(seen, "a2"))

    await scheduler.drain()
    await scheduler.close()

    assert seen == ["a2", "b1"]


async def test_resync_discards_pending_refresh() -> None:
    seen: list[str] = []
    scheduler = SerialEffectScheduler()
    scheduler.start()
    scheduler.submit("refresh", _appender(seen, "refresh"))
    scheduler.submit("other", _appender(seen, "other"))
    scheduler.submit("resync", _appender(seen, "resync"))

    await scheduler.drain()
    await scheduler.close()

    assert seen == ["other", "resync"]


async def test_effect_failure_is_logged_and_worker_continues() -> None:
    seen: list[str] = []

    async def failing() -> None:
        raise RuntimeError("boom")

    scheduler = SerialEffectScheduler()
    scheduler.start()
    scheduler.submit("bad", failing)
    scheduler.submit("good", _appender(seen, "good"))

    await scheduler.drain()
    await scheduler.close()

    assert seen == ["good"]


async def test_slow_resync_does_not_block_next_turn_event() -> None:
    gate = asyncio.Event()
    resync_started = asyncio.Event()
    resync_finished = asyncio.Event()
    turns: list[str] = []
    gateway = _FakeGateway(
        [
            [
                _event("resync", 3, reason="overflow"),
                _event("turn.text", 4, text="despues"),
            ]
        ]
    )

    async def on_turn(event: Event) -> None:
        turns.append(event.type)

    async def on_resync(event: Event) -> None:
        resync_started.set()
        await gate.wait()
        resync_finished.set()

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    scheduler = SerialEffectScheduler()
    scheduler.start()
    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        effect_scheduler=scheduler,
    )

    await asyncio.wait_for(pump.run(max_cycles=1), timeout=1.0)
    await asyncio.wait_for(resync_started.wait(), timeout=1.0)

    assert turns == ["turn.text"]
    assert not resync_finished.is_set()

    gate.set()
    await asyncio.wait_for(scheduler.drain(), timeout=1.0)
    assert resync_finished.is_set()
    await scheduler.close()


async def test_auth_error_calls_handler_and_stops_without_reconnect_loop() -> None:
    gateway = _FakeGateway([[GatewayAuthError("token revoked")]])
    auth_events: list[str] = []
    sleeps: list[float] = []

    async def on_turn(event: Event) -> None:
        return None

    async def on_resync(event: Event) -> None:
        return None

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    async def on_auth_error() -> None:
        auth_events.append("401")

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        on_auth_error=on_auth_error,
        sleep=sleep,
    )

    await asyncio.wait_for(pump.run(max_cycles=5), timeout=1.0)

    assert auth_events == ["401"]
    assert gateway.calls == [(None, None)]
    assert sleeps == []


def _on_turn_node() -> ast.AsyncFunctionDef:
    tree = ast.parse(_MAIN.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "on_turn":
            return node
    raise AssertionError("on_turn not found in flet_app/main.py")


def test_terminal_branches_submit_refresh_instead_of_awaiting_refresh_all() -> None:
    source = _MAIN.read_text(encoding="utf-8")
    on_turn = _on_turn_node()

    awaited_refresh = [
        node
        for node in ast.walk(on_turn)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "refresh_all"
    ]
    assert awaited_refresh == [], "terminal handlers must not await refresh_all"

    submit_calls = [
        node
        for node in ast.walk(on_turn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "submit"
    ]
    assert submit_calls, "terminal handlers must enqueue refresh via dispatcher.submit"

    for needle in (
        "turn.delta",
        'payload.get("kind") != "text"',
        ".delta(",
        "show_final",
        "SerialEffectScheduler",
        "dispatcher.submit(",
        "effect_scheduler=dispatcher",
        "on_auth_error=handle_auth_failure",
    ):
        assert needle in source, f"flet_app/main.py missing wiring: {needle}"
