"""Serial, coalescing effect scheduler for the Flet SSE pump (R-STO-04 / D7).

The SSE pump must never ``await`` heavy work (reconcile / refresh) while
reading the stream. Effects are submitted with a stable key; a single worker
runs them FIFO as they were first queued, while a repeated key replaces the
pending callable IN PLACE (coalescing). A ``resync`` key discards pending
``refresh`` effects because they are superseded by the authoritative resync.

Flet-free and core-free: stdlib ``asyncio`` + logging only.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

Effect = Callable[[], Awaitable[None]]

#: Key whose submission supersedes pending ``refresh`` effects.
RESYNC_KEY = "resync"
REFRESH_KEY = "refresh"


class EffectScheduler(Protocol):
    """Minimal seam the event pump depends on (queue an async effect)."""

    def submit(self, key: str, effect: Effect) -> None: ...


class SerialEffectScheduler:
    """Single-worker FIFO effect queue with per-key coalescing (fail-open)."""

    def __init__(self, *, logger: logging.Logger | None = None) -> None:
        self._logger = logger if logger is not None else logging.getLogger(__name__)
        self._pending: dict[str, Effect] = {}
        self._queue: list[str] = []
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._worker: asyncio.Task[None] | None = None
        self._running = False
        self._closed = False

    @property
    def pending_keys(self) -> tuple[str, ...]:
        """Queued keys in FIFO order (diagnostics/tests)."""
        return tuple(self._queue)

    def start(self) -> None:
        """Start the single worker task (idempotent)."""
        if self._closed or self._worker is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._run())

    def submit(self, key: str, effect: Effect) -> None:
        """Queue ``effect`` under ``key`` (coalescing a pending same-key one)."""
        if self._closed:
            self._logger.debug(
                "Effect ignored on closed scheduler",
                extra={"event": "flet_effect_closed_dropped", "effect_key": key},
            )
            return
        if key == RESYNC_KEY and REFRESH_KEY in self._pending:
            self._pending.pop(REFRESH_KEY, None)
            with contextlib.suppress(ValueError):
                self._queue.remove(REFRESH_KEY)
        if key in self._pending:
            # Same key replaces the pending callable WITHOUT moving its slot.
            self._pending[key] = effect
        else:
            self._pending[key] = effect
            self._queue.append(key)
        self._idle.clear()
        self._wake.set()
        if self._worker is None:
            self.start()

    async def _run(self) -> None:
        while True:
            if not self._queue:
                self._idle.set()
                if self._closed:
                    return
                self._wake.clear()
                await self._wake.wait()
                continue
            key = self._queue.pop(0)
            effect = self._pending.pop(key, None)
            if effect is None:
                continue
            self._running = True
            try:
                await effect()
            except asyncio.CancelledError:
                raise
            except Exception:
                self._logger.exception(
                    "Effect failed; worker continues",
                    extra={"event": "flet_effect_failed", "effect_key": key},
                )
            finally:
                self._running = False

    async def drain(self) -> None:
        """Wait until every submitted effect has finished running."""
        if self._worker is None:
            if self._queue or self._pending:
                self.start()
            if self._worker is None:
                return
        while self._queue or self._pending or self._running:
            await self._idle.wait()

    async def close(self) -> None:
        """Stop accepting effects, drop pending work and cancel the worker."""
        self._closed = True
        self._queue.clear()
        self._pending.clear()
        self._wake.set()
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
        self._idle.set()


__all__ = [
    "REFRESH_KEY",
    "RESYNC_KEY",
    "Effect",
    "EffectScheduler",
    "SerialEffectScheduler",
]
