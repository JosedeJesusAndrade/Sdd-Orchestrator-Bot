"""Headless entry point: guard, core, OpenCode lifecycle and API ownership.

``api_main.main`` must acquire the single-process guard, build the shared core,
start the OpenCode server lifecycle (ensure + supervisor), run ONLY the API and
finally stop the lifecycle and release the guard. ``API_ENABLED`` keeps
readiness semantics: it is passed through to ``/v1/ready`` while the API still
serves. Heavy collaborators are swapped for recorders so no server/engine starts.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

import api_main
from api.config import ApiSettings
from services.opencode_server.errors import OpenCodeServerConfigError
from services.process_guard import SessionStoreLockedError
from tests.seam_support import ImportProbeCache, loaded_modules


def test_importing_api_main_does_not_load_telegram_or_flet(
    import_probes: ImportProbeCache,
) -> None:
    result = import_probes.probe("api_main", watch=("telegram", "flet"))
    assert result.returncode == 0, result.stderr
    assert loaded_modules(result) == set()


def test_main_acquires_guard_builds_core_and_owns_engine_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    run_calls: list[tuple[Any, Any]] = []
    manager = object()

    class FakeGuard:
        def __init__(self, path: str) -> None:
            self.path = path

        def acquire(self) -> None:
            order.append("acquire")

        def release(self) -> None:
            order.append("release")

    core = SimpleNamespace(server_manager=manager)
    supervisor = object()

    def fake_build() -> object:
        order.append("build")
        return core

    async def fake_start(server_manager: object, *, start_polling: Any) -> object:
        order.append("start_lifecycle")
        assert server_manager is manager
        await start_polling()
        return supervisor

    async def fake_stop(server_manager: object, received_supervisor: object) -> None:
        order.append("stop_lifecycle")
        assert server_manager is manager
        assert received_supervisor is supervisor

    async def fake_run(received_core: object, settings: object) -> None:
        order.append("run")
        run_calls.append((received_core, settings))

    monkeypatch.setattr(api_main, "SingleProcessGuard", FakeGuard)
    monkeypatch.setattr(api_main, "build_prompt_stack", fake_build)
    monkeypatch.setattr(api_main, "start_server_lifecycle", fake_start)
    monkeypatch.setattr(api_main, "stop_server_lifecycle", fake_stop)
    monkeypatch.setattr(api_main, "run_api", fake_run)

    api_main.main()

    assert order == [
        "acquire",
        "build",
        "start_lifecycle",
        "run",
        "stop_lifecycle",
        "release",
    ]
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


def test_engine_startup_failure_logs_exits_and_stops_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    failures: list[str] = []
    manager = object()

    class FakeGuard:
        def __init__(self, path: str) -> None:
            self.path = path

        def acquire(self) -> None:
            order.append("acquire")

        def release(self) -> None:
            order.append("release")

    def fake_build() -> object:
        order.append("build")
        return SimpleNamespace(server_manager=manager)

    async def fake_start(server_manager: object, *, start_polling: Any) -> object:
        order.append("start_lifecycle")
        raise OpenCodeServerConfigError("OPENCODE_SERVER_PASSWORD is missing")

    async def fake_stop(server_manager: object, supervisor: object) -> None:
        order.append("stop_lifecycle")
        assert server_manager is manager
        assert supervisor is None

    async def fake_run(received_core: object, settings: object) -> None:  # pragma: no cover
        order.append("run")

    def fake_log(error: OpenCodeServerConfigError) -> None:
        failures.append(type(error).__name__)
        order.append("log_failure")

    monkeypatch.setattr(api_main, "SingleProcessGuard", FakeGuard)
    monkeypatch.setattr(api_main, "build_prompt_stack", fake_build)
    monkeypatch.setattr(api_main, "start_server_lifecycle", fake_start)
    monkeypatch.setattr(api_main, "stop_server_lifecycle", fake_stop)
    monkeypatch.setattr(api_main, "run_api", fake_run)
    monkeypatch.setattr(api_main, "log_startup_failure", fake_log)

    with pytest.raises(SystemExit) as exc_info:
        api_main.main()

    assert exc_info.value.code == 1
    assert failures == ["OpenCodeServerConfigError"]
    assert order == [
        "acquire",
        "build",
        "start_lifecycle",
        "log_failure",
        "stop_lifecycle",
        "release",
    ]


def test_main_always_serves_even_when_api_enabled_is_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``API_ENABLED`` is readiness-only; the headless API still starts."""
    settings = replace(ApiSettings.from_config(), enabled=False)
    order: list[str] = []
    received_settings: list[ApiSettings] = []

    class FakeGuard:
        def __init__(self, path: str) -> None:
            self.path = path

        def acquire(self) -> None:
            order.append("acquire")

        def release(self) -> None:
            order.append("release")

    async def fake_start(server_manager: object, *, start_polling: Any) -> object:
        order.append("start_lifecycle")
        return object()

    async def fake_stop(server_manager: object, supervisor: object) -> None:
        order.append("stop_lifecycle")

    async def fake_run(received_core: object, received: ApiSettings) -> None:
        order.append("run")
        received_settings.append(received)

    monkeypatch.setattr(ApiSettings, "from_config", lambda: settings)
    monkeypatch.setattr(api_main, "SingleProcessGuard", FakeGuard)
    monkeypatch.setattr(
        api_main,
        "build_prompt_stack",
        lambda: SimpleNamespace(server_manager=object()),
    )
    monkeypatch.setattr(api_main, "start_server_lifecycle", fake_start)
    monkeypatch.setattr(api_main, "stop_server_lifecycle", fake_stop)
    monkeypatch.setattr(api_main, "run_api", fake_run)

    api_main.main()

    assert order == ["acquire", "start_lifecycle", "run", "stop_lifecycle", "release"]
    assert received_settings[0].enabled is False
