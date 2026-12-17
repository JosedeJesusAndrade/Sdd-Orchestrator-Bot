"""One-time pairing codes: TTL, single use, expiry, masked logging (task 3.2)."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.pairing import PairingError, PairingStore
from api.tokens import TokenStore
from tests.api.support import fake_core

_HEX6 = re.compile(r"^[0-9a-f]{6}$")


class FakeClock:
    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value


def _store(tmp_path: Path, ttl: int = 300) -> tuple[PairingStore, FakeClock]:
    clock = FakeClock()
    tokens = TokenStore(str(tmp_path / "tokens.db"))
    return PairingStore(tokens, ttl=ttl, clock=clock), clock


def test_issue_returns_six_hex_chars(tmp_path: Path) -> None:
    pairing, _ = _store(tmp_path)
    code = pairing.issue()
    assert _HEX6.match(code) is not None


def test_exchange_returns_token_and_client_id(tmp_path: Path) -> None:
    pairing, _ = _store(tmp_path)
    code = pairing.issue()
    token, client_id = pairing.exchange(code)
    assert token
    assert re.fullmatch(r"[0-9a-f]{12}", client_id)

    store = TokenStore(str(tmp_path / "tokens.db"))
    record = store.lookup(token)
    assert record is not None
    assert record.client_id == client_id
    assert record.identity is None


def test_code_is_single_use(tmp_path: Path) -> None:
    pairing, _ = _store(tmp_path)
    code = pairing.issue()
    pairing.exchange(code)
    with pytest.raises(PairingError) as excinfo:
        pairing.exchange(code)
    assert excinfo.value.reason == "used"


def test_expired_code_is_rejected(tmp_path: Path) -> None:
    pairing, clock = _store(tmp_path, ttl=300)
    code = pairing.issue()
    clock.value += 301
    with pytest.raises(PairingError) as excinfo:
        pairing.exchange(code)
    assert excinfo.value.reason == "expired"


def test_unknown_code_is_rejected(tmp_path: Path) -> None:
    pairing, _ = _store(tmp_path)
    with pytest.raises(PairingError) as excinfo:
        pairing.exchange("ffffff")
    assert excinfo.value.reason == "unknown"


def test_issue_logs_masked_code_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pairing, _ = _store(tmp_path)
    with caplog.at_level(logging.INFO, logger="opencode_bot.api.pairing"):
        code = pairing.issue()

    records = [r for r in caplog.records if getattr(r, "event", None) == "pairing_code_issued"]
    assert records, "expected a pairing_code_issued event"
    record = cast(Any, records[0])
    assert record.code_masked == f"{code[:2]}{'*' * (len(code) - 4)}{code[-2:]}"
    assert code not in record.getMessage()
    assert code not in str(record.code_masked)


def test_pairing_admin_routes_reject_non_loopback(tmp_path: Path) -> None:
    settings = replace(
        ApiSettings.from_config(),
        tokens_path=str(tmp_path / "tokens.db"),
    )
    app = create_app(fake_core(), settings)  # type: ignore[arg-type]
    with TestClient(app, client=("203.0.113.7", 50000)) as client:
        response = client.post("/v1/pairing/code")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
