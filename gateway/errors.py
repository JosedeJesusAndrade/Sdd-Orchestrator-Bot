"""Typed gateway errors with converging HTTP / core mappings (R-GW-04).

Frontends decide by ``code``/``reason`` — never by message text. Two adapters
produce the SAME error surface:

* :func:`from_http` reads the stable ``/v1`` envelope
  ``{error: {code, kind, detail, reason?}}`` plus the ``Retry-After`` header.
* :func:`from_core_exception` mirrors :func:`api.errors.map_exception` for the
  exceptions/``SubmissionResult`` the in-process adapter sees.

Both converge to identical ``code``/``kind``/``reason`` for the same failure, so
``tests/gateway/test_errors.py`` can assert parity across the seam (R-PARITY-01).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from services.agent_sessions import InvalidSessionIdError
from services.conversations_service import ConversationHistoryError
from services.prompt_service import PromptAlreadyRunningError, SubmissionResult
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

#: Workdir kinds that are a security/permission rejection (403), not bad input.
_WORKDIR_FORBIDDEN_KINDS = frozenset(
    {
        WorkdirFailureKind.OUTSIDE_ROOT,
        WorkdirFailureKind.SYMLINK_ESCAPE,
        WorkdirFailureKind.FORBIDDEN,
        WorkdirFailureKind.PERMISSION_DENIED,
    }
)


class GatewayError(Exception):
    """Base of the typed gateway error hierarchy.

    Carries the machine-readable ``code``/``kind`` and, when relevant, the
    ``reason`` (busy/session) and ``retry_after`` (busy) so a frontend never has
    to parse text. ``status`` is the originating HTTP status when known.
    """

    code: str = "gateway_error"
    kind: str = "gateway"

    def __init__(
        self,
        detail: str = "",
        *,
        code: str | None = None,
        kind: str | None = None,
        reason: str | None = None,
        retry_after: float | None = None,
        status: int | None = None,
    ) -> None:
        self.detail = detail
        self.code = code or type(self).code
        self.kind = kind or type(self).kind
        self.reason = reason
        self.retry_after = retry_after
        self.status = status
        #: The originating core exception, when known. Frontend-specific views may
        #: inspect it for richer copy WITHOUT importing the core on the hot path.
        self.original: object | None = None
        super().__init__(detail or self.code)


class GatewayAuthError(GatewayError):
    """``401`` — missing/invalid/revoked credentials."""

    code = "unauthorized"
    kind = "auth"


class GatewayForbiddenError(GatewayError):
    """``403`` — the request is authenticated but not permitted."""

    code = "forbidden"
    kind = "workdir"


class GatewayNotFoundError(GatewayError):
    """``404`` — the referenced session/resource does not exist."""

    code = "not_found"
    kind = "session"


class GatewayConflictError(GatewayError):
    """``409`` — busy or duplicate; inspect ``reason`` (never the text)."""

    code = "busy"
    kind = "busy"


class GatewayValidationError(GatewayError):
    """``400``/``422`` — the request or a value was rejected as invalid."""

    code = "invalid_request"
    kind = "validation"


class GatewayUnavailableError(GatewayError):
    """``503`` — a dependency (history engine/store) is unavailable."""

    code = "service_unavailable"
    kind = "dependency"


class GatewayUnsupportedError(GatewayError):
    """The adapter does not implement this capability (e.g. HTTP ``transcribe``)."""

    code = "unsupported"
    kind = "capability"


class GatewayTransportError(GatewayError):
    """A transport/network/SSE failure with no HTTP status to report."""

    code = "transport_error"
    kind = "transport"


#: HTTP status → concrete error class (specifics override generic by design).
_STATUS_CLASS: dict[int, type[GatewayError]] = {
    400: GatewayValidationError,
    401: GatewayAuthError,
    403: GatewayForbiddenError,
    404: GatewayNotFoundError,
    409: GatewayConflictError,
    413: GatewayValidationError,
    422: GatewayValidationError,
    503: GatewayUnavailableError,
}


def _error_fields(body: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the inner ``error`` object of the envelope (or ``body`` itself)."""
    inner = body.get("error")
    return inner if isinstance(inner, Mapping) else body


