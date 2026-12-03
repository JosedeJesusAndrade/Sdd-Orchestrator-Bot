"""Broker sink lifecycle and idle LRU eviction (task 2.6 / R-SSE-01, R-RES-04)."""

from __future__ import annotations

from api.sse import EventBroker


def test_sink_for_is_stable_per_conversation() -> None:
    broker = EventBroker()
    assert broker.sink_for("api:a") is broker.sink_for("api:a")


def test_sink_for_creates_distinct_sinks() -> None:
    broker = EventBroker()
    a = broker.sink_for("api:a")
    b = broker.sink_for("api:b")
    assert a is not b
    assert broker.sink_count == 2


def test_subscribe_returns_sink_subscription_and_replay() -> None:
    broker = EventBroker()
    sink = broker.sink_for("api:a")
    sink.append("turn.started", {})
    resolved_sink, subscription, replay = broker.subscribe("api:a", last_event_id=0)
    assert resolved_sink is sink
    assert sink.subscriber_count == 1
    assert [event.type for event in replay.events] == ["turn.started"]
    broker.unsubscribe("api:a", subscription)
    assert sink.subscriber_count == 0


def test_idle_sinks_are_evicted_lru() -> None:
    broker = EventBroker(max_sinks=2)
    broker.sink_for("api:a")
    broker.sink_for("api:b")
    broker.sink_for("api:a")  # touch a so b is the least-recently-used
    broker.sink_for("api:c")

    assert broker.sink_count == 2
    assert broker.has_sink("api:a") is True
    assert broker.has_sink("api:b") is False
    assert broker.has_sink("api:c") is True


def test_sink_with_subscriber_is_not_evicted() -> None:
    broker = EventBroker(max_sinks=1)
    a = broker.sink_for("api:a")
    _, subscription, _ = broker.subscribe("api:a")
    broker.sink_for("api:b")  # cap exceeded, but a is protected

    assert broker.has_sink("api:a") is True
    assert a.subscriber_count == 1
    broker.unsubscribe("api:a", subscription)


def test_busy_sink_is_not_evicted() -> None:
    broker = EventBroker(max_sinks=1)
    a = broker.sink_for("api:a")
    a.begin_turn()
    broker.sink_for("api:b")  # cap exceeded, but a is busy

    assert broker.has_sink("api:a") is True
    a.end_turn()
