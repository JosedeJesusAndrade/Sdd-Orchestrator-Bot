"""Tests for the exception→HTTP mapping table and handlers (task 1.5 / §8).

Covers every row of the design table plus the envelope shape delivered over HTTP.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from api.app import create_app
from api.errors import ApiError, map_exception
from services.agent_sessions import InvalidSessionIdError
from services.conversations_service import ConversationHistoryError
from services.prompt_service import PromptAlreadyRunningError
from services.session_store import SessionExistsError, SessionNotFoundError
from services.settings_service import (
    InvalidModelError,
    InvalidProviderError,
    InvalidSettingValueError,
    InvalidWorkdirError,
    UnknownSettingError,
)
from services.workdir_failures import WorkdirFailure, WorkdirFailureKind
from tests.api.support import fake_core


def _assert(error: ApiError, status: int, code: str, kind: str) -> None:
    assert (error.status_code, error.code, error.kind) == (status, code, kind)


def test_history_unavailable_maps_to_503() -> None:
    _assert(
        map_exception(ConversationHistoryError("db down")),
        503,
        "history_unavailable",
        "history_unavailable",
    )


def test_missing_session_maps_to_404() -> None:
    _assert(map_exception(SessionNotFoundError("x")), 404, "not_found", "session")
    _assert(map_exception(InvalidSessionIdError("bad")), 404, "not_found", "session")


def test_existing_session_maps_to_409() -> None:
    _assert(map_exception(SessionExistsError("x")), 409, "session_exists", "session")


def test_busy_maps_to_409() -> None:
    _assert(map_exception(PromptAlreadyRunningError("x")), 409, "busy", "busy")


def test_settings_errors_map_to_422() -> None:
    _assert(
        map_exception(InvalidSettingValueError("bad")),
        422,
        "invalid_value",
        "settings",
    )
    _assert(map_exception(UnknownSettingError("k")), 422, "invalid_value", "settings")
    _assert(map_exception(InvalidProviderError("p")), 422, "invalid_value", "settings")
    _assert(map_exception(InvalidModelError("m")), 422, "invalid_value", "settings")
    _assert(
        map_exception(InvalidWorkdirError(None, detail="d")),
        422,
        "invalid_value",
        "settings",
    )


def test_invalid_model_is_mapped_explicitly() -> None:
    """S4: register InvalidModelError by name, not only via MRO inheritance."""
    app = create_app(fake_core())  # type: ignore[arg-type]

    @app.get("/invalid-model")
    async def invalid_model() -> None:
        raise InvalidModelError("nope/nope")

    with TestClient(app) as client:
        response = client.get("/invalid-model")

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "invalid_value"
    assert body["error"]["kind"] == "settings"
    _assert(
        map_exception(InvalidModelError("nope/nope")),
        422,
        "invalid_value",
        "settings",
    )


def test_workdir_escape_maps_to_403() -> None:
    for kind in (
        WorkdirFailureKind.SYMLINK_ESCAPE,
        WorkdirFailureKind.OUTSIDE_ROOT,
        WorkdirFailureKind.FORBIDDEN,
        WorkdirFailureKind.PERMISSION_DENIED,
    ):
        _assert(
            map_exception(WorkdirFailure(kind=kind, path=Path("/x"))),
            403,
            "forbidden",
            "workdir",
        )


def test_workdir_input_error_maps_to_400() -> None:
    _assert(
        map_exception(
            WorkdirFailure(kind=WorkdirFailureKind.NOT_FOUND, path=Path("/x"))
        ),
        400,
        "workdir_error",
        "workdir",
    )


def test_unexpected_exception_maps_to_500() -> None:
    _assert(map_exception(RuntimeError("boom")), 500, "internal_error", "internal")


def test_api_error_is_passthrough() -> None:
    original = ApiError(401, "unauthorized", "auth", "missing token")
    assert map_exception(original) is original


def _client() -> TestClient:
    app = create_app(fake_core())  # type: ignore[arg-type]

    @app.get("/boom")
    async def boom() -> None:
        raise ConversationHistoryError("history down")

    @app.get("/validate")
    async def validate(q: int) -> dict[str, int]:
        return {"q": q}

    return TestClient(app)


def test_handler_emits_envelope_for_typed_error() -> None:
    with _client() as client:
        response = client.get("/boom")
    assert response.status_code == 503
    body = response.json()
    assert set(body["error"]) == {"code", "kind", "detail"}
    assert body["error"]["code"] == "history_unavailable"
    assert body["error"]["kind"] == "history_unavailable"


def test_validation_error_returns_422_envelope() -> None:
    with _client() as client:
        response = client.get("/validate", params={"q": "not-int"})
    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "validation"


def test_unknown_route_returns_404_envelope() -> None:
    with _client() as client:
        response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_envelope_content_type_is_utf8_json() -> None:
    with _client() as client:
        response = client.get("/boom")
    assert response.headers["content-type"] == "application/json; charset=utf-8"
