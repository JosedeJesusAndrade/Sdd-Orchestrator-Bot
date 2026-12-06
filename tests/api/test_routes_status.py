"""Status router tests (task 5.7 / R-STATUS-01)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from services.conversation import ConversationKey
from services.status_service import StatusSnapshot
from tests.api.support import auth, build_client, fake_core


class FakeStatusService:
    async def snapshot(self, cid: ConversationKey) -> StatusSnapshot:
        return StatusSnapshot(
            session_name="chat-1",
            session_real_id="ses_a",
            model="deepseek/deepseek-flash",
            branch="main",
            workdir="C:/work",
            provider="opencode",
            session_count=4,
            created=datetime(2026, 5, 19, tzinfo=UTC),
            last_used=None,
            prompt_count=7,
            uptime_seconds=120,
        )


class FakePromptService:
    def __init__(self, *, parallel: bool = True, limit: int = 3) -> None:
        self.parallel_enabled = parallel
        self.max_concurrent_turns = limit


def _core(*, backend: str = "server", parallel: bool = True, limit: int = 3) -> Any:
    return fake_core(
        status_service=FakeStatusService(),
        backend=backend,
        prompt_service=FakePromptService(parallel=parallel, limit=limit),
    )


def test_status_snapshot(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get("/v1/status", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["session_name"] == "chat-1"
    assert body["branch"] == "main"
    assert body["session_count"] == 4
    assert body["uptime_seconds"] == 120
    assert body["created"].endswith("Z")
    assert body["last_used"] is None
    # Capacity/capability surface (P2, R-CLI-02).
    assert body["backend"] == "server"
    assert body["parallel"] is True
    assert body["max_concurrent_turns"] == 3


def test_status_reports_cli_serial_capacity(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(
        _core(backend="cli", parallel=False, limit=1), tmp_path
    )
    with client:
        response = client.get("/v1/status", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["backend"] == "cli"
    assert body["parallel"] is False
    assert body["max_concurrent_turns"] == 1
