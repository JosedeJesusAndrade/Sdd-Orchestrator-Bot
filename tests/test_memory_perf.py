"""Memory/performance guards (R-MEM-01..05 / D9).

Covers the bounded chat history pager (30/150, dedupe, before cursor, load-more
state), ListView on-demand chat rendering, LRU limits for the session view
registry and history switcher, Markdown stylesheet caching, bounded-width
Markdown tables (cells wrap within the chat width; no horizontal-scroll Row),
final streamed Markdown reconciliation, permission queue bound, batch
update flags and progress-handle cleanup. Headless fakes only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import cast

import flet as ft

from flet_app.components.message_bubble import render_message_content
from flet_app.core.design_system import DS
from flet_app.data.message_pager import (
    MAX_LOADED_MESSAGES,
    MESSAGE_PAGE_SIZE,
    MessagePager,
)
from flet_app.data.session_switch import (
    MAX_CACHED_SESSIONS as SWITCHER_MAX_SESSIONS,
)
from flet_app.data.session_switch import (
    MAX_MESSAGES_PER_SESSION,
    SessionSwitcher,
)
from flet_app.data.sidebar import SidebarSnapshot
from flet_app.data.state import LoadReady
from flet_app.flet_chat_view import (
    FletChatView,
    FletProgressHandle,
    render_history,
)
from flet_app.screens.chat_screen import build_chat_screen
from flet_app.session_views import MAX_CACHED_SESSIONS, SessionViewRegistry
from services.agent_sessions import Message

_REPO = str(Path(__file__).resolve().parents[1])
_MAIN = Path(__file__).resolve().parents[1] / "flet_app" / "main.py"


class FakePage:
    def __init__(self) -> None:
        self.update_calls = 0

    def update(self, *controls: ft.Control) -> None:
        self.update_calls += 1


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Timer:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeScheduler:
    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self.jobs: list[tuple[float, Callable[[], None], _Timer]] = []

    def __call__(self, delay: float, callback: Callable[[], None]) -> _Timer:
        timer = _Timer()
        self.jobs.append((self._clock.now + delay, callback, timer))
        return timer

    def advance(self, seconds: float) -> None:
        self._clock.now += seconds
        ready = [job for job in self.jobs if not job[2].cancelled and job[0] <= self._clock.now]
        self.jobs = [job for job in self.jobs if job not in ready]
        for _at, callback, _timer in ready:
            callback()


def _msg(
    index: int,
    *,
    timestamp: int | None = None,
    role: str = "user",
    text: str | None = None,
) -> Message:
    return Message(
        id=f"m{index}",
        role=role,
        text=text if text is not None else f"hola {index}",
        timestamp=index if timestamp is None else timestamp,
    )


# ── 5.1 MessagePager ────────────────────────────────────────────────────


def test_pager_initial_page_sets_has_more_and_before_cursor() -> None:
    pager = MessagePager()
    rows = [_msg(index) for index in range(1, MESSAGE_PAGE_SIZE + 1)]

    added = pager.merge_newer(rows)

    assert added == MESSAGE_PAGE_SIZE
    assert len(pager.messages) == MESSAGE_PAGE_SIZE
    assert pager.has_more is True
    assert pager.oldest_ts_seconds == 1
    assert pager.before_cursor == 2  # oldest_ts_seconds + 1


def test_pager_short_page_has_no_more_history() -> None:
    pager = MessagePager()

    pager.merge_newer([_msg(1), _msg(2)])

    assert pager.has_more is False
    assert pager.oldest_ts_seconds == 1
    assert pager.before_cursor == 2


def test_pager_merge_older_prepends_dedupes_and_keeps_cursor() -> None:
    pager = MessagePager()
    pager.merge_newer([_msg(index) for index in range(31, 41)])  # 10 rows < 30

    older = [_msg(index) for index in range(21, 31)]  # includes no overlap
    added = pager.merge_older(older)
    assert added == 10
    assert [m.id for m in pager.messages] == [f"m{i}" for i in range(21, 41)]
    assert pager.oldest_ts_seconds == 21
    assert pager.before_cursor == 22

    # Re-fetching the overlapping page adds nothing and clears has_more.
    duplicate_rows = [_msg(index) for index in range(21, 31)]
    assert pager.merge_older(duplicate_rows) == 0
    assert pager.has_more is False


def test_pager_merge_older_full_page_keeps_has_more_until_cap() -> None:
    pager = MessagePager()
    pager.merge_newer([_msg(index) for index in range(31, 61)])

    added = pager.merge_older([_msg(index) for index in range(1, 31)])

    assert added == 30
    assert len(pager.messages) == 60
    assert pager.has_more is True
    assert pager.oldest_ts_seconds == 1


def test_pager_merge_older_trims_oldest_past_the_cap() -> None:
    pager = MessagePager()
    for start in (121, 91, 61, 31, 1):
        pager.merge_older([_msg(index) for index in range(start, start + 30)])
    assert len(pager.messages) == MAX_LOADED_MESSAGES == 150
    assert pager.messages[0].id == "m1"

    older = [_msg(index) for index in range(-29, 1)]
    added = pager.merge_older(older, max_loaded=MAX_LOADED_MESSAGES)

    assert added == 0
    assert len(pager.messages) == 150
    # The oldest rows are trimmed: the window still starts at the same oldest.
    assert pager.messages[0].id == "m1"
    assert pager.has_more is False


def test_pager_normalizes_millisecond_epochs_for_before_cursor() -> None:
    base_ms = 1_700_000_000_000
    pager = MessagePager()
    rows = [
        _msg(index, timestamp=base_ms + (index - 1) * 1000)
        for index in range(1, MESSAGE_PAGE_SIZE + 1)
    ]

    pager.merge_newer(rows)

    assert pager.oldest_ts_seconds == 1_700_000_000
    assert pager.before_cursor == 1_700_000_001_000


def test_pager_merge_newer_dedupes_and_keeps_newest() -> None:
    pager = MessagePager()
    pager.merge_newer([_msg(index) for index in range(1, 11)])

    added = pager.merge_newer([_msg(index) for index in range(6, 16)])

    assert added == 5
    assert [m.id for m in pager.messages] == [f"m{i}" for i in range(1, 16)]
    assert len({m.id for m in pager.messages}) == len(pager.messages)


# ── 5.2 ListView on-demand ──────────────────────────────────────────────


def test_chat_screen_and_registry_use_on_demand_listview() -> None:
    chat = build_chat_screen(model="deepseek/deepseek-flash", workdir=_REPO)
    registry = SessionViewRegistry(cast(ft.Page, FakePage()))
    column = registry.column_for("chat-1")

    for control in (chat.conversation, column):
        assert isinstance(control, ft.ListView)
        assert control.build_controls_on_demand is True
        assert control.auto_scroll is True
        assert control.expand is True
        assert control.spacing == DS.spacing.chat_turn_gap
    assert chat.conversation_holder.content is chat.conversation
    assert chat.conversation_holder.visible is True


def test_render_history_keeps_markdown_tables_bounded() -> None:
    column = ft.ListView(controls=[])
    table = "| A | B |\n| --- | --- |\n| 1 | 2 |"

    rendered = render_history(
        column,
        [
            _msg(1, text=table, role="assistant"),
            _msg(2, text="texto plano", role="assistant"),
        ],
    )

    assert rendered == 2
    first = cast(ft.Container, column.controls[0])
    markdown = cast(ft.Markdown, first.content)
    assert isinstance(markdown, ft.Markdown)
    assert markdown.value == table
    second = cast(ft.Container, column.controls[1])
    assert isinstance(second.content, ft.Markdown)


# ── 5.3 LRU registry + switcher ─────────────────────────────────────────


def test_registry_evicts_least_recently_used_session() -> None:
    evicted: list[str] = []
    registry = SessionViewRegistry(
        cast(ft.Page, FakePage()),
        max_sessions=2,
        on_evict=evicted.append,
    )

    registry.column_for("chat-a")
    registry.column_for("chat-b")
    registry.column_for("chat-a")  # touch a -> b is now LRU
    registry.column_for("chat-c")

    assert evicted == ["chat-b"]
    assert set(registry.known()) == {"chat-a", "chat-c"}
    assert MAX_CACHED_SESSIONS == 8


def test_registry_protects_displayed_and_active_sessions() -> None:
    protected = {"chat-shown"}
    evicted: list[str] = []
    registry = SessionViewRegistry(
        cast(ft.Page, FakePage()),
        max_sessions=2,
        protected=protected.__contains__,
        on_evict=evicted.append,
    )

    registry.column_for("chat-shown")
    registry.column_for("chat-old")
    registry.column_for("chat-new")

    assert evicted == ["chat-old"]
    assert set(registry.known()) == {"chat-shown", "chat-new"}


def test_registry_may_exceed_cap_when_all_sessions_are_protected() -> None:
    registry = SessionViewRegistry(
        cast(ft.Page, FakePage()),
        max_sessions=2,
        protected=lambda _name: True,
    )

    registry.column_for("chat-1")
    registry.column_for("chat-2")
    registry.column_for("chat-3")

    assert set(registry.known()) == {"chat-1", "chat-2", "chat-3"}


def test_registry_rebuilds_evicted_view_and_control() -> None:
    registry = SessionViewRegistry(cast(ft.Page, FakePage()), max_sessions=1)
    first_view = registry.view_for("chat-1")
    first_column = registry.column_for("chat-1")

    registry.column_for("chat-2")

    assert "chat-1" not in registry.known()
    rebuilt_view = registry.view_for("chat-1")
    assert rebuilt_view is not first_view
    assert registry.column_for("chat-1") is not first_column


def _snapshot(active_name: str | None) -> SidebarSnapshot:
    return SidebarSnapshot(
        expanded=False,
        sessions=(),
        active_real_id=None,
        workdir="C:/proj",
        model="deepseek/deepseek-flash",
        state=LoadReady(None),
        error=None,
        profile_name="Ana",
        active_name=active_name,
    )


class FakeSidebar:
    def __init__(self, active_name: str | None) -> None:
        self._snapshot = _snapshot(active_name)

    @property
    def snapshot(self) -> SidebarSnapshot:
        return self._snapshot

    async def select(self, name: str) -> SidebarSnapshot:
        self._snapshot = replace(self._snapshot, active_name=name)
        return self._snapshot


class CountingHistory:
    def __init__(self, messages: int = 1) -> None:
        self.calls: list[str] = []
        self.messages = messages

    async def __call__(self, name: str) -> list[Message]:
        self.calls.append(name)
        return [
            Message(
                id=f"{name}-{index}",
                role="user",
                text=f"hola {index}",
                timestamp=index + 1,
            )
            for index in range(self.messages)
        ]


async def test_switcher_cache_is_bounded_lru() -> None:
    history = CountingHistory()
    switcher = SessionSwitcher(
        FakeSidebar(None),
        history,
        max_sessions=2,
        max_messages=MAX_MESSAGES_PER_SESSION,
    )

    await switcher.switch("chat-a")
    await switcher.switch("chat-b")
    await switcher.switch("chat-a")  # touch a -> b is now LRU
    await switcher.switch("chat-c")

    assert switcher.cached("chat-b") is None
    assert switcher.cached("chat-a") is not None
    assert switcher.cached("chat-c") is not None
    assert switcher.current == "chat-c"


async def test_switcher_never_evicts_current_and_caps_sessions() -> None:
    history = CountingHistory()
    switcher = SessionSwitcher(
        FakeSidebar(None),
        history,
        max_sessions=SWITCHER_MAX_SESSIONS,
    )

    for index in range(SWITCHER_MAX_SESSIONS + 2):
        await switcher.switch(f"chat-{index}")

    assert SWITCHER_MAX_SESSIONS == 8
    assert switcher.cached("chat-0") is None
    assert switcher.cached("chat-1") is None
    assert switcher.cached(f"chat-{SWITCHER_MAX_SESSIONS + 1}") is not None
    assert switcher.current == f"chat-{SWITCHER_MAX_SESSIONS + 1}"

    single = SessionSwitcher(FakeSidebar(None), CountingHistory(), max_sessions=1)
    await single.switch("only-a")
    await single.switch("only-b")
    assert single.cached("only-a") is None
    assert single.cached("only-b") is not None
    assert single.current == "only-b"


async def test_switcher_trims_cached_history_to_the_last_messages() -> None:
    history = CountingHistory(messages=70)
    switcher = SessionSwitcher(FakeSidebar(None), history)

    result = await switcher.switch("chat-a")

    assert MAX_MESSAGES_PER_SESSION == 50
    assert result is not None
    assert len(result.messages) == 50
    assert [m.id for m in result.messages] == [f"chat-a-{i}" for i in range(20, 70)]
    cached = switcher.cached("chat-a")
    assert cached is not None and len(cached) == 50
    assert history.calls == ["chat-a"]


# ── 5.4 progress cleanup wiring ─────────────────────────────────────────


def test_main_wires_progress_cleanup_and_page_size() -> None:
    source = _MAIN.read_text(encoding="utf-8")

    assert "def clear_turn_progress(session: str | None = None)" in source
    assert "active_turns.clear()" in source
    assert "active_turns.discard(session)" in source
    assert "clear_turn_progress()" in source  # resync_effect + on_page_close
    assert "clear_turn_progress(name)" in source  # new_chat
    assert "recover_permissions" not in source
    assert "MessagePager()" in source
    assert "limit=MESSAGE_PAGE_SIZE" in source
    assert "before=before" in source
    assert "render_pager_history" in source


# ── 5.5 Markdown final + batch updates ──────────────────────────────────


def _progress(
    *,
    max_fps: int | None = 20,
) -> tuple[FletProgressHandle, ft.Text, ft.Container, FakePage, FakeClock, FakeScheduler]:
    page = FakePage()
    clock = FakeClock()
    scheduler = FakeScheduler(clock)
    control = ft.Text(value="⏳")
    holder = ft.Container(content=control)
    handle = FletProgressHandle(
        cast(ft.Page, page),
        holder,
        max_fps=max_fps,
        clock=clock,
        schedule=scheduler,
        cancel=lambda timer: timer.cancel(),
    )
    return handle, control, holder, page, clock, scheduler


async def test_final_streamed_text_reconciles_to_markdown_in_same_row() -> None:
    handle, control, holder, page, _clock, _scheduler = _progress()

    await handle.delta("Hola ")
    assert control.value == "Hola "
    await handle.finish("**Hola mundo**")

    assert isinstance(holder.content, ft.Markdown)
    assert holder.content.value == "**Hola mundo**"
    assert page.update_calls == 2


async def test_error_keeps_notice_text_and_cancel_stops_throttle() -> None:
    handle, control, holder, page, _clock, scheduler = _progress(max_fps=20)

    await handle.delta("parcial")
    await handle.delta(" viejo")  # schedules a trailing refresh
    assert page.update_calls == 1
    timer = scheduler.jobs[0][2]
    assert timer.cancelled is False

    handle.cancel()
    assert timer.cancelled is True
    scheduler.advance(1.0)
    assert page.update_calls == 1

    await handle.error("❌ Error")
    assert isinstance(holder.content, ft.Text)
    assert holder.content is control
    assert control.value == "❌ Error"


async def test_batch_update_flags_avoid_per_message_page_updates() -> None:
    page = FakePage()
    column = ft.ListView(controls=[])
    view = FletChatView(cast(ft.Page, page), column, "chat-1", max_fps=20)

    assert await view.send("hola", role="user", update=False) is True
    handle = await view.start_progress(update=False)
    await handle.update("⏳ procesando", update=False)
    await handle.show_final("**fin**", update=False)
    await handle.finish("✅ Completado.", update=False)
    await handle.error("❌ Error", update=False)

    assert page.update_calls == 0
    assert len(column.controls) == 2
    holder = cast(ft.Container, cast(ft.Container, column.controls[1]).content)
    assert isinstance(holder.content, ft.Markdown)
    assert holder.content.value == "**fin**"

    await view.send("otro", role="user")
    assert page.update_calls == 1


async def test_stream_throttle_still_bounds_updates_to_fps() -> None:
    handle, control, _holder, page, _clock, scheduler = _progress(max_fps=20)

    for index in range(30):
        await handle.delta(str(index % 10))

    assert page.update_calls == 1
    scheduler.advance(0.05)
    assert page.update_calls == 2
    assert control.value == "".join(str(index % 10) for index in range(30))


def test_render_message_content_always_returns_bounded_markdown() -> None:
    table = "| A | B |\n|---|---|\n| 1 | 2 |"
    plain = "| not a table |\n\ntexto"

    assert isinstance(render_message_content(table), ft.Markdown)
    assert isinstance(render_message_content(plain), ft.Markdown)
