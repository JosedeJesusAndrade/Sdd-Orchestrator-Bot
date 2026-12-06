"""``http_request`` log line tests (task 8.2 / R-OBS-02).

Every request must emit exactly one ``http_request`` line with
``method/path/status/duration_ms/client_id/chat_id_masked``; the conversation
must be masked (and the unauthenticated case masked too).
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, cast

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.deps import ClientIdentity, require_client
from api.tokens import TokenStore
from tests.api.support import fake_core
from utils.logging import mask_conversation_key

_LOGGER = "opencode_bot.api.middleware"


def _build(tmp_path: Path) -> tuple[TestClient, TokenStore]:
    settings = replace(ApiSettings.from_config(), tokens_path=str(tmp_path / "tokens.db"))
    store = TokenStore(settings.tokens_path)
    app = create_app(fake_core(), settings, token_store=store)  # type: ignore[arg-type]

    @app.get("/probe/open")
    async def open_route() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/probe/secure")
    async def secure_route(
        identity: Annotated[ClientIdentity, Depends(require_client)],
    ) -> dict[str, str]:
        return {"cid": str(identity.cid)}

    return TestClient(app), store


def _http_request_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        record
        for record in caplog.records
        if record.name == _LOGGER and getattr(record, "event", None) == "http_request"
    ]


def test_http_request_line_has_all_fields_and_masks_conversation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, store = _build(tmp_path)
    token, client_id = store.issue()
    with client, caplog.at_level(logging.INFO, logger=_LOGGER):
        response = client.get("/probe/secure", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200

    records = _http_request_records(caplog)
    assert len(records) == 1
    record = cast(Any, records[0])
    assert record.method == "GET"
    assert record.path == "/probe/secure"
    assert record.status == 200
    assert isinstance(record.duration_ms, float)
    assert record.client_id == client_id
    expected_mask = mask_conversation_key(f"api:{client_id}")
    assert record.chat_id_masked == expected_mask
    assert "*" in record.chat_id_masked


def test_unauthenticated_request_is_masked(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, _ = _build(tmp_path)
    with client, caplog.at_level(logging.INFO, logger=_LOGGER):
        response = client.get("/probe/open")
    assert response.status_code == 200

    record = cast(Any, _http_request_records(caplog)[0])
    assert record.client_id == "-"
    # No raw identifier leaks even when unauthenticated.
    assert record.chat_id_masked == mask_conversation_key("-")
