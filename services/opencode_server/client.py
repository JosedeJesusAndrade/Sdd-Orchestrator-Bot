"""Async HTTP client for the OpenCode v2 HTTP API (``opencode serve``).

Contract source: OpenCode v2.6.6 OpenAPI (``/api/*`` routes).

Design notes:
  - One ``httpx.AsyncClient`` with Basic auth user ``opencode`` and the
    configured password (``OPENCODE_PASSWORD`` preferred, legacy
    ``OPENCODE_SERVER_PASSWORD`` resolved by ``core_config``).
  - Session routes are addressed by id only. Location-scoped endpoints carry
    ``location[directory]=<absolute posix path>`` as a deepObject query; the
    directory can be overridden per call with the CONVERSATION's workdir.
  - Idempotent GETs retry twice (0.5s / 1s) on transport/5xx failures.
    Prompts, session switches and permission replies NEVER retry blindly: a
    duplicate has real side effects. Only connect-phase failures are marked
    ``retryable``.
  - ``stream_events()`` parses SSE framing (``data:``/``event:``/comments,
    blank-line delimited) through the pure parser in ``services.opencode_v2``
    and yields normalized ``{"id", "type", "session_id", "data"}`` events.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

import httpx

from core_config import OPENCODE_SSE_CONNECT_TIMEOUT
from services.opencode_server.errors import (
    OpenCodeAuthError,
    OpenCodeBusyError,
    OpenCodeLocationNotFoundError,
    OpenCodePermissionNotFoundError,
    OpenCodeRequestError,
    OpenCodeServerError,
    OpenCodeSessionNotFoundError,
    OpenCodeUnavailableError,
)
from services.opencode_v2.events import SSEFrameParser, normalize_event
from services.opencode_v2.messages import MessagePayloadError, normalize_messages_payload
from services.opencode_v2.models import parse_model_ref
from services.opencode_v2.permissions import (
    permission_from_v2,
    reply_body,
)
from services.opencode_v2.server_info import ServerProbe, probe_response
from services.permissions import PermissionRequest, Reply
from utils.logging import get_module_logger

logger = get_module_logger(__name__)

AUTH_USERNAME = "opencode"
GET_ATTEMPTS = 3  # first try + 2 retries
_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0)
#: Match the backend's configurable connect wait: a 2 s TCP connect budget was
#: too aggressive for the server's first-turn warm-up.
_SSE_TIMEOUT = httpx.Timeout(30.0, connect=OPENCODE_SSE_CONNECT_TIMEOUT, read=None)
_MAX_MESSAGE_LIMIT = 200


def _normalize_directory(directory: str | Path) -> str:
    """Resolve a workdir to an absolute posix spelling for deepObject queries."""
    path = Path(directory).expanduser()
    with contextlib.suppress(OSError):
        path = path.resolve()
    return path.as_posix()


def _tag_matches(tag: str | None, expected: str) -> bool:
    """Accept the OpenAPI tag and the live v2.6.6 ``<Tag>Error`` spelling."""
    return tag == expected or tag == f"{expected}Error"


class OpenCodeServerClient:
    """Thin typed wrapper around the OpenCode v2 ``/api/*`` endpoints."""

    def __init__(
        self,
        base_url: str,
        password: str,
        directory: str | Path,
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._default_directory = _normalize_directory(directory)
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            auth=httpx.BasicAuth(AUTH_USERNAME, password),
            timeout=httpx.Timeout(timeout),
            transport=transport,
        )

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def directory(self) -> str:
        """The default location directory used when a call does not override it."""
        return self._default_directory

    # ── Endpoints ──────────────────────────────────────────────────────────

    async def health(self) -> bool:
        """Return True only for ``200`` JSON ``/api/info`` with version major >= 2."""
        try:
            response = await self._request("GET", "/api/info")
        except OpenCodeAuthError:
            self._log_unhealthy(ServerProbe(False, "unauthorized", detail="HTTP 401"))
            return False
        except OpenCodeRequestError as exc:
            self._log_unhealthy(ServerProbe(False, "http_error", detail=f"HTTP {exc.status_code}"))
            return False
        except OpenCodeUnavailableError as exc:
            if exc.status_code is not None:
                self._log_unhealthy(ServerProbe(False, "http_error", detail=type(exc).__name__))
            else:
                self._log_unhealthy(ServerProbe(False, "unreachable", detail=type(exc).__name__))
            return False
        except OpenCodeServerError as exc:
            self._log_unhealthy(ServerProbe(False, "invalid_json", detail=type(exc).__name__))
            return False

        probe = probe_response(
            status_code=response.status_code,
            body=response.text,
            content_type=response.headers.get("content-type"),
        )
        if not probe.ok:
            self._log_unhealthy(probe)
        return probe.ok

    async def create_session(
        self,
        title: str,
        *,
        directory: str | Path | None = None,
        agent: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
    ) -> str:
        """Create a session (``POST /api/session``) and return its server id."""
        body: dict[str, Any] = {
            "title": title,
            "location": {"directory": self._resolve_directory(directory)},
        }
        if agent:
            body["agent"] = agent
        if model is not None:
            body["model"] = parse_model_ref(model)
        if session_id:
            body["id"] = session_id

        response = await self._request("POST", "/api/session", json=body)
        data = self._json_object(response)
        session_data = data.get("data")
        if not isinstance(session_data, dict):
            raise OpenCodeUnavailableError("El servidor no devolvió un id de sesión válido.")
        session_id_value = cast(dict[str, Any], session_data).get("id")
        if not isinstance(session_id_value, str) or not session_id_value:
            raise OpenCodeUnavailableError("El servidor no devolvió un id de sesión válido.")
        return session_id_value

    async def configure_session(
        self,
        session_id: str,
        *,
        model: str,
        agent: str | None = None,
        directory: str | Path | None = None,
    ) -> None:
        """Apply the turn's model/agent to an existing session when they differ."""
        del directory  # session routes are addressed by id only
        target_model = parse_model_ref(model)
        data = await self._get_session_data(session_id)

        if not self._model_ref_matches(data.get("model"), target_model):
            await self._request(
                "POST",
                f"/api/session/{session_id}/model",
                json={"model": target_model},
            )
        if agent is not None and data.get("agent") != agent:
            await self._request(
                "POST",
                f"/api/session/{session_id}/agent",
                json={"agent": agent},
            )

    async def send_prompt(
        self,
        session_id: str,
        prompt: str,
        *,
        model: str,
        agent: str | None = None,
        directory: str | Path | None = None,
    ) -> None:
        """Queue an async prompt (``POST /api/session/{id}/prompt`` ``{text}``)."""
        del agent, directory  # model is applied on the session, not per prompt
        parse_model_ref(model)
        await self._request(
            "POST",
            f"/api/session/{session_id}/prompt",
            json={"text": prompt},
        )

    async def get_messages(
        self,
        session_id: str,
        limit: int = 50,
        *,
        directory: str | Path | None = None,
        order: str = "asc",
        cursor: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return normalized visible history (oldest first by default)."""
        del directory  # session routes are addressed by id only
        clamped_limit = max(1, min(_MAX_MESSAGE_LIMIT, limit))
        params: dict[str, Any] = {"limit": clamped_limit}
        if cursor:
            params["cursor"] = cursor
        else:
            params["order"] = order if order in ("asc", "desc") else "asc"

        response = await self._get(f"/api/session/{session_id}/message", params=params)
        payload = self._json_object(response)
        raw = payload.get("data")
        if not isinstance(raw, list):
            raise OpenCodeUnavailableError("Respuesta inválida de /api/session/{id}/message.")
        for item in raw:
            if not isinstance(item, dict):
                raise OpenCodeUnavailableError("Mensaje inválido en la respuesta del servidor.")
        try:
            return normalize_messages_payload(payload, order=order)
        except MessagePayloadError as exc:
            raise OpenCodeUnavailableError(
                "Respuesta inválida de /api/session/{id}/message."
            ) from exc

    async def list_providers(
        self,
        *,
        directory: str | Path | None = None,
    ) -> dict[str, Any]:
        """Return the split v2 catalog as ``{"providers": [...], "models": [...]}``."""
        location = self._location_params(directory)
        provider_response = await self._get("/api/provider", params=location)
        provider_data = self._envelope_data_list(provider_response, "/api/provider")

        model_params: dict[str, Any] = {**location, "types": "chat"}
        model_response = await self._get("/api/model", params=model_params)
        model_data = self._envelope_data_list(model_response, "/api/model")
        return {"providers": provider_data, "models": model_data}

    async def list_permissions(
        self,
        *,
        session_id: str | None = None,
        directory: str | Path | None = None,
    ) -> list[PermissionRequest]:
        """List pending permissions for a session or the configured location."""
        if session_id:
            response = await self._get(f"/api/session/{session_id}/permission")
            endpoint = "/api/session/{id}/permission"
        else:
            response = await self._get(
                "/api/permission/request",
                params=self._location_params(directory),
            )
            endpoint = "/api/permission/request"
        data = self._data_list(response, endpoint)

        requests: list[PermissionRequest] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            raw_item = cast(dict[str, Any], item)
            request_id = raw_item.get("id")
            if not isinstance(request_id, str) or not request_id:
                raise OpenCodeUnavailableError("Solicitud de permiso sin id.")
            mapped = permission_from_v2(
                raw_item,
                session_id_fallback=session_id or "",
            )
            if mapped is not None:
                requests.append(mapped)
        return requests

    async def reply_permission(
        self,
        request_id: str,
        reply: Reply,
        message: str | None = None,
        *,
        session_id: str = "",
        directory: str | Path | None = None,
    ) -> bool:
        """Answer a permission request; 204 (or true JSON) means accepted."""
        del directory  # session routes are addressed by id only
        if not session_id:
            return False
        try:
            response = await self._request(
                "POST",
                f"/api/session/{session_id}/permission/{request_id}/reply",
                json=reply_body(reply, message),
            )
        except OpenCodeRequestError as exc:
            if exc.status_code in (400, 404, 409):
                return False
            raise
        if response.status_code == 204:
            return True
        try:
            return response.json() is True
        except ValueError:
            return False

    async def get_session_status(
        self,
        session_id: str,
        *,
        directory: str | Path | None = None,
    ) -> str | None:
        """Return ``"busy"`` (active/running), ``"idle"`` (absent) or unknown."""
        del directory  # session routes are addressed by id only
        try:
            response = await self._get("/api/session/active")
        except OpenCodeRequestError as exc:
            if exc.status_code == 404:
                return None
            raise
        payload = self._json_object(response)
        active = payload.get("data")
        if not isinstance(active, dict):
            raise OpenCodeUnavailableError("Respuesta inválida de /api/session/active.")
        entry = cast(dict[str, Any], active).get(session_id)
        if entry is None:
            return "idle"
        if isinstance(entry, dict) and cast(dict[str, Any], entry).get("type") == "running":
            return "busy"
        return None

    async def abort(
        self,
        session_id: str,
        *,
        directory: str | Path | None = None,
    ) -> bool:
        """Best-effort interrupt (``POST /api/session/{id}/interrupt?resume=false``)."""
        del directory  # session routes are addressed by id only
        try:
            response = await self._request(
                "POST",
                f"/api/session/{session_id}/interrupt",
                params={"resume": "false"},
            )
        except OpenCodeRequestError as exc:
            if exc.status_code == 404:
                return False
            raise
        try:
            payload: object = response.json()
        except ValueError:
            return False
        if isinstance(payload, dict):
            interrupted = cast(dict[str, Any], payload).get("interrupted")
            if isinstance(interrupted, bool):
                return interrupted
        return False

    async def stream_events(
        self,
        *,
        on_connect: Callable[[], None] | None = None,
        directory: str | Path | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield normalized v2 SSE events (``GET /api/event``)."""
        del directory  # v2 stream is global; sessions filter by event session_id
        parser = SSEFrameParser()
        try:
            async with self._client.stream(
                "GET",
                "/api/event",
                headers={"Accept": "text/event-stream"},
                timeout=_SSE_TIMEOUT,
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    self._raise_response_error(response)

                if on_connect is not None:
                    on_connect()

                async for line in response.aiter_lines():
                    frame = parser.feed_line(line)
                    if frame is None:
                        continue
                    event = normalize_event(frame.data, event_name=frame.event)
                    if event is not None:
                        yield event

                trailing = parser.finish()
                if trailing is not None:
                    event = normalize_event(trailing.data, event_name=trailing.event)
                    if event is not None:
                        yield event
        except httpx.HTTPError as exc:
            retryable = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
            raise OpenCodeUnavailableError(
                f"No se pudo conectar con el servidor OpenCode (GET /api/event): {exc}",
                retryable=retryable,
            ) from exc

    # ── Internals ──────────────────────────────────────────────────────────

    def _log_unhealthy(self, probe: ServerProbe) -> None:
        logger.warning(
            "OpenCode /api/info health check failed",
            extra={
                "event": "opencode_health_unsupported",
                "reason": probe.reason,
                "version": probe.version,
                "detail": probe.detail,
            },
        )

    def _resolve_directory(self, directory: str | Path | None) -> str:
        if directory is None:
            return self._default_directory
        return _normalize_directory(directory)

    def _location_params(
        self,
        directory: str | Path | None = None,
    ) -> dict[str, str]:
        return {"location[directory]": self._resolve_directory(directory)}

    async def _get_session_data(self, session_id: str) -> dict[str, Any]:
        response = await self._get(f"/api/session/{session_id}")
        payload = self._json_object(response)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise OpenCodeUnavailableError("Respuesta inválida de /api/session/{id}.")
        return cast(dict[str, Any], data)

    @staticmethod
    def _model_ref_matches(current: object, target: dict[str, str]) -> bool:
        if not isinstance(current, dict):
            return False
        current_data = cast(dict[str, Any], current)
        if current_data.get("providerID") != target["providerID"]:
            return False
        if current_data.get("id") != target["id"]:
            return False
        raw_variant = current_data.get("variant")
        current_variant = raw_variant if isinstance(raw_variant, str) and raw_variant else "default"
        # Live v2.6.6 normalizes a model ref without variant to "default".
        target_variant = target.get("variant") or "default"
        return current_variant == target_variant

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Single request, typed errors, no automatic retries."""
        try:
            response = await self._client.request(
                method,
                path,
                params=params,
                json=json,
            )
        except httpx.HTTPError as exc:
            # Only connection establishment failures are safe to retry for a
            # non-idempotent call: the server never received the request. A
            # read timeout or a connection drop AFTER sending is ambiguous.
            retryable = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
            raise OpenCodeUnavailableError(
                f"No se pudo conectar con el servidor OpenCode ({method} {path}): {exc}",
                retryable=retryable,
            ) from exc

        if response.status_code >= 400:
            self._raise_response_error(response)
        return response

    async def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Idempotent GET: retry transport/5xx failures twice."""
        last_error: OpenCodeUnavailableError | None = None
        for attempt in range(GET_ATTEMPTS):
            try:
                return await self._request("GET", path, params=params)
            except OpenCodeUnavailableError as exc:
                last_error = exc
                if attempt < len(_RETRY_DELAYS):
                    delay = _RETRY_DELAYS[attempt]
                    logger.debug(
                        "Retrying OpenCode GET",
                        extra={
                            "event": "opencode_client_retry",
                            "path": path,
                            "attempt": attempt + 1,
                            "delay_s": delay,
                        },
                    )
                    await asyncio.sleep(delay)

        assert last_error is not None
        raise last_error

    def _raise_response_error(self, response: httpx.Response) -> None:
        status = response.status_code
        body = response.text[:300]
        if status == 401:
            raise OpenCodeAuthError(
                "El servidor OpenCode rechazó las credenciales (401). "
                "Revisa OPENCODE_PASSWORD (o la variable heredada "
                "OPENCODE_SERVER_PASSWORD)."
            )

        tag, server_message = self._error_details(response)
        if 400 <= status < 500:
            if status == 404:
                if _tag_matches(tag, "LocationNotFound"):
                    raise OpenCodeLocationNotFoundError(
                        server_message
                        or "El directorio no existe para el servidor OpenCode (404).",
                        body=body,
                        error_tag=tag,
                    )
                if _tag_matches(tag, "PermissionNotFound"):
                    raise OpenCodePermissionNotFoundError(
                        server_message or "La solicitud de permiso ya no existe (404).",
                        body=body,
                        error_tag=tag,
                    )
                raise OpenCodeSessionNotFoundError(
                    server_message or "La sesión no existe en el servidor OpenCode (404).",
                    body=body,
                    error_tag=tag or "SessionNotFound",
                )
            if status == 409:
                raise OpenCodeBusyError(
                    server_message or "La sesión OpenCode está ocupada (409).",
                    body=body,
                    error_tag=tag or "SessionBusy",
                )
            raise OpenCodeRequestError(
                server_message or f"El servidor OpenCode rechazó la petición ({status}).",
                status_code=status,
                body=body,
                error_tag=tag,
            )
        raise OpenCodeUnavailableError(
            server_message or f"El servidor OpenCode falló ({status}).",
            status_code=status,
        )

    @staticmethod
    def _error_details(response: httpx.Response) -> tuple[str | None, str]:
        try:
            raw: object = response.json()
        except ValueError:
            return None, ""
        if not isinstance(raw, dict):
            return None, ""
        payload = cast(dict[str, Any], raw)
        raw_tag = payload.get("_tag")
        tag = raw_tag if isinstance(raw_tag, str) and raw_tag else None
        raw_message = payload.get("message")
        message = raw_message if isinstance(raw_message, str) and raw_message else ""
        return tag, message

    def _json_object(self, response: httpx.Response) -> dict[str, Any]:
        try:
            raw: object = response.json()
        except ValueError as exc:
            raise OpenCodeUnavailableError("El servidor devolvió JSON inválido.") from exc
        if not isinstance(raw, dict):
            raise OpenCodeUnavailableError("El servidor devolvió un objeto JSON inesperado.")
        return cast(dict[str, Any], raw)

    def _data_list(self, response: httpx.Response, endpoint: str) -> list[Any]:
        payload = self._json_object(response)
        raw = payload.get("data")
        if not isinstance(raw, list):
            raise OpenCodeUnavailableError(f"Respuesta inválida de {endpoint}.")
        return raw

    def _envelope_data_list(self, response: httpx.Response, endpoint: str) -> list[Any]:
        """Validate the v2 ``{location, data: list}`` catalog envelope."""
        payload = self._json_object(response)
        location = payload.get("location")
        raw = payload.get("data")
        if not isinstance(location, dict) or not isinstance(raw, list):
            raise OpenCodeUnavailableError(f"Respuesta inválida de {endpoint}.")
        return raw