def from_http(
    status: int,
    error_body: Mapping[str, Any],
    retry_after: float | None = None,
) -> GatewayError:
    """Build a :class:`GatewayError` from an ``/v1`` status + error payload.

    The envelope's ``code``/``kind``/``reason`` win when present (the server is
    the source of truth); otherwise the status-derived class defaults apply.
    ``Retry-After`` travels as a parsed ``retry_after`` (seconds).

    Only ``503`` means "dependency unavailable"; any OTHER unspecified ``5xx``
    converges with :func:`from_core_exception`'s generic ``internal_error`` so a
    crash reports the same ``code``/``kind`` on both adapters (R-GW-04).
    """
    fields = _error_fields(error_body)
    code = _opt_str(fields.get("code"))
    kind = _opt_str(fields.get("kind"))
    reason = _opt_str(fields.get("reason"))
    detail = str(fields.get("detail", ""))

    if status >= 500 and status != 503:
        return GatewayError(
            detail,
            code=code or "internal_error",
            kind=kind or "internal",
            reason=reason,
            retry_after=retry_after,
            status=status,
        )

    cls = _STATUS_CLASS.get(status)
    if cls is None:
        cls = GatewayError
    return cls(
        detail,
        code=code,
        kind=kind,
        reason=reason,
        retry_after=retry_after,
        status=status,
    )


def _opt_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _from_workdir(failure: WorkdirFailure) -> GatewayError:
    """Mirror :func:`api.errors._workdir_error` (403 forbidden vs 400 bad input)."""
    detail = failure.detail or str(failure.kind)
    if failure.kind in _WORKDIR_FORBIDDEN_KINDS:
        return GatewayForbiddenError(
            detail, code="forbidden", kind="workdir", status=403
        )
    return GatewayValidationError(
        detail, code="workdir_error", kind="workdir", status=400
    )


def from_core_exception(exc: object) -> GatewayError:
    """Translate a core exception or ``SubmissionResult`` into a typed error.

    Mirrors :func:`api.errors.map_exception` so the in-process adapter reports
    the same ``code``/``kind``/``reason`` as an equivalent HTTP response. The
    originating exception travels on ``error.original`` so a frontend view can
    render richer copy without importing the core types itself.
    """
    error = _map_core_exception(exc)
    error.original = exc
    return error


def _map_core_exception(exc: object) -> GatewayError:
    if isinstance(exc, GatewayError):
        return exc

    if isinstance(exc, SubmissionResult):
        if exc.busy:
            return GatewayConflictError(
                "session is busy",
                code="busy",
                kind="busy",
                reason=exc.reason or "session_busy",
                status=409,
            )
        return GatewayForbiddenError(
            "prompt submission was denied", code="forbidden", kind="auth", status=403
        )

    if isinstance(exc, ConversationHistoryError):
        return GatewayUnavailableError(
            str(exc), code="history_unavailable", kind="history_unavailable", status=503
        )

    if isinstance(exc, (SessionNotFoundError, InvalidSessionIdError, SessionNotDiscoveredError)):
        return GatewayNotFoundError(
            str(exc), code="not_found", kind="session", status=404
        )

    if isinstance(exc, InvalidSessionNameError):
        return GatewayValidationError(
            str(exc), code="invalid_request", kind="validation", status=422
        )

    if isinstance(exc, InvalidSessionTargetError):
        return GatewayValidationError(
            str(exc), code="invalid_value", kind="session", status=422
        )

    if isinstance(exc, SessionExistsError):
        return GatewayConflictError(
            str(exc),
            code="session_exists",
            kind="session",
            reason="session_exists",
            status=409,
        )

    if isinstance(exc, PromptAlreadyRunningError):
        return GatewayConflictError(
            str(exc),
            code="busy",
            kind="busy",
            reason="session_busy",
            status=409,
        )

    if isinstance(exc, WorkdirFailure):
        return _from_workdir(exc)

    if isinstance(exc, InvalidWorkdirError):
        return GatewayValidationError(
            str(exc), code="invalid_value", kind="settings", status=422
        )

    if isinstance(exc, (InvalidSettingValueError, UnknownSettingError)):
        return GatewayValidationError(
            str(exc), code="invalid_value", kind="settings", status=422
        )

    if isinstance(exc, (InvalidProviderError, InvalidModelError)):
        return GatewayValidationError(
            str(exc), code="invalid_value", kind="settings", status=422
        )

    return GatewayError(str(exc), code="internal_error", kind="internal", status=500)
