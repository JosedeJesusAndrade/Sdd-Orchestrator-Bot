"""Teardown/hermeticity proof for the loopback uvicorn integration helper.

The helper runs uvicorn as an asyncio task on the current loop (no server
thread, no child process). These tests verify that leaving ``running_api`` --
both on success and when the test body raises -- releases the listening port
and leaves no pending API task, thread, or multiprocessing child behind.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import threading
from pathlib import Path

import pytest

from api.main import API_TASK_NAME
from tests.api.server_helpers import (
    assert_port_is_closed,
    live_settings,
    running_api,
)
from tests.api.support import fake_core


def _pending_api_tasks() -> list[asyncio.Task[object]]:
    return [
        task
        for task in asyncio.all_tasks()
        if task.get_name() == API_TASK_NAME and not task.done()
    ]


async def test_running_api_teardown_closes_port_and_leaves_no_task(
    tmp_path: Path,
) -> None:
    settings = live_settings(tmp_path)
    threads_before = set(threading.enumerate())

    async with running_api(fake_core(), settings) as client:
        response = await client.get("/openapi.json")
        assert response.status_code == 200
        assert _pending_api_tasks(), "server task must be alive while serving"

    assert_port_is_closed(settings.host, settings.port)
    assert _pending_api_tasks() == []
    assert multiprocessing.active_children() == []
    assert set(threading.enumerate()) <= threads_before


async def test_running_api_teardown_releases_port_on_body_failure(
    tmp_path: Path,
) -> None:
    settings = live_settings(tmp_path)

    with pytest.raises(RuntimeError, match="body failure"):
        async with running_api(fake_core(), settings) as client:
            response = await client.get("/openapi.json")
            assert response.status_code == 200
            raise RuntimeError("body failure")

    assert_port_is_closed(settings.host, settings.port)
    assert _pending_api_tasks() == []
    assert multiprocessing.active_children() == []
