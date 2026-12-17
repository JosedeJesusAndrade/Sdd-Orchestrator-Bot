"""Loopback admin chat-token provisioning and revocation."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, cast

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.deps import ClientIdentity, require_client
from api.tokens import TokenStore, hash_token
from tests.api.support import fake_core


def _build(
    tmp_path: Path,
    *,
    client_host: str = "127.0.0.1",
) -> tuple[TestClient, TokenStore]:
    settings = replace(
        ApiSettings.from_config(),
        tokens_path=str(tmp_path / "tokens.db"),
    )
    store = TokenStore(settings.tokens_path)
    app = create_app(fake_core(), settings, token_store=store)  # type: ignore[arg-type]

    @app.get("/probe/whoami")
    async def whoami(
        identity: Annotated[ClientIdentity, Depends(require_client)],
    ) -> dict[str, str]:
        return {"client_id": identity.client_id, "cid": str(identity.cid)}

    return TestClient(app, client=(client_host, 50000)), store


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_issue_chat_token_returns_secret_once_and_hash_only(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    with client:
        response = client.post("/v1/admin/chat-tokens", json={"chat_id": 12345})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"token", "client_id", "identity"}
    assert body["identity"] == "telegram:12345"
    assert body["token"]
    assert body["client_id"]

    record = store.lookup(body["token"])
    assert record is not None
    assert record.client_id == body["client_id"]
    assert record.identity == "telegram:12345"

    db_path = tmp_path / "tokens.db"
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT token_hash, identity FROM clients WHERE client_id = ?",
            (body["client_id"],),
        ).fetchone()
    assert row is not None
    assert row[0] == hash_token(body["token"])
    assert row[1] == "telegram:12345"
    assert body["token"] not in db_path.read_bytes().decode("latin-1")


def test_issued_chat_token_resolves_pinned_identity(tmp_path: Path) -> None:
    client, _store = _build(tmp_path)
    with client:
        issued = client.post("/v1/admin/chat-tokens", json={"chat_id": 12345}).json()
        whoami = client.get("/probe/whoami", headers=_bearer(issued["token"]))
    assert whoami.status_code == 200
    assert whoami.json() == {
        "client_id": issued["client_id"],
        "cid": "telegram:12345",
    }


def test_issue_accepts_negative_chat_id(tmp_path: Path) -> None:
    client, _store = _build(tmp_path)
    with client:
        response = client.post("/v1/admin/chat-tokens", json={"chat_id": -100123})
    assert response.status_code == 200
    assert response.json()["identity"] == "telegram:-100123"


def test_revoke_chat_token_invalidates_next_request(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    with client:
        issued = client.post("/v1/admin/chat-tokens", json={"chat_id": 12345}).json()
        revoke = client.delete(f"/v1/admin/chat-tokens/{issued['client_id']}")
        whoami = client.get("/probe/whoami", headers=_bearer(issued["token"]))
    assert revoke.status_code == 200
    assert revoke.json() == {"revoked": True}
    assert whoami.status_code == 401
    assert store.lookup(issued["token"]) is None


def test_revoke_unknown_chat_token_returns_false(tmp_path: Path) -> None:
    client, _store = _build(tmp_path)
    with client:
        response = client.delete("/v1/admin/chat-tokens/missing")
    assert response.status_code == 200
    assert response.json() == {"revoked": False}


def test_admin_chat_tokens_reject_non_loopback(tmp_path: Path) -> None:
    client, store = _build(tmp_path, client_host="203.0.113.7")
    with client:
        issue = client.post("/v1/admin/chat-tokens", json={"chat_id": 12345})
        revoke = client.delete("/v1/admin/chat-tokens/some-client")
    assert issue.status_code == 403
    assert issue.json()["error"]["code"] == "forbidden"
    assert issue.json()["error"]["kind"] == "auth"
    assert revoke.status_code == 403
    assert store.list() == []


def test_admin_chat_tokens_reject_testclient_host(tmp_path: Path) -> None:
    client, store = _build(tmp_path, client_host="testclient")
    with client:
        issue = client.post("/v1/admin/chat-tokens", json={"chat_id": 12345})
        revoke = client.delete("/v1/admin/chat-tokens/some-client")
    assert issue.status_code == 403
    assert issue.json()["error"]["code"] == "forbidden"
    assert revoke.status_code == 403
    assert store.list() == []


def test_admin_chat_tokens_validate_chat_id(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    with client:
        missing = client.post("/v1/admin/chat-tokens", json={})
        non_numeric = client.post("/v1/admin/chat-tokens", json={"chat_id": "abc"})
        zero = client.post("/v1/admin/chat-tokens", json={"chat_id": 0})
    for response in (missing, non_numeric, zero):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_request"
        assert response.json()["error"]["kind"] == "validation"
    assert store.list() == []


def test_admin_chat_token_routes_are_mounted(tmp_path: Path) -> None:
    client, _store = _build(tmp_path)
    paths = cast(Any, client.app).openapi()["paths"]
    assert "/v1/admin/chat-tokens" in paths
    assert "/v1/admin/chat-tokens/{client_id}" in paths


def test_issue_chat_token_does_not_log_plaintext_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, _store = _build(tmp_path)
    with caplog.at_level(logging.INFO, logger="opencode_bot.api.tokens"), client:
        response = client.post("/v1/admin/chat-tokens", json={"chat_id": 12345})
    assert response.status_code == 200
    token = response.json()["token"]
    assert token not in caplog.text
