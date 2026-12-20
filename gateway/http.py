"""``HttpGateway`` — a ``GatewayClient`` over the real ``/v1`` REST+SSE API (P1b).

This is the adapter Flet consumes: every capability maps 1:1 to its `/v1`
endpoint, authenticated with a bearer token from a
:class:`~gateway.auth.TokenProvider`. It carries NO business logic — it forwards
the server's truth and translates failures through
:func:`~gateway.errors.from_http`. Streaming reconnects use :mod:`gateway.sse`.

Boundary (R-GW-06 / D1): this module imports only ``gateway.dto``,
``gateway.errors``, ``gateway.sse``, ``gateway.auth``, ``httpx`` and stdlib. It
never imports ``services.*``, the engine (``opencode``) or ``api.*`` internals.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any, Protocol, cast

import httpx

from gateway import dto
from gateway.auth import TokenProvider
from gateway.client import Event, Reply, TurnView
from gateway.errors import (
    GatewayTransportError,
    GatewayUnsupportedError,
    from_http,
)
from gateway.sse import HEARTBEAT_EVENT, SSEFrame, SSEParser

#: Attribute names of ``TurnStrings`` forwarded as the additive ``strings`` map.
_TURN_STRING_FIELDS: tuple[str, ...] = (
    "processing",
    "processing_elapsed",
    "cancelled",
    "completed",
    "completed_no_output",
    "error",
    "error_code",
    "error_code_no_output",
    "delivery_failed",
    "permission_not_accepted",
    "permission_not_accepted_notice",
    "new_session",
)


class _ConnectivityProbe(Protocol):
    """Local bot-side probe merged into the core health snapshot."""

    async def get_me(self) -> dict[str, Any]: ...


def _turn_strings(strings: object) -> dict[str, str] | None:
    """Extract the additive copy overrides from a ``TurnStrings`` value."""
    result: dict[str, str] = {}
    for name in _TURN_STRING_FIELDS:
        value = getattr(strings, name, None)
        if isinstance(value, str):
            result[name] = value
    return result or None


def _retry_after(headers: Mapping[str, str]) -> float | None:
    """Parse a ``Retry-After`` header (seconds) when present and numeric."""
    raw = headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _error_body(response: httpx.Response) -> dict[str, Any]:
    """Return the JSON error envelope, degrading to a detail string."""
    try:
        parsed: object = response.json()
    except (ValueError, httpx.HTTPError):
        return {"detail": response.text}
    if isinstance(parsed, dict):
        return cast(dict[str, Any], parsed)
    return {"detail": str(parsed)}


def _raise_for(response: httpx.Response) -> None:
    """Raise the matching typed error when ``response`` is not 2xx."""
    if response.is_success:
        return
    raise from_http(
        response.status_code,
        _error_body(response),
        retry_after=_retry_after(response.headers),
    )


def _frame_to_event(frame: SSEFrame) -> Event | None:
    """Decode a data frame's JSON envelope into a :class:`gateway.client.Event`."""
    if not frame.data:
        return None
    try:
        payload: object = json.loads(frame.data)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    data = cast(dict[str, Any], payload)

    event_id = _as_int(data.get("event_id"))
    if event_id is None:
        event_id = frame.last_event_id or 0

    raw_payload = data.get("payload")
    event_payload = cast(dict[str, Any], raw_payload) if isinstance(raw_payload, dict) else {}

    return Event(
        v=_as_int(data.get("v")) or 1,
        type=str(data.get("type") or frame.event or ""),
        event_id=event_id,
        conversation=str(data.get("conversation") or ""),
        turn_id=_as_opt_str(data.get("turn_id")),
        session_id=_as_opt_str(data.get("session_id")),
        ts=str(data.get("ts") or ""),
        payload=dict(event_payload),
        session_name=_as_opt_str(data.get("session_name")),
    )


def _heartbeat_event(comment: str | None) -> Event:
    """Build the sentinel event for a comment-only SSE heartbeat frame."""
    return Event(
        v=1,
        type=HEARTBEAT_EVENT,
        event_id=0,
        conversation="",
        turn_id=None,
        session_id=None,
        ts="",
        payload={"comment": comment or ""},
    )


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _as_opt_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _drop_none(values: Mapping[str, object]) -> dict[str, str | int]:
    """Keep only non-``None`` query params as ``str``/``int`` values."""
    result: dict[str, str | int] = {}
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, int) and not isinstance(value, bool):
            result[key] = value
        else:
            result[key] = str(value)
    return result


