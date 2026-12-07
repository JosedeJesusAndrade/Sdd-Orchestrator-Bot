"""Transversal route contracts: Content-Type + ErrorEnvelope (task 5.12)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from services.conversation import ConversationKey
from services.status_service import StatusSnapshot
from tests.api.support import auth, build_client, fake_core

_JSON = "application/json; charset=utf-8"


class FakeStatusService:
    async def snapshot(self, cid: ConversationKey) -> StatusSnapshot:
        return StatusSnapshot(
            session_name=None,
            session_real_id=None,
            model="deepseek/deepseek-flash",
            branch="main",
            workdir="C:/work",
            provider="opencode",
            session_count=0,
            created=datetime(2026, 5, 19, tzinfo=UTC),
            last_used=None,
            prompt_count=0,
            uptime_seconds=1,
        )


def _core() -> Any:
    return fake_core(status_service=FakeStatusService())


def test_success_content_type_is_utf8_json(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get("/v1/status", headers=auth(token))
    assert response.status_code == 200
    assert response.headers["content-type"] == _JSON


def test_missing_token_is_401_envelope(tmp_path: Path) -> None:
    client, _store, _token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get("/v1/status")
    assert response.status_code == 401
    assert response.headers["content-type"] == _JSON
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "kind", "detail"}
    assert body["error"]["code"] == "unauthorized"
    assert body["error"]["kind"] == "auth"


def test_validation_error_is_422_envelope(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.post("/v1/prompts", json={}, headers=auth(token))
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "invalid_request"
    assert body["error"]["kind"] == "validation"


def test_path_outside_v1_is_404_envelope(tmp_path: Path) -> None:
    client, _store, _token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get("/sessions")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    "path",
    [
        "/v1/sidebar",
        "/v1/conversations",
        "/v1/conversations/ses_a/messages",
        "/v1/sessions",
        "/v1/sessions/discover",
        "/v1/sessions/chat-1",
        "/v1/prompts/state",
        "/v1/permissions",
        "/v1/models",
        "/v1/status",
        "/v1/workdir",
        "/v1/workdir/list",
        "/v1/workdir/peers?session=A",
        "/v1/settings",
    ],
)
def test_read_routes_require_auth(path: str, tmp_path: Path) -> None:
    client, _store, _token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get(path)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_prompt_submit_requires_auth(tmp_path: Path) -> None:
    client, _store, _token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.post("/v1/prompts", json={"text": "hi"})
    assert response.status_code == 401
