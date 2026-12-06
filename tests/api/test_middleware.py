"""Request-id middleware tests (task 8.1 / R-OBS-01, R-OBS-06).

The middleware accepts an inbound ``X-Request-Id`` (or mints one) and sets the
context BEFORE the route runs, so a background ``asyncio.create_task`` inherits
the request identity.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Annotated

from fastapi import Depends
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.deps import ClientIdentity, require_client
from api.tokens import TokenStore
from tests.api.support import fake_core
from utils.logging import client_id_var, request_id_var


def _build(tmp_path: Path) -> tuple[TestClient, TokenStore]:
    settings = replace(ApiSettings.from_config(), tokens_path=str(tmp_path / "tokens.db"))
    store = TokenStore(settings.tokens_path)
    app = create_app(fake_core(), settings, token_store=store)  # type: ignore[arg-type]

    @app.get("/probe/echo-id")
    async def echo_id() -> dict[str, str]:
        return {"request_id": request_id_var.get()}

    @app.get("/probe/bg")
    async def bg(
        identity: Annotated[ClientIdentity, Depends(require_client)],
    ) -> dict[str, str]:
        async def read_context() -> tuple[str, str]:
            return request_id_var.get(), client_id_var.get()

        # A task spawned inside the request must inherit the request context.
        task = asyncio.create_task(read_context())
        request_id, client_id = await task
        return {
            "request_id": request_id,
            "client_id": client_id,
            "identity": identity.client_id,
        }

    return TestClient(app), store


def test_inbound_request_id_is_propagated(tmp_path: Path) -> None:
    client, _ = _build(tmp_path)
    with client:
        response = client.get("/probe/echo-id", headers={"X-Request-Id": "rid-abc"})
    assert response.status_code == 200
    assert response.json()["request_id"] == "rid-abc"


def test_request_id_is_minted_when_absent(tmp_path: Path) -> None:
    client, _ = _build(tmp_path)
    with client:
        response = client.get("/probe/echo-id")
    request_id = response.json()["request_id"]
    assert len(request_id) == 8
    int(request_id, 16)


def test_background_task_inherits_request_and_client_context(tmp_path: Path) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue()
    with client:
        response = client.get(
            "/probe/bg",
            headers={"Authorization": f"Bearer {token}", "X-Request-Id": "rid-bg"},
        )
    body = response.json()
    assert response.status_code == 200
    assert body["identity"] == client_id
    # The spawned task saw the SAME context the middleware set.
    assert body["request_id"] == "rid-bg"
    assert body["client_id"] == client_id
