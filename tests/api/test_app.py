"""Tests for ``create_app`` (task 1.2 / R-API-01).

The factory builds a FastAPI app around an injected core, exposes it on
``app.state``, runs its lifespan hook, and mounts the error handlers. No routers
exist yet in Phase 1.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.errors import ApiError
from api.sse import EventBroker
from tests.api.support import fake_core


def _settings() -> ApiSettings:
    return ApiSettings.from_config()


def test_create_app_builds_with_core() -> None:
    core = fake_core()
    settings = _settings()
    app = create_app(core, settings)  # type: ignore[arg-type]
    assert isinstance(app, FastAPI)
    assert app.state.core is core
    assert app.state.settings is settings


def test_create_app_defaults_settings_from_config() -> None:
    app = create_app(fake_core())  # type: ignore[arg-type]
    assert isinstance(app.state.settings, ApiSettings)
    assert app.state.settings.port == _settings().port


def test_create_app_mounts_error_handlers() -> None:
    app = create_app(fake_core())  # type: ignore[arg-type]
    assert ApiError in app.exception_handlers
    assert Exception in app.exception_handlers


def test_lifespan_installs_broker() -> None:
    core = fake_core()
    app = create_app(core)  # type: ignore[arg-type]
    with TestClient(app):
        assert isinstance(app.state.broker, EventBroker)
        assert app.state.core is core


def test_create_app_accepts_injected_broker() -> None:
    broker = EventBroker(max_buffer=8)
    app = create_app(fake_core(), broker=broker)  # type: ignore[arg-type]
    assert app.state.broker is broker


def test_events_router_mounted_under_v1() -> None:
    app = create_app(fake_core())  # type: ignore[arg-type]
    assert "/v1/events" in app.openapi()["paths"]


def test_phase_five_routers_are_mounted() -> None:
    """Phase 5 mounts every REST router under ``/v1``."""
    app = create_app(fake_core())  # type: ignore[arg-type]
    paths = app.openapi()["paths"]
    for path in ("/v1/sidebar", "/v1/sessions", "/v1/prompts", "/v1/status"):
        assert path in paths


def test_route_outside_v1_is_not_found() -> None:
    """A path without ``/v1`` never reaches a service (R-API-01)."""
    app = create_app(fake_core())  # type: ignore[arg-type]
    with TestClient(app) as client:
        response = client.get("/sessions")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"

