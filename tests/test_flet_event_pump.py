"""Behavioral tests for the Flet SSE pump (R-FLET-03/05, verify W1).

The pump is driven with a FAKE async event iterator (no server, no Flet) and must:

* dispatch ``turn.*`` / ``permission.*`` to the matching callback;
* route ``resync`` to the re-synchronise callback (state + history);
* reconnect with capped exponential backoff after a transport drop instead of
  aborting the turn, resuming from ``Last-Event-ID``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any, cast

from flet_app.data.event_pump import FletEventPump
from gateway.client import Event, GatewayClient


def _event(
    event_type: str,
    event_id: int,
    *,
    payload: dict[str, Any] | None = None,
) -> Event:
    return Event(
        v=1,
        type=event_type,
        event_id=event_id,
        conversation="api:client-1",
        turn_id="turn_1",
        session_id="ses_a",
        ts="2026-05-19T00:00:00Z",
        payload=dict(payload or {}),
        session_name="chat-1",
    )


class _FakeGateway:
    """A ``GatewayClient.events`` source that yields scripted connections.

    Each item in ``streams`` is one connection: a list of ``Event`` values and
    optional ``BaseException`` entries (raised mid-stream to simulate a drop).
    """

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


def _collector() -> tuple[list[Event], Callable[[Event], Any]]:
    events: list[Event] = []

    async def _on(event: Event) -> None:
        events.append(event)

    return events, _on


async def test_dispatches_each_event_kind_to_its_handler() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 1),
                _event("turn.started", 2),
                _event("heartbeat", 0, payload={"comment": "hb 2"}),
                _event("turn.text", 3, payload={"text": "hola"}),
                _event("permission.asked", 4, payload={"id": "p1"}),
                _event("permission.resolved", 5, payload={"id": "p1", "reply": "once"}),
                _event("resync", 6, payload={"reason": "overflow"}),
                _event("turn.completed", 7),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    asked: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []

    async def on_permission_asked(payload: Mapping[str, Any]) -> None:
        asked.append(dict(payload))

    async def on_permission_resolved(payload: Mapping[str, Any]) -> None:
        resolved.append(dict(payload))

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=on_permission_asked,
        on_permission_resolved=on_permission_resolved,
        on_resync=on_resync,
        session="chat-1",
    )

    await pump.run(max_cycles=1)

    assert [event.type for event in turns] == [
        "turn.started",
        "turn.text",
        "turn.completed",
    ]
    assert asked == [{"id": "p1"}]
    assert resolved == [{"id": "p1", "reply": "once"}]
    assert [event.payload for event in resyncs] == [{"reason": "overflow"}]
    # ``hello`` is a handshake and heartbeat frames are keepalives; neither is
    # dispatched as a turn nor advances the resume cursor.
    assert all(event.type not in {"hello", "heartbeat"} for event in turns)
    assert pump.last_event_id == 7
    assert pump.reconnects == 0


async def test_control_frame_ids_do_not_drop_lower_id_live_events() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 5),
                _event("turn.text", 3, payload={"text": "respuesta"}),
                _event("resync", 9, payload={"reason": "overflow"}),
                _event("turn.completed", 4, payload={"text": "listo"}),
            ]
        ]
    )
    turns, on_turn = _collector()
    resyncs, on_resync = _collector()

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
    )

    await pump.run(max_cycles=1)

    assert [(event.type, event.event_id) for event in turns] == [
        ("turn.text", 3),
        ("turn.completed", 4),
    ]
    assert [event.payload for event in resyncs] == [{"reason": "overflow"}]
    assert pump.last_event_id == 4


async def test_reconnects_with_backoff_and_resumes_without_aborting() -> None:
    first_connection: list[Event | BaseException] = [
        _event("turn.started", 1),
        RuntimeError("connection dropped"),
    ]
    second_connection: list[Event | BaseException] = [_event("turn.completed", 2)]
    gateway = _FakeGateway([first_connection, second_connection])

    turns, on_turn = _collector()
    resyncs, on_resync = _collector()
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        base_delay=0.5,
        max_delay=30.0,
        jitter=0.5,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    # One reconnect, one backoff wait (base * 2**0 with zero jitter).
    assert pump.reconnects == 1
    assert sleeps == [0.5]
    # The reconnect resumes from the highest id seen on the dropped connection.
    assert gateway.calls == [
        (None, None),
        (None, 1),
    ]
    # The turn survived the drop: both halves were dispatched, no abort.
    assert [event.type for event in turns] == ["turn.started", "turn.completed"]
    assert resyncs == []


async def test_backoff_grows_across_successive_disconnects() -> None:
    gateway = _FakeGateway(
        [
            [RuntimeError("drop 1")],
            [RuntimeError("drop 2")],
            [],
        ]
    )
    _turns, on_turn = _collector()
    _resyncs, on_resync = _collector()
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    async def noop(_: Mapping[str, Any]) -> None:
        return None

    pump = FletEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_permission_asked=noop,
        on_permission_resolved=noop,
        on_resync=on_resync,
        base_delay=0.5,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=3)

    assert pump.reconnects == 2
    # Capped exponential backoff: 0.5 * 2**0, then 0.5 * 2**1.
    assert sleeps == [0.5, 1.0]
