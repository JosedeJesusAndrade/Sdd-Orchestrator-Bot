"""Gateway-backed implementations of the Flet data-layer ports (R-FLET-02/10).

The Flet controllers were written against small structural ports
(``ConversationsPort``, ``SessionWriterPort``, ``WorkdirPort``,
``SessionStatePort``, ``ModelCatalogPort``, ``StatusPort``,
``WorkdirExplorerPort``). This module adapts a :class:`GatewayClient` to those
SAME ports by mapping the gateway DTOs (aliases of ``api.schemas``) back into the
core dataclasses the controllers already render. The controllers are untouched
(OCP): only the injected sources change, from the old in-process services to the
``/v1`` gateway.

These adapters carry no business logic; they translate shapes and turn typed
``GatewayError`` failures into the core's typed ``WorkdirFailure`` so the
explorer keeps rendering failures inline.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from flet_app.data.sidebar_snapshot import SidebarSnapshotCache
from gateway import dto
from gateway.client import GatewayClient
from gateway.errors import GatewayError, GatewayForbiddenError, GatewayNotFoundError
from services.agent_sessions import ConversationSummary, Message, MessagePart
from services.conversation import ConversationKey
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.model_catalog import ModelCatalogSnapshot, ModelGroup, ModelOption
from services.session_store import SessionInfo
from services.status_service import StatusSnapshot
from services.workdir_contract import DirectoryEntry, DirectoryListing
from services.workdir_failures import WorkdirFailure, WorkdirFailureKind

#: Cap for a single conversation listing (matches the API's ``limit`` ceiling).
_MAX_LIST = 200


# ── DTO -> core dataclass mapping ──────────────────────────────────────


def _epoch_ms(value: datetime) -> int:
    """Milliseconds since the Unix epoch — the unit the core/Flet UI uses.

    The DTO carries an aware ``datetime``; the core dataclasses and the drawer
    (``session_buckets``/``relative_time``) work in epoch MILLISECONDS, which is
    also what OpenCode stores natively. ``round`` keeps the ms precision the
    float round-trip would otherwise truncate by one.
    """
    return int(round(value.timestamp() * 1000))


def _summary(out: dto.ConversationSummaryOut) -> ConversationSummary:
    return ConversationSummary(
        real_id=out.real_id,
        title=out.title,
        created_at=_epoch_ms(out.created_at),
        updated_at=_epoch_ms(out.updated_at),
        message_count=out.message_count,
        directory=out.directory,
        agent=out.agent,
        is_active=out.is_active,
        adopted_name=out.adopted_name,
        name=out.name,
        pending=out.pending,
        busy=out.busy,
    )


def _session_info(out: dto.SessionInfoOut) -> SessionInfo:
    return SessionInfo(
        name=out.name,
        real_id=out.real_id,
        title=out.title,
        created=out.created,
        last_used=out.last_used,
        prompt_count=out.prompt_count,
        is_active=out.is_active,
        workdir=out.workdir,
    )


def _message(out: dto.MessageOut) -> Message:
    parts = tuple(MessagePart(type=part.type, text=part.text) for part in out.parts)
    return Message(
        id=out.id,
        role=out.role,
        text=out.text,
        timestamp=_epoch_ms(out.timestamp),
        parts=parts,
    )


def message_from_dto(out: dto.MessageOut) -> Message:
    """Public DTO->``Message`` mapping (used by the history loader in main)."""
    return _message(out)


def _status(out: dto.StatusSnapshotOut) -> StatusSnapshot:
    return StatusSnapshot(
        session_name=out.session_name,
        session_real_id=out.session_real_id,
        model=out.model,
        branch=out.branch,
        workdir=out.workdir,
        provider=out.provider,
        session_count=out.session_count,
        created=out.created,
        last_used=out.last_used,
        prompt_count=out.prompt_count,
        uptime_seconds=out.uptime_seconds,
        created_fallback=out.created_fallback,
        last_used_fallback=out.last_used_fallback,
    )


def _model_snapshot(out: dto.ModelCatalogSnapshotOut) -> ModelCatalogSnapshot:
    return ModelCatalogSnapshot(
        options=tuple(_model_option(option) for option in out.options),
        groups=tuple(_model_group(group) for group in out.groups),
        source=out.source,
        degraded=out.degraded,
        fetched_at=out.fetched_at,
    )


def _model_option(out: dto.ModelOptionOut) -> ModelOption:
    return ModelOption(
        id=out.id, provider=out.provider, label=out.label, is_default=out.is_default
    )


def _model_group(out: dto.ModelGroupOut) -> ModelGroup:
    return ModelGroup(
        provider=out.provider,
        label=out.label,
        options=tuple(_model_option(option) for option in out.options),
    )


def _entry(out: dto.DirectoryEntryOut) -> DirectoryEntry:
    return DirectoryEntry(
        name=out.name,
        path=Path(out.path),
        is_dir=out.is_dir,
        is_git=out.is_git,
        is_symlink=out.is_symlink,
    )


def _listing(out: dto.DirectoryListingOut) -> DirectoryListing:
    return DirectoryListing(
        path=Path(out.path),
        parent=Path(out.parent) if out.parent is not None else None,
        entries=tuple(_entry(entry) for entry in out.entries),
        ancestors=tuple(Path(ancestor) for ancestor in out.ancestors),
        is_git=out.is_git,
        is_writable=out.is_writable,
    )


def _workdir_failure(
    exc: GatewayError, path: Path | str, default: WorkdirFailureKind
) -> WorkdirFailure:
    """Map a gateway error onto the explorer's typed failure vocabulary."""
    if isinstance(exc, GatewayForbiddenError):
        kind = WorkdirFailureKind.OUTSIDE_ROOT
    elif isinstance(exc, GatewayNotFoundError):
        kind = WorkdirFailureKind.NOT_FOUND
    else:
        kind = default
    return WorkdirFailure(kind=kind, path=Path(path), detail=str(exc))


