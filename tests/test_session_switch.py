"""Tests for ``SessionSwitcher`` — the BUG #2 no-reload + history cache.

Identity is the stable bot HANDLE (``chat-N``/``default``), so drafts (no
``real_id``) switch just like adopted sessions. The switcher is driven with tiny
structural fakes (no Flet, no services): the sidebar records ``select`` calls and
the history loader counts fetches.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

from flet_app.data.session_switch import SessionSwitcher, SwitchResult
from flet_app.data.sidebar import SidebarSnapshot
from flet_app.data.state import LoadReady
from services.agent_sessions import ConversationSummary, Message


def _summary(
    name: str,
    *,
    real_id: str | None = "ses_x",
    active: bool = False,
) -> ConversationSummary:
    return ConversationSummary(
        real_id=real_id,
        title=name,
        created_at=0,
        updated_at=0,
        message_count=0,
        directory="/w",
        agent="opencode",
        is_active=active,
        adopted_name=name,
        name=name,
    )


def _snapshot(
    active_name: str | None, sessions: tuple[ConversationSummary, ...] = ()
) -> SidebarSnapshot:
    return SidebarSnapshot(
        expanded=False,
        sessions=sessions,
        active_real_id=None,
        workdir="C:/proj",
        model="deepseek/deepseek-flash",
        state=LoadReady(None),
        error=None,
        profile_name="Ana",
        active_name=active_name,
    )


class FakeSidebar:
    def __init__(self, active_name: str | None, sessions: tuple[ConversationSummary, ...] = ()):
        self._snapshot = _snapshot(active_name, sessions)
        self.select_calls: list[str] = []

    @property
    def snapshot(self) -> SidebarSnapshot:
        return self._snapshot

    async def select(self, name: str) -> SidebarSnapshot:
        self.select_calls.append(name)
        self._snapshot = replace(self._snapshot, active_name=name)
        return self._snapshot


class FakeHistory:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, name: str) -> list[Message]:
        self.calls.append(name)
        return [Message(id=f"{name}-1", role="user", text="hola", timestamp=1)]


async def test_tapping_the_active_session_at_startup_loads_it() -> None:
    """At startup the newest is active but the chat shows the welcome.

    The first tap must LOAD it (a fresh switcher has no loaded session, so the
    active one is NOT the loaded one); only the SECOND tap — now that the chat
    is showing it — skips with zero reload (BUG #2 preserved).
    """
    sidebar = FakeSidebar("chat-1", sessions=(_summary("chat-1", active=True),))
    history = FakeHistory()
    switcher = SessionSwitcher(sidebar, history)

    first = await switcher.switch("chat-1")

    assert isinstance(first, SwitchResult)
    assert [message.text for message in first.messages] == ["hola"]
    assert sidebar.select_calls == ["chat-1"]
    assert history.calls == ["chat-1"]
    assert switcher.current == "chat-1"

    again = await switcher.switch("chat-1")

    assert again is None
    assert sidebar.select_calls == ["chat-1"]
    assert history.calls == ["chat-1"]


async def test_tapping_another_session_loads_it_and_tracks_current() -> None:
    sidebar = FakeSidebar("chat-a", sessions=(_summary("chat-a", active=True),))
    history = FakeHistory()
    switcher = SessionSwitcher(sidebar, history)

    await switcher.switch("chat-a")  # the active/newest, not yet loaded -> loads
    other = await switcher.switch("chat-b")  # different from current -> loads

    assert isinstance(other, SwitchResult)
    assert switcher.current == "chat-b"
    assert history.calls == ["chat-a", "chat-b"]


async def test_new_chat_reset_makes_the_next_tap_load() -> None:
    """``main.new_chat`` clears the cache and forgets the loaded session."""

    sidebar = FakeSidebar("chat-a")
    history = FakeHistory()
    switcher = SessionSwitcher(sidebar, history)

    await switcher.switch("chat-a")
    assert await switcher.switch("chat-a") is None  # skip while loaded

    switcher.invalidate()
    switcher.reset_current()  # exactly what ``main.new_chat`` does

    assert switcher.current is None
    reloaded = await switcher.switch("chat-a")
    assert isinstance(reloaded, SwitchResult)
    assert switcher.current == "chat-a"
    assert history.calls == ["chat-a", "chat-a"]


async def test_switch_loads_history_and_serves_it_from_cache() -> None:
    sidebar = FakeSidebar(None)
    history = FakeHistory()
    switcher = SessionSwitcher(sidebar, history)

    first_a = await switcher.switch("chat-a")
    await switcher.switch("chat-b")
    back_to_a = await switcher.switch("chat-a")

    assert isinstance(first_a, SwitchResult)
    assert isinstance(back_to_a, SwitchResult)
    assert history.calls == ["chat-a", "chat-b"]  # the second visit hit the cache
    assert first_a.messages == back_to_a.messages
    assert [message.text for message in back_to_a.messages] == ["hola"]


async def test_switch_reports_the_updated_snapshot() -> None:
    sidebar = FakeSidebar("chat-a")
    switcher = SessionSwitcher(sidebar, FakeHistory())

    result = await switcher.switch("chat-b")

    assert result is not None
    assert result.snapshot.active_name == "chat-b"
    assert sidebar.select_calls == ["chat-b"]


async def test_invalidate_forces_a_reload() -> None:
    sidebar = FakeSidebar(None)
    history = FakeHistory()
    switcher = SessionSwitcher(sidebar, history)

    await switcher.switch("chat-a")
    switcher.invalidate("chat-a")
    await switcher.switch("chat-b")
    await switcher.switch("chat-a")

    assert history.calls == ["chat-a", "chat-b", "chat-a"]


async def test_invalidate_all_clears_every_entry() -> None:
    sidebar = FakeSidebar(None)
    history = FakeHistory()
    switcher = SessionSwitcher(sidebar, history)

    await switcher.switch("chat-a")
    await switcher.switch("chat-b")
    switcher.invalidate()
    await switcher.switch("chat-a")
    await switcher.switch("chat-b")

    assert history.calls == ["chat-a", "chat-b", "chat-a", "chat-b"]


async def test_cached_reports_only_cached_entries() -> None:
    switcher = SessionSwitcher(FakeSidebar(None), FakeHistory())

    await switcher.switch("chat-a")

    assert switcher.cached("chat-a") is not None
    assert switcher.cached("chat-b") is None


async def test_cache_is_keyed_by_handle_for_drafts_too() -> None:
    """A draft (``real_id=None``) switches and caches by its handle."""
    sidebar = FakeSidebar("chat-1", sessions=(_summary("chat-1", real_id=None, active=True),))
    history = FakeHistory()
    switcher = SessionSwitcher(sidebar, history)

    first = await switcher.switch("chat-1")
    again = await switcher.switch("chat-1")

    assert isinstance(first, SwitchResult)
    assert again is None
    assert history.calls == ["chat-1"]
    assert switcher.cached("chat-1") == first.messages


async def test_switching_between_sessions_is_under_200ms_with_fakes() -> None:
    """The orchestration itself adds no latency; only the (cached) history does."""

    calls: list[str] = []

    async def history(name: str) -> list[Any]:
        calls.append(name)
        return []

    switcher = SessionSwitcher(FakeSidebar("chat-a"), history)
    started = time.perf_counter()
    await switcher.switch("chat-b")
    await switcher.switch("chat-c")
    await switcher.switch("chat-b")  # cached
    elapsed = time.perf_counter() - started

    assert calls == ["chat-b", "chat-c"]
    assert elapsed < 0.2
