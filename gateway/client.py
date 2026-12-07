"""The ``GatewayClient`` seam — capability Protocols mirrored from ``/v1`` (ISP).

A frontend depends on the small capability Protocol it uses; both adapters
(``HttpGateway`` for Flet, ``InProcessGateway`` for Telegram) implement the
composed :class:`GatewayClient`. The Protocols annotate ONLY ``gateway.dto``
types (aliases of ``api.schemas``) and gateway-owned structural types, never a
``services.*`` domain type, so a consumer imports the contract without importing
the core (R-GW-01, R-GW-06).

``TurnView`` is a structural rendering port owned by the gateway: it mirrors
``services.chat_view.ChatView`` field-for-field (``source_label``, ``strings``,
``send``, ``start_progress``) so ``TelegramChatView`` satisfies it WITHOUT any
``services.*`` type leaking into this module. HTTP ignores ``view`` (delivery is
by SSE); the in-process adapter forwards it to the core.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from gateway import dto

#: A permission reply. Mirrors ``api.schemas.Reply`` (kept local to stay core-free).
Reply = Literal["once", "always", "reject"]


# ── Structural rendering ports (satisfied by services.chat_view.ChatView) ──


class ProgressHandle(Protocol):
    """Opaque in-place progress placeholder (mirrors ``ChatView``'s handle)."""

    async def update(self, text: str) -> None: ...

    async def finish(self, text: str) -> None: ...

    async def error(self, text: str) -> None: ...


class TurnStrings(Protocol):
    """Frontend-owned UI copy the core formats (mirrors ``CoreStrings``)."""

    processing: str
    processing_elapsed: str
    cancelled: str
    completed: str
    completed_no_output: str
    error: str
    error_code: str
    error_code_no_output: str
    delivery_failed: str
    permission_not_accepted: str
    permission_not_accepted_notice: str
    new_session: str


class TurnView(Protocol):
    """A frontend conversation surface (structurally identical to ``ChatView``)."""

    source_label: str
    strings: TurnStrings

    async def send(self, text: str) -> bool: ...

    async def start_progress(self) -> ProgressHandle: ...


# ── Event envelope DTO (mirrors api.sse.EventEnvelope) ─────────────────────


@dataclass(frozen=True, slots=True)
class Event:
    """A client-side event envelope for the SSE stream (R-FLET-03).

    Mirrors ``api.sse.EventEnvelope`` so both adapters emit the same shape without
    importing the API internals.
    """

    v: int
    type: str
    event_id: int
    conversation: str
    turn_id: str | None
    session_id: str | None
    ts: str
    payload: dict[str, Any] = field(default_factory=dict)
    session_name: str | None = None


# ── Capability Protocols (ISP) ─────────────────────────────────────────────


class SidebarCapability(Protocol):
    """The fused sidebar snapshot (R-GW-01)."""

    async def sidebar(self) -> dto.SidebarSnapshotOut: ...


class ConversationsCapability(Protocol):
    """List/open/new/rename conversations and page their messages."""

    async def conversations(self, limit: int = 50) -> list[dto.ConversationSummaryOut]: ...

    async def messages(
        self, handle: str, limit: int = 50, before: int | None = None
    ) -> list[dto.MessageOut]: ...

    async def new_conversation(self) -> dto.SessionInfoOut: ...

    async def open_conversation(
        self, handle: str, title: str | None = None
    ) -> dto.OpenConversationResponse: ...

    async def rename_conversation(
        self, real_id: str, title: str
    ) -> dto.SessionInfoOut | None: ...


class SessionsCapability(Protocol):
    """Named bot sessions: list/discover/create/switch/delete/info/adopt.

    Mirrors the ``/v1/sessions`` resources so a frontend drives the SAME session
    lifecycle through the seam instead of the core ``SessionService`` (R-TG-01).
    """

    async def list_sessions(self) -> dto.SessionListSnapshotOut: ...

    async def discover_sessions(self) -> list[dto.DiscoveredSessionOut]: ...

    async def create_session(self, name: str) -> dto.SessionInfoOut: ...

    async def switch_session(self, name: str) -> dto.SessionInfoOut: ...

    async def delete_session(self, name: str) -> dto.DeleteSessionResponse: ...

    async def session_details(self, name: str | None = None) -> dto.SessionDetailsOut: ...

    async def adopt_session(self, real_id: str, name: str) -> dto.AdoptSessionResponse: ...


class PromptsCapability(Protocol):
    """Submit/cancel/reconcile turns and read their state."""

    async def submit(
        self,
        text: str,
        session: str | None = None,
        client_msg_id: str | None = None,
        *,
        view: TurnView | None = None,
    ) -> dto.PromptSubmitResponse: ...

    async def cancel(self, session: str | None = None) -> dto.PromptCancelResponse: ...

    async def state(self, session: str | None = None) -> dto.PromptStateResponse: ...

    async def reconcile(self, session: str | None = None) -> dto.ReconcileResultOut: ...


class EventsCapability(Protocol):
    """The SSE event stream, resumable by ``last_event_id``."""

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]: ...


