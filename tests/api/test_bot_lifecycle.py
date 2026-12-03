"""bot.py API wiring (task 7.2 / R-RES-01).

Drives the small ``_start_api`` / ``_stop_api`` helpers directly so the phase-7
wiring is proven without importing PTB's update loop or starting polling. The
default (``API_ENABLED`` OFF) must be a no-op that leaves the bot untouched.
"""

from __future__ import annotations

import asyncio

import pytest

import bot
from api.config import API_ENABLED as _DEFAULT_API_ENABLED


def test_api_is_off_by_default() -> None:
    """The shipped configuration keeps the embedded API disabled."""
    assert _DEFAULT_API_ENABLED is False


def test_start_api_is_a_noop_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bot, "API_ENABLED", False)

    assert bot._start_api(object()) is None  # type: ignore[arg-type]


def test_start_api_installs_on_the_current_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import main as api_main

    calls: list[object] = []
    sentinel = object()

    def fake_install(core: object) -> object:
        calls.append(core)
        return sentinel

    monkeypatch.setattr(bot, "API_ENABLED", True)
    monkeypatch.setattr(api_main, "install_api_on_loop", fake_install)

    core = object()
    assert bot._start_api(core) is sentinel  # type: ignore[arg-type]
    assert calls == [core]


async def test_stop_api_cancels_and_awaits(monkeypatch: pytest.MonkeyPatch) -> None:
    async def forever() -> None:
        await asyncio.Event().wait()

    task = asyncio.create_task(forever())

    await bot._stop_api(task)

    assert task.done() is True
    assert task.cancelled() is True


async def test_stop_api_without_task_is_a_noop() -> None:
    await bot._stop_api(None)


async def test_stop_api_does_not_fail_on_a_finished_task() -> None:
    task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(0))
    await task

    await bot._stop_api(task)

    assert task.done() is True
