"""``/v1/health`` reads the PUBLIC ``HealthService.version`` seam (O7).

The router must not reach into the private ``_read_version``: renaming would
silently degrade ``/health`` to ``"?"``. These tests lock the public seam.
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.tokens import TokenStore


class PublicVersionHealth:
    @property
    def version(self) -> str:
        return "1.2.3"


class PrivateOnlyHealth:
    """Exposes only ``_read_version``; the router must NOT use it anymore."""

    def _read_version(self) -> str:
        return "9.9.9"


def _core(health_service: Any) -> Any:
    return SimpleNamespace(
        start_time=time.time() - 5,
        health_service=health_service,
        backend="server",
        parallel_enabled=True,
        max_concurrent_turns=3,
    )


def _build(tmp_path: Path, core: Any) -> TestClient:
    settings = replace(
        ApiSettings.from_config(), tokens_path=str(tmp_path / "tokens.db")
    )
    store = TokenStore(settings.tokens_path)
    app = create_app(cast(Any, core), settings, token_store=store)
    return TestClient(app)


def test_health_uses_public_version_seam(tmp_path: Path) -> None:
    client = _build(tmp_path, _core(PublicVersionHealth()))
    with client:
        response = client.get("/v1/health")
    assert response.status_code == 200
    assert response.json()["version"] == "1.2.3"


def test_health_does_not_read_the_private_version(tmp_path: Path) -> None:
    client = _build(tmp_path, _core(PrivateOnlyHealth()))
    with client:
        response = client.get("/v1/health")
    assert response.status_code == 200
    assert response.json()["version"] == "?"


def test_real_health_service_exposes_version(tmp_path: Path) -> None:
    from services.health_service import HealthService
    from services.session_store import SessionStore

    store = SessionStore(tmp_path / "sessions.json")
    service = HealthService(store, time.time())
    assert isinstance(service.version, str)
