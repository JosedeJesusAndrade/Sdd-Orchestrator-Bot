"""Headless entry point (tasks 7.3 / 7.5 / R-RES-01, R-RES-02).

``api_main.main`` must build the shared core, hold the single-process guard, and
run ONLY the API (PTB never imported). The heavy collaborators are swapped for
recorders so the wiring order is asserted without starting uvicorn or the bot.
"""

from __future__ import annotations

from typing import Any

import pytest

import api_main
from services.process_guard import SessionStoreLockedError
from tests.seam_support import run_python


def test_importing_api_main_does_not_load_telegram_or_flet() -> None:
    result = run_python(
        "import sys\nimport api_main\nprint('telegram' in sys.modules, 'flet' in sys.modules)\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False False"


def test_main_acquires_guard_builds_core_and_runs_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    run_calls: list[tuple[Any, Any]] = []

    class FakeGuard:
        def __init__(self, path: str) -> None:
            self.path = path

        def acquire(self) -> None:
            order.append("acquire")

        def release(self) -> None:
            order.append("release")

    core = object()

    def fake_build() -> object:
        order.append("build")
        return core

    async def fake_run(received_core: object, settings: object) -> None:
        order.append("run")
        run_calls.append((received_core, settings))

    monkeypatch.setattr(api_main, "SingleProcessGuard", FakeGuard)
    monkeypatch.setattr(api_main, "build_prompt_stack", fake_build)
    monkeypatch.setattr(api_main, "run_api", fake_run)

    api_main.main()

    assert order == ["acquire", "build", "run", "release"]
    assert run_calls and run_calls[0][0] is core


def test_main_exits_1_when_the_store_is_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []

    class LockedGuard:
        def __init__(self, path: str) -> None:
            self.path = path

        def acquire(self) -> None:
            raise SessionStoreLockedError(self.path)

        def release(self) -> None:  # pragma: no cover - never reached
            order.append("release")

    monkeypatch.setattr(api_main, "SingleProcessGuard", LockedGuard)
    monkeypatch.setattr(
        api_main,
        "build_prompt_stack",
        lambda: order.append("build"),  # pragma: no cover - must not run
    )
    monkeypatch.setattr(
        api_main,
        "run_api",
        lambda *args, **kwargs: order.append("run"),  # pragma: no cover
    )

    with pytest.raises(SystemExit) as exc_info:
        api_main.main()

    assert exc_info.value.code == 1
    assert order == []
