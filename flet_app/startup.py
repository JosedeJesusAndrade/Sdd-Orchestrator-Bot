"""Consolidated startup / chrome refresh orchestration (R-STO-03 / D6).

A cold start must stay within a measurable REST budget: one ``GET /v1/sidebar``
(the shared :class:`~flet_app.data.sidebar_snapshot.SidebarSnapshotCache` serves
the conversations/session-state/workdir projections), followed by ONE
``asyncio.gather`` of the independent calls (status, prompt state, messages,
workdir peers, pending permissions). A chrome refresh is at most three calls
(sidebar + status + peers) and a session select is two (status + peers).

Fail-open: an individual call failing degrades to an empty/``None`` value so the
shell still renders; only an auth failure (401/revoked token) re-raises so the
caller can return to onboarding/re-pair.

Flet-free and core-free: it composes the gateway seam and the data controllers.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from flet_app.data.gateway_sources import message_from_dto
from flet_app.data.sidebar import SidebarController, SidebarSnapshot
from flet_app.data.status_strip import StatusStripController
from gateway import dto
from gateway.client import GatewayClient
from gateway.errors import GatewayAuthError
from services.agent_sessions import Message
from services.status_service import StatusSnapshot


@dataclass(frozen=True, slots=True)
class StartupState:
    """Everything the first consolidated startup pass renders."""

    sidebar: SidebarSnapshot
    status: StatusSnapshot | None
    busy: bool
    messages: tuple[Message, ...]
    has_more_history: bool
    peers: tuple[str, ...]
    permissions: tuple[dto.PermissionRequestOut, ...]


@dataclass(frozen=True, slots=True)
class ChromeState:
    """The chrome-only refresh result (sidebar, status strip, workdir peers)."""

    sidebar: SidebarSnapshot
    status: StatusSnapshot | None
    peers: tuple[str, ...]


def _invalidate_cache(sidebar: SidebarController) -> None:
    invalidate = getattr(sidebar, "invalidate_cache", None)
    if callable(invalidate):
        cast(Callable[[], None], invalidate)()


def _rethrow_auth(results: tuple[object, ...]) -> None:
    for result in results:
        if isinstance(result, GatewayAuthError):
            raise result


async def load_startup_state(
    gateway: GatewayClient,
    sidebar: SidebarController,
    status_strip: StatusStripController,
    displayed_session: str | None = None,
    *,
    history_limit: int = 30,
    invalidate: bool = False,
) -> StartupState:
    """Load the initial shell state with a bounded number of REST calls."""
    if invalidate:
        _invalidate_cache(sidebar)
    snapshot = await sidebar.load()
    displayed = displayed_session or snapshot.active_name or "default"
    raw = await asyncio.gather(
        status_strip.load(),
        gateway.state(displayed),
        gateway.messages(displayed, limit=history_limit),
        gateway.workdir_peers(displayed),
        gateway.list_permissions(),
        return_exceptions=True,
    )
    _rethrow_auth(cast(tuple[object, ...], raw))

    status_result = raw[0]
    state_result = raw[1]
    messages_result = raw[2]
    peers_result = raw[3]
    permissions_result = raw[4]

    status = None if isinstance(status_result, BaseException) else status_result
    busy = False if isinstance(state_result, BaseException) else bool(state_result.busy)
    if isinstance(messages_result, BaseException):
        rows: list[dto.MessageOut] = []
    else:
        rows = list(messages_result)
    messages = tuple(message_from_dto(row) for row in rows)
    if isinstance(peers_result, BaseException):
        peers: tuple[str, ...] = ()
    else:
        peers = tuple(str(peer) for peer in peers_result.peers)
    if isinstance(permissions_result, BaseException):
        permissions: tuple[dto.PermissionRequestOut, ...] = ()
    else:
        permissions = tuple(permissions_result)
    return StartupState(
        sidebar=snapshot,
        status=status,
        busy=busy,
        messages=messages,
        has_more_history=len(rows) == history_limit,
        peers=peers,
        permissions=permissions,
    )


async def refresh_chrome(
    gateway: GatewayClient,
    sidebar: SidebarController,
    status_strip: StatusStripController,
    displayed_session: str,
    *,
    invalidate: bool = True,
) -> ChromeState:
    """Refresh the chrome only: sidebar + status + workdir peers (at most 3)."""
    if invalidate:
        _invalidate_cache(sidebar)
    raw = await asyncio.gather(
        sidebar.load(),
        status_strip.load(),
        gateway.workdir_peers(displayed_session),
        return_exceptions=True,
    )
    _rethrow_auth(cast(tuple[object, ...], raw))

    sidebar_result = raw[0]
    status_result = raw[1]
    peers_result = raw[2]

    snapshot = sidebar.snapshot if isinstance(sidebar_result, BaseException) else sidebar_result
    status = None if isinstance(status_result, BaseException) else status_result
    if isinstance(peers_result, BaseException):
        peers: tuple[str, ...] = ()
    else:
        peers = tuple(str(peer) for peer in peers_result.peers)
    return ChromeState(sidebar=snapshot, status=status, peers=peers)


__all__ = [
    "ChromeState",
    "StartupState",
    "load_startup_state",
    "refresh_chrome",
]
