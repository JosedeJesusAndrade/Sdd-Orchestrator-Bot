"""Helpers to run the real uvicorn server on an ephemeral loopback port.

The integration tests genuinely serve HTTP (task 7.1 / R-RES-01) instead of
mocking the transport, so they bind ``127.0.0.1`` on a free port and always shut
the server down afterwards. Nothing is left listening when a test returns.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from api.config import ApiSettings
from api.main import install_api_on_loop, stop_api
from tests.api.support import make_settings

API_TEARDOWN_TIMEOUT_SECONDS = 5.0
API_START_TIMEOUT_SECONDS = 10.0
_REBIND_RETRY_SECONDS = 2.0
_REBIND_POLL_SECONDS = 0.05


class _SignalingServer(uvicorn.Server):
    """``uvicorn.Server`` that signals an Event once startup bound the socket.

    ``running_api`` awaits this signal instead of polling ``/openapi.json``, so
    server startup is event-based and has no sleep/poll loop.
    """

    def __init__(self, config: uvicorn.Config, ready: asyncio.Event) -> None:
        super().__init__(config)
        self._ready = ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self._ready.set()


def free_port() -> int:
    """Reserve-and-release an OS-assigned loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_accepts_connections(host: str, port: int, timeout: float) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        try:
            probe.connect((host, port))
        except OSError:
            return False
        return True


def _rebind_error(host: str, port: int) -> OSError | None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        # SO_REUSEADDR lets a freshly stopped server's address be re-bound
        # even when closed connections linger in TIME_WAIT (Linux keeps them
        # for ~60s after SSE teardown). The connect probe above still catches
        # any real listener, so this cannot mask a server that is still up.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as exc:
            return exc
    return None


def assert_port_is_closed(
    host: str,
    port: int,
    *,
    timeout: float = 0.5,
    rebind_timeout: float = _REBIND_RETRY_SECONDS,
) -> None:
    """Assert nothing is listening on ``host:port`` anymore.

    Primary check: a TCP connect attempt must fail (normally
    ``ConnectionRefusedError``); if it succeeds a server is still listening and
    the assertion fails immediately. Secondary check: the address must be
    re-bindable with ``SO_REUSEADDR``. On Linux the bind can briefly report
    ``EADDRINUSE`` while connections from the just-stopped server are in
    ``TIME_WAIT``; retry only that transient error for up to
    ``rebind_timeout`` seconds (small poll), and fail immediately on any other
    bind error or after the deadline. The listener check is never retried.
    """
    assert not _port_accepts_connections(host, port, timeout), (
        f"port {host}:{port} still accepts connections after teardown"
    )
    deadline = time.monotonic() + rebind_timeout
    while True:
        error = _rebind_error(host, port)
        if error is None:
            return
        if (
            error.errno != errno.EADDRINUSE
            or time.monotonic() >= deadline
        ):
            raise AssertionError(
                f"port {host}:{port} cannot be re-bound after teardown: {error}"
            ) from error
        time.sleep(_REBIND_POLL_SECONDS)


async def _teardown_api_task(task: asyncio.Task[None]) -> None:
    """Cancel and await the API task with a bounded wait, never leaking it."""
    if task.done():
        if not task.cancelled():
            task.exception()
        return
    try:
        await asyncio.wait_for(stop_api(task), timeout=API_TEARDOWN_TIMEOUT_SECONDS)
    except TimeoutError:
        task.cancel()
        raise AssertionError(
            f"API server task {task.get_name()!r} did not stop within "
            f"{API_TEARDOWN_TIMEOUT_SECONDS:.1f}s"
        ) from None
    finally:
        if task.done() and not task.cancelled():
            task.exception()
    assert task.done(), "API server task is still pending after teardown"


def live_settings(tmp_path: Path) -> ApiSettings:
    """Settings isolated to ``tmp_path`` bound to an ephemeral loopback port."""
    return replace(make_settings(tmp_path), host="127.0.0.1", port=free_port())


async def _wait_for_start_signal(
    ready: asyncio.Event,
    server_task: asyncio.Task[None],
    *,
    base_url: str,
    timeout: float,
) -> None:
    """Wait on the startup Event, failing fast if the server task dies first."""
    waiter: asyncio.Task[bool] = asyncio.create_task(ready.wait())
    try:
        done, _ = await asyncio.wait(
            {waiter, server_task},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        if not waiter.done():
            waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await waiter
    if ready.is_set():
        return
    if server_task in done:
        error = None if server_task.cancelled() else server_task.exception()
        raise AssertionError(f"API server ended before serving at {base_url}: {error!r}")
    raise AssertionError(f"API server did not come up at {base_url}")


async def wait_until_serving(
    base_url: str,
    *,
    ready: asyncio.Event | None = None,
    server_task: asyncio.Task[None] | None = None,
    timeout: float = API_START_TIMEOUT_SECONDS,
) -> None:
    """Wait until the server is accepting connections.

    When the caller owns the serve task (e.g. ``running_api``) it passes the
    server's ``ready`` startup signal and the task: startup is then awaited
    event-driven with no polling loop. The URL-only fallback remains for
    callers that installed the server themselves and only know its address.
    """
    if ready is not None:
        if server_task is not None:
            await _wait_for_start_signal(
                ready,
                server_task,
                base_url=base_url,
                timeout=timeout,
            )
            return
        try:
            await asyncio.wait_for(ready.wait(), timeout=timeout)
        except TimeoutError:
            raise AssertionError(f"API server did not come up at {base_url}") from None
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    async with httpx.AsyncClient(base_url=base_url, timeout=0.5) as client:
        while True:
            try:
                response = await client.get("/openapi.json")
                if response.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if loop.time() >= deadline:
                raise AssertionError(f"API server did not come up at {base_url}")
            await asyncio.sleep(0.05)


@asynccontextmanager
async def running_api(core: Any, settings: ApiSettings) -> AsyncIterator[httpx.AsyncClient]:
    """Install the API on the current loop, yield a client, then stop it.

    Startup waits on the server's startup signal (no polling/sleep). Teardown
    always runs (success or body failure) and fails loudly if the task refuses
    to stop within the bounded wait.
    """
    ready = asyncio.Event()

    def factory(config: uvicorn.Config) -> uvicorn.Server:
        return _SignalingServer(config, ready)

    task = install_api_on_loop(core, settings, server_factory=factory)
    base_url = f"http://{settings.host}:{settings.port}"
    try:
        await wait_until_serving(base_url, ready=ready, server_task=task)
        async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
            yield client
    finally:
        await _teardown_api_task(task)
