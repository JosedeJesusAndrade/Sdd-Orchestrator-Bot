"""Flet disconnect/close wiring: schedule the guard without ``page.run_task``.

Root cause pinned here: ``page.run_task`` reads ``page.session.connection.loop``
but at disconnect/close time ``session.connection`` is already ``None``. It then
raises ``AttributeError`` *before* scheduling, so the coroutine is never awaited
and ``DisconnectGuard`` never runs in the Flet app.

The fix schedules on the running event loop instead. These tests simulate the
dead page (``session.connection = None``) and prove the guard still executes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast

import pytest

from flet_app.main import _schedule_close_guard, _schedule_disconnect_guard
from flet_app.resilience import DisconnectGuard


class _FakeSession:
    """A page session whose connection is already torn down."""

    def __init__(self) -> None:
        self.connection: Any = None


class _FakePage:
    """Mimics Flet's ``page.run_task`` failure ordering (coroutine first)."""

    def __init__(self) -> None:
        self.session = _FakeSession()

    def run_task(self, handler: Any, *args: Any, **kwargs: Any) -> Any:
        coro: Any = handler(*args, **kwargs)
        try:
            # Flet returns ``self.session.connection.loop.create_task(...)``.
            connection = self.session.connection
            loop = connection.loop
            return loop.create_task(coro)
        except AttributeError:
            coro.close()
            raise


class _AbortSpy:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self) -> bool:
        self.calls += 1
        return True


def _guard(grace_s: float) -> tuple[DisconnectGuard, _AbortSpy]:
    spy = _AbortSpy()
    return DisconnectGuard(spy, grace_s=grace_s), spy


async def test_disconnect_runs_the_guard_with_a_dead_page_connection() -> None:
    page = _FakePage()
    guard, spy = _guard(grace_s=0.0)

    # The old wiring exploded on a dead connection and never scheduled the guard.
    with pytest.raises(AttributeError):
        page.run_task(guard.on_disconnect)
    await asyncio.sleep(0)
    assert spy.calls == 0

    # The extracted helper ignores the page and schedules on the running loop.
    _schedule_disconnect_guard(guard)
    await asyncio.sleep(0.02)

    assert spy.calls == 1


async def test_close_runs_the_guard_with_a_dead_page_connection() -> None:
    page = _FakePage()
    guard, spy = _guard(grace_s=10.0)

    with pytest.raises(AttributeError):
        page.run_task(guard.on_close)
    await asyncio.sleep(0)
    assert spy.calls == 0

    _schedule_close_guard(guard)
    await asyncio.sleep(0.02)

    assert spy.calls == 1


async def test_repeated_disconnects_do_not_stack_aborts() -> None:
    guard, spy = _guard(grace_s=0.02)

    # Multiple disconnects fire in real life. Only one grace timer may survive.
    _schedule_disconnect_guard(guard)
    _schedule_disconnect_guard(guard)
    _schedule_disconnect_guard(guard)
    await asyncio.sleep(0.1)

    assert spy.calls == 1


async def test_close_after_disconnect_leaves_no_orphan_abort() -> None:
    guard, spy = _guard(grace_s=10.0)

    _schedule_disconnect_guard(guard)
    await asyncio.sleep(0)  # let the disconnect arm its long grace timer
    _schedule_close_guard(guard)
    await asyncio.sleep(0.02)

    # The close aborts once; the pending grace timer was disarmed, no second one.
    assert spy.calls == 1


async def test_disarm_before_the_scheduled_disconnect_task_runs_cancels_the_abort() -> None:
    guard, spy = _guard(grace_s=0.02)

    # The helper arms the grace timer synchronously. A fast reconnect calls
    # ``disarm`` on the same tick, before the loop runs the grace sleep; the
    # abort must not fire even though the queued task had not started yet.
    _schedule_disconnect_guard(guard)
    guard.disarm()
    await asyncio.sleep(0.05)

    assert spy.calls == 0


class _DisarmSpy:
    """A stand-in guard that records the synchronous close-path cleanup."""

    def __init__(self) -> None:
        self.disarms = 0

    @property
    def armed(self) -> bool:
        return False

    def disarm(self) -> None:
        self.disarms += 1

    async def on_close(self) -> bool:
        return True


def test_scheduling_without_a_running_loop_is_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    guard, spy = _guard(grace_s=0.0)

    with caplog.at_level(logging.DEBUG, logger="flet_app.main"):
        _schedule_disconnect_guard(guard)

    assert spy.calls == 0
    assert any(
        "event=flet_guard_skip" in record.getMessage() for record in caplog.records
    )


def test_close_without_a_running_loop_still_cleans_up_synchronously(
    caplog: pytest.LogCaptureFixture,
) -> None:
    spy = _DisarmSpy()

    # No running loop: the async abort cannot be scheduled, but the synchronous
    # disarm still runs so the guard's state is consistent afterwards.
    with caplog.at_level(logging.DEBUG, logger="flet_app.main"):
        _schedule_close_guard(cast(DisconnectGuard, spy))

    assert spy.disarms == 1
    assert any(
        "event=flet_guard_skip" in record.getMessage() for record in caplog.records
    )
