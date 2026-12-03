"""Helpers to run the real uvicorn server on an ephemeral loopback port.

The integration tests genuinely serve HTTP (task 7.1 / R-RES-01) instead of
mocking the transport, so they bind ``127.0.0.1`` on a free port and always shut
the server down afterwards. Nothing is left listening when a test returns.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

from api.config import ApiSettings
from api.main import install_api_on_loop, stop_api
from tests.api.support import make_settings


def free_port() -> int:
    """Reserve-and-release an OS-assigned loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def live_settings(tmp_path: Path) -> ApiSettings:
    """Settings isolated to ``tmp_path`` bound to an ephemeral loopback port."""
    return replace(make_settings(tmp_path), host="127.0.0.1", port=free_port())


async def wait_until_serving(base_url: str, *, timeout: float = 10.0) -> None:
    """Poll ``/openapi.json`` until the server answers or the deadline passes."""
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
    """Install the API on the current loop, yield a client, then stop it."""
    task = install_api_on_loop(core, settings)
    base_url = f"http://{settings.host}:{settings.port}"
    try:
        await wait_until_serving(base_url)
        async with httpx.AsyncClient(base_url=base_url, timeout=5.0) as client:
            yield client
    finally:
        await stop_api(task)
