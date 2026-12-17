"""Behavioral tests for ``TelegramTurnRenderer`` (Phase 3B / R-TG-CLI-03)."""

from __future__ import annotations

import asyncio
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
