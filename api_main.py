"""Headless API entry point and sole owner of the core process resources.

Owns the frontend-agnostic core graph (``build_prompt_stack``), the
single-process guard on ``sessions.json`` and the OpenCode server lifecycle
(ensure + supervisor + shutdown) on one asyncio loop. It serves ONLY the
HTTP/SSE API: no Telegram and no Flet.

``API_ENABLED`` has readiness semantics here: ``api_main`` always serves ``/v1``
so the bot can reach it; the flag is reported by ``GET /v1/ready`` as
``api_enabled`` (and gates its ``ready`` verdict). ``bot.py`` runs concurrently
as a pure HTTP/SSE client and never takes the guard or builds the core.
"""

from __future__ import annotations

import asyncio

from api.config import ApiSettings
from api.main import run_api
from core_config import setup_logger
from services.composition import CoreStack, build_prompt_stack
from services.opencode_server.errors import OpenCodeServerError
from services.process_guard import SessionStoreLockedError, SingleProcessGuard
from services.server_lifecycle import (
    log_startup_failure,
    start_server_lifecycle,
    stop_server_lifecycle,
)
from utils.logging import get_module_logger

logger = get_module_logger("api_main")


async def _noop_start_polling() -> None:
    """The headless API has no polling loop; the lifecycle seam stays explicit."""
    return None


async def _run_api_with_lifecycle(core: CoreStack, settings: ApiSettings) -> None:
    """Ensure/supervise the engine, serve the API, then stop what we own."""
    supervisor: asyncio.Task[None] | None = None
    try:
        try:
            supervisor = await start_server_lifecycle(
                core.server_manager,
                start_polling=_noop_start_polling,
            )
        except OpenCodeServerError as exc:
            log_startup_failure(exc)
            raise SystemExit(1) from None
        await run_api(core, settings)
    finally:
        await stop_server_lifecycle(core.server_manager, supervisor)


def main() -> None:
    """Guard the store, build the core, own the engine lifecycle, serve ``/v1``."""
    setup_logger()
    settings = ApiSettings.from_config()

    guard = SingleProcessGuard(settings.lock_path)
    try:
        guard.acquire()
    except SessionStoreLockedError as exc:
        logger.critical(
            str(exc),
            extra={"event": "session_store_locked", "lock_path": settings.lock_path},
        )
        raise SystemExit(1) from None

    try:
        core = build_prompt_stack()
        logger.info(
            "Starting headless API",
            extra={
                "event": "api_main_start",
                "host": settings.host,
                "port": settings.port,
                "api_enabled": settings.enabled,
            },
        )
        asyncio.run(_run_api_with_lifecycle(core, settings))
    finally:
        guard.release()


if __name__ == "__main__":
    main()
