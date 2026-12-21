"""Per-session render model registry (P1 R-UI-03/05).

Each session handle owns an isolated ``ft.Column`` + ``FletChatView``. Only the
displayed session's column is mounted; a switch to another session mounts that
column and leaves the previous one detached with its turns intact.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import flet as ft

from flet_app.screens.chat_screen import build_chat_screen
from flet_app.session_views import SessionViewRegistry

_REPO = str(Path(__file__).resolve().parents[1])


class FakePage:
    def __init__(self) -> None:
        self.update_calls = 0

    def update(self, *controls: ft.Control) -> None:
        self.update_calls += 1


def _registry() -> tuple[SessionViewRegistry, FakePage]:
    page = FakePage()
    return SessionViewRegistry(cast(ft.Page, page)), page


def test_registry_isolates_columns_per_session() -> None:
    registry, _ = _registry()

    column_a = registry.column_for("chat-1")
    column_b = registry.column_for("chat-2")

    assert column_a is not column_b
    column_a.controls.append(ft.Text("A"))
    column_b.controls.append(ft.Text("B"))

    assert len(column_a.controls) == 1
    assert len(column_b.controls) == 1
    assert registry.column_for("chat-1") is column_a


async def test_view_for_is_lazy_and_cached_per_session() -> None:
    registry, _ = _registry()

    view_a = registry.view_for("chat-1")
    view_b = registry.view_for("chat-2")

    assert view_a is registry.view_for("chat-1")
    assert view_a is not view_b
    assert view_a.session_name == "chat-1"
    assert view_b.session_name == "chat-2"
    await view_a.send("turno de chat-1")
    assert len(registry.column_for("chat-1").controls) == 1
    assert registry.column_for("chat-2").controls == []
    assert set(registry.known()) == {"chat-1", "chat-2"}


async def test_background_view_writes_only_to_its_own_column() -> None:
    registry, _ = _registry()

    view_a = registry.view_for("chat-1")
    view_b = registry.view_for("chat-2")

    await view_a.send("progreso de A", role="assistant")
    await view_b.send("mensaje de B", role="user")

    assert len(registry.column_for("chat-1").controls) == 1
    assert len(registry.column_for("chat-2").controls) == 1
    assert (
        registry.column_for("chat-1").controls[0] is not registry.column_for("chat-2").controls[0]
    )


def test_set_conversation_mounts_only_displayed() -> None:
    registry, _ = _registry()
    chat = build_chat_screen(model="deepseek/deepseek-flash", workdir=_REPO)

    column_a = registry.column_for("chat-1")
    column_b = registry.column_for("chat-2")

    chat.set_conversation(column_a)
    assert chat.conversation_holder.content is column_a
    assert chat.conversation is column_a

    chat.set_conversation(column_b)
    assert chat.conversation_holder.content is column_b
    # The previous session's column is detached, not destroyed.
    assert chat.conversation_holder.content is not column_a
    assert "chat-1" in registry.known()


async def test_reset_clears_a_sessions_turns_and_rebuilds_its_view() -> None:
    registry, _ = _registry()

    column = registry.column_for("chat-1")
    first_view = registry.view_for("chat-1")
    column.controls.append(ft.Text("viejo turno"))

    registry.reset("chat-1")

    assert column.controls == []
    rebuilt = registry.view_for("chat-1")
    assert rebuilt is not first_view
    await rebuilt.send("turno nuevo")
    assert len(column.controls) == 1
