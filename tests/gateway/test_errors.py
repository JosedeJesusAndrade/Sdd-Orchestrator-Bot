"""Error-map parity: ``from_http`` and ``from_core_exception`` converge (R-GW-04).

The in-process and HTTP adapters must report the SAME ``code``/``kind``/``reason``
for an equivalent failure so a frontend never branches on the transport
(R-PARITY-01). ``Retry-After`` is surfaced as a parsed ``retry_after`` (seconds).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from gateway.errors import (
    GatewayAuthError,
    GatewayConflictError,
    GatewayError,
    GatewayForbiddenError,
    GatewayNotFoundError,
    GatewayUnavailableError,
    GatewayValidationError,
    from_core_exception,
    from_http,
)
from services.conversations_service import ConversationHistoryError
from services.prompt_service import PromptAlreadyRunningError, SubmissionResult
from services.session_service import InvalidSessionNameError, InvalidSessionTargetError
from services.session_store import SessionNotFoundError
from services.workdir_failures import WorkdirFailure, WorkdirFailureKind


def _triple(error: GatewayError) -> tuple[str, str, str | None]:
    return (error.code, error.kind, error.reason)


@pytest.mark.parametrize(
    ("status", "body", "core_exc", "expected"),
    [
        (
            409,
            {"error": {"code": "busy", "kind": "busy", "reason": "session_busy"}},
            SubmissionResult(accepted=False, busy=True, reason="session_busy"),
            ("busy", "busy", "session_busy"),
        ),
        (
            503,
            {"error": {"code": "history_unavailable", "kind": "history_unavailable"}},
            ConversationHistoryError("engine down"),
            ("history_unavailable", "history_unavailable", None),
        ),
        (
            404,
            {"error": {"code": "not_found", "kind": "session"}},
            SessionNotFoundError("missing"),
            ("not_found", "session", None),
        ),
        (
            422,
            {"error": {"code": "invalid_request", "kind": "validation"}},
            InvalidSessionNameError("bad name"),
            ("invalid_request", "validation", None),
        ),
        (
            422,
            {"error": {"code": "invalid_value", "kind": "session"}},
            InvalidSessionTargetError("bad target"),
            ("invalid_value", "session", None),
        ),
        (
            403,
            {"error": {"code": "forbidden", "kind": "workdir"}},
            WorkdirFailure(kind=WorkdirFailureKind.SYMLINK_ESCAPE, path=Path("C:/etc")),
            ("forbidden", "workdir", None),
        ),
        (
            400,
            {"error": {"code": "workdir_error", "kind": "workdir"}},
            WorkdirFailure(kind=WorkdirFailureKind.NOT_FOUND, path=Path("C:/gone")),
            ("workdir_error", "workdir", None),
        ),
    ],
)
def test_http_and_core_mappings_converge(
    status: int,
    body: dict[str, object],
    core_exc: object,
    expected: tuple[str, str, str | None],
) -> None:
    http_error = from_http(status, body)
    core_error = from_core_exception(core_exc)

    assert _triple(http_error) == expected
    assert _triple(core_error) == expected
    assert _triple(http_error) == _triple(core_error)


def test_busy_exception_matches_http_default_reason() -> None:
    http_error = from_http(
        409, {"error": {"code": "busy", "kind": "busy", "reason": "session_busy"}}
    )
    core_error = from_core_exception(PromptAlreadyRunningError("already running"))
    assert _triple(http_error) == _triple(core_error) == ("busy", "busy", "session_busy")


def test_retry_after_is_parsed_from_header_value() -> None:
    error = from_http(
        409,
        {"error": {"code": "busy", "kind": "busy", "reason": "concurrency_limit"}},
        retry_after=1.5,
    )
    assert error.retry_after == 1.5
    assert error.reason == "concurrency_limit"
    assert isinstance(error, GatewayConflictError)


@pytest.mark.parametrize(
    ("status", "expected_type"),
    [
        (401, GatewayAuthError),
        (403, GatewayForbiddenError),
        (404, GatewayNotFoundError),
        (409, GatewayConflictError),
        (413, GatewayValidationError),
        (422, GatewayValidationError),
        (503, GatewayUnavailableError),
    ],
)
def test_http_status_selects_error_class(status: int, expected_type: type[GatewayError]) -> None:
    error = from_http(status, {"error": {"code": "x", "kind": "y"}})
    assert isinstance(error, expected_type)


def test_core_mapping_sets_matching_status() -> None:
    assert from_core_exception(ConversationHistoryError("down")).status == 503
    assert from_core_exception(SessionNotFoundError("missing")).status == 404
    assert (
        from_core_exception(WorkdirFailure(WorkdirFailureKind.FORBIDDEN, Path("C:/x"))).status
        == 403
    )


def test_gateway_error_passes_through_unchanged() -> None:
    original = GatewayForbiddenError("nope", code="forbidden", kind="workdir")
    assert from_core_exception(original) is original


@pytest.mark.parametrize("status", [500, 502, 504])
def test_unspecified_5xx_maps_to_internal_error_not_unavailable(status: int) -> None:
    """Non-503 5xx converges with ``from_core_exception``'s generic error (S4)."""
    http_error = from_http(status, {"error": {"detail": "boom"}})
    core_error = from_core_exception(RuntimeError("boom"))

    assert (
        _triple(http_error)
        == _triple(core_error)
        == (
            "internal_error",
            "internal",
            None,
        )
    )
    assert not isinstance(http_error, GatewayUnavailableError)
    assert isinstance(http_error, GatewayError)


def test_413_payload_too_large_is_validation_error() -> None:
    error = from_http(
        413,
        {"error": {"code": "payload_too_large", "kind": "validation", "detail": "big"}},
    )
    assert isinstance(error, GatewayValidationError)
    assert _triple(error) == ("payload_too_large", "validation", None)
    assert error.status == 413


def test_503_maps_to_service_unavailable() -> None:
    error = from_http(503, {"error": {"detail": "dependency down"}})
    assert _triple(error) == ("service_unavailable", "dependency", None)
    assert isinstance(error, GatewayUnavailableError)


def test_malformed_5xx_envelope_falls_back_to_internal_error() -> None:
    core_like = from_http(500, {})
    assert _triple(core_like) == ("internal_error", "internal", None)
