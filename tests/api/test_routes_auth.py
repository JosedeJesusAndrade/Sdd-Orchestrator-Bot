"""Pairing router end-to-end: code → exchange → revoke + admin gate (task 3.5)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.errors import ApiError
from api.routers.pairing import _require_admin
from api.tokens import TokenStore
from tests.api.support import fake_core


def _build(tmp_path: Path) -> tuple[TestClient, TokenStore]:
    settings = replace(
        ApiSettings.from_config(),
        tokens_path=str(tmp_path / "tokens.db"),
        pairing_ttl=300,
    )
    store = TokenStore(settings.tokens_path)
    app = create_app(fake_core(), settings, token_store=store)  # type: ignore[arg-type]
    return TestClient(app, client=("127.0.0.1", 50000)), store


def test_code_then_exchange_then_revoke(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    with client:
        code_response = client.post("/v1/pairing/code")
        assert code_response.status_code == 200
        payload = code_response.json()
        assert payload["expires_in"] == 300
        assert len(payload["code"]) == 6

        exchange_response = client.post("/v1/pairing/exchange", json={"code": payload["code"]})
        assert exchange_response.status_code == 200
        credentials = exchange_response.json()
        assert credentials["token"]
        assert store.lookup(credentials["token"]) is not None

        revoke_response = client.post(
            "/v1/pairing/revoke", json={"client_id": credentials["client_id"]}
        )
        assert revoke_response.status_code == 200
        assert revoke_response.json() == {"revoked": True}
        assert store.lookup(credentials["token"]) is None


def test_exchange_rejects_reused_code(tmp_path: Path) -> None:
    client, _store = _build(tmp_path)
    with client:
        code = client.post("/v1/pairing/code").json()["code"]
        assert client.post("/v1/pairing/exchange", json={"code": code}).status_code == 200
        second = client.post("/v1/pairing/exchange", json={"code": code})
    assert second.status_code == 401
    assert second.json()["error"]["code"] == "unauthorized"


def test_exchange_rejects_unknown_code(tmp_path: Path) -> None:
    client, _store = _build(tmp_path)
    with client:
        response = client.post("/v1/pairing/exchange", json={"code": "ffffff"})
    assert response.status_code == 401


def test_admin_gate_allows_loopback_and_rejects_remote() -> None:
    _require_admin(SimpleNamespace(client=SimpleNamespace(host="127.0.0.1")))  # type: ignore[arg-type]
    _require_admin(SimpleNamespace(client=SimpleNamespace(host="::1")))  # type: ignore[arg-type]
    _require_admin(SimpleNamespace(client=SimpleNamespace(host="localhost")))  # type: ignore[arg-type]
    for host in ("testclient", "203.0.113.7"):
        with pytest.raises(ApiError) as excinfo:
            _require_admin(SimpleNamespace(client=SimpleNamespace(host=host)))  # type: ignore[arg-type]
        assert excinfo.value.status_code == 403


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("POST", "/v1/transcriptions", None),
        ("POST", "/v1/pull-requests/branch-name", {"title": "T"}),
        ("POST", "/v1/pull-requests", {"title": "T"}),
        ("POST", "/v1/sessions/active/reset", None),
        ("GET", "/v1/workdir/projects", None),
        ("POST", "/v1/workdir/projects/switch", {"query": "alpha"}),
        ("GET", "/v1/health/snapshot", None),
    ],
)
def test_extras_routes_require_bearer_auth(
    method: str, path: str, payload: dict[str, object] | None, tmp_path: Path
) -> None:
    client, _store = _build(tmp_path)
    with client:
        response = (
            client.request(method, path, json=payload)
            if payload is not None
            else client.request(method, path)
        )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.json()["error"]["kind"] == "auth"


def test_revoked_chat_token_is_401_on_extras(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue(identity="telegram:12345")
    store.revoke(client_id)
    with client:
        response = client.get("/v1/health/snapshot", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
