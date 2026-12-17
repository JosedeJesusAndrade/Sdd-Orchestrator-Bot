"""Health / ready / metrics router tests (task 8.5 / R-OBS-05 / R-AUTH-06).

``/v1/health`` is open; ``/v1/ready`` and ``/metrics`` require a bearer token.
Readiness degrades to ``503`` with a breakdown when the engine is unhealthy, and
that never downs ``/health``.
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
from tests.api.support import auth


class FakeServerClient:
    def __init__(self, healthy: bool) -> None:
        self._healthy = healthy

    async def health(self) -> bool:
        return self._healthy


class FakeSessionStore:
    async def get_active_session(self, conversation: str) -> None:
        return None


class FakeHealthService:
    @property
    def version(self) -> str:
        return "9.9.9"


def _core(engine_healthy: bool) -> Any:
    return SimpleNamespace(
        start_time=time.time() - 42,
        server_client=FakeServerClient(engine_healthy),
        session_store=FakeSessionStore(),
        health_service=FakeHealthService(),
        prompt_service=SimpleNamespace(total_active_turns=lambda: 0),
        backend="server",
        parallel_enabled=True,
        max_concurrent_turns=3,
    )


def _build(tmp_path: Path, core: Any, *, enabled: bool = True) -> tuple[TestClient, str]:
    settings = replace(
        ApiSettings.from_config(),
        tokens_path=str(tmp_path / "tokens.db"),
        enabled=enabled,
    )
    store = TokenStore(settings.tokens_path)
    token, _ = store.issue()
    app = create_app(cast(Any, core), settings, token_store=store)
    return TestClient(app), token


def test_health_is_open(tmp_path: Path) -> None:
    client, _ = _build(tmp_path, _core(engine_healthy=True))
    with client:
        response = client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == "9.9.9"
    assert body["uptime"] >= 42


def test_health_stays_up_when_engine_is_down(tmp_path: Path) -> None:
    client, _ = _build(tmp_path, _core(engine_healthy=False))
    with client:
        assert client.get("/v1/health").status_code == 200


def test_ready_requires_token(tmp_path: Path) -> None:
    client, _ = _build(tmp_path, _core(engine_healthy=True))
    with client:
        response = client.get("/v1/ready")
    assert response.status_code == 401


def test_metrics_requires_token(tmp_path: Path) -> None:
    client, _ = _build(tmp_path, _core(engine_healthy=True))
    with client:
        response = client.get("/metrics")
    assert response.status_code == 401


def test_ready_ok_when_dependencies_are_healthy(tmp_path: Path) -> None:
    client, token = _build(tmp_path, _core(engine_healthy=True))
    with client:
        response = client.get("/v1/ready", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["engine_healthy"] is True
    assert body["store_readable"] is True
    assert body["api_enabled"] is True


def test_ready_degrades_to_503_when_engine_unhealthy(tmp_path: Path) -> None:
    client, token = _build(tmp_path, _core(engine_healthy=False))
    with client:
        response = client.get("/v1/ready", headers=auth(token))
    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    assert body["engine_healthy"] is False


def test_ready_reports_api_enabled_flag_false_but_api_still_serves(
    tmp_path: Path,
) -> None:
    client, token = _build(tmp_path, _core(engine_healthy=True), enabled=False)
    with client:
        health = client.get("/v1/health")
        ready = client.get("/v1/ready", headers=auth(token))

    assert health.status_code == 200
    assert ready.status_code == 503
    body = ready.json()
    assert body["ready"] is False
    assert body["api_enabled"] is False
    assert body["engine_healthy"] is True
    assert body["store_readable"] is True


def test_metrics_returns_prometheus_text(tmp_path: Path) -> None:
    client, token = _build(tmp_path, _core(engine_healthy=True))
    with client:
        response = client.get("/metrics", headers=auth(token))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "version=0.0.4" in response.headers["content-type"]
    assert "http_requests_total" in response.text
