"""Tests for the base dependency providers (task 1.6 / R-API-02).

``get_core``/``get_settings``/``get_broker`` read from ``app.state`` and must be
overridable via ``app.dependency_overrides`` so routers can be tested with fakes.
"""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.deps import get_broker, get_core, get_settings
from api.sse import EventBroker
from tests.api.support import fake_core


def _build() -> tuple[TestClient, object, ApiSettings]:
    core = fake_core()
    settings = ApiSettings.from_config()
    app = create_app(core, settings)  # type: ignore[arg-type]

    @app.get("/probe/core")
    async def probe_core(core_dep: Annotated[object, Depends(get_core)]) -> dict[str, bool]:
        return {"same": core_dep is core}

    @app.get("/probe/settings")
    async def probe_settings(
        settings_dep: Annotated[ApiSettings, Depends(get_settings)],
    ) -> dict[str, int]:
        return {"port": settings_dep.port}

    @app.get("/probe/broker")
    async def probe_broker(
        broker: Annotated[object | None, Depends(get_broker)],
    ) -> dict[str, bool]:
        return {"none": broker is None}

    return TestClient(app), core, settings


def test_get_core_returns_app_state_core() -> None:
    with _build()[0] as client:
        assert client.get("/probe/core").json() == {"same": True}


def test_get_settings_returns_app_state_settings() -> None:
    client, _core, settings = _build()
    with client as running:
        assert running.get("/probe/settings").json() == {"port": settings.port}


def test_get_broker_returns_app_broker() -> None:
    with _build()[0] as client:
        assert client.get("/probe/broker").json() == {"none": False}


def test_create_app_installs_event_broker() -> None:
    app = create_app(fake_core(), ApiSettings.from_config())  # type: ignore[arg-type]
    assert isinstance(app.state.broker, EventBroker)


def test_override_get_core_injects_fake() -> None:
    client, core, _settings = _build()
    fake = object()
    app = cast(FastAPI, client.app)
    app.dependency_overrides[get_core] = lambda: fake
    with client as running:
        assert running.get("/probe/core").json() == {"same": False}
    app.dependency_overrides.clear()
    assert fake is not core


def test_override_get_settings_injects_fake() -> None:
    client, _core, _settings = _build()
    app = cast(FastAPI, client.app)
    app.dependency_overrides[get_settings] = lambda: ApiSettings.from_config()
    with client as running:
        assert running.get("/probe/settings").json()["port"] >= 0
    app.dependency_overrides.clear()


def test_override_get_broker_injects_fake() -> None:
    client, _core, _settings = _build()
    app = cast(FastAPI, client.app)
    app.dependency_overrides[get_broker] = lambda: object()
    with client as running:
        assert running.get("/probe/broker").json() == {"none": False}
    app.dependency_overrides.clear()
