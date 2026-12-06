"""The API error model, the core→HTTP mapping table and the handlers (§8).

Every failure leaves the process as the stable envelope
``{"error": {"code", "kind", "detail"}}`` (R-API-03). ``code`` is a machine
identifier, ``kind`` mirrors the core failure class, and ``detail`` is
diagnostic only — never user-facing copy (D-SPEC-08).
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from api.metrics import MetricsRegistry
from services.agent_sessions import InvalidSessionIdError
from services.conversations_service import ConversationHistoryError
from services.prompt_service import PromptAlreadyRunningError
from services.session_service import (
    InvalidSessionNameError,
    InvalidSessionTargetError,
    SessionNotDiscoveredError,
)
from services.session_store import SessionExistsError, SessionNotFoundError
from services.settings_service import (
    InvalidModelError,
    InvalidProviderError,
    InvalidSettingValueError,
    InvalidWorkdirError,
    UnknownSettingError,
)
from services.workdir_failures import WorkdirFailure, WorkdirFailureKind

_JSON_CONTENT_TYPE = "application/json; charset=utf-8"

#: Workdir kinds that are a security/permission rejection (403), not bad input.
_WORKDIR_FORBIDDEN_KINDS = frozenset(
    {
        WorkdirFailureKind.OUTSIDE_ROOT,
        WorkdirFailureKind.SYMLINK_ESCAPE,
        WorkdirFailureKind.FORBIDDEN,
        WorkdirFailureKind.PERMISSION_DENIED,
    }
)


class ApiError(Exception):
    """Transport-level error carrying its own HTTP status and envelope fields.

    ``headers`` (e.g. ``Retry-After``) are applied to the response unchanged;
    ``extra`` is merged INTO the ``error`` object (e.g. ``{"reason": ...}``).
    Both are additive: the stable ``code``/``kind``/``detail`` envelope is
    preserved so P1 clients keep working (R-API-08).
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        kind: str,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
        extra: dict[str, object] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.kind = kind
        self.detail = detail
        self.headers = dict(headers) if headers else {}
        self.extra = dict(extra) if extra else {}
        super().__init__(detail)


def _workdir_error(failure: WorkdirFailure) -> ApiError:
    """Single kind→status decision for a ``WorkdirFailure`` (O13).

    Used by both the exception path (``map_exception``) and the returned-value
    path (``api_error_from_workdir``) so the 403/400 rule cannot drift.
    """
    detail = failure.detail or str(failure.kind)
    if failure.kind in _WORKDIR_FORBIDDEN_KINDS:
        return ApiError(403, "forbidden", "workdir", detail)
    return ApiError(400, "workdir_error", "workdir", detail)


def map_exception(exc: Exception | WorkdirFailure) -> ApiError:
    """Translate a core exception into an :class:`ApiError` (design §8 table)."""
    if isinstance(exc, ApiError):
        return exc

    if isinstance(exc, ConversationHistoryError):
        return ApiError(503, "history_unavailable", "history_unavailable", str(exc))

    if isinstance(exc, (SessionNotFoundError, InvalidSessionIdError, SessionNotDiscoveredError)):
        return ApiError(404, "not_found", "session", str(exc))

    if isinstance(exc, InvalidSessionNameError):
        return ApiError(422, "invalid_request", "validation", str(exc))

    if isinstance(exc, InvalidSessionTargetError):
        return ApiError(422, "invalid_value", "session", str(exc))

    if isinstance(exc, SessionExistsError):
        return ApiError(409, "session_exists", "session", str(exc))

    if isinstance(exc, PromptAlreadyRunningError):
        return ApiError(409, "busy", "busy", str(exc))

    if isinstance(exc, WorkdirFailure):
        return _workdir_error(exc)

    if isinstance(exc, InvalidWorkdirError):
        return ApiError(422, "invalid_value", "settings", str(exc))

    if isinstance(exc, (InvalidSettingValueError, UnknownSettingError)):
        return ApiError(422, "invalid_value", "settings", str(exc))

    return ApiError(500, "internal_error", "internal", str(exc))


def api_error_from_workdir(failure: WorkdirFailure) -> ApiError:
    """Map a returned :class:`WorkdirFailure` to the §8 envelope.

    ``WorkdirFailure`` is a dataclass, not an exception, so routers convert it
    explicitly instead of relying on the exception handlers.
    """
    return _workdir_error(failure)


def error_response(error: ApiError) -> JSONResponse:
    """Build the JSON envelope response for an :class:`ApiError`.

    ``error.extra`` is merged into the ``error`` object (additive fields such as
    ``reason``) and ``error.headers`` (e.g. ``Retry-After``) is applied to the
    response. The base envelope is unchanged for P1 compatibility.
    """
    error_body: dict[str, object] = {
        "code": error.code,
        "kind": error.kind,
        "detail": error.detail,
    }
    if error.extra:
        error_body.update(error.extra)
    body = {"error": error_body}
    response = JSONResponse(
        status_code=error.status_code,
        content=body,
        headers=error.headers or None,
    )
    response.headers["content-type"] = _JSON_CONTENT_TYPE
    return response


def _record_error(request: Request, kind: str) -> None:
    """Increment ``errors_total{type=kind}`` when a metrics registry is attached."""
    registry = getattr(request.app.state, "metrics", None)
    if isinstance(registry, MetricsRegistry):
        registry.record_error(kind)


async def _api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    _record_error(request, exc.kind)
    return error_response(exc)


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    _record_error(request, "validation")
    return error_response(
        ApiError(422, "invalid_request", "validation", str(exc.errors()))
    )


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code, kind = _http_code_kind(exc.status_code)
    _record_error(request, kind)
    return error_response(ApiError(exc.status_code, code, kind, str(exc.detail)))


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = map_exception(exc)
    _record_error(request, error.kind)
    return error_response(error)


async def _mapped_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render a known core exception with its mapped status/envelope fields."""
    error = map_exception(exc)
    _record_error(request, error.kind)
    return error_response(error)


#: Concrete exception types the core raises that have a row in the §8 table.
#: Registered explicitly (not via the generic ``Exception`` handler) so their
#: 4xx/503 responses are produced by ``ExceptionMiddleware``, never re-raised by
#: ``ServerErrorMiddleware`` as if they were unexpected 500s. ``WorkdirFailure``
#: is a return-value dataclass, not an ``Exception`` — routers map it directly.
_MAPPED_EXCEPTION_TYPES: tuple[type[Exception], ...] = (
    ConversationHistoryError,
    SessionNotFoundError,
    InvalidSessionIdError,
    SessionNotDiscoveredError,
    InvalidSessionNameError,
    InvalidSessionTargetError,
    SessionExistsError,
    PromptAlreadyRunningError,
    InvalidWorkdirError,
    InvalidSettingValueError,
    UnknownSettingError,
    InvalidProviderError,
    InvalidModelError,
)


def _http_code_kind(status_code: int) -> tuple[str, str]:
    mapping = {
        400: ("invalid_request", "validation"),
        401: ("unauthorized", "auth"),
        403: ("forbidden", "workdir"),
        404: ("not_found", "http"),
        409: ("busy", "busy"),
        422: ("invalid_request", "validation"),
        503: ("service_unavailable", "dependency"),
    }
    return mapping.get(status_code, ("http_error", "http"))


def install_exception_handlers(app: FastAPI) -> None:
    """Wire every handler onto ``app`` so failures share one envelope shape."""
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    for exc_type in _MAPPED_EXCEPTION_TYPES:
        app.add_exception_handler(exc_type, _mapped_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
