"""Per-subscriber backpressure policy (task 2.7 / R-RES-04, R-SSE-07).

All assertions are deterministic: ``Subscription.offer`` is synchronous and
never awaits, so the queue is inspected directly with no sleeps.
"""

from __future__ import annotations

import asyncio

from api.sse import RESYNC_BACKPRESSURE, EventEnvelope, Subscription


def _env(event_type: str, event_id: int) -> EventEnvelope:
    return EventEnvelope(
        v=1,
        type=event_type,
        event_id=event_id,
        conversation="api:a",
        turn_id=None,
        session_id=None,
        ts="2026-12-01T00:00:00Z",
        payload={},
    )


def _drain(subscription: Subscription) -> list[EventEnvelope]:
    items: list[EventEnvelope] = []
    while True:
        try:
            items.append(subscription.queue.get_nowait())
        except asyncio.QueueEmpty:
            break
    return items


def test_oldest_non_terminal_dropped_when_full() -> None:
    sub = Subscription("api:a", max_queue=2)
    for event in (_env("turn.text", 1), _env("turn.text", 2)):
        sub.offer(event)
    sub.offer(_env("turn.text", 3))
    ids = [event.event_id for event in _drain(sub)]
    assert ids == [2, 3]


def test_terminal_is_never_dropped() -> None:
    sub = Subscription("api:a", max_queue=2)
    terminal = _env("turn.completed", 1)
    sub.offer(terminal)
    sub.offer(_env("turn.text", 2))
    sub.offer(_env("turn.text", 3))  # drops text id 2, keeps terminal
    items = _drain(sub)
    assert terminal in items
    assert {event.event_id for event in items} == {1, 3}


def test_terminal_drops_a_non_terminal_instead_of_clearing_the_queue() -> None:
    sub = Subscription("api:a", max_queue=2)
    sub.offer(_env("turn.text", 1))
    sub.offer(_env("turn.text", 2))
    terminal = _env("turn.error", 3)
    sub.offer(terminal)
    items = _drain(sub)
    # Terminal is enqueued; only the oldest non-terminal is dropped.
    assert items == [_env("turn.text", 2), terminal]


def test_terminal_of_one_turn_survives_saturation_by_another() -> None:
    sub = Subscription("api:a", max_queue=2)
    terminal_b = _env("turn.completed", 1)
    sub.offer(terminal_b)
    for event_id in (2, 3, 4):  # flood from another turn
        sub.offer(_env("turn.text", event_id))
    items = _drain(sub)
    assert terminal_b in items  # never discarded
    assert all(item.type != "turn.progress" for item in items)


def test_resync_flagged_when_only_terminal_remains() -> None:
    sub = Subscription("api:a", max_queue=1)
    terminal = _env("turn.completed", 1)
    sub.offer(terminal)
    sub.offer(_env("turn.text", 2))  # parses nothing droppable -> resync
    assert sub.needs_resync is True
    assert sub.resync_reason == RESYNC_BACKPRESSURE
    assert _drain(sub) == [terminal]


def test_closed_subscription_ignores_offers() -> None:
    sub = Subscription("api:a", max_queue=2)
    sub.close()
    sub.offer(_env("turn.text", 1))
    assert _drain(sub) == []
