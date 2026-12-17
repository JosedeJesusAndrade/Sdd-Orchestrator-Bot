"""Bearer auth dependency: 401 paths, identity + contextvar, SSE fallback (task 3.4/3.6)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.deps import ClientIdentity, require_client, require_client_sse
from api.tokens import TokenStore
from tests.api.support import fake_core
from utils.logging import client_id_var


def _build(tmp_path: Path, *, allow_query_token: bool = False) -> tuple[TestClient, TokenStore]:
    settings = replace(
        ApiSettings.from_config(),
        tokens_path=str(tmp_path / "tokens.db"),
        sse_allow_query_token=allow_query_token,
    )
    store = TokenStore(settings.tokens_path)
    app = create_app(fake_core(), settings, token_store=store)  # type: ignore[arg-type]

    @app.get("/probe/whoami")
    async def whoami(
        identity: Annotated[ClientIdentity, Depends(require_client)],
    ) -> dict[str, str]:
        return {
            "client_id": identity.client_id,
            "cid": str(identity.cid),
            "ctx": client_id_var.get(),
        }

    @app.get("/probe/sse-identity")
    async def sse_identity(
        identity: Annotated[ClientIdentity, Depends(require_client_sse)],
    ) -> dict[str, str]:
        return {"client_id": identity.client_id, "cid": str(identity.cid)}

    return TestClient(app), store


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_missing_token_is_401(tmp_path: Path) -> None:
    client, _ = _build(tmp_path)
    with client:
        response = client.get("/probe/whoami")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.json()["error"]["kind"] == "auth"


@pytest.mark.parametrize("header", ["Bearer", "Basic abc", "Token xyz", "Bearer ", "garbage"])
def test_malformed_token_is_401(tmp_path: Path, header: str) -> None:
    client, _ = _build(tmp_path)
    with client:
        response = client.get("/probe/whoami", headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_unknown_token_is_401(tmp_path: Path) -> None:
    client, _ = _build(tmp_path)
    with client:
        response = client.get("/probe/whoami", headers=_bearer("never-issued"))
    assert response.status_code == 401


def test_revoked_token_is_401(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue()
    store.revoke(client_id)
    with client:
        response = client.get("/probe/whoami", headers=_bearer(token))
    assert response.status_code == 401


def test_valid_token_injects_identity_and_contextvar(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue()
    with client:
        response = client.get("/probe/whoami", headers=_bearer(token))
    assert response.status_code == 200
    body = response.json()
    assert body["client_id"] == client_id
    assert body["cid"] == f"api:{client_id}"
    assert body["ctx"] == client_id


def test_two_tokens_two_keys(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token_a, client_a = store.issue()
    token_b, client_b = store.issue()
    with client:
        body_a = client.get("/probe/whoami", headers=_bearer(token_a)).json()
        body_b = client.get("/probe/whoami", headers=_bearer(token_b)).json()

    assert client_a != client_b
    assert body_a["cid"] == f"api:{client_a}"
    assert body_b["cid"] == f"api:{client_b}"
    assert body_a["cid"] != body_b["cid"]


def test_query_token_rejected_by_default(tmp_path: Path) -> None:
    client, store = _build(tmp_path, allow_query_token=False)
    token, _ = store.issue()
    with client:
        response = client.get(f"/probe/sse-identity?access_token={token}")
    assert response.status_code == 401


def test_query_token_allowed_when_opted_in(tmp_path: Path) -> None:
    client, store = _build(tmp_path, allow_query_token=True)
    token, client_id = store.issue()
    with client:
        response = client.get(f"/probe/sse-identity?access_token={token}")
    assert response.status_code == 200
    assert response.json()["client_id"] == client_id


def test_sse_bearer_header_works_even_without_query_token(tmp_path: Path) -> None:
    client, store = _build(tmp_path, allow_query_token=False)
    token, client_id = store.issue()
    with client:
        response = client.get("/probe/sse-identity", headers=_bearer(token))
    assert response.status_code == 200
    assert response.json()["cid"] == f"api:{client_id}"


def test_pairing_router_mounted_under_v1() -> None:
    app = create_app(fake_core())  # type: ignore[arg-type]
    paths = app.openapi()["paths"]
    assert "/v1/pairing/code" in paths
    assert "/v1/pairing/exchange" in paths
    assert "/v1/pairing/revoke" in paths


def test_pinned_identity_token_resolves_telegram_key(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue(identity="telegram:12345")
    with client:
        response = client.get("/probe/whoami", headers=_bearer(token))
    assert response.status_code == 200
    body = response.json()
    assert body["client_id"] == client_id
    assert body["cid"] == "telegram:12345"
    assert body["ctx"] == client_id


def test_delegation_headers_are_ignored(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, _client_id = store.issue(identity="telegram:111")
    headers = {
        **_bearer(token),
        "X-Conversation-Key": "telegram:222",
        "X-Telegram-Chat-Id": "222",
    }
    with client:
        response = client.get("/probe/whoami", headers=headers)
    assert response.status_code == 200
    assert response.json()["cid"] == "telegram:111"


def test_delegation_headers_are_ignored_for_legacy_tokens(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue()
    headers = {
        **_bearer(token),
        "X-Conversation-Key": "telegram:222",
        "X-Telegram-Chat-Id": "222",
    }
    with client:
        response = client.get("/probe/whoami", headers=headers)
    assert response.status_code == 200
    assert response.json()["cid"] == f"api:{client_id}"


def test_revoked_chat_token_is_401(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue(identity="telegram:12345")
    store.revoke(client_id)
    with client:
        response = client.get("/probe/whoami", headers=_bearer(token))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_two_chat_tokens_are_isolated(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token_a, _id_a = store.issue(identity="telegram:111")
    token_b, _id_b = store.issue(identity="telegram:222")
    with client:
        body_a = client.get("/probe/whoami", headers=_bearer(token_a)).json()
        body_b = client.get("/probe/whoami", headers=_bearer(token_b)).json()
    assert body_a["cid"] == "telegram:111"
    assert body_b["cid"] == "telegram:222"
    assert body_a["cid"] != body_b["cid"]
