"""Behavioral tests for ``TelegramEventPump`` (Phase 3B / R-TG-CLI-02)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any, cast

from frontends.telegram.event_pump import ResyncSnapshot, TelegramEventPump
from gateway.client import Event, GatewayClient
from gateway.errors import GatewayAuthError
from gateway.sse import HEARTBEAT_EVENT


def _event(
    event_type: str,
    event_id: int,
    *,
    payload: dict[str, Any] | None = None,
    session_id: str | None = "ses_a",
    turn_id: str | None = "t_1",
    session_name: str | None = "chat-1",
) -> Event:
    return Event(
        v=1,
        type=event_type,
        event_id=event_id,
        conversation="telegram:111",
        turn_id=turn_id,
        session_id=session_id,
        ts="2026-05-19T00:00:00Z",
        payload=dict(payload or {}),
        session_name=session_name,
    )


class _PendingPermission:
    def __init__(self, request_id: str = "per_1") -> None:
        self.id = request_id
        self.session_id = "ses_a"
        self.permission = "bash"
        self.patterns = ("git commit *",)
        self.metadata = {"command": "git commit -m x", "agent": "build"}
        self.always = ("git commit *",)


class _FakeGateway:
    def __init__(self, streams: list[list[Event | BaseException]]) -> None:
        self._streams = list(streams)
        self.events_calls: list[tuple[str | None, int | None]] = []
        self.state_calls = 0
        self.list_sessions_calls = 0
        self.messages_calls: list[str] = []
        self.list_permissions_calls = 0
        self.state_result: Any = None
        self.sessions_result: Any = None
        self.messages_result: Any = []
        self.permissions_result: Any = []

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        self.events_calls.append((session, last_event_id))
        stream = self._streams.pop(0) if self._streams else []

        async def _iterate() -> AsyncIterator[Event]:
            for item in stream:
                if isinstance(item, BaseException):
                    raise item
                yield item

        return _iterate()

    async def state(self) -> Any:
        self.state_calls += 1
        return self.state_result

    async def list_sessions(self) -> Any:
        self.list_sessions_calls += 1
        return self.sessions_result

    async def messages(self, handle: str, limit: int = 50, before: int | None = None) -> Any:
        del limit, before
        self.messages_calls.append(handle)
        return list(self.messages_result)

    async def list_permissions(self) -> Any:
        self.list_permissions_calls += 1
        return list(self.permissions_result)


async def test_dispatches_turn_and_permission_events_ignoring_hello() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 1),
                _event("turn.started", 2),
                _event("permission.asked", 3, payload={"request_id": "p1"}),
                _event(
                    "permission.resolved",
                    4,
                    payload={"request_id": "p1", "reply": "once"},
                ),
                _event("turn.completed", 5),
            ]
        ]
    )
    turns: list[Event] = []
    asked: list[dict[str, Any]] = []
    resolved: list[dict[str, Any]] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    async def on_asked(payload: Mapping[str, Any]) -> None:
        asked.append(dict(payload))

    async def on_resolved(payload: Mapping[str, Any]) -> None:
        resolved.append(dict(payload))

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        chat_id=111,
        on_turn=on_turn,
        on_permission_asked=on_asked,
        on_permission_resolved=on_resolved,
    )

    await pump.run(max_cycles=1)

    assert [event.type for event in turns] == ["turn.started", "turn.completed"]
    assert all(event.type != "hello" for event in turns)
    assert asked == [{"request_id": "p1"}]
    assert resolved == [{"request_id": "p1", "reply": "once"}]
    assert pump.last_event_id == 5
    assert pump.reconnects == 0
    assert gateway.events_calls == [(None, None)]


async def test_control_frame_ids_do_not_drop_lower_id_live_events() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 5, turn_id=None),
                _event("turn.text", 3, payload={"text": "respuesta"}),
                _event(
                    "resync",
                    9,
                    payload={"reason": "overflow"},
                    turn_id=None,
                ),
                _event("turn.completed", 4, payload={"text": "listo"}),
            ]
        ]
    )
    turns: list[Event] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    pump = TelegramEventPump(cast(GatewayClient, gateway), chat_id=111, on_turn=on_turn)

    await pump.run(max_cycles=1)

    assert [(event.type, event.event_id) for event in turns] == [
        ("turn.text", 3),
        ("turn.completed", 4),
    ]
    assert pump.last_event_id == 4


async def test_startup_reconcile_recovers_inflight_and_pending_permissions() -> None:
    gateway = _FakeGateway([[]])
    gateway.state_result = _ns(busy=True, session="chat-1", session_id="ses_a")
    gateway.sessions_result = _ns(
        sessions=[_ns(name="chat-1", is_active=True, real_id="ses_a")]
    )
    gateway.messages_result = [
        _ns(id="m1", role="assistant", text="respuesta"),
    ]
    gateway.permissions_result = [_PendingPermission("per_1")]
    snapshots: list[ResyncSnapshot] = []
    asked: list[dict[str, Any]] = []

    async def on_reconcile(snapshot: ResyncSnapshot) -> None:
        snapshots.append(snapshot)

    async def on_asked(payload: Mapping[str, Any]) -> None:
        asked.append(dict(payload))

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        chat_id=111,
        on_reconcile=on_reconcile,
        on_permission_asked=on_asked,
    )

    await pump.run(max_cycles=1)

    assert [snapshot.reason for snapshot in snapshots] == ["startup"]
    snapshot = snapshots[0]
    assert snapshot.state is gateway.state_result
    assert snapshot.sessions is gateway.sessions_result
    assert [message.id for message in snapshot.messages] == ["m1"]
    assert [request.id for request in snapshot.permissions] == ["per_1"]
    assert gateway.messages_calls == ["chat-1"]
    assert gateway.list_permissions_calls == 1
    assert asked[0]["request_id"] == "per_1"
    assert asked[0]["permission"] == "bash"
    assert asked[0]["metadata"]["command"] == "git commit -m x"
    assert asked[0]["always"] == ["git commit *"]


async def test_resync_event_reconciles_state_and_pending_permissions() -> None:
    gateway = _FakeGateway(
        [[_event("resync", 3, payload={"reason": "overflow"}, turn_id=None)]]
    )
    gateway.state_result = _ns(busy=False, session=None, session_id=None)
    gateway.sessions_result = _ns(sessions=[])
    gateway.permissions_result = [_PendingPermission("per_resync")]
    snapshots: list[ResyncSnapshot] = []
    asked: list[str] = []

    async def on_reconcile(snapshot: ResyncSnapshot) -> None:
        snapshots.append(snapshot)

    async def on_asked(payload: Mapping[str, Any]) -> None:
        asked.append(str(payload["request_id"]))

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        on_reconcile=on_reconcile,
        on_permission_asked=on_asked,
    )

    await pump.run(max_cycles=1)

    assert [snapshot.reason for snapshot in snapshots] == ["startup", "overflow"]
    assert snapshots[1].event is not None
    assert gateway.state_calls == 2
    assert gateway.list_sessions_calls == 2
    assert gateway.list_permissions_calls == 2
    assert asked == ["per_resync", "per_resync"]


async def test_reconnect_resumes_last_event_id_and_dedupes_replayed_events() -> None:
    gateway = _FakeGateway(
        [
            [_event("turn.started", 1), RuntimeError("connection dropped")],
            [_event("turn.started", 1), _event("turn.completed", 2)],
        ]
    )
    turns: list[Event] = []
    sleeps: list[float] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        base_delay=0.5,
        max_delay=30.0,
        jitter=0.5,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    assert pump.reconnects == 1
    assert sleeps == [0.5]
    assert gateway.events_calls == [(None, None), (None, 1)]
    assert [event.type for event in turns] == ["turn.started", "turn.completed"]
    assert pump.last_event_id == 2


async def test_backoff_grows_across_successive_disconnects() -> None:
    gateway = _FakeGateway(
        [
            [RuntimeError("drop 1")],
            [RuntimeError("drop 2")],
            [],
        ]
    )
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        base_delay=0.5,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=3)

    assert pump.reconnects == 2
    assert sleeps == [0.5, 1.0]


async def test_auth_and_transport_errors_do_not_kill_the_pump() -> None:
    gateway = _FakeGateway(
        [
            [GatewayAuthError("revoked")],
            [_event("turn.completed", 9)],
        ]
    )
    turns: list[Event] = []
    sleeps: list[float] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    assert [event.event_id for event in turns] == [9]
    assert pump.reconnects == 1
    assert len(sleeps) == 1


async def test_invalid_cursor_reconnect_triggers_resync_and_pending_permissions() -> None:
    gateway = _FakeGateway(
        [
            [_event("turn.started", 5), RuntimeError("connection dropped")],
            [_event("resync", 0, payload={"reason": "unknown"}, turn_id=None)],
        ]
    )
    gateway.state_result = _ns(busy=False, session=None, session_id=None)
    gateway.sessions_result = _ns(sessions=[])
    gateway.permissions_result = [_PendingPermission("per_after_restart")]
    snapshots: list[ResyncSnapshot] = []
    asked: list[str] = []
    sleeps: list[float] = []

    async def on_reconcile(snapshot: ResyncSnapshot) -> None:
        snapshots.append(snapshot)

    async def on_asked(payload: Mapping[str, Any]) -> None:
        asked.append(str(payload["request_id"]))

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        on_reconcile=on_reconcile,
        on_permission_asked=on_asked,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    assert gateway.events_calls == [(None, None), (None, 5)]
    assert [snapshot.reason for snapshot in snapshots] == ["startup", "unknown"]
    assert snapshots[1].event is not None
    assert snapshots[1].event.type == "resync"
    assert "per_after_restart" in asked
    assert pump.last_event_id == 5
    assert pump.reconnects == 1
    assert len(sleeps) == 1


async def test_terminal_survives_reconnect_without_loss_or_duplication() -> None:
    gateway = _FakeGateway(
        [
            [_event("turn.started", 1), RuntimeError("socket closed")],
            [
                _event("turn.started", 1),
                _event("turn.progress", 2, payload={"text": "casi"}),
                _event("turn.completed", 3, payload={"text": "listo"}),
            ],
        ]
    )
    turns: list[Event] = []
    sleeps: list[float] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    assert gateway.events_calls == [(None, None), (None, 1)]
    assert [event.type for event in turns] == [
        "turn.started",
        "turn.progress",
        "turn.completed",
    ]
    assert [event.event_id for event in turns] == [1, 2, 3]
    assert pump.last_event_id == 3
    assert pump.reconnects == 1
    assert len(sleeps) == 1


async def test_heartbeat_observes_and_resets_liveness_without_moving_cursor() -> None:
    gateway = _FakeGateway(
        [
            [
                _event(
                    HEARTBEAT_EVENT,
                    0,
                    payload={"comment": "hb 1"},
                    turn_id=None,
                    session_id=None,
                ),
                _event(
                    HEARTBEAT_EVENT,
                    0,
                    payload={"comment": "hb 2"},
                    turn_id=None,
                    session_id=None,
                ),
            ]
        ]
    )
    ticks = iter([42.0, 99.0])
    heartbeats: list[dict[str, Any]] = []
    turns: list[Event] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    async def on_heartbeat(payload: Mapping[str, Any]) -> None:
        heartbeats.append(dict(payload))

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_heartbeat=on_heartbeat,
        clock=lambda: next(ticks),
    )

    await pump.run(max_cycles=1)

    assert pump.heartbeats == 2
    assert pump.last_liveness == 99.0
    assert pump.last_event_id is None
    assert turns == []
    assert heartbeats == [{"comment": "hb 1"}, {"comment": "hb 2"}]
    assert pump.reconnects == 0


async def test_heartbeat_stream_drop_still_reconnects_from_last_event_id() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("turn.started", 1),
                _event(
                    HEARTBEAT_EVENT,
                    0,
                    payload={"comment": "hb 1"},
                    turn_id=None,
                    session_id=None,
                ),
                RuntimeError("connection dropped"),
            ],
            [_event("turn.completed", 2)],
        ]
    )
    turns: list[Event] = []
    sleeps: list[float] = []
    heartbeats: list[dict[str, Any]] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    async def on_heartbeat(payload: Mapping[str, Any]) -> None:
        heartbeats.append(dict(payload))

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    pump = TelegramEventPump(
        cast(GatewayClient, gateway),
        on_turn=on_turn,
        on_heartbeat=on_heartbeat,
        base_delay=0.5,
        jitter=0.0,
        sleep=sleep,
        rand=lambda: 0.0,
    )

    await pump.run(max_cycles=2)

    assert gateway.events_calls == [(None, None), (None, 1)]
    assert [event.type for event in turns] == ["turn.started", "turn.completed"]
    assert heartbeats == [{"comment": "hb 1"}]
    assert pump.heartbeats == 1
    assert pump.last_liveness is not None
    assert pump.last_event_id == 2
    assert pump.reconnects == 1
    assert sleeps == [0.5]


async def test_stop_prevents_further_cycles() -> None:
    gateway = _FakeGateway([[_event("turn.started", 1)], [_event("turn.completed", 2)]])
    turns: list[Event] = []
    pump: TelegramEventPump

    async def on_turn(event: Event) -> None:
        turns.append(event)
        pump.stop()

    pump = TelegramEventPump(cast(GatewayClient, gateway), on_turn=on_turn)

    await pump.run(max_cycles=5)

    assert pump.stopped is True
    assert [event.type for event in turns] == ["turn.started"]
    assert len(gateway.events_calls) == 1
    assert pump.reconnects == 0


async def test_stopped_pump_does_not_connect() -> None:
    gateway = _FakeGateway([[_event("turn.started", 1)]])
    pump = TelegramEventPump(cast(GatewayClient, gateway))
    pump.stop()

    await pump.run(max_cycles=1)

    assert gateway.events_calls == []
    assert gateway.state_calls == 0


def _ns(**kwargs: Any) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(**kwargs)

async def test_turn_delta_is_forwarded_to_the_turn_handler() -> None:
    gateway = _FakeGateway(
        [
            [
                _event("hello", 1, turn_id=None),
                _event(
                    "turn.delta",
                    2,
                    payload={"turn_id": "t_1", "seq": 1, "delta": "Hola ", "kind": "text"},
                ),
                _event("turn.text", 3, payload={"text": "Hola"}),
                _event("turn.completed", 4),
            ]
        ]
    )
    turns: list[Event] = []

    async def on_turn(event: Event) -> None:
        turns.append(event)

    pump = TelegramEventPump(cast(GatewayClient, gateway), chat_id=111, on_turn=on_turn)

    await pump.run(max_cycles=1)

    assert [event.type for event in turns] == ["turn.delta", "turn.text", "turn.completed"]
    assert turns[0].payload == {"turn_id": "t_1", "seq": 1, "delta": "Hola ", "kind": "text"}