def _sidebar_session(name: dto.ConversationSummaryOut, handle: str) -> SessionInfo:
    """Project one sidebar row into the ``SessionInfo`` shape the overlay uses."""
    return SessionInfo(
        name=handle,
        real_id=name.real_id,
        title=name.title,
        created="",
        last_used=None,
        prompt_count=name.message_count,
        is_active=name.is_active,
        workdir=None,
    )


# ── Ports ──────────────────────────────────────────────────────────────


class GatewayConversationsSource:
    """``ConversationsPort`` + ``SessionWriterPort`` over the gateway.

    Conversations are derived from the SAME fused ``/v1/sidebar`` snapshot as
    the session state/workdir sources (no ``/v1/conversations`` call). Mutating
    calls invalidate the shared cache so the next read sees server truth.
    """

    def __init__(
        self, gateway: GatewayClient, *, cache: SidebarSnapshotCache | None = None
    ) -> None:
        self._gateway = gateway
        self._cache = cache if cache is not None else SidebarSnapshotCache(gateway)

    def invalidate_cache(self) -> None:
        """Drop the shared sidebar snapshot memo."""
        self._cache.invalidate()

    async def list_conversations(
        self, key: ConversationKey
    ) -> list[ConversationSummary]:
        snapshot = await self._cache.get()
        rows = list(snapshot.sessions)[:_MAX_LIST]
        return [_summary(row) for row in rows]

    async def open(self, key: ConversationKey, target: str, title: str) -> str:
        response = await self._gateway.open_conversation(target, title)
        self._cache.invalidate()
        return response.name

    async def new_chat(self, key: ConversationKey) -> SessionInfo:
        info = await self._gateway.new_conversation()
        self._cache.invalidate()
        return _session_info(info)

    async def rename(
        self, key: ConversationKey, real_id: str, title: str
    ) -> SessionInfo | None:
        renamed = await self._gateway.rename_conversation(real_id, title)
        self._cache.invalidate()
        return None if renamed is None else _session_info(renamed)


class GatewaySessionStateSource:
    """``SessionStatePort`` derived from the fused ``/v1/sidebar`` snapshot."""

    def __init__(
        self, gateway: GatewayClient, *, cache: SidebarSnapshotCache | None = None
    ) -> None:
        self._gateway = gateway
        self._cache = cache if cache is not None else SidebarSnapshotCache(gateway)

    def invalidate_cache(self) -> None:
        """Drop the shared sidebar snapshot memo."""
        self._cache.invalidate()

    async def get_model(self, key: ConversationKey) -> str:
        return (await self._cache.get()).model

    async def list_sessions(self, key: ConversationKey) -> list[SessionInfo]:
        snapshot = await self._cache.get()
        sessions: list[SessionInfo] = []
        for row in snapshot.sessions:
            handle = row.name or row.adopted_name
            if handle is None:
                continue
            sessions.append(_sidebar_session(row, handle))
        return sessions

    async def get_active_session(self, key: ConversationKey) -> SessionInfo | None:
        snapshot = await self._cache.get()
        for row in snapshot.sessions:
            handle = row.name or row.adopted_name
            active = row.is_active or (
                handle is not None and handle == snapshot.active_name
            )
            if active and handle is not None:
                return _sidebar_session(row, handle)
        return None


