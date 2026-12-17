"""``InProcessGateway`` — an internal ``GatewayClient`` over the shared core.

Retained for tests, internal tooling and rollback only (R-TG-COMPAT-02): the
production Telegram bot uses ``HttpGateway`` over ``/v1`` and never constructs
this adapter. It fixes the conversation identity at construction (for example
``telegram:{chat_id}`` or ``api:{client_id}``) and maps every core result through
the SAME ``from_core`` constructors and :func:`gateway.errors.from_core_exception`
the ``/v1`` routers use, so both adapters return identical DTOs and identical
``code``/``reason`` errors (R-GW-03 / R-PARITY-01, LSP).

It also implements the Telegram-only :class:`gateway.extras.TelegramExtras`
(voice, ``/pr``, ``/update``, ``/new`` reset, health probe, ``/wdir``); those are
NOT part of the ``/v1`` contract. This is the ONLY gateway module allowed to
import ``services.*`` (the adapter allowlist, R-PARITY-02). ``api.sse`` is only
imported for typing.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core_config import DEFAULT_SESSION_NAME
from gateway import dto
from gateway.client import Event, Reply, TurnView
from gateway.errors import GatewayUnsupportedError, from_core_exception
from services.conversation import ConversationKey
from services.health_service import ConnectivityProbe
from services.permissions import PermissionDecision
from services.pull_request_service import NothingToCommitError, PullRequestError
from services.workdir_failures import WorkdirFailure

if TYPE_CHECKING:
    from api.sse import EventBroker, EventEnvelope
    from services.composition import CoreStack


def _envelope_to_event(envelope: EventEnvelope) -> Event:
    """Adapt an ``api.sse`` envelope to the gateway-owned ``Event`` DTO."""
    return Event(
        v=envelope.v,
        type=envelope.type,
        event_id=envelope.event_id,
        conversation=envelope.conversation,
        turn_id=envelope.turn_id,
        session_id=envelope.session_id,
        ts=envelope.ts,
        payload=dict(envelope.payload),
        session_name=envelope.session_name,
    )


def _matches_session(envelope: EventEnvelope, session: str | None) -> bool:
    """Whether ``envelope`` belongs to the requested session (handle or id)."""
    if session is None:
        return True
    return envelope.session_name == session or envelope.session_id == session


def _as_raw(value: Any) -> str:
    """Render a settings value as the string ``SettingsService.set`` expects."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        raise from_core_exception(
            ValueError("boolean setting values are invalid")
        )
    if isinstance(value, (int, float)):
        return str(value)
    raise from_core_exception(ValueError("setting value must be a scalar"))


