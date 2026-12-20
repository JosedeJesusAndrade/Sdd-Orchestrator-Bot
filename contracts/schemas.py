"""Leaf pydantic DTOs mirroring the core dataclasses (R-API-02 / R-DEP-02).

The API is a thin transport: these models carry explicit, JSON-safe fields and
never leak core-only types (``Path``, ``datetime`` objects, tuples of dataclasses)
to the wire. Timestamp fields are normalized to ISO-8601 in UTC; every model has
a ``from_core`` constructor so routers stay 1:1 with the services.

This module is the single source of truth for the shared contract: it imports
only pydantic plus pure core dataclasses (no FastAPI/starlette/uvicorn/telegram/
openai/flet), so both the HTTP transport (``api.schemas`` re-export) and the
client gateway (``gateway.dto``) share the identical objects.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    PlainSerializer,
    StringConstraints,
    field_validator,
)

from services.agent_sessions import ConversationSummary as CoreConversationSummary
from services.agent_sessions import Message as CoreMessage
from services.agent_sessions import MessagePart as CoreMessagePart
from services.conversations_service import SidebarSnapshot as CoreSidebarSnapshot
from services.health_service import HealthSnapshot as CoreHealthSnapshot
from services.model_catalog import ModelCatalogSnapshot as CoreModelCatalogSnapshot
from services.model_catalog import ModelGroup as CoreModelGroup
from services.model_catalog import ModelOption as CoreModelOption
from services.permissions import PermissionDecision as CorePermissionDecision
from services.permissions import PermissionRequest as CorePermissionRequest
from services.prompt_service import ReconcileResult as CoreReconcileResult
from services.session_service import DiscoveredSession as CoreDiscoveredSession
from services.session_service import SessionDetails as CoreSessionDetails
from services.session_service import SessionListSnapshot as CoreSessionListSnapshot
from services.session_store import SessionInfo as CoreSessionInfo
from services.settings_service import ChatSettings as CoreChatSettings
from services.status_service import StatusSnapshot as CoreStatusSnapshot
from services.workdir_contract import DirectoryEntry as CoreDirectoryEntry
from services.workdir_contract import DirectoryListing as CoreDirectoryListing
from services.workdir_service import AmbiguousWorkdirError as CoreAmbiguousWorkdirError
from services.workdir_service import ProjectEntry as CoreProjectEntry
from services.workdir_service import ProjectsSnapshot as CoreProjectsSnapshot
from services.workdir_service import ResolveResult as CoreResolveResult
from services.workdir_service import WorkdirError as CoreWorkdirError
from services.workdir_service import WorkdirNoProjectsError as CoreWorkdirNoProjectsError
from services.workdir_service import WorkdirNotFoundError as CoreWorkdirNotFoundError
from services.workdir_service import (
    WorkdirPermissionDeniedError as CoreWorkdirPermissionDeniedError,
)
from services.workdir_service import WorkdirRootNotFoundError as CoreWorkdirRootNotFoundError

Reply = Literal["once", "always", "reject"]


def _iso_utc(value: datetime) -> str:
    """Render a datetime as ISO-8601 UTC (``Z`` suffix) for the wire."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


#: Values above this are treated as epoch MILLISECONDS. 1e11 seconds is the year
#: 5138, so every real second-based value stays below it while OpenCode's
#: millisecond timestamps (~1.79e12 today) sit well above it.
_EPOCH_MS_THRESHOLD = 100_000_000_000


def _epoch_seconds(epoch: int | float) -> float:
    """Normalize a Unix epoch expressed in SECONDS or MILLISECONDS to seconds."""
    value = float(epoch)
    if abs(value) > _EPOCH_MS_THRESHOLD:
        value /= 1000.0
    return value


