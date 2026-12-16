"""Same-loop uvicorn integration (tasks 7.1 / R-RES-01).

``install_api_on_loop`` must schedule ``uvicorn.Server.serve()`` on the loop that
is ALREADY running and return a cancellable task. These tests use the real
server on an ephemeral loopback port for the serve proof, plus an injected
server double for the loop-identity/cancellation contract.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any, cast

import pytest

from api import main as api_main
from api.config import ApiSettings
from api.main import API_TASK_NAME, install_api_on_loop, run_api, stop_api
from tests.api.server_helpers import live_settings, running_api
from tests.api.support import fake_core


@pytest.mark.slow
async def test_installed_task_serves_a_request(tmp_path: Path) -> None:
    core = fake_core()
    settings = live_settings(tmp_path)

    async with running_api(core, settings) as client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    assert "/v1/status" in response.json()["paths"]


async def test_install_uses_the_current_loop_and_cancels_cleanly() -> None:
    class FakeServer:
        def __init__(self) -> None:
            self.loop: asyncio.AbstractEventLoop | None = None
            self.served = asyncio.Event()
            self.stopped = False

        async def serve(self) -> None:
            self.loop = asyncio.get_running_loop()
            self.served.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.stopped = True

    server = FakeServer()
    task = install_api_on_loop(
        cast(Any, fake_core()),
        ApiSettings.from_config(),
        server_factory=lambda _config: server,
    )

    assert task.get_name() == API_TASK_NAME
    await asyncio.wait_for(server.served.wait(), timeout=1)
    assert server.loop is asyncio.get_running_loop()
    assert task.done() is False

    await stop_api(task)

    assert task.done() is True
    assert server.stopped is True


async def test_run_api_awaits_the_task_and_is_cancellable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[bool] = []

    class FakeServer:
        async def serve(self) -> None:
            ran.append(True)
            await asyncio.Event().wait()

    monkeypatch.setattr(
        api_main,
        "install_api_on_loop",
        lambda _core, _settings=None: asyncio.create_task(FakeServer().serve()),
    )

    task = asyncio.create_task(run_api(cast(Any, fake_core())))
    for _ in range(100):
        if ran:
            break
        await asyncio.sleep(0)
    assert ran == [True]

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled() is True
