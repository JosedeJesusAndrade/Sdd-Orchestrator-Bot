"""Tests for the composer state machine (CP-02/CP-03/CP-04).

The unit tests validate the configuration and the send↔cancel morph. The real
Enter-newline and autogrow behavior depends on the on-device keyboard, so the
manual APK check is deferred (A7).
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from typing import cast

import flet as ft

from flet_app.components.composer import build_composer
from flet_app.core.design_system import DS
from flet_app.resilience import (
    SESSION_BUSY_NOTICE,
    WorkdirPeerNoticeState,
    busy_notice,
)
from flet_app.session_views import composer_running
from flet_app.ui_strings import WORKDIR_PEER_BANNER, WORKDIR_PEER_INDICATOR
from services.prompt_service import SubmissionResult
from tests.conversation_keys import conv


def test_field_is_multiline_one_to_five_lines_and_never_submits() -> None:
    composer = build_composer(workdir=".")

    assert composer.field.multiline is True
    assert composer.field.min_lines == 1
    assert composer.field.max_lines == 5
    assert composer.field.on_submit is None
    assert composer.field.keyboard_type == ft.KeyboardType.MULTILINE


def test_button_starts_as_send() -> None:
    composer = build_composer(workdir=".")

    assert composer.running is False
    icon = cast(ft.Icon, composer.icon_switcher.content)
    assert icon.icon == ft.Icons.ARROW_UPWARD
    assert composer.send_button.tooltip == "Enviar"
    assert composer.icon_switcher.duration == DS.motion.send_ms


def test_set_running_morphs_to_cancel_and_back() -> None:
    composer = build_composer(workdir=".")

    composer.set_running(True)

    assert composer.running is True
    icon = cast(ft.Icon, composer.icon_switcher.content)
    assert icon.icon == ft.Icons.STOP_CIRCLE
    assert composer.send_button.tooltip == "Cancelar"
    assert composer.send_button.bgcolor == DS.colors.danger

    composer.set_running(False)

    assert composer.running is False
    assert cast(ft.Icon, composer.icon_switcher.content).icon == ft.Icons.ARROW_UPWARD
    assert composer.send_button.bgcolor == DS.colors.accent


def test_set_busy_disables_the_field() -> None:
    composer = build_composer(workdir=".")

    composer.set_busy(True)
    assert composer.field.disabled is True

    composer.set_busy(False)
    assert composer.field.disabled is False


async def test_dispatch_sends_when_idle() -> None:
    composer = build_composer(workdir=".")
    sent: list[str] = []
    cancelled: list[str] = []

    async def on_send(event: object = None) -> None:
        sent.append("send")

    async def on_cancel(event: object = None) -> None:
        cancelled.append("cancel")

    composer.bind(on_send, on_cancel=on_cancel)
    click = cast(Callable[[object], Awaitable[None]], composer.send_button.on_click)
    await click(None)

    assert sent == ["send"]
    assert cancelled == []


async def test_dispatch_cancels_while_running() -> None:
    composer = build_composer(workdir=".")
    sent: list[str] = []
    cancelled: list[str] = []

    async def on_send(event: object = None) -> None:
        sent.append("send")

    async def on_cancel(event: object = None) -> None:
        cancelled.append("cancel")

    composer.bind(on_send, on_cancel=on_cancel)
    composer.set_running(True)
    click = cast(Callable[[object], Awaitable[None]], composer.send_button.on_click)
    await click(None)

    assert cancelled == ["cancel"]
    assert sent == []


def test_set_workdir_updates_the_caption() -> None:
    composer = build_composer(workdir=".")
    path = "C:/Users/marie/Desktop/mono/python/Sdd-Orchestrator-Telegram-Bot"

    composer.set_workdir(path)

    expected = "…" + os.sep + os.sep.join(["python", "Sdd-Orchestrator-Telegram-Bot"])
    assert composer.workdir_text.value == expected
    assert composer.workdir_caption.tooltip == path


class _FakeRunningPrompt:
    """Reports which session handles currently own a turn."""

    def __init__(self, running: set[str]) -> None:
        self._running = running

    def is_running(self, conversation_id: object, session_name: str) -> bool:
        return session_name in self._running


def test_running_reflects_displayed_session() -> None:
    """The composer follows the DISPLAYED session, not a global busy boolean."""
    composer = build_composer(workdir=".")
    prompt = _FakeRunningPrompt({"chat-1"})
    key = conv("flet:local")

    # Displayed chat-1 (running) => cancel.
    composer.set_running(composer_running(prompt, key, "chat-1"))
    assert composer.running is True
    assert cast(ft.Icon, composer.icon_switcher.content).icon == ft.Icons.STOP_CIRCLE
    assert composer.send_button.tooltip == "Cancelar"

    # Displayed chat-2 (idle while chat-1 runs) => send.
    composer.set_running(composer_running(prompt, key, "chat-2"))
    assert composer.running is False
    assert cast(ft.Icon, composer.icon_switcher.content).icon == ft.Icons.ARROW_UPWARD
    assert composer.send_button.tooltip == "Enviar"


# ── Workdir peer warning (R-WORKDIR-02/03) ────────────────────────────────


def test_workdir_peer_state_shows_the_banner_once_then_the_indicator() -> None:
    state = WorkdirPeerNoticeState()

    first = state.evaluate("chat-2", ["chat-1"])
    assert first.show_banner is True
    assert first.show_indicator is False
    assert first.peers == ("chat-1",)

    second = state.evaluate("chat-2", ["chat-1"])
    assert second.show_banner is False
    assert second.show_indicator is True


def test_workdir_peer_state_clears_and_warns_again_after_the_peers_leave() -> None:
    state = WorkdirPeerNoticeState()
    state.evaluate("chat-2", ["chat-1"])

    gone = state.evaluate("chat-2", [])
    assert gone.show_banner is False
    assert gone.show_indicator is False

    again = state.evaluate("chat-2", ["chat-1"])
    assert again.show_banner is True
    assert again.show_indicator is False


def test_workdir_peer_state_ignores_self_and_duplicate_names() -> None:
    state = WorkdirPeerNoticeState()

    notice = state.evaluate("chat-2", ["chat-2", "chat-1", "chat-1"])

    assert notice.peers == ("chat-1",)


def test_workdir_peer_state_dismiss_falls_back_to_the_indicator() -> None:
    state = WorkdirPeerNoticeState()
    state.evaluate("chat-2", ["chat-1"])

    state.dismiss("chat-2")

    assert state.evaluate("chat-2", ["chat-1"]).show_indicator is True


def test_composer_renders_the_banner_and_indicator_without_blocking() -> None:
    composer = build_composer(workdir=".")

    composer.apply_workdir_notice(["chat-1"], show_banner=True, show_indicator=False)
    assert composer.peer_banner.visible is True
    assert composer.peer_indicator.visible is False
    assert composer.field.disabled is False
    banner_row = cast(ft.Row, composer.peer_banner.content)
    assert any(
        isinstance(control, ft.Text) and control.value == WORKDIR_PEER_BANNER
        for control in banner_row.controls
    )

    composer.hide_workdir_banner()
    assert composer.peer_banner.visible is False
    assert composer.peer_indicator.visible is True
    assert composer.peer_indicator.tooltip.startswith(WORKDIR_PEER_INDICATOR)

    composer.apply_workdir_notice([], show_banner=False, show_indicator=False)
    assert composer.peer_banner.visible is False
    assert composer.peer_indicator.visible is False


# ── Copy by reason (R-UI-04 / R-CONC-03) ──────────────────────────────────


def test_busy_notice_for_session_busy_is_the_session_copy() -> None:
    result = SubmissionResult(accepted=False, busy=True, reason="session_busy")

    assert busy_notice(result) == SESSION_BUSY_NOTICE


def test_busy_notice_for_limit_mentions_default_effective_and_env() -> None:
    result = SubmissionResult(accepted=False, busy=True, reason="concurrency_limit")

    notice = busy_notice(result, max_concurrent_turns=5)

    assert notice is not None
    assert "predeterminado es 3" in notice
    assert "límite efectivo actual es 5" in notice
    assert "API_MAX_CONCURRENT_TURNS" in notice

    default_notice = busy_notice(result)
    assert default_notice is not None
    assert "límite efectivo actual es 3" in default_notice


def test_busy_notice_is_none_when_accepted() -> None:
    assert busy_notice(SubmissionResult(accepted=True)) is None


async def test_composer_accepts_a_distinct_session_while_another_runs() -> None:
    """R-UI-04: B can be composed/sent while A runs (capacity permitting)."""
    composer = build_composer(workdir=".")
    prompt = _FakeRunningPrompt({"chat-1"})
    key = conv("flet:local")
    sent: list[str] = []

    async def on_send(event: object = None) -> None:
        sent.append("send")

    composer.bind(on_send)
    composer.set_running(composer_running(prompt, key, "chat-2"))
    composer.set_busy(False)

    assert composer.running is False
    assert composer.field.disabled is False
    click = cast(Callable[[object], Awaitable[None]], composer.send_button.on_click)
    await click(None)
    assert sent == ["send"]
