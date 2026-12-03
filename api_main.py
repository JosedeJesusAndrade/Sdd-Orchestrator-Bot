"""Headless API entry point (tasks 7.3 / 7.5 / R-RES-01, R-RES-02).

Runs ONLY the HTTP/SSE API: no Telegram, no polling. It builds the same
frontend-agnostic core graph as the bot (``build_prompt_stack``), takes the
single-process guard, and hands the loop to uvicorn.

``bot.py`` and ``api_main.py`` are mutually exclusive on purpose: both guard the
same ``sessions.json`` with :class:`~services.process_guard.SingleProcessGuard`,
so a second process is rejected before it can touch the store.
"""

from __future__ import annotations

import asyncio

from api.config import ApiSettings
from api.main import run_api
from core_config import setup_logger
from services.composition import build_prompt_stack
from services.process_guard import SessionStoreLockedError, SingleProcessGuard
from utils.logging import get_module_logger

logger = get_module_logger("api_main")


def main() -> None:
    """Build the core, guard the store, and serve the API on one loop."""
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
            },
        )
        asyncio.run(run_api(core, settings))
    finally:
        guard.release()


if __name__ == "__main__":
    main()