def epoch_to_dt(epoch: int) -> datetime:
    """Convert a Unix epoch (seconds OR milliseconds) into an aware UTC datetime.

    OpenCode persists session timestamps in milliseconds; other callers may pass
    seconds. Units are normalized (``> 1e11`` is treated as ms). A malformed or
    out-of-range value NEVER raises — it falls back to the Unix epoch so a bad
    row cannot turn ``/v1/conversations`` or ``/v1/sidebar`` into a 500.
    """
    try:
        return datetime.fromtimestamp(_epoch_seconds(epoch), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return datetime(1970, 1, 1, tzinfo=UTC)


def epoch_to_iso_utc(epoch: int) -> str:
    """Convert a Unix epoch (seconds OR milliseconds) into an ISO-8601 UTC string."""
    return _iso_utc(epoch_to_dt(epoch))


#: A datetime that serializes as an ISO-8601 UTC string in JSON output.
UtcDateTime = Annotated[
    datetime,
    PlainSerializer(_iso_utc, return_type=str, when_used="json"),
]


class _ApiModel(BaseModel):
    """Base for every DTO: reject unknown fields, allow constructing from attrs."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)


# ── Error envelope (R-API-03) ──────────────────────────────────────────


class ErrorDetail(_ApiModel):
    code: str
    kind: str
    detail: str


class ErrorEnvelope(_ApiModel):
    error: ErrorDetail


# ── Conversations / messages ───────────────────────────────────────────


class MessagePartOut(_ApiModel):
    type: str
    text: str

    @classmethod
    def from_core(cls, part: CoreMessagePart) -> MessagePartOut:
        return cls(type=part.type, text=part.text)


class MessageOut(_ApiModel):
    id: str
    role: str
    text: str
    timestamp: UtcDateTime
    parts: list[MessagePartOut]

    @classmethod
    def from_core(cls, message: CoreMessage) -> MessageOut:
        return cls(
            id=message.id,
            role=message.role,
            text=message.text,
            timestamp=epoch_to_dt(message.timestamp),
            parts=[MessagePartOut.from_core(part) for part in message.parts],
        )


class ConversationSummaryOut(_ApiModel):
    real_id: str | None
    title: str
    created_at: UtcDateTime
    updated_at: UtcDateTime
    message_count: int
    directory: str
    agent: str
    is_active: bool
    adopted_name: str | None
    name: str | None = None
    pending: bool = False
    busy: bool = False

    @classmethod
    def from_core(cls, summary: CoreConversationSummary) -> ConversationSummaryOut:
        return cls(
            real_id=summary.real_id,
            title=summary.title,
            created_at=epoch_to_dt(summary.created_at),
            updated_at=epoch_to_dt(summary.updated_at),
            message_count=summary.message_count,
            directory=summary.directory,
            agent=summary.agent,
            is_active=summary.is_active,
            adopted_name=summary.adopted_name,
            name=summary.name,
            pending=summary.pending,
            busy=summary.busy,
        )


class ConversationOpenRequest(_ApiModel):
    """Body for ``POST /v1/conversations/{real_id}/open`` (O15)."""

    title: str | None = None


class OpenConversationResponse(_ApiModel):
    """Result of opening/activating a conversation: the active session name."""

    name: str


# ── Sessions ───────────────────────────────────────────────────────────


class SessionInfoOut(_ApiModel):
    name: str
    real_id: str | None
    title: str
    created: str
    last_used: str | None
    prompt_count: int
    is_active: bool
    workdir: str | None

    @classmethod
    def from_core(cls, session: CoreSessionInfo) -> SessionInfoOut:
        return cls(
            name=session.name,
            real_id=session.real_id,
            title=session.title,
            created=session.created,
            last_used=session.last_used,
            prompt_count=session.prompt_count,
            is_active=session.is_active,
            workdir=session.workdir,
        )


class SessionDetailsOut(_ApiModel):
    name: str
    real_id: str | None
    title: str
    created: str
    last_used: str | None
    prompt_count: int
    enrichment: dict[str, Any]

    @classmethod
    def from_core(cls, details: CoreSessionDetails) -> SessionDetailsOut:
        return cls(
            name=details.name,
            real_id=details.real_id,
            title=details.title,
            created=details.created,
            last_used=details.last_used,
            prompt_count=details.prompt_count,
            enrichment=dict(details.enrichment),
        )


class SessionAdoptRequest(_ApiModel):
    real_id: str
    name: str


class AdoptSessionResponse(_ApiModel):
    """Result of adopting an existing OpenCode session (O11)."""

    adopted: bool
    name: str
    real_id: str


class DeleteSessionResponse(_ApiModel):
    """Result of deleting a bot session record (OpenCode history kept, O11)."""

    deleted_name: str
    opencode_kept: bool
    opencode_id: str | None


class DiscoveredSessionOut(_ApiModel):
    id: str
    title: str
    updated: str
    adopted_name: str | None
    prompt_count: int

    @classmethod
    def from_core(cls, session: CoreDiscoveredSession) -> DiscoveredSessionOut:
        return cls(
            id=session.id,
            title=session.title,
            updated=session.updated,
            adopted_name=session.adopted_name,
            prompt_count=session.prompt_count,
        )


class SessionListSnapshotOut(_ApiModel):
    sessions: list[SessionInfoOut]
    unadopted: list[DiscoveredSessionOut]

    @classmethod
    def from_core(cls, snapshot: CoreSessionListSnapshot) -> SessionListSnapshotOut:
        return cls(
            sessions=[SessionInfoOut.from_core(info) for info in snapshot.sessions],
            unadopted=[DiscoveredSessionOut.from_core(item) for item in snapshot.unadopted],
        )


class SidebarSnapshotOut(_ApiModel):
    """The merged sidebar snapshot (O13, R-CONV-01).

    ``state`` is the server-derived turn state (``idle``/``running``); the APK
    renders it without polling.
    """

    sessions: list[ConversationSummaryOut]
    active_real_id: str | None
    workdir: str
    model: str
    profile_name: str
    state: str
    active_name: str | None = None

    @classmethod
    def from_core(cls, snapshot: CoreSidebarSnapshot) -> SidebarSnapshotOut:
        return cls(
            sessions=[
                ConversationSummaryOut.from_core(item) for item in snapshot.sessions
            ],
            active_real_id=snapshot.active_real_id,
            workdir=snapshot.workdir,
            model=snapshot.model,
            profile_name=snapshot.profile_name,
            state=snapshot.state,
            active_name=snapshot.active_name,
        )


# ── Status / health ────────────────────────────────────────────────────


class StatusSnapshotOut(_ApiModel):
    session_name: str | None
    session_real_id: str | None
    model: str
    branch: str
    workdir: str
    provider: str
    session_count: int
    created: UtcDateTime | None
    last_used: UtcDateTime | None
    prompt_count: int
    uptime_seconds: int | None
    created_fallback: str | None
    last_used_fallback: str | None
    #: Capacity/capability fields (P2, R-CLI-02). Defaults are safe for fakes;
    #: the status router overwrites them with the EFFECTIVE values.
    backend: str = "server"
    parallel: bool = True
    max_concurrent_turns: int = 3

    @classmethod
    def from_core(cls, snapshot: CoreStatusSnapshot) -> StatusSnapshotOut:
        return cls(
            session_name=snapshot.session_name,
            session_real_id=snapshot.session_real_id,
            model=snapshot.model,
            branch=snapshot.branch,
            workdir=snapshot.workdir,
            provider=snapshot.provider,
            session_count=snapshot.session_count,
            created=snapshot.created,
            last_used=snapshot.last_used,
            prompt_count=snapshot.prompt_count,
            uptime_seconds=snapshot.uptime_seconds,
            created_fallback=snapshot.created_fallback,
            last_used_fallback=snapshot.last_used_fallback,
        )


class HealthSnapshotOut(_ApiModel):
    version: str
    uptime_seconds: int
    python: str
    connected: bool | None
    bot_user: str
    oc_session_count: int | None
    workdir: str
    model: str

    @classmethod
    def from_core(cls, snapshot: CoreHealthSnapshot) -> HealthSnapshotOut:
        return cls(
            version=snapshot.version,
            uptime_seconds=snapshot.uptime_seconds,
            python=snapshot.python,
            connected=snapshot.connected,
            bot_user=snapshot.bot_user,
            oc_session_count=snapshot.oc_session_count,
            workdir=snapshot.workdir,
            model=snapshot.model,
        )


class LivenessOut(_ApiModel):
    """``/v1/health`` payload: liveness only, no sensitive data (R-OBS-05)."""

    status: str
    uptime: int
    version: str


class ReadinessOut(_ApiModel):
    """``/v1/ready`` payload: engine + store + API flag (R-OBS-05)."""

    ready: bool
    engine_healthy: bool
    store_readable: bool
    api_enabled: bool


# ── Models catalog ─────────────────────────────────────────────────────


class ModelOptionOut(_ApiModel):
    id: str
    provider: str
    label: str
    is_default: bool

    @classmethod
    def from_core(cls, option: CoreModelOption) -> ModelOptionOut:
        return cls(
            id=option.id,
            provider=option.provider,
            label=option.label,
            is_default=option.is_default,
        )


class ModelGroupOut(_ApiModel):
    provider: str
    label: str
    options: list[ModelOptionOut]

    @classmethod
    def from_core(cls, group: CoreModelGroup) -> ModelGroupOut:
        return cls(
            provider=group.provider,
            label=group.label,
            options=[ModelOptionOut.from_core(option) for option in group.options],
        )


class ModelCatalogSnapshotOut(_ApiModel):
    options: list[ModelOptionOut]
    groups: list[ModelGroupOut]
    source: str
    degraded: bool
    fetched_at: UtcDateTime

    @classmethod
    def from_core(cls, snapshot: CoreModelCatalogSnapshot) -> ModelCatalogSnapshotOut:
        return cls(
            options=[ModelOptionOut.from_core(option) for option in snapshot.options],
            groups=[ModelGroupOut.from_core(group) for group in snapshot.groups],
            source=snapshot.source,
            degraded=snapshot.degraded,
            fetched_at=snapshot.fetched_at,
        )


class ModelCurrentResponse(_ApiModel):
    """The effective model after ``PUT /v1/models/current`` (O11)."""

    model: str


# ── Settings ───────────────────────────────────────────────────────────


class ChatSettingsOut(_ApiModel):
    model: str
    timeout: int | str
    workdir: str
    provider: str

    @classmethod
    def from_core(cls, settings: CoreChatSettings) -> ChatSettingsOut:
        return cls(
            model=settings.model,
            timeout=settings.timeout,
            workdir=settings.workdir,
            provider=settings.provider,
        )


# ── Workdir explorer ───────────────────────────────────────────────────


class DirectoryEntryOut(_ApiModel):
    name: str
    path: str
    is_dir: bool
    is_git: bool
    is_symlink: bool

    @classmethod
    def from_core(cls, entry: CoreDirectoryEntry) -> DirectoryEntryOut:
        return cls(
            name=entry.name,
            path=str(entry.path),
            is_dir=entry.is_dir,
            is_git=entry.is_git,
            is_symlink=entry.is_symlink,
        )


class WorkdirSummaryOut(_ApiModel):
    current: str
    roots: list[str]
    recent: list[str]
    workdir: str


class AncestorsResponse(_ApiModel):
    """The home → path chain for the explorer breadcrumb (O11)."""

    ancestors: list[str]


class WorkdirPeersResponse(_ApiModel):
    """Sessions with an active turn on the same resolved workdir (R-WD-01).

    The router is a 1:1 transport of ``ConversationsService.workdir_peers``: the
    core owns the intersection, self-exclusion and case-insensitive comparison.
    """

    peers: list[str]


class DirectoryListingOut(_ApiModel):
    path: str
    parent: str | None
    entries: list[DirectoryEntryOut]
    ancestors: list[str]
    is_git: bool
    is_writable: bool

    @classmethod
    def from_core(cls, listing: CoreDirectoryListing) -> DirectoryListingOut:
        return cls(
            path=str(listing.path),
            parent=str(listing.parent) if listing.parent is not None else None,
            entries=[DirectoryEntryOut.from_core(entry) for entry in listing.entries],
            ancestors=[str(ancestor) for ancestor in listing.ancestors],
            is_git=listing.is_git,
            is_writable=listing.is_writable,
        )


# ── Extras (core-backed Telegram capabilities) ─────────────────────────


class TranscriptionOut(_ApiModel):
    """Result of ``POST /v1/transcriptions`` (``None`` when unavailable)."""

    text: str | None


class PullRequestBranchNameRequest(_ApiModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class PullRequestBranchNameOut(_ApiModel):
    branch_name: str


class PullRequestCreateRequest(_ApiModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    branch_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None


class PullRequestOutcomeOut(_ApiModel):
    """A frontend-neutral ``/pr`` outcome (mirrors ``PullRequestOutcome``)."""

    created: bool = False
    nothing_to_commit: bool = False
    title: str = ""
    url: str | None = None
    output: str = ""
    branch_name: str | None = None
    error_stage: str | None = None
    error_detail: str = ""


class ResetActiveOut(_ApiModel):
    """Result of ``POST /v1/sessions/active/reset`` (active session name)."""

    name: str


class ProjectEntryOut(_ApiModel):
    name: str
    alias: str
    path: str
    is_current: bool

    @classmethod
    def from_core(cls, entry: CoreProjectEntry) -> ProjectEntryOut:
        return cls(
            name=entry.name,
            alias=entry.alias,
            path=str(entry.path),
            is_current=entry.is_current,
        )


class WorkdirProjectErrorOut(_ApiModel):
    """Discriminated project-preset error (``kind`` selects the copy)."""

    kind: str
    root: str | None = None
    query: str | None = None
    candidates: list[str] = []


def _workdir_project_error_out(
    error: CoreWorkdirError | None,
) -> WorkdirProjectErrorOut | None:
    if error is None:
        return None
    if isinstance(error, CoreWorkdirRootNotFoundError):
        return WorkdirProjectErrorOut(kind="root_not_found", root=str(error.root))
    if isinstance(error, CoreWorkdirPermissionDeniedError):
        return WorkdirProjectErrorOut(kind="permission_denied")
    if isinstance(error, CoreWorkdirNoProjectsError):
        return WorkdirProjectErrorOut(kind="no_projects")
    if isinstance(error, CoreAmbiguousWorkdirError):
        return WorkdirProjectErrorOut(kind="ambiguous", candidates=list(error.candidates))
    if isinstance(error, CoreWorkdirNotFoundError):
        return WorkdirProjectErrorOut(kind="not_found", query=error.query)
    return WorkdirProjectErrorOut(
        kind="unknown",
        query=str(error.args[0]) if error.args else None,
    )


class ProjectsSnapshotOut(_ApiModel):
    root: str
    current: str
    entries: list[ProjectEntryOut]
    error: WorkdirProjectErrorOut | None = None

    @classmethod
    def from_core(cls, snapshot: CoreProjectsSnapshot) -> ProjectsSnapshotOut:
        return cls(
            root=str(snapshot.root),
            current=str(snapshot.current),
            entries=[ProjectEntryOut.from_core(entry) for entry in snapshot.entries],
            error=_workdir_project_error_out(snapshot.error),
        )


class WorkdirProjectsSwitchRequest(_ApiModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ResolveResultOut(_ApiModel):
    query: str
    found: bool = False
    entry: ProjectEntryOut | None = None
    candidates: list[str] = []
    error: WorkdirProjectErrorOut | None = None

    @classmethod
    def from_core(cls, result: CoreResolveResult) -> ResolveResultOut:
        return cls(
            query=result.query,
            found=result.found,
            entry=ProjectEntryOut.from_core(result.entry) if result.entry is not None else None,
            candidates=list(result.candidates),
            error=_workdir_project_error_out(result.error),
        )


# ── Prompts / turn lifecycle ───────────────────────────────────────────


class PromptSubmitRequest(_ApiModel):
    #: Non-empty prompt text; surrounding whitespace is stripped at the edge so a
    #: blank/whitespace-only turn is rejected with ``422`` before any service call.
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    client_msg_id: str | None = None
    #: Target bot session handle or ``ses_`` id. Omitted -> the active session
    #: (compat, R-API-01). Present but blank after stripping -> 422 (F-P1).
    session: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    #: Optional additive copy overrides (Telegram sends its label/strings).
    source_label: str | None = None
    strings: dict[str, str] | None = None


class PromptSubmitResponse(_ApiModel):
    turn_id: str
    status: str
    session: str | None = None
    session_id: str | None = None


class PromptStateResponse(_ApiModel):
    busy: bool
    session_id: str | None
    server_status: str | None
    session: str | None = None


class PromptCancelRequest(_ApiModel):
    #: Session to cancel. Omitted -> the active session (compat, R-API-03).
    session: str | None = None


class PromptReconcileRequest(_ApiModel):
    #: Session to reconcile. Omitted -> the active session (R-API-04).
    session: str | None = None


class PromptCancelResponse(_ApiModel):
    cancelled: bool


class ReconcileResultOut(_ApiModel):
    session_id: str | None
    server_status: str | None
    aborted_stale: bool
    busy: bool

    @classmethod
    def from_core(cls, result: CoreReconcileResult) -> ReconcileResultOut:
        return cls(
            session_id=result.session_id,
            server_status=result.server_status,
            aborted_stale=result.aborted_stale,
            busy=result.busy,
        )


# ── Permissions ────────────────────────────────────────────────────────


class PermissionRequestOut(_ApiModel):
    id: str
    session_id: str
    permission: str
    patterns: list[str]
    metadata: dict[str, Any]
    always: list[str]
    message_id: str | None
    call_id: str | None

    @classmethod
    def from_core(cls, request: CorePermissionRequest) -> PermissionRequestOut:
        return cls(
            id=request.id,
            session_id=request.session_id,
            permission=request.permission,
            patterns=list(request.patterns),
            metadata=dict(request.metadata),
            always=list(request.always),
            message_id=request.message_id,
            call_id=request.call_id,
        )


class PermissionDecisionOut(_ApiModel):
    reply: Reply
    message: str | None
    timed_out: bool
    cancelled: bool
    turn_ended: bool

    @classmethod
    def from_core(cls, decision: CorePermissionDecision) -> PermissionDecisionOut:
        return cls(
            reply=decision.reply,
            message=decision.message,
            timed_out=decision.timed_out,
            cancelled=decision.cancelled,
            turn_ended=decision.turn_ended,
        )


class PermissionReplyRequest(_ApiModel):
    reply: Reply


class PermissionReplyResponse(_ApiModel):
    accepted: bool


class PermissionListResponse(_ApiModel):
    requests: list[PermissionRequestOut]


# ── Pairing (auth) ─────────────────────────────────────────────────────


class PairingCodeResponse(_ApiModel):
    code: str
    expires_in: int


class PairingExchangeRequest(_ApiModel):
    code: str


class PairingExchangeResponse(_ApiModel):
    token: str
    client_id: str


class PairingRevokeRequest(_ApiModel):
    client_id: str


class RevokeResponse(_ApiModel):
    """Result of revoking a device token (O11)."""

    revoked: bool


class ChatTokenIssueRequest(_ApiModel):
    chat_id: int

    @field_validator("chat_id")
    @classmethod
    def _nonzero_chat_id(cls, value: int) -> int:
        if value == 0:
            raise ValueError("chat_id must be non-zero")
        return value


class ChatTokenIssueResponse(_ApiModel):
    token: str
    client_id: str
    identity: str


# ── Identity migration ─────────────────────────────────────────────────


class IdentityMigrateRequest(_ApiModel):
    """Body for ``POST /v1/identity/migrate`` (R-ID-02).

    ``source`` is the legacy conversation key whose history is copied to the
    caller's ``api:{client_id}`` key on first pairing.
    """

    source: str = "flet:local"


class IdentityMigrateResponse(_ApiModel):
    """Outcome of an identity migration: ``migrated`` is an idempotent no-op flag."""

    migrated: bool
    outcome: str
    sessions: int


# ── Models / settings / workdir requests ───────────────────────────────


class ModelSelectRequest(_ApiModel):
    model: str


class SettingUpdateRequest(_ApiModel):
    value: Any


class SettingUpdateResponse(_ApiModel):
    key: str
    value: Any


class ConversationRenameRequest(_ApiModel):
    title: str


class SessionCreateRequest(_ApiModel):
    name: str | None = None


class WorkdirSelectRequest(_ApiModel):
    path: str


class WorkdirCreateRequest(_ApiModel):
    parent: str
    name: str


class WorkdirRenameRequest(_ApiModel):
    path: str
    name: str


__all__ = [
    "AdoptSessionResponse",
    "AncestorsResponse",
    "ChatSettingsOut",
    "ChatTokenIssueRequest",
    "ChatTokenIssueResponse",
    "ConversationOpenRequest",
    "ConversationRenameRequest",
    "ConversationSummaryOut",
    "DeleteSessionResponse",
    "DirectoryEntryOut",
    "DirectoryListingOut",
    "DiscoveredSessionOut",
    "ErrorDetail",
    "ErrorEnvelope",
    "HealthSnapshotOut",
    "IdentityMigrateRequest",
    "IdentityMigrateResponse",
    "LivenessOut",
    "MessageOut",
    "MessagePartOut",
    "ModelCatalogSnapshotOut",
    "ModelCurrentResponse",
    "ModelGroupOut",
    "ModelOptionOut",
    "ModelSelectRequest",
    "OpenConversationResponse",
    "PairingCodeResponse",
    "PairingExchangeRequest",
    "PairingExchangeResponse",
    "PairingRevokeRequest",
    "PermissionDecisionOut",
    "PermissionListResponse",
    "PermissionReplyRequest",
    "PermissionReplyResponse",
    "PermissionRequestOut",
    "ProjectEntryOut",
    "ProjectsSnapshotOut",
    "PromptCancelRequest",
    "PromptCancelResponse",
    "PromptReconcileRequest",
    "PromptStateResponse",
    "PromptSubmitRequest",
    "PromptSubmitResponse",
    "PullRequestBranchNameOut",
    "PullRequestBranchNameRequest",
    "PullRequestCreateRequest",
    "PullRequestOutcomeOut",
    "ReadinessOut",
    "ReconcileResultOut",
    "Reply",
    "ResetActiveOut",
    "ResolveResultOut",
    "RevokeResponse",
    "SessionAdoptRequest",
    "SessionCreateRequest",
    "SessionDetailsOut",
    "SessionInfoOut",
    "SessionListSnapshotOut",
    "SettingUpdateRequest",
    "SettingUpdateResponse",
    "SidebarSnapshotOut",
    "StatusSnapshotOut",
    "TranscriptionOut",
    "UtcDateTime",
    "WorkdirCreateRequest",
    "WorkdirPeersResponse",
    "WorkdirProjectErrorOut",
    "WorkdirProjectsSwitchRequest",
    "WorkdirRenameRequest",
    "WorkdirSelectRequest",
    "WorkdirSummaryOut",
    "epoch_to_dt",
    "epoch_to_iso_utc",
]
