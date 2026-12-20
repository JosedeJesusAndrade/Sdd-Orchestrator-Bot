"""Behavioral tests for ``TelegramTurnRenderer`` (Phase 3B / R-TG-CLI-03)."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, cast

from frontends.telegram.bot_port import MessageInfo
from frontends.telegram.event_pump import ResyncSnapshot
from frontends.telegram.strings import TELEGRAM_STRINGS
from frontends.telegram.turn_renderer import (
    TELEGRAM_SOURCE_LABEL,
    TelegramTurnRenderer,
    TelegramTurnView,
)
from gateway.client import Event


def _event(
    event_type: str,
    *,
    event_id: int = 1,
    turn_id: str | None = "t_1",
    session_id: str | None = "ses_a",
    session_name: str | None = "chat-1",
    payload: dict[str, Any] | None = None,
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


class _FakeSender:
    def __init__(self, *, block_edit: bool = False) -> None:
        self.plain: list[tuple[int, str]] = []
        self.edits: list[tuple[int, int, str]] = []
        self.formatted: list[tuple[int, str]] = []
        self._next_id = 0
        self.edit_started = asyncio.Event()
        self.release_edit = asyncio.Event()
        if not block_edit:
            self.release_edit.set()

    async def send_plain(self, chat_id: int, text: str) -> MessageInfo:
        self._next_id += 1
        self.plain.append((chat_id, text))
        return MessageInfo(chat_id=chat_id, message_id=self._next_id, text=text)

    async def edit_message(self, chat_id: int, message_id: int, text: str) -> MessageInfo:
        self.edits.append((chat_id, message_id, text))
        self.edit_started.set()
        await self.release_edit.wait()
        return MessageInfo(chat_id=chat_id, message_id=message_id, text=text)

    async def send_formatted(self, chat_id: int, text: str) -> list[MessageInfo]:
        self.formatted.append((chat_id, text))
        return [MessageInfo(chat_id=chat_id, message_id=999, text=text)]


async def test_started_sends_placeholder_and_duplicates_are_ignored() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)

    await renderer.handle_event(_event("turn.started"))
    await renderer.handle_event(_event("turn.started"))

    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]


async def test_progress_edits_the_placeholder_and_skips_identical_copy() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)

    await renderer.handle_event(_event("turn.started"))
    await renderer.handle_event(_event("turn.progress", payload={"text": "p1"}))
    await renderer.handle_event(_event("turn.progress", payload={"text": "p1"}))
    await renderer.handle_event(_event("turn.progress", payload={"text": "p2"}))

    assert sender.edits == [
        (111, 1, "p1"),
        (111, 1, "p2"),
    ]


async def test_progress_coalesces_to_the_latest_update_while_editing() -> None:
    sender = _FakeSender(block_edit=True)
    renderer = TelegramTurnRenderer(sender, 111)
    await renderer.handle_event(_event("turn.started"))

    first = asyncio.create_task(
        renderer.handle_event(_event("turn.progress", payload={"text": "p1"}))
    )
    await sender.edit_started.wait()
    await renderer.handle_event(_event("turn.progress", payload={"text": "p2"}))
    await renderer.handle_event(_event("turn.progress", payload={"text": "p3"}))
    sender.release_edit.set()
    await first

    assert sender.edits == [
        (111, 1, "p1"),
        (111, 1, "p3"),
    ]


async def test_text_uses_send_formatted_and_preserves_copy() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)
    text = f"{TELEGRAM_STRINGS.new_session.format(name='chat-1')}respuesta"

    await renderer.handle_event(_event("turn.started"))
    await renderer.handle_event(_event("turn.text", payload={"text": text}))

    assert sender.formatted == [(111, text)]


async def test_completed_edits_placeholder_with_telegram_copy() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)

    await renderer.handle_event(_event("turn.started"))
    await renderer.handle_event(_event("turn.completed", payload={"text": "completed"}))
    await renderer.handle_event(_event("turn.completed", payload={"text": "completed"}))

    assert sender.edits == [(111, 1, TELEGRAM_STRINGS.completed)]
    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]


async def test_cancelled_and_error_use_telegram_copy_and_preserve_detail() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)

    await renderer.handle_event(_event("turn.started", turn_id="t_cancel"))
    await renderer.handle_event(_event("turn.cancelled", turn_id="t_cancel"))
    await renderer.handle_event(_event("turn.started", turn_id="t_error"))
    await renderer.handle_event(
        _event(
            "turn.error",
            turn_id="t_error",
            payload={"kind": "turn_error", "detail": "❌ Error: boom"},
        )
    )

    assert sender.edits == [
        (111, 1, TELEGRAM_STRINGS.cancelled),
        (111, 2, "❌ Error: boom"),
    ]


async def test_terminal_without_placeholder_sends_copy_to_the_chat() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)

    await renderer.handle_event(_event("turn.completed", payload={}))

    assert sender.plain == [(111, TELEGRAM_STRINGS.completed)]


async def test_turns_are_keyed_by_session_and_turn_id() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)

    await renderer.handle_event(_event("turn.started", turn_id="t1", session_id="s1"))
    await renderer.handle_event(_event("turn.started", turn_id="t2", session_id="s1"))
    await renderer.handle_event(_event("turn.progress", turn_id="t1", session_id="s1", payload={"text": "a"}))
    await renderer.handle_event(_event("turn.progress", turn_id="t2", session_id="s1", payload={"text": "b"}))

    assert sender.plain == [
        (111, TELEGRAM_STRINGS.processing),
        (111, TELEGRAM_STRINGS.processing),
    ]
    assert sender.edits == [
        (111, 1, "a"),
        (111, 2, "b"),
    ]


async def test_reconcile_busy_recovers_placeholder_and_real_events_adopt_it() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)
    snapshot = ResyncSnapshot(
        reason="startup",
        state=_ns(busy=True, session="chat-1", session_id="ses_a"),
        sessions=_ns(
            sessions=[_ns(name="chat-1", is_active=True, real_id="ses_a")]
        ),
        messages=(),
        permissions=(),
    )

    await renderer.reconcile(snapshot)
    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]

    await renderer.handle_event(_event("turn.started", turn_id="t_real"))
    await renderer.handle_event(
        _event("turn.completed", turn_id="t_real", payload={})
    )

    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]
    assert sender.edits == [(111, 1, TELEGRAM_STRINGS.completed)]
    assert sender.formatted == []


async def test_reconcile_busy_then_terminal_replay_adopts_orphan_placeholder() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)
    busy = ResyncSnapshot(
        reason="startup",
        state=_ns(busy=True, session="chat-1", session_id="ses_a"),
        sessions=_ns(
            sessions=[_ns(name="chat-1", is_active=True, real_id="ses_a")]
        ),
        messages=(),
        permissions=(),
    )

    await renderer.reconcile(busy)
    await renderer.handle_event(
        _event("turn.completed", turn_id="t_replayed", payload={})
    )

    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]
    assert sender.edits == [(111, 1, TELEGRAM_STRINGS.completed)]
    assert sender.formatted == []


async def test_reconcile_busy_is_idempotent_across_restarts() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)
    busy = ResyncSnapshot(
        reason="startup",
        state=_ns(busy=True, session="chat-1", session_id="ses_a"),
        sessions=_ns(
            sessions=[_ns(name="chat-1", is_active=True, real_id="ses_a")]
        ),
        messages=(),
        permissions=(),
    )

    await renderer.reconcile(busy)
    await renderer.reconcile(busy)

    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]
    assert sender.edits == []


async def test_reconcile_terminal_delivers_last_assistant_message_once() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)
    snapshot = ResyncSnapshot(
        reason="startup",
        state=_ns(busy=False, session="chat-1", session_id="ses_a"),
        sessions=_ns(
            sessions=[_ns(name="chat-1", is_active=True, real_id="ses_a")]
        ),
        messages=(_ns(id="m1", role="assistant", text="respuesta final"),),
        permissions=(),
    )

    await renderer.reconcile(snapshot)
    await renderer.reconcile(snapshot)

    assert sender.formatted == [(111, "respuesta final")]
    assert sender.plain == []


async def test_reconcile_finishes_an_orphan_placeholder_with_terminal_result() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111)
    busy = ResyncSnapshot(
        reason="startup",
        state=_ns(busy=True, session="chat-1", session_id="ses_a"),
        sessions=_ns(
            sessions=[_ns(name="chat-1", is_active=True, real_id="ses_a")]
        ),
        messages=(),
        permissions=(),
    )
    await renderer.reconcile(busy)
    done = ResyncSnapshot(
        reason="resync",
        state=_ns(busy=False, session="chat-1", session_id="ses_a"),
        sessions=busy.sessions,
        messages=(_ns(id="m1", role="assistant", text="respuesta final"),),
        permissions=(),
    )

    await renderer.reconcile(done)

    assert sender.formatted == [(111, "respuesta final")]
    assert sender.edits == [(111, 1, TELEGRAM_STRINGS.completed)]


def test_turn_view_exposes_telegram_metadata() -> None:
    view = TelegramTurnView()
    assert view.source_label == TELEGRAM_SOURCE_LABEL == "\U0001f4f1 Telegram"
    assert cast(Any, view).strings is TELEGRAM_STRINGS
    assert TelegramTurnRenderer.source_label == "\U0001f4f1 Telegram"


def _ns(**kwargs: Any) -> Any:
    return SimpleNamespace(**kwargs)

# ── Streaming turn.delta renderer (R-CLI-02) ──────────────────────────


def _delta(
    seq: int,
    delta: str,
    *,
    event_id: int = 2,
    kind: str = "text",
    turn_id: str = "t_1",
) -> Event:
    return _event(
        "turn.delta",
        event_id=event_id,
        turn_id=turn_id,
        payload={"turn_id": turn_id, "seq": seq, "delta": delta, "kind": kind},
    )


def _fake_clock() -> tuple[list[float], Any]:
    now = [0.0]
    return now, (lambda: now[0])


async def test_delta_accumulates_and_throttles_edits_with_coalescing() -> None:
    now, clock = _fake_clock()
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)
        now[0] += delay

    sender = _FakeSender()
    renderer = TelegramTurnRenderer(
        sender,
        111,
        delta_edit_interval=1.0,
        clock=clock,
        sleep=sleep,
    )
    await renderer.handle_event(_event("turn.started"))

    await renderer.handle_event(_delta(1, "Hola ", event_id=2))
    assert sender.edits == [(111, 1, "Hola ")]

    # Both deltas land inside the 1 s window; they coalesce into one edit.
    await renderer.handle_event(_delta(2, "mun", event_id=3))
    await renderer.handle_event(_delta(3, "do", event_id=4))
    for _ in range(3):
        await asyncio.sleep(0)

    assert sender.edits == [
        (111, 1, "Hola "),
        (111, 1, "Hola mundo"),
    ]
    assert sleeps == [1.0]


async def test_delta_seq_dedupes_ignores_non_text_and_logs_gap(
    caplog: Any,
) -> None:
    now, clock = _fake_clock()

    async def sleep(delay: float) -> None:
        now[0] += delay

    sender = _FakeSender()
    renderer = TelegramTurnRenderer(
        sender,
        111,
        delta_edit_interval=1.0,
        clock=clock,
        sleep=sleep,
    )
    await renderer.handle_event(_event("turn.started"))

    with caplog.at_level(logging.WARNING):
        await renderer.handle_event(_delta(1, "uno", event_id=2))
        now[0] += 2.0
        # Duplicate seq is ignored.
        await renderer.handle_event(_delta(1, "duplicado", event_id=3))
        # Non-text kinds and empty deltas are ignored.
        await renderer.handle_event(_delta(2, "razonamiento", event_id=4, kind="reasoning"))
        await renderer.handle_event(_delta(2, "", event_id=5))
        # Gap 1 -> 3 logs a warning but still accumulates; turn.text reconciles.
        await renderer.handle_event(_delta(3, "tres", event_id=6))
        now[0] += 2.0
        # Out-of-order older seq is ignored.
        await renderer.handle_event(_delta(2, "tarde", event_id=7))

    assert sender.edits == [
        (111, 1, "uno"),
        (111, 1, "unotres"),
    ]
    gaps = [
        record
        for record in caplog.records
        if record.__dict__.get("event") == "telegram_delta_seq_gap"
    ]
    assert len(gaps) == 1
    assert gaps[0].__dict__["received_seq"] == 3


async def test_delta_preview_truncates_and_final_turn_text_is_authoritative() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(
        sender,
        111,
        delta_edit_interval=1.0,
        clock=lambda: 0.0,
        sleep=lambda delay: asyncio.sleep(0),
    )
    await renderer.handle_event(_event("turn.started"))

    await renderer.handle_event(_delta(1, "x" * 4500, event_id=2))
    assert len(sender.edits) == 1
    assert len(sender.edits[0][2]) == 4000

    # A pending trailing edit is dropped when the authoritative text lands.
    await renderer.handle_event(_delta(2, "pendiente", event_id=3))
    final_text = "y" * 4500
    await renderer.handle_event(_event("turn.text", event_id=4, payload={"text": final_text}))
    for _ in range(3):
        await asyncio.sleep(0)

    assert sender.formatted == [(111, final_text)]
    assert len(sender.edits) == 1


class _FailingEditSender(_FakeSender):
    async def edit_message(self, chat_id: int, message_id: int, text: str) -> MessageInfo:
        self.edits.append((chat_id, message_id, text))
        raise RuntimeError("transient edit failure")


async def test_delta_edit_failure_is_non_destructive_and_final_still_delivers() -> None:
    sender = _FailingEditSender()
    renderer = TelegramTurnRenderer(sender, 111, clock=lambda: 0.0)
    await renderer.handle_event(_event("turn.started"))

    await renderer.handle_event(_delta(1, "parcial", event_id=2))
    await renderer.handle_event(_event("turn.text", event_id=3, payload={"text": "final"}))
    await renderer.handle_event(_event("turn.completed", event_id=4, payload={}))

    assert sender.formatted == [(111, "final")]
    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]
    assert sender.edits[-1][2] == TELEGRAM_STRINGS.completed


async def test_delta_opens_placeholder_once_and_terminal_finishes_it() -> None:
    sender = _FakeSender()
    renderer = TelegramTurnRenderer(sender, 111, clock=lambda: 0.0)

    await renderer.handle_event(_delta(1, "sin started", event_id=2))
    await renderer.handle_event(_event("turn.started", event_id=3))
    await renderer.handle_event(_event("turn.completed", event_id=4, payload={}))

    assert sender.plain == [(111, TELEGRAM_STRINGS.processing)]
    assert sender.edits == [
        (111, 1, "sin started"),
        (111, 1, TELEGRAM_STRINGS.completed),
    ]


def test_telegram_stream_edit_interval_knob_normalization() -> None:
    from core_config import (
        normalize_telegram_stream_edit_interval_s,
    )

    assert normalize_telegram_stream_edit_interval_s(None) == 1.0
    assert normalize_telegram_stream_edit_interval_s("0.05") == 0.05
    assert normalize_telegram_stream_edit_interval_s("30") == 30.0
    assert normalize_telegram_stream_edit_interval_s("0") == 1.0
    assert normalize_telegram_stream_edit_interval_s("-1") == 1.0
    assert normalize_telegram_stream_edit_interval_s("31") == 1.0
    assert normalize_telegram_stream_edit_interval_s("nope") == 1.0