class PermissionsCapability(Protocol):
    """List pending permissions and reply to them."""

    async def list_permissions(self) -> list[dto.PermissionRequestOut]: ...

    async def reply_permission(
        self, request_id: str, reply: Reply
    ) -> dto.PermissionReplyResponse: ...


class ModelsCapability(Protocol):
    """The model catalog and the current selection."""

    async def models(self) -> dto.ModelCatalogSnapshotOut: ...

    async def select_model(self, model: str) -> dto.ModelCurrentResponse: ...


class SettingsCapability(Protocol):
    """Read/write chat settings."""

    async def get_settings(self) -> dto.ChatSettingsOut: ...

    async def set_setting(self, key: str, value: Any) -> dto.SettingUpdateResponse: ...


class WorkdirCapability(Protocol):
    """The workdir explorer plus the same-workdir peers query (R-WD-01)."""

    async def workdir(self) -> dto.WorkdirSummaryOut: ...

    async def list_dir(self, path: str | None = None) -> dto.DirectoryListingOut: ...

    async def ancestors(self, path: str | None = None) -> list[str]: ...

    async def select_workdir(self, path: str) -> dto.DirectoryEntryOut: ...

    async def create_workdir(self, parent: str, name: str) -> dto.DirectoryEntryOut: ...

    async def rename_workdir(self, path: str, name: str) -> dto.DirectoryEntryOut: ...

    async def delete_workdir(self, path: str) -> dto.DirectoryEntryOut: ...

    async def workdir_peers(self, session: str) -> dto.WorkdirPeersResponse: ...


class StatusCapability(Protocol):
    """The status snapshot."""

    async def status(self) -> dto.StatusSnapshotOut: ...


class IdentityCapability(Protocol):
    """Pairing, identity migration and token revocation."""

    async def pair(self, code: str) -> dto.PairingExchangeResponse: ...

    async def migrate_identity(self, source: str = "flet:local") -> None: ...

    async def revoke(self, client_id: str) -> dto.RevokeResponse: ...


class GatewayClient(
    SidebarCapability,
    ConversationsCapability,
    SessionsCapability,
    PromptsCapability,
    EventsCapability,
    PermissionsCapability,
    ModelsCapability,
    SettingsCapability,
    WorkdirCapability,
    StatusCapability,
    IdentityCapability,
    Protocol,
):
    """The full seam: every capability composed into one interchangeable client."""


__all__ = [
    "ConversationsCapability",
    "Event",
    "EventsCapability",
    "GatewayClient",
    "IdentityCapability",
    "ModelsCapability",
    "PermissionsCapability",
    "ProgressHandle",
    "PromptsCapability",
    "Reply",
    "SettingsCapability",
    "SidebarCapability",
    "SessionsCapability",
    "StatusCapability",
    "TurnStrings",
    "TurnView",
    "WorkdirCapability",
]
