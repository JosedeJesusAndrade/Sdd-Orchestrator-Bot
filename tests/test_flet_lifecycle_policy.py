"""Lifecycle SSE policy tests (R-STO-05, R-APK-02; D8).

Covers the pure ``LifecycleAction`` mapping, the pump ``pause``/``resume``
semantics (no connection while paused, reconnect from ``Last-Event-ID`` on
resume, backoff wake-up) and the ``main.py`` lifecycle wiring.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, cast

import flet as ft

from flet_app.data.event_pump import FletEventPump
from flet_app.runtime import LifecycleAction, lifecycle_action
from gateway.client import Event, GatewayClient

_MAIN = Path(__file__).resolve().parent.parent / "flet_app" / "main.py"


def _event(event_type: str, event_id: int) -> Event:
    return Event(
        v=1,
        type=event_type,
        event_id=event_id,
        conversation="api:client-1",
        turn_id="t-1",
        session_id="ses_a",
        ts="2026-01-01T00:00:00Z",
        payload={},
        session_name="chat-1",
    )


def test_lifecycle_action_maps_every_state() -> None:
    for state in ("PAUSE", "HIDE", "DETACH", "INACTIVE", "pause", "hide"):
        assert lifecycle_action(state) is LifecycleAction.PAUSE
    assert lifecycle_action("RESUME") is LifecycleAction.RESUME
    assert lifecycle_action("resume") is LifecycleAction.RESUME
    assert lifecycle_action("SHOW") is LifecycleAction.RECONCILE
    assert lifecycle_action("RESTART") is LifecycleAction.RECONCILE
    assert lifecycle_action("UNKNOWN") is LifecycleAction.IGNORE
    assert lifecycle_action(None) is LifecycleAction.IGNORE
    assert lifecycle_action(ft.AppLifecycleState.RESTART) is LifecycleAction.RECONCILE
    assert lifecycle_action(ft.AppLifecycleState.PAUSE) is LifecycleAction.PAUSE
    assert lifecycle_action(ft.AppLifecycleState.SHOW) is LifecycleAction.RECONCILE


class _GatedGateway:
    """First connection blocks after one event; second completes."""

    def __init__(self) -> None:
        self.calls: list[tuple[str | None, int | None]] = []
        self._cycle = 0

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        self.calls.append((session, last_event_id))
        self._cycle += 1
        cycle = self._cycle

        async def _iterate() -> AsyncIterator[Event]:
            if cycle == 1:
                yield _event("turn.started", 1)
                await asyncio.Event().wait()
                return
            yield _event("turn.started", 1)
            yield _event("turn.completed", 2)

        return _iterate()


class _FiniteGateway:
    def __init__(self, events: list[Event]) -> None:
        self._events = events
        self.calls: list[tuple[str | None, int | None]] = []

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        self.calls.append((session, last_event_id))
        events = list(self._events)

        async def _iterate() -> AsyncIterator[Event]:
            for event in events:
                yield event

        return _iterate()


async def _noop_payload(_: Mapping[str, Any]) -> None:
    return None


async def test_paused_pump_does_not_open_connections_until_resume() -> None:
    gateway = _FiniteGateway([_event("turn.completed", 1)])
    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=lambda event: _noop_event(event),
        on_permission_asked=_noop_payload,
        on_permission_resolved=_noop_payload,
        on_resync=_noop_event,
    )
    await pump.pause()
    task = asyncio.create_task(pump.run(max_cycles=1))
    await asyncio.sleep(0.05)

    assert gateway.calls == []

    await pump.resume()
    await asyncio.wait_for(task, timeout=1.0)
    assert gateway.calls == [(None, None)]


async def _noop_event(_event: Event) -> None:
    return None


async def test_pause_closes_stream_and_resume_reconnects_with_last_event_id() -> None:
    gateway = _GatedGateway()
    turns: list[Event] = []
    first_seen = asyncio.Event()

    async def on_turn(event: Event) -> None:
        turns.append(event)
        first_seen.set()

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=_noop_payload,
        on_permission_resolved=_noop_payload,
        on_resync=_noop_event,
        jitter=0.0,
    )
    task = asyncio.create_task(pump.run(max_cycles=2))
    await asyncio.wait_for(first_seen.wait(), timeout=1.0)

    await pump.pause()
    await asyncio.sleep(0.05)
    assert gateway.calls == [(None, None)]

    await pump.resume()
    await asyncio.wait_for(task, timeout=1.0)

    assert gateway.calls == [(None, None), (None, 1)]
    assert [event.event_id for event in turns] == [1, 2]
    assert pump.reconnects >= 1


async def test_pause_wakes_backoff_sleep_without_opening_connections() -> None:
    class _FailThenOkGateway:
        def __init__(self) -> None:
            self.calls: list[tuple[str | None, int | None]] = []

        def events(
            self, session: str | None = None, last_event_id: int | None = None
        ) -> AsyncIterator[Event]:
            self.calls.append((session, last_event_id))
            first = len(self.calls) == 1

            async def _iterate() -> AsyncIterator[Event]:
                if first:
                    raise RuntimeError("drop")
                yield _event("turn.completed", 1)

            return _iterate()

    gateway = _FailThenOkGateway()
    sleep_started = asyncio.Event()
    never = asyncio.Event()

    async def sleep(_delay: float) -> None:
        sleep_started.set()
        await never.wait()

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=_noop_event,
        on_permission_asked=_noop_payload,
        on_permission_resolved=_noop_payload,
        on_resync=_noop_event,
        jitter=0.0,
        sleep=sleep,
    )
    task = asyncio.create_task(pump.run(max_cycles=2))
    await asyncio.wait_for(sleep_started.wait(), timeout=1.0)

    await pump.pause()
    await asyncio.sleep(0.05)
    assert len(gateway.calls) == 1
    assert not task.done()

    await pump.resume()
    await asyncio.wait_for(task, timeout=1.0)
    assert len(gateway.calls) == 2


async def test_resume_without_pause_reconnects_like_trigger_reconnect() -> None:
    gateway = _GatedGateway()
    first_seen = asyncio.Event()
    turns: list[Event] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)
        first_seen.set()

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=_noop_payload,
        on_permission_resolved=_noop_payload,
        on_resync=_noop_event,
        jitter=0.0,
    )
    task = asyncio.create_task(pump.run(max_cycles=2))
    await asyncio.wait_for(first_seen.wait(), timeout=1.0)

    await pump.resume()
    await asyncio.wait_for(task, timeout=1.0)

    assert gateway.calls == [(None, None), (None, 1)]
    assert [event.event_id for event in turns] == [1, 2]


def test_main_lifecycle_wiring_uses_actions_pause_resume_and_cursor_flush() -> None:
    source = _MAIN.read_text(encoding="utf-8")
    for needle in (
        "on_app_lifecycle_state_change",
        "lifecycle_action(event.state)",
        "LifecycleAction.PAUSE",
        "LifecycleAction.RESUME",
        "LifecycleAction.RECONCILE",
        "pump.pause",
        "pump.resume",
        "cursor_writer.flush()",
        "handle_foreground",
        "trigger_reconnect",
        "SHOW",
        "RESTART",
    ):
        assert needle in source, f"flet_app/main.py missing lifecycle wiring: {needle}"
