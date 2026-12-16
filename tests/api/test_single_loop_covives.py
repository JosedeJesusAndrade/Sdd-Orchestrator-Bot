"""G11 validation: one clean loop for PTB-like work and uvicorn (task 7.7).

Decision: ``nest_asyncio.apply()`` is NOT required. PTB's only nested-loop usage
lives in its ``run_polling`` convenience method, which ``bot.py`` never calls (it
drives ``initialize``/``start``/``updater.start_polling`` directly). So the bot
now uses a single ``asyncio.run`` loop, and uvicorn co-lives on that loop with a
concurrent PTB-like task. These tests document and prove that decision without
starting the real bot.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.api.server_helpers import live_settings, running_api
from tests.api.support import fake_core

_BOT_SOURCE = Path(__file__).resolve().parents[2] / "bot.py"


def test_bot_entrypoint_no_longer_needs_nest_asyncio() -> None:
    source = _BOT_SOURCE.read_text(encoding="utf-8")
    assert "import nest_asyncio" not in source
    assert "nest_asyncio.apply()" not in source
    assert "asyncio.run(run_bot())" in source


@pytest.mark.slow
async def test_uvicorn_covives_with_a_telegram_like_task(tmp_path: Path) -> None:
    core = fake_core()
    settings = live_settings(tmp_path)

    ticks = 0
    stop = asyncio.Event()

    async def telegram_like_polling() -> None:
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    ticker = asyncio.create_task(telegram_like_polling())
    try:
        async with running_api(core, settings) as client:
            before = ticks
            response = await client.get("/openapi.json")
            assert response.status_code == 200

            # Both tasks share the same loop: the ticker keeps advancing while
            # uvicorn serves HTTP.
            assert ticker is not asyncio.current_task()
            assert ticker.done() is False
            await asyncio.sleep(0.05)
            assert ticks > before
    finally:
        stop.set()
        await ticker

    assert ticker.done() is True