class InProcessGateway:
    """A ``GatewayClient`` + ``TelegramExtras`` backed by the live core graph."""

    def __init__(
        self,
        core: CoreStack,
        cid: ConversationKey,
        *,
        broker: EventBroker | None = None,
        connectivity_probe: ConnectivityProbe | None = None,
        update_trigger: Callable[[], None] | None = None,
    ) -> None:
        self._core = core
        self._cid = cid
        self._broker = broker
        self._connectivity_probe = connectivity_probe
        self._update_trigger = update_trigger
        # ``client_msg_id`` idempotency mirroring the API's bounded store: a
        # retried submit with the same id returns the SAME accepted turn instead
        # of starting a second one (R-FLET-06 / S5). Bounded FIFO per adapter.
        self._submissions: OrderedDict[str, dto.PromptSubmitResponse] = OrderedDict()
        self._max_idempotency = 1024

    # -- helpers -----------------------------------------------------------

    async def _resolve_session(self, session: str | None) -> str:
        """The explicit handle, else the active session, else ``default``."""
        if session:
            return session
        store = getattr(self._core, "session_store", None)
        if store is not None:
            try:
                active = await store.get_active_session(self._cid)
            except Exception:
                active = None
            if active is not None:
                return str(active.name)
        return DEFAULT_SESSION_NAME

    async def _workdir_target(self, path: str | None) -> str:
        """Resolve an explorer target, defaulting to the effective workdir."""
        if path is not None and path.strip():
            return path.strip()
        resolved = await self._core.effective_workdir.resolve(self._cid)
        return str(resolved.path)

    # -- SidebarCapability -------------------------------------------------

    async def sidebar(self) -> dto.SidebarSnapshotOut:
        try:
            snapshot = await self._core.conversations_service.sidebar(self._cid)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SidebarSnapshotOut.from_core(snapshot)

    # -- ConversationsCapability -------------------------------------------

    async def conversations(
        self, limit: int = 50
    ) -> list[dto.ConversationSummaryOut]:
        try:
            summaries = await self._core.conversations_service.list_conversations(
                self._cid
            )
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return [
            dto.ConversationSummaryOut.from_core(item) for item in summaries[:limit]
        ]

    async def messages(
        self, handle: str, limit: int = 50, before: int | None = None
    ) -> list[dto.MessageOut]:
        try:
            messages = await self._core.conversations_service.messages(
                self._cid, handle, limit=limit, before=before
            )
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return [dto.MessageOut.from_core(message) for message in messages]

    async def new_conversation(self) -> dto.SessionInfoOut:
        try:
            session = await self._core.session_service.new_chat(self._cid)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SessionInfoOut.from_core(session)

    async def open_conversation(
        self, handle: str, title: str | None = None
    ) -> dto.OpenConversationResponse:
        try:
            name = await self._core.conversations_service.open(
                self._cid, handle, title if title is not None else handle
            )
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.OpenConversationResponse(name=name)

    async def rename_conversation(
        self, real_id: str, title: str
    ) -> dto.SessionInfoOut | None:
        try:
            session = await self._core.session_service.rename(
                self._cid, real_id, title
            )
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SessionInfoOut.from_core(session) if session is not None else None

    # -- SessionsCapability ------------------------------------------------

    async def list_sessions(self) -> dto.SessionListSnapshotOut:
        try:
            snapshot = await self._core.session_service.list_with_discovered(self._cid)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SessionListSnapshotOut.from_core(snapshot)

    async def discover_sessions(self) -> list[dto.DiscoveredSessionOut]:
        try:
            discovered = await self._core.session_service.discover(self._cid)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return [dto.DiscoveredSessionOut.from_core(item) for item in discovered]

    async def create_session(self, name: str) -> dto.SessionInfoOut:
        try:
            session = await self._core.session_service.create(self._cid, name)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SessionInfoOut.from_core(session)

    async def switch_session(self, name: str) -> dto.SessionInfoOut:
        try:
            session = await self._core.session_service.switch(self._cid, name)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SessionInfoOut.from_core(session)

    async def delete_session(self, name: str) -> dto.DeleteSessionResponse:
        try:
            outcome = await self._core.session_service.delete(self._cid, name)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.DeleteSessionResponse(
            deleted_name=outcome.deleted_name,
            opencode_kept=outcome.opencode_kept,
            opencode_id=outcome.opencode_id,
        )

    async def session_details(self, name: str | None = None) -> dto.SessionDetailsOut:
        try:
            details = await self._core.session_service.get_info(self._cid, name)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SessionDetailsOut.from_core(details)

    async def adopt_session(self, real_id: str, name: str) -> dto.AdoptSessionResponse:
        try:
            await self._core.session_service.adopt(self._cid, real_id, name)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.AdoptSessionResponse(adopted=True, name=name, real_id=real_id)

    # -- PromptsCapability -------------------------------------------------

    async def submit(
        self,
        text: str,
        session: str | None = None,
        client_msg_id: str | None = None,
        *,
        view: TurnView | None = None,
    ) -> dto.PromptSubmitResponse:
        # ``client_msg_id`` is the retry-dedupe key (same semantics as HTTP):
        # return the cached turn if this id was already accepted.
        if client_msg_id is not None:
            cached = self._submissions.get(client_msg_id)
            if cached is not None:
                return cached.model_copy()
        service = self._core.prompt_service
        # ``TurnView`` and the core ``ChatView`` are structural twins; the cast is
        # type-only (a Protocol instance cannot be proven assignable to the
        # concrete core type by mypy). At runtime the TelegramChatView satisfies
        # ChatView field-for-field.
        view_arg: Any = view
        empty_view: Any = None
        try:
            if session is None:
                if view_arg is None:
                    result = await service.submit_active(
                        self._cid, text, empty_view, background=True
                    )
                else:
                    result = await service.submit_active(self._cid, text, view_arg)
            else:
                if view_arg is None:
                    result = await service.submit(
                        self._cid, session, text, empty_view, background=True
                    )
                else:
                    result = await service.submit(self._cid, session, text, view_arg)
        except Exception as exc:
            raise from_core_exception(exc) from exc

        if not result.accepted or result.busy:
            raise from_core_exception(result)

        name = session
        if name is None:
            try:
                name = await self._resolve_session(None)
            except Exception:
                name = None
        response = dto.PromptSubmitResponse(
            turn_id=result.turn_id or "",
            status="running",
            session=name,
            session_id=result.session_id,
        )
        if client_msg_id is not None:
            self._submissions[client_msg_id] = response
            self._submissions.move_to_end(client_msg_id)
            while len(self._submissions) > self._max_idempotency:
                self._submissions.popitem(last=False)
        return response

    async def cancel(self, session: str | None = None) -> dto.PromptCancelResponse:
        name = await self._resolve_session(session)
        service = self._core.prompt_service
        try:
            is_running = getattr(service, "is_running", None)
            if callable(is_running) and not is_running(self._cid, name):
                return dto.PromptCancelResponse(cancelled=False)
            cancelled = bool(service.cancel(self._cid, name))
            abort = getattr(service, "abort_session", None)
            if callable(abort):
                cancelled = bool(cancelled or await abort(self._cid, name))
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.PromptCancelResponse(cancelled=cancelled)

    async def state(self, session: str | None = None) -> dto.PromptStateResponse:
        name = await self._resolve_session(session)
        try:
            result = await self._core.prompt_service.reconcile(self._cid, name)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.PromptStateResponse(
            busy=result.busy,
            session_id=result.session_id,
            server_status=result.server_status,
            session=name,
        )

    async def reconcile(self, session: str | None = None) -> dto.ReconcileResultOut:
        name = await self._resolve_session(session)
        try:
            result = await self._core.prompt_service.reconcile(self._cid, name)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.ReconcileResultOut.from_core(result)

    # -- EventsCapability --------------------------------------------------

    def events(
        self, session: str | None = None, last_event_id: int | None = None
    ) -> AsyncIterator[Event]:
        return self._event_stream(session, last_event_id)

    async def _event_stream(
        self, session: str | None, last_event_id: int | None
    ) -> AsyncIterator[Event]:
        if self._broker is None:
            raise GatewayUnsupportedError(
                "events", code="unsupported", kind="capability"
            )
        sink, subscription, replay = self._broker.subscribe(
            str(self._cid), last_event_id=last_event_id
        )
        try:
            if replay.resync_reason is not None:
                resync = sink.emit_transient(
                    "resync",
                    {"reason": replay.resync_reason, "last_event_id": last_event_id},
                )
                yield _envelope_to_event(resync)
            else:
                for envelope in replay.events:
                    if _matches_session(envelope, session):
                        yield _envelope_to_event(envelope)

            seen = sink.progress_seen()
            while not subscription.closed:
                emitted = False
                for _turn_id, progress in sink.take_progress(seen):
                    if _matches_session(progress, session):
                        yield _envelope_to_event(progress)
                        emitted = True
                if subscription.needs_resync:
                    subscription.needs_resync = False
                    reason = subscription.resync_reason or "backpressure"
                    subscription.resync_reason = None
                    resync = sink.emit_transient(
                        "resync",
                        {
                            "reason": reason,
                            "last_event_id": subscription.last_delivered_id or 0,
                        },
                    )
                    yield _envelope_to_event(resync)
                    emitted = True
                while True:
                    try:
                        envelope = subscription.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if not _matches_session(envelope, session):
                        continue
                    if envelope.event_id:
                        current = subscription.last_delivered_id or 0
                        subscription.last_delivered_id = max(
                            current, envelope.event_id
                        )
                    yield _envelope_to_event(envelope)
                    emitted = True
                if not emitted:
                    await asyncio.sleep(0.05)
        finally:
            self._broker.unsubscribe(str(self._cid), subscription)

    # -- PermissionsCapability ---------------------------------------------

    async def list_permissions(self) -> list[dto.PermissionRequestOut]:
        router = self._core.permission_router
        if router is None:
            return []
        return [
            dto.PermissionRequestOut.from_core(request)
            for request in router.pending_requests()
        ]

    async def reply_permission(
        self, request_id: str, reply: Reply
    ) -> dto.PermissionReplyResponse:
        router = self._core.permission_router
        if router is None:
            return dto.PermissionReplyResponse(accepted=False)
        accepted = await router.resolve_from_ui(
            request_id, PermissionDecision(reply=reply)
        )
        return dto.PermissionReplyResponse(accepted=bool(accepted))

    # -- ModelsCapability --------------------------------------------------

    async def models(self) -> dto.ModelCatalogSnapshotOut:
        try:
            snapshot = await self._core.model_catalog.list(self._cid)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.ModelCatalogSnapshotOut.from_core(snapshot)

    async def select_model(self, model: str) -> dto.ModelCurrentResponse:
        try:
            stored = await self._core.settings_service.set(self._cid, "model", model)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.ModelCurrentResponse(model=str(stored))

    # -- SettingsCapability ------------------------------------------------

    async def get_settings(self) -> dto.ChatSettingsOut:
        try:
            settings = await self._core.settings_service.get(self._cid)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.ChatSettingsOut.from_core(settings)

    async def set_setting(self, key: str, value: Any) -> dto.SettingUpdateResponse:
        raw = _as_raw(value)
        try:
            stored = await self._core.settings_service.set(self._cid, key, raw)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.SettingUpdateResponse(key=key, value=stored)

    # -- WorkdirCapability -------------------------------------------------

    async def workdir(self) -> dto.WorkdirSummaryOut:
        try:
            resolved = await self._core.effective_workdir.resolve(self._cid)
            current = await self._core.workdir_service.current(self._cid)
            recent = await self._core.workdir_service.recent(self._cid)
            roots = self._core.workdir_service.roots()
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.WorkdirSummaryOut(
            current=str(current),
            roots=[str(root) for root in roots],
            recent=[str(item) for item in recent],
            workdir=str(resolved.path),
        )

    async def list_dir(self, path: str | None = None) -> dto.DirectoryListingOut:
        target = await self._workdir_target(path)
        result = await self._core.workdir_service.list_dir(target)
        if isinstance(result, WorkdirFailure):
            raise from_core_exception(result)
        return dto.DirectoryListingOut.from_core(result)

    async def ancestors(self, path: str | None = None) -> list[str]:
        target = await self._workdir_target(path)
        result = await self._core.workdir_service.ancestors(target)
        if isinstance(result, WorkdirFailure):
            raise from_core_exception(result)
        return [str(ancestor) for ancestor in result]

    async def select_workdir(self, path: str) -> dto.DirectoryEntryOut:
        return await self._entry(self._core.workdir_service.select(self._cid, path))

    async def create_workdir(self, parent: str, name: str) -> dto.DirectoryEntryOut:
        return await self._entry(self._core.workdir_service.create_child(parent, name))

    async def rename_workdir(self, path: str, name: str) -> dto.DirectoryEntryOut:
        return await self._entry(self._core.workdir_service.rename(path, name))

    async def delete_workdir(self, path: str) -> dto.DirectoryEntryOut:
        return await self._entry(self._core.workdir_service.delete(path))

    async def _entry(self, awaitable: Any) -> dto.DirectoryEntryOut:
        result = await awaitable
        if isinstance(result, WorkdirFailure):
            raise from_core_exception(result)
        return dto.DirectoryEntryOut.from_core(result)

    async def workdir_peers(self, session: str) -> dto.WorkdirPeersResponse:
        try:
            peers = await self._core.conversations_service.workdir_peers(
                self._cid, session
            )
        except Exception as exc:
            raise from_core_exception(exc) from exc
        return dto.WorkdirPeersResponse(peers=peers)

    # -- StatusCapability --------------------------------------------------

    async def status(self) -> dto.StatusSnapshotOut:
        try:
            snapshot = await self._core.status_service.snapshot(self._cid)
        except Exception as exc:
            raise from_core_exception(exc) from exc
        out = dto.StatusSnapshotOut.from_core(snapshot)
        out.backend = str(getattr(self._core, "backend", out.backend))
        out.parallel = bool(getattr(self._core, "parallel_enabled", out.parallel))
        out.max_concurrent_turns = int(
            getattr(self._core, "max_concurrent_turns", out.max_concurrent_turns)
        )
        return out

    # -- IdentityCapability (Telegram keeps its own key; no pairing) --------

    async def pair(self, code: str) -> dto.PairingExchangeResponse:
        del code
        raise GatewayUnsupportedError("pair", code="unsupported", kind="capability")

    async def migrate_identity(self, source: str = "flet:local") -> None:
        del source
        raise GatewayUnsupportedError(
            "migrate_identity", code="unsupported", kind="capability"
        )

    async def revoke(self, client_id: str) -> dto.RevokeResponse:
        del client_id
        raise GatewayUnsupportedError("revoke", code="unsupported", kind="capability")

    # -- TelegramExtras ----------------------------------------------------

    async def transcribe(
        self, audio: bytes, filename: str = "audio.ogg"
    ) -> str | None:
        suffix = Path(filename).suffix
        if not suffix or len(suffix) > 10 or not suffix[1:].isalnum():
            suffix = ".ogg"
        fd, temp_path = tempfile.mkstemp(prefix="inproc_audio_", suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(audio)
            return await self._core.transcription_service.transcribe(
                temp_path, key=self._cid
            )
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temp_path)

    async def new_branch_name(self, title: str) -> str:
        return str(self._core.pull_request_service.new_branch_name(title))

    async def create_pull_request(
        self, title: str, branch_name: str | None = None
    ) -> dto.PullRequestOutcomeOut:
        service = self._core.pull_request_service
        try:
            result = await service.create(self._cid, title, branch_name=branch_name)
        except NothingToCommitError:
            return dto.PullRequestOutcomeOut(
                nothing_to_commit=True, title=title, branch_name=branch_name
            )
        except PullRequestError as exc:
            return dto.PullRequestOutcomeOut(
                title=title,
                branch_name=branch_name,
                error_stage=exc.stage,
                error_detail=exc.stderr,
            )
        return dto.PullRequestOutcomeOut(
            created=True,
            title=result.title,
            url=result.url,
            output=result.output,
            branch_name=result.branch,
        )

    async def trigger_update(self) -> None:
        if self._update_trigger is None:
            raise GatewayUnsupportedError(
                "trigger_update", code="unsupported", kind="capability"
            )
        self._update_trigger()

    async def reset_active_session(self) -> str:
        store = self._core.session_store
        await store.reset_session(self._cid)
        active = await store.get_active_session(self._cid)
        return active.name if active is not None else DEFAULT_SESSION_NAME

    async def health_probe(self) -> dto.HealthSnapshotOut:
        snapshot = await self._core.health_service.snapshot(
            self._cid, connectivity_probe=self._connectivity_probe
        )
        return dto.HealthSnapshotOut.from_core(snapshot)

    async def wdir_list(self) -> dto.ProjectsSnapshotOut:
        snapshot = await self._core.workdir_service.list(self._cid)
        return dto.ProjectsSnapshotOut.from_core(snapshot)

    async def wdir_switch(self, query: str) -> dto.ResolveResultOut:
        result = await self._core.workdir_service.switch(self._cid, query)
        return dto.ResolveResultOut.from_core(result)


__all__ = ["InProcessGateway"]
