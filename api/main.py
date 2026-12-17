"""Run the API on the CURRENT event loop (tasks 7.1 / 7.2 / R-RES-01).

The core graph is loop-bound: ``SessionStore``, ``PromptService`` and the SSE
broker all live on one asyncio loop. The API therefore never creates a loop of
its own — it schedules ``uvicorn.Server.serve()`` as an ``asyncio.Task`` on the
loop that is already running (the PTB loop in ``bot.py`` or the loop owned by
``api_main.py``). Shutting it down is cancelling and awaiting that task; a real
uvicorn server still closes its listening sockets via graceful shutdown before
the cancellation propagates.

Importing this module pulls in ``uvicorn``/``fastapi`` but never ``telegram`` or
``flet`` (G7), so it is safe for the headless entry point.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Protocol

import uvicorn

from api.app import create_app
from api.config import ApiSettings
from services.composition import CoreStack

#: Name of the uvicorn serve task, visible in ``asyncio.all_tasks()``.
API_TASK_NAME = "api_server"


class ServerLike(Protocol):
    """Minimal contract of ``uvicorn.Server`` that this module actually drives."""

    async def serve(self) -> None: ...


#: Builds the server from a config. Injectable so tests can run without binding.
ServerFactory = Callable[[uvicorn.Config], ServerLike]


def _default_server_factory(config: uvicorn.Config) -> uvicorn.Server:
    return uvicorn.Server(config)


def build_config(core: CoreStack, settings: ApiSettings) -> uvicorn.Config:
    """Build the uvicorn config bound to ``settings.host``/``settings.port``.

    ``loop="asyncio"`` keeps uvicorn on the running loop; ``log_config=None``
    leaves the project's own logging configuration untouched.
    """
    return uvicorn.Config(
        app=create_app(core, settings),
        host=settings.host,
        port=settings.port,
        loop="asyncio",
        log_config=None,
    )


def _close_active_connections(server: ServerLike) -> None:
    """Close in-flight transports so shutdown cannot wait on a streaming response.

    Uvicorn's ``shutdown()`` waits for every open connection to finish. An SSE
    request never finishes on its own, so cancelling the serve task mid-stream
    would hang until the client closed. Closing the transports triggers a clean
    ``connection_lost``/``http.disconnect``, letting Starlette end the response
    and uvicorn complete its graceful shutdown.
    """
    state = getattr(server, "server_state", None)
    if state is None:
        return
    for connection in tuple(getattr(state, "connections", ())):
        transport = getattr(connection, "transport", None)
        close = getattr(transport, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()


async def _serve_with_graceful_cancel(server: ServerLike) -> None:
    """Run ``server.serve()`` and close its sockets when the task is cancelled.

    Uvicorn's ``serve()`` skips ``shutdown()`` when ``main_loop()`` receives a
    ``CancelledError``, leaving the listening socket bound. Intercepting the
    cancellation here closes any in-flight connections (so streaming responses
    cannot block shutdown) and runs the server's shutdown before re-raising, so
    the task still ends cancelled.
    """
    try:
        await server.serve()
    except asyncio.CancelledError:
        _close_active_connections(server)
        shutdown = getattr(server, "shutdown", None)
        if callable(shutdown):
            with contextlib.suppress(Exception):
                await shutdown()
        raise


def install_api_on_loop(
    core: CoreStack,
    settings: ApiSettings | None = None,
    *,
    server_factory: ServerFactory = _default_server_factory,
) -> asyncio.Task[None]:
    """Schedule the API on the running loop and return its serve task.

    Must be called from within a running event loop (``bot.py`` and
    ``api_main.py`` both do). The returned task is cancellable: cancelling and
    awaiting it is the shutdown path exposed by :func:`stop_api`.
    """
    resolved = settings if settings is not None else ApiSettings.from_config()
    server = server_factory(build_config(core, resolved))
    return asyncio.create_task(_serve_with_graceful_cancel(server), name=API_TASK_NAME)


async def run_api(core: CoreStack, settings: ApiSettings | None = None) -> None:
    """Serve the API on the CURRENT running loop until cancelled.

    This is the headless entry point's coroutine: it schedules the uvicorn task
    on the loop ``asyncio.run`` created and awaits it. It never spins up a
    second loop.
    """
    task = install_api_on_loop(core, settings)
    try:
        await task
    except asyncio.CancelledError:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        raise


async def stop_api(task: asyncio.Task[None] | None) -> None:
    """Cancel and await a server task. Idempotent and never raises."""
    if task is None or task.done():
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
