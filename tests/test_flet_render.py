"""Regression tests for the Flet conversation render pipeline (no client).

The Slice 1 screen used to mount the conversation column with
``visible=False`` and reveal it in the SAME page patch that appended the
first message. Some Flet clients never built that subtree, so the prompt
ran to completion while the screen stayed empty (user turn, progress row
and answer all invisible).

These tests pin the invariant that fixes it: the conversation column is
attached and visible from the very first frame, and each ``FletChatView``
appends every turn to its OWN session column and flushes with
``page.update()`` (P1 per-session render, R-UI-03).
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import flet as ft

from flet_app.flet_chat_view import FletChatView
from flet_app.flet_strings import FLET_STRINGS
from flet_app.screens.chat_screen import ChatScreen, build_chat_screen

_REPO = str(Path(__file__).resolve().parents[1])


class FakePage:
    """Minimal stand-in for ``ft.Page``: records update() calls only."""

    def __init__(self) -> None:
        self.update_calls = 0

    def update(self, *controls: ft.Control) -> None:
        self.update_calls += 1


def _build_view(session_name: str = "chat-1") -> tuple[FletChatView, ChatScreen, FakePage]:
    chat = build_chat_screen(model="deepseek/deepseek-flash", workdir=_REPO)
    page = FakePage()
    view = FletChatView(cast(ft.Page, page), chat.conversation, session_name)
    return view, chat, page


def test_conversation_is_mounted_visible_before_any_message() -> None:
    """The scrollable column must never start hidden (root-cause regression)."""
    _, chat, _ = _build_view()

    assert chat.conversation_holder.visible is True
    assert chat.conversation_holder.content is chat.conversation
    assert chat.conversation.controls == []
    assert chat.greeting.visible is True


async def test_send_appends_to_the_attached_visible_column() -> None:
    view, chat, page = _build_view()

    sent = await view.send("hola", role="user")

    assert sent is True
    assert len(chat.conversation.controls) == 1
    # The SAME column instance that is attached to the screen received it.
    assert chat.conversation_holder.content is chat.conversation
    assert chat.conversation_holder.visible is True
    assert page.update_calls == 1


async def test_view_writes_only_to_its_own_column() -> None:
    """Two session views never cross-render (the core P1 invariant)."""
    page = FakePage()
    column_a = ft.ListView(controls=[])
    column_b = ft.ListView(controls=[])
    view_a = FletChatView(cast(ft.Page, page), column_a, "chat-1")
    view_b = FletChatView(cast(ft.Page, page), column_b, "chat-2")

    await view_a.send("para A", role="user")
    await view_b.send("para B", role="assistant")

    assert view_a.session_name == "chat-1"
    assert view_b.session_name == "chat-2"
    assert len(column_a.controls) == 1
    assert len(column_b.controls) == 1
    assert column_a.controls[0] is not column_b.controls[0]


def test_flet_view_exposes_its_own_strings() -> None:
    view, _, _ = _build_view()

    assert view.strings is FLET_STRINGS


async def test_progress_row_is_appended_and_finished_in_place() -> None:
    view, chat, page = _build_view()

    handle = await view.start_progress()
    assert len(chat.conversation.controls) == 1

    await handle.finish("\u2705 Completado.")

    assert len(chat.conversation.controls) == 1, "progress is edited in place"
    assert page.update_calls == 2


async def test_reset_clears_turns_and_keeps_the_column_reusable() -> None:
    """``reset`` empties the attached column and leaves it mounted/reusable."""
    chat = build_chat_screen(model="deepseek/deepseek-flash", workdir=_REPO)
    page = FakePage()
    view = FletChatView(cast(ft.Page, page), chat.conversation, "chat-1")

    await view.send("hola", role="user")
    assert len(chat.conversation.controls) == 1

    view.reset()
    assert chat.conversation.controls == []
    # The same attached column stays visible and reusable.
    assert chat.conversation_holder.visible is True
    assert chat.conversation_holder.content is chat.conversation

    await view.send("otra vez", role="user")
    assert len(chat.conversation.controls) == 1
