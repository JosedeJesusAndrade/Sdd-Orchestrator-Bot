"""Shared memo of the fused ``GET /v1/sidebar`` snapshot (R-STO-03 / D6).

The sidebar-derived data sources (conversations, session state, effective
workdir) all project the SAME fused snapshot. Without a shared cache each
controller read would hit ``/v1/sidebar`` again (4x per sidebar load) and the
conversations source would also call ``/v1/conversations``. This module holds a
single memo per shell that is fetched once and reused until explicitly
invalidated after a mutation (open / new chat / rename) or a forced refresh.

Flet-free and core-free: it only depends on the gateway capability protocol.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from gateway import dto


class SidebarCapability(Protocol):
    """The single call this cache needs (satisfied by ``GatewayClient``)."""

    async def sidebar(self) -> dto.SidebarSnapshotOut: ...


class SidebarSnapshotCache:
    """Fetch ``/v1/sidebar`` once and memoize it until invalidated."""

    def __init__(self, gateway: SidebarCapability) -> None:
        self._gateway = gateway
        self._snapshot: dto.SidebarSnapshotOut | None = None
        self._lock = asyncio.Lock()

    @property
    def has_snapshot(self) -> bool:
        """Whether a snapshot is currently memoized (diagnostics/tests)."""
        return self._snapshot is not None

    async def get(self) -> dto.SidebarSnapshotOut:
        """Return the memoized snapshot, fetching it once on a cold cache."""
        cached = self._snapshot
        if cached is not None:
            return cached
        async with self._lock:
            if self._snapshot is None:
                self._snapshot = await self._gateway.sidebar()
            return self._snapshot

    def seed(self, snapshot: dto.SidebarSnapshotOut) -> None:
        """Prime the cache with an already-fetched snapshot."""
        self._snapshot = snapshot

    def invalidate(self) -> None:
        """Drop the memo so the next ``get`` re-fetches from the server."""
        self._snapshot = None


__all__ = ["SidebarCapability", "SidebarSnapshotCache"]
