"""Startup/chrome REST budget tests (R-STO-03; D6).

A fake gateway counts every capability call. Cold start must issue exactly one
``GET /v1/sidebar`` (zero ``/v1/conversations``) and at most six REST calls in
total; chrome refresh is at most three; reconnect (invalidate) is at most six.
Fail-open and auth propagation are checked too.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from flet_app.data.gateway_sources import (
    GatewayConversationsSource,
    GatewaySessionStateSource,
    GatewayStatusSource,
    GatewayWorkdirSource,
    GatewayWorkdirSummarySource,
)
from flet_app.data.sidebar import SidebarController
from flet_app.data.sidebar_snapshot import SidebarSnapshotCache
from flet_app.data.status_strip import StatusStripController
from flet_app.startup import load_startup_state, refresh_chrome
from gateway import dto
from gateway.client import GatewayClient
from gateway.errors import GatewayAuthError
from services.conversation import ConversationKey


def _key() -> ConversationKey:
    return ConversationKey("flet:local")


def _as_client(gateway: FakeGateway) -> GatewayClient:
    return cast(GatewayClient, gateway)


def _sidebar_snapshot() -> dto.SidebarSnapshotOut:
    return dto.SidebarSnapshotOut.model_validate(
        {
            "sessions": [
                {
                    "real_id": "ses_a",
                    "title": "Alpha",
                    "created_at": datetime(2026, 1, 1, tzinfo=UTC),
                    "updated_at": datetime(2026, 1, 2, tzinfo=UTC),
                    "message_count": 3,
                    "directory": "/w",
                    "agent": "opencode",
                    "is_active": True,
                    "adopted_name": "chat-1",
                    "name": "chat-1",
                    "pending": False,
                    "busy": True,
                }
            ],
            "active_real_id": "ses_a",
            "workdir": "/w",
            "model": "deepseek/deepseek-flash",
            "profile_name": "Tester",
            "state": "ready",
            "active_name": "chat-1",
        }
    )


def _message(index: int = 1) -> dto.MessageOut:
    return dto.MessageOut.model_validate(
        {
            "id": f"m{index}",
            "role": "user",
            "text": f"hola {index}",
            "timestamp": datetime(2026, 1, 1, tzinfo=UTC),
            "parts": [{"type": "text", "text": f"hola {index}"}],
        }
    )


def _status() -> dto.StatusSnapshotOut:
    return dto.StatusSnapshotOut.model_validate(
        {
            "session_name": "chat-1",
            "session_real_id": "ses_a",
            "model": "deepseek/deepseek-flash",
            "branch": "main",
            "workdir": "/w",
            "provider": "opencode",
            "session_count": 1,
            "created": None,
            "last_used": None,
            "prompt_count": 0,
            "uptime_seconds": 1,
            "created_fallback": "",
            "last_used_fallback": "",
        }
    )


def _permission() -> dto.PermissionRequestOut:
    return dto.PermissionRequestOut.model_validate(
        {
            "id": "per_1",
            "session_id": "ses_a",
            "permission": "bash",
            "patterns": ["git *"],
            "metadata": {"command": "git status"},
            "always": [],
            "message_id": None,
            "call_id": None,
        }
    )


class FakeGateway:
    """Counts every REST capability call; can be told to fail selected ones."""

    def __init__(self, *, rows: int = 1) -> None:
        self.calls: Counter[str] = Counter()
        self.fail: dict[str, BaseException] = {}
        self.rows = [_message(index) for index in range(rows)]
        self.snapshot = _sidebar_snapshot()
        self.workdir_root = Path("/w")

    def _hit(self, name: str) -> None:
        self.calls[name] += 1
        exc = self.fail.get(name)
        if exc is not None:
            raise exc

    async def sidebar(self) -> dto.SidebarSnapshotOut:
        self._hit("sidebar")
        return self.snapshot

    async def conversations(self, limit: int = 50) -> list[dto.ConversationSummaryOut]:
        self._hit("conversations")
        return []

    async def status(self) -> dto.StatusSnapshotOut:
        self._hit("status")
        return _status()

    async def state(self, session: str | None = None) -> dto.PromptStateResponse:
        self._hit("state")
        return dto.PromptStateResponse.model_validate(
            {
                "busy": True,
                "session_id": "ses_a",
                "server_status": "busy",
                "session": session,
            }
        )

    async def messages(
        self, handle: str, limit: int = 50, before: int | None = None
    ) -> list[dto.MessageOut]:
        self._hit("messages")
        return list(self.rows[:limit])

    async def workdir_peers(self, session: str) -> dto.WorkdirPeersResponse:
        self._hit("workdir_peers")
        return dto.WorkdirPeersResponse.model_validate({"peers": ["chat-2"]})

    async def list_permissions(self) -> list[dto.PermissionRequestOut]:
        self._hit("list_permissions")
        return [_permission()]

    async def workdir(self) -> dto.WorkdirSummaryOut:
        self._hit("workdir")
        return dto.WorkdirSummaryOut.model_validate(
            {
                "current": str(self.workdir_root),
                "roots": [str(self.workdir_root)],
                "recent": [],
                "workdir": str(self.workdir_root),
            }
        )

    async def open_conversation(
        self, handle: str, title: str | None = None
    ) -> dto.OpenConversationResponse:
        self._hit("open_conversation")
        return dto.OpenConversationResponse.model_validate({"name": handle})

    async def new_conversation(self) -> dto.SessionInfoOut:
        self._hit("new_conversation")
        return dto.SessionInfoOut.model_validate(
            {
                "name": "chat-2",
                "real_id": None,
                "title": "chat-2",
                "created": "2026-01-01T00:00:00+00:00",
                "last_used": None,
                "prompt_count": 0,
                "is_active": True,
                "workdir": None,
            }
        )

    async def rename_conversation(
        self, real_id: str, title: str
    ) -> dto.SessionInfoOut:
        self._hit("rename_conversation")
        return dto.SessionInfoOut.model_validate(
            {
                "name": "chat-1",
                "real_id": real_id,
                "title": title,
                "created": "2026-01-01T00:00:00+00:00",
                "last_used": None,
                "prompt_count": 0,
                "is_active": True,
                "workdir": None,
            }
        )


def _wire(
    gateway: FakeGateway,
) -> tuple[SidebarSnapshotCache, SidebarController, StatusStripController]:
    client = _as_client(gateway)
    cache = SidebarSnapshotCache(client)
    conversations = GatewayConversationsSource(client, cache=cache)
    session_state = GatewaySessionStateSource(client, cache=cache)
    workdir_summary = GatewayWorkdirSummarySource(client, cache=cache)
    sidebar = SidebarController(
        conversations,
        conversations,
        workdir_summary,
        session_state,
        _key(),
    )
    status_strip = StatusStripController(GatewayStatusSource(client), _key())
    return cache, sidebar, status_strip


async def test_sidebar_cache_memo_seed_and_invalidate() -> None:
    gateway = FakeGateway()
    cache = SidebarSnapshotCache(_as_client(gateway))

    first = await cache.get()
    second = await cache.get()
    assert first is second
    assert gateway.calls["sidebar"] == 1

    cache.invalidate()
    assert not cache.has_snapshot
    await cache.get()
    assert gateway.calls["sidebar"] == 2

    cache.seed(gateway.snapshot)
    seeded = await cache.get()
    assert seeded is gateway.snapshot
    assert gateway.calls["sidebar"] == 2


async def test_cold_start_budget_sidebar_one_conversations_zero_total_six() -> None:
    gateway = FakeGateway()
    _cache, sidebar, status_strip = _wire(gateway)

    snapshot = await sidebar.load()
    assert snapshot.active_name == "chat-1"
    state = await load_startup_state(
        _as_client(gateway), sidebar, status_strip, "chat-1"
    )

    assert gateway.calls["sidebar"] == 1
    assert gateway.calls["conversations"] == 0
    assert sum(gateway.calls.values()) == 6
    assert sum(gateway.calls.values()) <= 6
    assert state.busy is True
    assert [message.text for message in state.messages] == ["hola 0"]
    assert state.peers == ("chat-2",)
    assert [item.id for item in state.permissions] == ["per_1"]
    assert state.has_more_history is False


async def test_history_limit_drives_has_more_history() -> None:
    gateway = FakeGateway(rows=30)
    _cache, sidebar, status_strip = _wire(gateway)

    state = await load_startup_state(
        _as_client(gateway), sidebar, status_strip, "chat-1"
    )

    assert len(state.messages) == 30
    assert state.has_more_history is True


async def test_refresh_chrome_budget_at_most_three() -> None:
    gateway = FakeGateway()
    _cache, sidebar, status_strip = _wire(gateway)

    chrome = await refresh_chrome(
        _as_client(gateway), sidebar, status_strip, "chat-1"
    )

    assert sum(gateway.calls.values()) == 3
    assert gateway.calls["sidebar"] == 1
    assert gateway.calls["status"] == 1
    assert gateway.calls["workdir_peers"] == 1
    assert chrome.sidebar.active_name == "chat-1"
    assert chrome.status is not None
    assert chrome.peers == ("chat-2",)


async def test_reconnect_invalidate_budget_at_most_six() -> None:
    gateway = FakeGateway()
    _cache, sidebar, status_strip = _wire(gateway)

    await load_startup_state(
        _as_client(gateway), sidebar, status_strip, "chat-1"
    )
    before = sum(gateway.calls.values())
    await load_startup_state(
        _as_client(gateway), sidebar, status_strip, "chat-1", invalidate=True
    )

    assert gateway.calls["sidebar"] == 2
    assert gateway.calls["conversations"] == 0
    assert sum(gateway.calls.values()) - before == 6


async def test_load_startup_state_fails_open_on_errors() -> None:
    gateway = FakeGateway()
    _cache, sidebar, status_strip = _wire(gateway)
    for name in ("status", "state", "messages", "workdir_peers", "list_permissions"):
        gateway.fail[name] = RuntimeError(f"{name} down")

    state = await load_startup_state(
        _as_client(gateway), sidebar, status_strip, "chat-1"
    )

    assert state.sidebar.active_name == "chat-1"
    assert state.status is None
    assert state.busy is False
    assert state.messages == ()
    assert state.has_more_history is False
    assert state.peers == ()
    assert state.permissions == ()


async def test_load_startup_state_rethrows_auth_error() -> None:
    gateway = FakeGateway()
    _cache, sidebar, status_strip = _wire(gateway)
    gateway.fail["state"] = GatewayAuthError("token revoked")

    with pytest.raises(GatewayAuthError):
        await load_startup_state(
            _as_client(gateway), sidebar, status_strip, "chat-1"
        )


async def test_workdir_roots_are_lazy_until_primes() -> None:
    gateway = FakeGateway()
    source = GatewayWorkdirSource(_as_client(gateway))

    assert source.roots() == (Path.home(),)
    assert gateway.calls["workdir"] == 0

    await source.prime()
    assert gateway.calls["workdir"] == 1
    assert source.roots() == (Path("/w"),)