class HttpGateway:
    """A ``GatewayClient`` backed by ``httpx.AsyncClient`` over ``/v1``."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        token_provider: TokenProvider,
        *,
        connectivity_probe: _ConnectivityProbe | None = None,
        update_trigger: Callable[[], None] | None = None,
    ) -> None:
        self._client = client
        self._token_provider = token_provider
        self._connectivity_probe = connectivity_probe
        self._update_trigger = update_trigger

    # -- transport helpers -------------------------------------------------

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token_provider()}"}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, object] | None = None,
        json: Any = None,
        content: bytes | None = None,
        files: Mapping[str, tuple[str, bytes, str]] | None = None,
    ) -> httpx.Response:
        try:
            response = await self._client.request(
                method,
                path,
                headers=self._auth_headers(),
                params=None if params is None else _drop_none(params),
                json=json,
                content=content,
                files=files,
            )
        except httpx.HTTPError as exc:  # network/timeout (no HTTP status)
            raise GatewayTransportError(str(exc)) from exc
        _raise_for(response)
        return response

    async def _get_json(
        self, path: str, *, params: Mapping[str, object] | None = None
    ) -> Any:
        response = await self._request("GET", path, params=params)
        return response.json()

    # -- SidebarCapability -------------------------------------------------

    async def sidebar(self) -> dto.SidebarSnapshotOut:
        payload = await self._get_json("/v1/sidebar")
        return dto.SidebarSnapshotOut.model_validate(payload)

    # -- ConversationsCapability ------------------------------------------

    async def conversations(self, limit: int = 50) -> list[dto.ConversationSummaryOut]:
        payload = await self._get_json("/v1/conversations", params={"limit": limit})
        items = cast(list[Any], payload)
        return [dto.ConversationSummaryOut.model_validate(item) for item in items]

    async def messages(
        self, handle: str, limit: int = 50, before: int | None = None
    ) -> list[dto.MessageOut]:
        payload = await self._get_json(
            f"/v1/conversations/{handle}/messages",
            params={"limit": limit, "before": before},
        )
        items = cast(list[Any], payload)
        return [dto.MessageOut.model_validate(item) for item in items]

    async def new_conversation(self) -> dto.SessionInfoOut:
        response = await self._request("POST", "/v1/conversations/new")
        return dto.SessionInfoOut.model_validate(response.json())

    async def open_conversation(
        self, handle: str, title: str | None = None
    ) -> dto.OpenConversationResponse:
        response = await self._request(
            "POST", f"/v1/conversations/{handle}/open", json={"title": title}
        )
        return dto.OpenConversationResponse.model_validate(response.json())

    async def rename_conversation(
        self, real_id: str, title: str
    ) -> dto.SessionInfoOut | None:
        response = await self._request(
            "PATCH", f"/v1/conversations/{real_id}", json={"title": title}
        )
        payload: object = response.json()
        if payload is None:
            return None
        return dto.SessionInfoOut.model_validate(payload)

    # -- SessionsCapability (mirrors /v1/sessions) -------------------------

    async def list_sessions(self) -> dto.SessionListSnapshotOut:
        payload = await self._get_json("/v1/sessions")
        return dto.SessionListSnapshotOut.model_validate(payload)

    async def discover_sessions(self) -> list[dto.DiscoveredSessionOut]:
        payload = await self._get_json("/v1/sessions/discover")
        items = cast(list[Any], payload)
        return [dto.DiscoveredSessionOut.model_validate(item) for item in items]

    async def create_session(self, name: str) -> dto.SessionInfoOut:
        response = await self._request("POST", "/v1/sessions", json={"name": name})
        return dto.SessionInfoOut.model_validate(response.json())

    async def switch_session(self, name: str) -> dto.SessionInfoOut:
        response = await self._request("POST", f"/v1/sessions/{name}/switch")
        return dto.SessionInfoOut.model_validate(response.json())

    async def delete_session(self, name: str) -> dto.DeleteSessionResponse:
        response = await self._request("DELETE", f"/v1/sessions/{name}")
        return dto.DeleteSessionResponse.model_validate(response.json())

    async def session_details(self, name: str | None = None) -> dto.SessionDetailsOut:
        # Resolve ``None`` to the active session through the REAL sessions
        # resource (``GET /v1/sessions``), mirroring ``InProcessGateway``'s
        # ``get_info(..., None)`` resolution instead of the fused sidebar read.
        target = name
        if target is None:
            snapshot = await self.list_sessions()
            active = next(
                (session for session in snapshot.sessions if session.is_active),
                None,
            )
            target = active.name if active is not None else "default"
        payload = await self._get_json(f"/v1/sessions/{target}")
        return dto.SessionDetailsOut.model_validate(payload)

    async def adopt_session(self, real_id: str, name: str) -> dto.AdoptSessionResponse:
        response = await self._request(
            "POST",
            "/v1/sessions/adopt",
            json={"real_id": real_id, "name": name},
        )
        return dto.AdoptSessionResponse.model_validate(response.json())

    # -- PromptsCapability -------------------------------------------------

    async def submit(
        self,
        text: str,
        session: str | None = None,
        client_msg_id: str | None = None,
        *,
        view: TurnView | None = None,
    ) -> dto.PromptSubmitResponse:
        payload: dict[str, Any] = {
            "text": text,
            "session": session,
            "client_msg_id": client_msg_id,
        }
        if view is not None:
            payload["source_label"] = view.source_label
            strings = _turn_strings(view.strings)
            if strings is not None:
                payload["strings"] = strings
        response = await self._request("POST", "/v1/prompts", json=payload)
        return dto.PromptSubmitResponse.model_validate(response.json())

    async def cancel(self, session: str | None = None) -> dto.PromptCancelResponse:
        response = await self._request(
            "POST", "/v1/prompts/cancel", json={"session": session}
        )
        return dto.PromptCancelResponse.model_validate(response.json())

    async def state(self, session: str | None = None) -> dto.PromptStateResponse:
        payload = await self._get_json("/v1/prompts/state", params={"session": session})
        return dto.PromptStateResponse.model_validate(payload)

    async def reconcile(self, session: str | None = None) -> dto.ReconcileResultOut:
        response = await self._request(
            "POST", "/v1/prompts/reconcile", json={"session": session}
        )
        return dto.ReconcileResultOut.model_validate(response.json())

    # -- EventsCapability (SSE) -------------------------------------------

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        return self._event_stream(session, last_event_id)

    async def _event_stream(
        self, session: str | None, last_event_id: int | None
    ) -> AsyncIterator[Event]:
        headers = self._auth_headers()
        headers["Accept"] = "text/event-stream"
        if last_event_id is not None:
            headers["Last-Event-ID"] = str(last_event_id)
        params = _drop_none({"session": session}) or None
        try:
            async with self._client.stream(
                "GET", "/v1/events", headers=headers, params=params
            ) as response:
                if response.is_error:
                    await response.aread()
                    _raise_for(response)
                parser = SSEParser()
                async for line in response.aiter_lines():
                    frame = parser.feed_line(line)
                    if frame is None:
                        continue
                    if frame.is_heartbeat:
                        yield _heartbeat_event(frame.comment)
                        continue
                    if not frame.has_payload:
                        continue
                    event = _frame_to_event(frame)
                    if event is not None:
                        yield event
        except httpx.HTTPError as exc:
            raise GatewayTransportError(str(exc)) from exc

    # -- PermissionsCapability --------------------------------------------

    async def list_permissions(self) -> list[dto.PermissionRequestOut]:
        payload = await self._get_json("/v1/permissions")
        listing = dto.PermissionListResponse.model_validate(payload)
        return list(listing.requests)

    async def reply_permission(
        self, request_id: str, reply: Reply
    ) -> dto.PermissionReplyResponse:
        response = await self._request(
            "POST", f"/v1/permissions/{request_id}/reply", json={"reply": reply}
        )
        return dto.PermissionReplyResponse.model_validate(response.json())

    # -- ModelsCapability --------------------------------------------------

    async def models(self) -> dto.ModelCatalogSnapshotOut:
        payload = await self._get_json("/v1/models")
        return dto.ModelCatalogSnapshotOut.model_validate(payload)

    async def select_model(self, model: str) -> dto.ModelCurrentResponse:
        response = await self._request(
            "PUT", "/v1/models/current", json={"model": model}
        )
        return dto.ModelCurrentResponse.model_validate(response.json())

    # -- SettingsCapability ------------------------------------------------

    async def get_settings(self) -> dto.ChatSettingsOut:
        payload = await self._get_json("/v1/settings")
        return dto.ChatSettingsOut.model_validate(payload)

    async def set_setting(self, key: str, value: Any) -> dto.SettingUpdateResponse:
        response = await self._request(
            "PUT", f"/v1/settings/{key}", json={"value": value}
        )
        return dto.SettingUpdateResponse.model_validate(response.json())

    # -- WorkdirCapability -------------------------------------------------

    async def workdir(self) -> dto.WorkdirSummaryOut:
        payload = await self._get_json("/v1/workdir")
        return dto.WorkdirSummaryOut.model_validate(payload)

    async def list_dir(self, path: str | None = None) -> dto.DirectoryListingOut:
        payload = await self._get_json("/v1/workdir/list", params={"path": path})
        return dto.DirectoryListingOut.model_validate(payload)

    async def ancestors(self, path: str | None = None) -> list[str]:
        payload = await self._get_json("/v1/workdir/ancestors", params={"path": path})
        return list(dto.AncestorsResponse.model_validate(payload).ancestors)

    async def select_workdir(self, path: str) -> dto.DirectoryEntryOut:
        response = await self._request(
            "POST", "/v1/workdir/select", json={"path": path}
        )
        return dto.DirectoryEntryOut.model_validate(response.json())

    async def create_workdir(self, parent: str, name: str) -> dto.DirectoryEntryOut:
        response = await self._request(
            "POST", "/v1/workdir/create", json={"parent": parent, "name": name}
        )
        return dto.DirectoryEntryOut.model_validate(response.json())

    async def rename_workdir(self, path: str, name: str) -> dto.DirectoryEntryOut:
        response = await self._request(
            "POST", "/v1/workdir/rename", json={"path": path, "name": name}
        )
        return dto.DirectoryEntryOut.model_validate(response.json())

    async def delete_workdir(self, path: str) -> dto.DirectoryEntryOut:
        response = await self._request("DELETE", "/v1/workdir", params={"path": path})
        return dto.DirectoryEntryOut.model_validate(response.json())

    async def workdir_peers(self, session: str) -> dto.WorkdirPeersResponse:
        payload = await self._get_json(
            "/v1/workdir/peers", params={"session": session}
        )
        return dto.WorkdirPeersResponse.model_validate(payload)

    # -- StatusCapability --------------------------------------------------

    async def status(self) -> dto.StatusSnapshotOut:
        payload = await self._get_json("/v1/status")
        return dto.StatusSnapshotOut.model_validate(payload)

    # -- IdentityCapability ------------------------------------------------

    async def pair(self, code: str) -> dto.PairingExchangeResponse:
        response = await self._request(
            "POST", "/v1/pairing/exchange", json={"code": code}
        )
        return dto.PairingExchangeResponse.model_validate(response.json())

    async def migrate_identity(self, source: str = "flet:local") -> None:
        await self._request("POST", "/v1/identity/migrate", json={"source": source})

    async def revoke(self, client_id: str) -> dto.RevokeResponse:
        response = await self._request(
            "POST", "/v1/pairing/revoke", json={"client_id": client_id}
        )
        return dto.RevokeResponse.model_validate(response.json())

    # -- TelegramExtras (core-backed extras via /v1) ----------------------

    def _unsupported(self, name: str) -> GatewayUnsupportedError:
        return GatewayUnsupportedError(name, code="unsupported", kind="capability")

    async def transcribe(
        self, audio: bytes, filename: str = "audio.ogg"
    ) -> str | None:
        response = await self._request(
            "POST",
            "/v1/transcriptions",
            files={"audio": (filename, audio, "application/octet-stream")},
        )
        return dto.TranscriptionOut.model_validate(response.json()).text

    async def new_branch_name(self, title: str) -> str:
        response = await self._request(
            "POST", "/v1/pull-requests/branch-name", json={"title": title}
        )
        return dto.PullRequestBranchNameOut.model_validate(response.json()).branch_name

    async def create_pull_request(
        self, title: str, branch_name: str | None = None
    ) -> dto.PullRequestOutcomeOut:
        body: dict[str, Any] = {"title": title}
        if branch_name is not None:
            body["branch_name"] = branch_name
        response = await self._request("POST", "/v1/pull-requests", json=body)
        return dto.PullRequestOutcomeOut.model_validate(response.json())

    async def trigger_update(self) -> None:
        if self._update_trigger is None:
            raise self._unsupported("trigger_update")
        self._update_trigger()

    async def reset_active_session(self) -> str:
        response = await self._request("POST", "/v1/sessions/active/reset")
        return dto.ResetActiveOut.model_validate(response.json()).name

    async def health_probe(self) -> dto.HealthSnapshotOut:
        payload = await self._get_json("/v1/health/snapshot")
        snapshot = dto.HealthSnapshotOut.model_validate(payload)
        if self._connectivity_probe is None:
            return snapshot
        try:
            me = await self._connectivity_probe.get_me()
            connected = True
            bot_user = str(me.get("username", "?"))
        except Exception:
            connected = False
            bot_user = "?"
        return snapshot.model_copy(
            update={"connected": connected, "bot_user": bot_user}
        )

    async def wdir_list(self) -> dto.ProjectsSnapshotOut:
        payload = await self._get_json("/v1/workdir/projects")
        return dto.ProjectsSnapshotOut.model_validate(payload)

    async def wdir_switch(self, query: str) -> dto.ResolveResultOut:
        response = await self._request(
            "POST", "/v1/workdir/projects/switch", json={"query": query}
        )
        return dto.ResolveResultOut.model_validate(response.json())


__all__ = ["HttpGateway"]
