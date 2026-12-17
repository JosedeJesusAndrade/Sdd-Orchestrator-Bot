"""Teardown/hermeticity proof for the loopback uvicorn integration helper.

The helper runs uvicorn as an asyncio task on the current loop (no server
thread, no child process). These tests verify that leaving ``running_api`` --
both on success and when the test body raises -- releases the listening port
and leaves no pending API task, thread, or multiprocessing child behind.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import multiprocessing
import threading
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from api.main import API_TASK_NAME, install_api_on_loop, stop_api
from api.tokens import TokenStore
from tests.api.server_helpers import (
    assert_port_is_closed,
    live_settings,
    running_api,
    wait_until_serving,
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


async def test_cancelling_server_mid_stream_closes_port_and_leaves_no_task(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = live_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token, _client_id = token_store.issue()
    task = install_api_on_loop(cast(Any, fake_core()), settings)
    base_url = f"http://{settings.host}:{settings.port}"
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, object]] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))

    client = httpx.AsyncClient(base_url=base_url, timeout=5.0)
    stream_cm = client.stream(
        "GET", "/v1/events", headers={"Authorization": f"Bearer {token}"}
    )
    stop_task: asyncio.Task[None] | None = None
    try:
        await wait_until_serving(base_url)
        response = await stream_cm.__aenter__()
        assert response.status_code == 200
        lines = response.aiter_lines()
        while True:
            line = await asyncio.wait_for(anext(lines), timeout=5.0)
            if line.startswith("event: hello"):
                break
        assert _pending_api_tasks(), "server must be serving the in-flight SSE request"

        with caplog.at_level(logging.ERROR):
            stop_task = asyncio.create_task(stop_api(task))
            done, _pending = await asyncio.wait({stop_task}, timeout=5.0)
            assert stop_task in done, "server task did not stop within 5s mid-stream"
            await stop_task
    finally:
        if stop_task is not None and not stop_task.done():
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stop_task
        with contextlib.suppress(Exception):
            await stream_cm.__aexit__(None, None, None)
        await client.aclose()
        if not task.done():
            task.cancel()
            done, _pending = await asyncio.wait({task}, timeout=5.0)
            if task in done:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        loop.set_exception_handler(previous_handler)

    assert task.done() and task.cancelled()
    assert_port_is_closed(settings.host, settings.port)
    assert _pending_api_tasks() == []
    assert multiprocessing.active_children() == []
    assert unhandled == []
    assert [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR] == []