class GatewayWorkdirSummarySource:
    """``WorkdirPort`` over ``/v1/sidebar`` (the effective workdir)."""

    def __init__(
        self, gateway: GatewayClient, *, cache: SidebarSnapshotCache | None = None
    ) -> None:
        self._gateway = gateway
        self._cache = cache if cache is not None else SidebarSnapshotCache(gateway)

    def invalidate_cache(self) -> None:
        """Drop the shared sidebar snapshot memo."""
        self._cache.invalidate()

    async def resolve(self, key: ConversationKey) -> WorkdirResolution:
        snapshot = await self._cache.get()
        return WorkdirResolution(
            path=Path(snapshot.workdir), source=WorkdirSource.SETTING, mismatch=False
        )


class GatewayStatusSource:
    """``StatusPort`` over ``GET /v1/status``."""

    def __init__(self, gateway: GatewayClient) -> None:
        self._gateway = gateway

    async def snapshot(self, key: ConversationKey) -> StatusSnapshot:
        return _status(await self._gateway.status())


class GatewayModelSource:
    """``ModelCatalogPort`` + ``ModelPreferencePort`` over the gateway."""

    def __init__(self, gateway: GatewayClient) -> None:
        self._gateway = gateway

    async def list(self, key: ConversationKey) -> ModelCatalogSnapshot:
        return _model_snapshot(await self._gateway.models())

    async def set_model(self, key: ConversationKey, model: str) -> None:
        await self._gateway.select_model(model)


class GatewayWorkdirSource:
    """``WorkdirExplorerPort`` over the ``/v1/workdir`` explorer endpoints."""

    def __init__(self, gateway: GatewayClient) -> None:
        self._gateway = gateway
        self._roots: tuple[Path, ...] | None = None

    async def prime(self) -> None:
        """Cache the allowed roots from ``GET /v1/workdir`` (sync ``roots``)."""
        summary = await self._gateway.workdir()
        self._roots = tuple(Path(root) for root in summary.roots)

    def roots(self) -> tuple[Path, ...]:
        """The explorer roots (home by default until ``prime`` completes)."""
        return self._roots if self._roots is not None else (Path.home(),)

    async def list_dir(self, path: Path | str) -> DirectoryListing | WorkdirFailure:
        try:
            listing = await self._gateway.list_dir(str(path))
        except GatewayError as exc:
            return _workdir_failure(exc, path, WorkdirFailureKind.NOT_FOUND)
        return _listing(listing)

    async def create_child(
        self, parent: Path | str, name: str, *, init_git: bool = False
    ) -> DirectoryEntry | WorkdirFailure:
        # The /v1 create endpoint has no git-init flag; init_git is ignored.
        del init_git
        try:
            entry = await self._gateway.create_workdir(str(parent), name)
        except GatewayError as exc:
            return _workdir_failure(exc, parent, WorkdirFailureKind.INVALID_NAME)
        return _entry(entry)

    async def rename(
        self, path: Path | str, new_name: str
    ) -> DirectoryEntry | WorkdirFailure:
        try:
            entry = await self._gateway.rename_workdir(str(path), new_name)
        except GatewayError as exc:
            return _workdir_failure(exc, path, WorkdirFailureKind.CONFLICT)
        return _entry(entry)

    async def delete(self, path: Path | str) -> DirectoryEntry | WorkdirFailure:
        try:
            entry = await self._gateway.delete_workdir(str(path))
        except GatewayError as exc:
            return _workdir_failure(exc, path, WorkdirFailureKind.DIRECTORY_NOT_EMPTY)
        return _entry(entry)

    async def select(
        self, key: ConversationKey, path: Path | str
    ) -> DirectoryEntry | WorkdirFailure:
        try:
            entry = await self._gateway.select_workdir(str(path))
        except GatewayError as exc:
            return _workdir_failure(exc, path, WorkdirFailureKind.NOT_FOUND)
        return _entry(entry)

    async def recent(self, key: ConversationKey) -> tuple[Path, ...]:
        summary = await self._gateway.workdir()
        if self._roots is None:
            self._roots = tuple(Path(root) for root in summary.roots)
        return tuple(Path(item) for item in summary.recent)


__all__ = [
    "GatewayConversationsSource",
    "GatewayModelSource",
    "GatewaySessionStateSource",
    "GatewayStatusSource",
    "GatewayWorkdirSource",
    "GatewayWorkdirSummarySource",
    "message_from_dto",
]
