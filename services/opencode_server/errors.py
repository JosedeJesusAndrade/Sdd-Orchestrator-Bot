"""Typed errors for the OpenCode server lifecycle and HTTP client.

Every failure mode of the server stack is expressed as one of these types so
callers (the manager supervisor, the backend, the entry points) can make
policy decisions without inspecting strings:

  - ``OpenCodeServerConfigError``       -> configuration is invalid (fail fast)
  - ``OpenCodeAuthError``               -> credentials rejected (never retry)
  - ``OpenCodeRequestError``            -> 4xx from the API (never retry)
    - ``OpenCodeSessionNotFoundError``  -> 404 SessionNotFound
    - ``OpenCodeLocationNotFoundError`` -> 404 LocationNotFound
    - ``OpenCodePermissionNotFoundError`` -> 404 PermissionNotFound
    - ``OpenCodeBusyError``             -> 409 Conflict/SessionBusy
  - ``OpenCodeUnavailableError``        -> transport failure / 5xx (may retry)
  - ``OpenCodeUnsupportedVersionError`` -> server is not OpenCode v2
  - ``OpenCodeStreamError``             -> the SSE stream never opened / went silent

``OpenCodeServerError`` is the common base so a broad ``except`` can keep the
supervisor alive without swallowing unrelated programming errors.
"""

from __future__ import annotations


class OpenCodeServerError(Exception):
    """Base class for every OpenCode server error."""


class OpenCodeServerConfigError(OpenCodeServerError):
    """Invalid or incomplete server configuration (e.g. empty password)."""


class OpenCodeAuthError(OpenCodeServerError):
    """The server rejected the credentials (HTTP 401)."""


class OpenCodeRequestError(OpenCodeServerError):
    """The server rejected a request with a 4xx response.

    ``status_code`` and ``body`` are preserved so callers can log a useful
    diagnosis without re-reading the response (the client never includes the
    password or the Basic auth header in the body snippet). ``error_tag`` and
    ``message`` mirror the v2 ``{_tag, message}`` error body when present.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        body: str = "",
        error_tag: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.body = body
        self.error_tag = error_tag


class OpenCodeSessionNotFoundError(OpenCodeRequestError):
    """404 SessionNotFound for a session-scoped v2 route."""

    def __init__(
        self,
        message: str = "La sesión no existe en el servidor OpenCode (404).",
        *,
        status_code: int = 404,
        body: str = "",
        error_tag: str | None = "SessionNotFound",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            body=body,
            error_tag=error_tag,
        )


class OpenCodeLocationNotFoundError(OpenCodeRequestError):
    """404 LocationNotFound from a location-scoped v2 route."""

    def __init__(
        self,
        message: str = "El directorio no existe para el servidor OpenCode (404).",
        *,
        status_code: int = 404,
        body: str = "",
        error_tag: str | None = "LocationNotFound",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            body=body,
            error_tag=error_tag,
        )


class OpenCodePermissionNotFoundError(OpenCodeRequestError):
    """404 PermissionNotFound for a permission reply."""

    def __init__(
        self,
        message: str = "La solicitud de permiso ya no existe (404).",
        *,
        status_code: int = 404,
        body: str = "",
        error_tag: str | None = "PermissionNotFound",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            body=body,
            error_tag=error_tag,
        )


class OpenCodeBusyError(OpenCodeRequestError):
    """409 Conflict/SessionBusy (the session already has a running turn)."""

    def __init__(
        self,
        message: str = "La sesión OpenCode está ocupada (409).",
        *,
        status_code: int = 409,
        body: str = "",
        error_tag: str | None = "SessionBusy",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            body=body,
            error_tag=error_tag,
        )


class OpenCodeUnavailableError(OpenCodeServerError):
    """The server could not be reached, or answered with a 5xx.

    ``status_code`` is ``None`` for transport-level failures (connection
    refused, timeout) and the HTTP status for server-side failures.

    ``retryable`` is True ONLY when the request never reached the server
    (connection refused / connect timeout). It is the license to resend a
    non-idempotent call such as a permission reply: a read timeout or a 5xx is
    ambiguous because the server may already have applied it.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class OpenCodeUnsupportedVersionError(OpenCodeServerError):
    """The endpoint is not a supported OpenCode v2 server (``/api/info``)."""

    def __init__(
        self,
        message: str = (
            "El servidor OpenCode no es v2; se esperaba JSON de OpenCode v2 "
            "en GET /api/info. Revisa OPENCODE_PASSWORD "
            "(fallback OPENCODE_SERVER_PASSWORD) y el binario opencode."
        ),
        *,
        version: str | None = None,
    ) -> None:
        super().__init__(message)
        self.version = version


class OpenCodeStreamError(OpenCodeServerError):
    """The SSE stream could not be established, or delivered no events.

    Raised instead of waiting forever: a stream opened against the wrong
    directory (or a server that never emits) must fail with a typed, logged
    error rather than hang until the prompt idle timeout.
    """

    def __init__(self, message: str, *, directory: str | None = None) -> None:
        super().__init__(message)
        self.directory = directory
