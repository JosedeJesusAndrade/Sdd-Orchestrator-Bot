"""Flet GUI entry point — a pure ``/v1`` client (R-FLET-01..10).

Run (desktop):  .venv\\Scripts\\python.exe -m flet run flet_app/main.py
Android (QR):   .venv\\Scripts\\python.exe -m flet run --android flet_app/main.py

The app is now a THIN client of the API: it neither builds the core graph nor
opens a second ``SessionStore``. On startup it pairs once (bearer token persisted
in ``data/flet_client.json``), asks the server to migrate the legacy
``flet:local`` history to its ``api:{client_id}`` key, and then reads/writes
everything through :class:`gateway.http.HttpGateway`:

* REST for sidebar / conversations / messages / models / settings / workdir / status;
* an SSE pump (:class:`flet_app.data.event_pump.FletEventPump`) for turns and
  permissions, which RECONNECTS with backoff and NEVER aborts a running turn
  (O9 / R-FLET-05);
* permissions answered over ``/v1/permissions`` instead of a core presenter.

Everything is async on Flet's single event loop — never ``page.run_thread``.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

import httpx

# ``flet run`` may execute this file with flet_app/ as sys.path[0]; make the
# repository root importable so ``gateway``/``services`` resolve.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import flet as ft  # noqa: E402

from core_config import (  # noqa: E402
    API_BASE_URL,
    DEFAULT_MODEL,
    OPENCODE_BACKEND,
    setup_logger,
)

# Entry point: attach console + file handlers before anything logs. Importing
# config/library modules has no logging side effects by design.
setup_logger()

from flet_app.components.drawer import build_drawer  # noqa: E402
from flet_app.components.model_picker import model_picker  # noqa: E402
from flet_app.core.design_system import DS  # noqa: E402
from flet_app.core.navigation import ScreenHost  # noqa: E402
from flet_app.data.event_pump import CursorWriteCoalescer, FletEventPump  # noqa: E402
from flet_app.data.explorer import ExplorerController  # noqa: E402
from flet_app.data.gateway_sources import (  # noqa: E402
    GatewayConversationsSource,
    GatewayModelSource,
    GatewaySessionStateSource,
    GatewayStatusSource,
    GatewayWorkdirSource,
    GatewayWorkdirSummarySource,
    message_from_dto,
)
from flet_app.data.model_selector import ModelSelectorController  # noqa: E402
from flet_app.data.session_switch import SessionSwitcher, SwitchResult  # noqa: E402
from flet_app.data.sidebar import SidebarController, last_session_name  # noqa: E402
from flet_app.data.status_strip import StatusStripController  # noqa: E402
from flet_app.edit_mode import EditMode, rename_failure_notice  # noqa: E402
from flet_app.flet_chat_view import FletProgressHandle, render_history  # noqa: E402
from flet_app.flet_permission_presenter import (  # noqa: E402
    FletPermissionPresenter,
    decision_from_event,
    request_from_event,
)
from flet_app.keys import flet_key  # noqa: E402
from flet_app.resilience import WorkdirPeerNoticeState, reason_notice  # noqa: E402
from flet_app.screens.chat_screen import build_chat_screen  # noqa: E402
from flet_app.screens.explorer_screen import build_explorer_screen  # noqa: E402
from flet_app.session_views import (  # noqa: E402
    ActiveTurns,
    SessionViewRegistry,
    composer_running,
)
from flet_app.ui_strings import TOAST_COMING_SOON  # noqa: E402
from gateway.auth import (  # noqa: E402
    ClientCredentials,
    LocalClientStateStore,
    LocalTokenStore,
    credentials_provider,
    resolve_client_state_path,
    resolve_token_path,
)
from gateway.client import Event, GatewayClient  # noqa: E402
from gateway.errors import GatewayConflictError, GatewayError  # noqa: E402
from gateway.http import HttpGateway  # noqa: E402
from gateway.pairing import PairingClient  # noqa: E402
from services.agent_sessions import Message  # noqa: E402
from services.conversation import ConversationKey  # noqa: E402
from services.permissions import PermissionDecision, PermissionRequest  # noqa: E402
from services.workdir_service import (  # noqa: E402
    DirectoryEntry,
    DirectoryListing,
    WorkdirFailure,
)

#: Controller bookkeeping key. The REAL conversation identity is fixed by the
#: bearer token (``api:{client_id}``) inside the gateway; the Flet controllers
#: accept a key for symmetry with the old in-process wiring but the HTTP adapter
#: ignores it. ``flet:local`` is also the legacy bucket identity migration reads.
CONVERSATION_ID = flet_key()

#: Reconnect / request policy for the shared HTTP client. ``read=None`` keeps a
#: long-lived SSE stream alive between heartbeats; REST has its own per-call
#: timeouts at the server.
HTTP_TIMEOUT = httpx.Timeout(30.0, read=None)

#: Coalescing window for the persisted client resume cursor (one trailing write).
CLIENT_CURSOR_FLUSH_SECONDS = 0.5

#: Shown when neither pairing nor the API is reachable at startup.
API_UNAVAILABLE_MESSAGE = (
    "⚠️ No se pudo conectar con la API. Revisa que el bot/API esté corriendo "
    "(API_ENABLED=1) y vuelve a abrir la aplicación."
)

logger = logging.getLogger(__name__)


# ── Client bootstrap: pairing + identity migration ─────────────────────


@dataclass
class ClientSession:
    """The assembled ``/v1`` client plus the transport it borrows."""

    gateway: HttpGateway
    http: httpx.AsyncClient
    credentials: ClientCredentials


async def prepare_client(
    *,
    base_url: str = API_BASE_URL,
    store: LocalTokenStore | None = None,
    http: httpx.AsyncClient | None = None,
    source: str = "flet:local",
) -> ClientSession:
    """Pair once, persist the token, build the gateway and migrate history.

    Extracted from :func:`main` so the startup contract is unit-testable without
    a live Flet session. ``http`` is injectable for tests (an ASGI/Mock
    transport); otherwise a real ``httpx.AsyncClient`` is created and returned so
    the caller can close it when the app exits.
    """
    token_store = (
        store
        if store is not None
        else LocalTokenStore(resolve_token_path())
    )
    client = http if http is not None else httpx.AsyncClient(base_url=base_url, timeout=HTTP_TIMEOUT)

    credentials = token_store.load()
    if credentials is None:
        pairing = PairingClient(client, store=token_store)
        issued = await pairing.request_code()
        credentials = await pairing.pair(issued.code)

    gateway = HttpGateway(client, credentials_provider(credentials))
    # Idempotent on the server: a no-op once the target bucket is non-empty.
    await gateway.migrate_identity(source)
    return ClientSession(gateway=gateway, http=client, credentials=credentials)


def client_msg_id_for_send(
    state_store: LocalClientStateStore,
    *,
    text: str,
    session: str,
) -> str:
    """Return a stable idempotency key for one logical send (R-APK-02).

    A retry of the same text/session after a transport failure reuses the
    pending ``client_msg_id`` so the server returns the same turn instead of
    creating a duplicate. Editing the text starts a new logical send.
    """
    state = state_store.load()
    if (
        state.pending_client_msg_id
        and state.pending_text == text
        and state.pending_session in (None, session)
    ):
        return state.pending_client_msg_id
    client_msg_id = uuid.uuid4().hex
    state_store.save_pending_send(client_msg_id, text, session)
    return client_msg_id


# ── Pure UI orchestration (kept module-level and headless-testable) ─────


class MountTarget(Protocol):
    """The chat-screen operations a session mount drives."""

    def set_conversation(self, column: ft.Column) -> None: ...

    def reveal_conversation(self) -> None: ...

    def reset(self) -> None: ...


class LocalRunningPort(Protocol):
    """The subset of the turn tracker the mount reads (F-P4)."""

    def is_local_running(
        self, conversation_id: ConversationKey, session_name: str
    ) -> bool: ...


class SwitcherPort(Protocol):
    """The subset of ``SessionSwitcher`` the select flow drives."""

    async def switch(self, name: str) -> SwitchResult | None: ...


def mount_session_column(
    name: str,
    messages: Iterable[Message],
    *,
    registry: SessionViewRegistry,
    chat: MountTarget,
    prompt_service: LocalRunningPort,
    conversation_id: ConversationKey,
    after_mount: Callable[[], None],
) -> None:
    """Mount ``name``'s column, preserving an in-flight session's progress (F-P4).

    When the target is still running locally, its detached column already holds
    the user bubble and the progress placeholder. Rendering a history — empty OR
    non-empty — would wipe them, so the live column is only revealed. Only a
    NON-running session with a non-empty history is rendered; an idle session
    with no history is reset.
    """
    column = registry.column_for(name)
    chat.set_conversation(column)
    history = tuple(messages)
    if prompt_service.is_local_running(conversation_id, name):
        chat.reveal_conversation()
    elif history:
        render_history(column, history)
        chat.reveal_conversation()
    else:
        chat.reset()
    after_mount()


async def select_session_and_mount(
    name: str,
    *,
    switcher: SwitcherPort,
    mount: Callable[[str, Iterable[Message]], None],
    refresh_after_select: Callable[[], Awaitable[None]],
    on_dismiss: Callable[[], None],
) -> None:
    """Activate ``name`` and mount its column, handling history failures (F-P4)."""
    try:
        result = await switcher.switch(name)
    except Exception:
        logger.exception(
            "No se pudo cargar el historial de la sesión",
            extra={"event": "flet_history_failed"},
        )
        mount(name, ())
        await refresh_after_select()
        on_dismiss()
        return
    if result is not None:
        # ``sidebar.select`` may normalize a ``ses_`` target into its adopted
        # handle; mount the canonical name.
        mount(result.snapshot.active_name or name, result.messages)
        await refresh_after_select()
    on_dismiss()


class ExplorerView(Protocol):
    """The pure explorer view the presenter feeds (data in, callbacks out)."""

    @property
    def path(self) -> Path | None: ...

    def render(self, listing: DirectoryListing, recent: tuple[Path, ...] = ()) -> None: ...

    def set_error(self, failure: WorkdirFailure) -> None: ...

    def set_loading(self, loading: bool = True) -> None: ...


class ExplorerPresenter:
    """Drive the workdir controller and feed the pure explorer view (P5).

    Extracted from :func:`main` so the async orchestration (list/select/CRUD plus
    the post-mutation refresh) is unit-testable without a live Flet session.
    """

    def __init__(
        self,
        controller: ExplorerController,
        view: ExplorerView,
        *,
        on_selected: Callable[[], Awaitable[None]],
    ) -> None:
        self._controller = controller
        self._view = view
        self._on_selected = on_selected
        self._last_attempt: Path | None = None

    async def open(self) -> None:
        """List the first root, if any (the initial browse)."""
        roots = self._controller.roots()
        if roots:
            await self.load(roots[0])

    async def load(self, path: Path | str) -> None:
        """Browse ``path`` and render the listing or its typed failure."""
        target = Path(path)
        self._last_attempt = target
        try:
            # Disable the actions *inside* the guard: if the initial flush
            # raises (Flet re-mount patch), the ``finally`` still re-enables.
            self._view.set_loading(True)
            result = await self._controller.list_dir(target)
            if isinstance(result, WorkdirFailure):
                self._view.set_error(result)
                return
            await self._show(result)
        finally:
            # Every terminal path (success, failure and exception) must clear the
            # in-flight state so the CTA/actions never stay stuck disabled.
            self._view.set_loading(False)

    async def select(self, path: Path | str) -> None:
        """Persist ``path`` as the workdir, refresh then return to the chat."""
        try:
            # See ``load``: the disable must not precede the guarded block.
            self._view.set_loading(True)
            result = await self._controller.select(path)
            if isinstance(result, WorkdirFailure):
                self._view.set_error(result)
                return
            await self._show_refreshed()
            await self._on_selected()
        finally:
            self._view.set_loading(False)

    async def create(self, name: str, init_git: bool) -> None:
        """Create a child under the directory the view is browsing."""
        parent = self._view.path
        if parent is None:
            return
        result = await self._controller.create_child(parent, name, init_git=init_git)
        await self._after_mutation(result)

    async def rename(self, path: Path, new_name: str) -> None:
        """Rename the directory at ``path`` then refresh its parent."""
        result = await self._controller.rename(path, new_name)
        await self._after_mutation(result)

    async def delete(self, path: Path) -> None:
        """Delete the directory at ``path`` then refresh its parent."""
        result = await self._controller.delete(path)
        await self._after_mutation(result)

    async def retry(self) -> None:
        """Re-attempt the last browse target (only after a failure)."""
        if self._last_attempt is not None:
            await self.load(self._last_attempt)

    async def _after_mutation(self, result: DirectoryEntry | WorkdirFailure) -> None:
        if isinstance(result, WorkdirFailure):
            self._view.set_error(result)
            return
        await self._show_refreshed()

    async def _show_refreshed(self) -> None:
        listing = self._controller.listing
        if isinstance(listing, DirectoryListing):
            await self._show(listing)

    async def _show(self, listing: DirectoryListing) -> None:
        self._last_attempt = listing.path
        recent = await self._recent_for(listing)
        self._view.render(listing, recent)

    async def _recent_for(self, listing: DirectoryListing) -> tuple[Path, ...]:
        """Recent shortcuts only at the explorer root (no clutter deeper)."""
        roots = self._controller.roots()
        if not roots or listing.path.resolve() != roots[0].resolve():
            return ()
        return await self._controller.recent()


def _permission_request_from_dto(request: object) -> PermissionRequest:
    """Convert a ``PermissionRequestOut`` DTO into the presenter's input type."""

    def _get(name: str, default: object = None) -> object:
        return getattr(request, name, default)

    return PermissionRequest(
        id=str(_get("id", "")),
        session_id=str(_get("session_id", "")),
        permission=str(_get("permission", "")),
        patterns=tuple(str(item) for item in cast(Iterable[object], _get("patterns", ()))),
        metadata=dict(cast(dict[str, object], _get("metadata", {}))),
        always=tuple(str(item) for item in cast(Iterable[object], _get("always", ()))),
        message_id=cast("str | None", _get("message_id")),
        call_id=cast("str | None", _get("call_id")),
    )


async def main(page: ft.Page) -> None:
    page.title = "SDD Orchestrator"
    page.padding = 0
    page.bgcolor = DS.colors.background
    page.theme_mode = ft.ThemeMode.DARK

    try:
        session = await prepare_client()
    except Exception as exc:
        logger.exception("No se pudo preparar el cliente /v1", extra={"event": "flet_api_unavailable"})
        page.add(
            ft.Container(
                alignment=ft.Alignment.CENTER,
                padding=DS.spacing.xl,
                content=ft.Text(value=API_UNAVAILABLE_MESSAGE, color=DS.colors.text_primary),
            )
        )
        logger.debug("Flet API bootstrap failed", extra={"error": str(exc)})
        return

    gateway: GatewayClient = session.gateway

    # ── Data sources over the gateway (controllers stay untouched, OCP) ──
    conversations_source = GatewayConversationsSource(gateway)
    session_state_source = GatewaySessionStateSource(gateway)
    workdir_summary_source = GatewayWorkdirSummarySource(gateway)
    status_source = GatewayStatusSource(gateway)
    model_source = GatewayModelSource(gateway)
    workdir_source = GatewayWorkdirSource(gateway)
    try:
        await workdir_source.prime()
    except GatewayError:
        logger.warning("No se pudieron leer los roots del workdir", extra={"event": "flet_roots_failed"})

    sidebar = SidebarController(
        conversations_source,
        conversations_source,
        workdir_summary_source,
        session_state_source,
        CONVERSATION_ID,
    )
    status_strip = StatusStripController(status_source, CONVERSATION_ID)
    model_selector = ModelSelectorController(model_source, model_source, CONVERSATION_ID)
    explorer = ExplorerController(workdir_source, CONVERSATION_ID)

    async def load_history(name: str) -> list[Message]:
        rows = await gateway.messages(name, limit=50)
        return [message_from_dto(row) for row in rows]

    # Switching skips the active session and caches each session's history, so a
    # tap costs zero history reads after the first visit (BUG #2).
    switcher = SessionSwitcher(sidebar, load_history)

    initial_snapshot = await sidebar.load()
    model = initial_snapshot.model or DEFAULT_MODEL
    workdir = initial_snapshot.workdir or str(workdir_source.roots()[0])
    edit_mode: EditMode | None = None

    # Per-session render models: one column + one FletChatView per session
    # handle. Only the displayed session's column is mounted at a time, so a
    # background turn writes into a detached column (R-UI-03/05).
    registry = SessionViewRegistry(page)
    active_turns = ActiveTurns()
    #: The stable handle whose column is currently mounted and being composed.
    displayed_session: str = initial_snapshot.active_name or "default"
    #: First-occurrence workdir warning state, keyed by the displayed session.
    workdir_notice = WorkdirPeerNoticeState()
    #: Progress handle per (session, turn), created from ``turn.started``.
    turn_progress: dict[tuple[str, str], FletProgressHandle] = {}
    #: Optional resume cursor + pending idempotency key in writable storage.
    state_store = LocalClientStateStore(resolve_client_state_path())
    client_state = state_store.load()

    def show_snackbar(message: str) -> None:
        page.show_dialog(
            ft.SnackBar(
                content=ft.Text(value=message),
                duration=3000,
                behavior=ft.SnackBarBehavior.FLOATING,
                bgcolor=DS.colors.surface_raised,
            )
        )

    async def open_drawer() -> None:
        if page.drawer is None:
            return
        try:
            show = cast(Callable[[], Awaitable[None]], page.show_drawer)
            await show()
        except ValueError:
            logger.debug("Drawer no disponible", extra={"event": "flet_drawer_open_failed"})

    async def close_drawer() -> None:
        if page.drawer is None:
            return
        try:
            hide = cast(Callable[[], Awaitable[None]], page.close_drawer)
            await hide()
        except Exception:
            logger.debug("Drawer no disponible", extra={"event": "flet_drawer_close_failed"})

    def set_drawer_open(open_: bool) -> None:
        """Sync ``expanded``, play/re-arm the shimmer, then reveal/hide."""
        if sidebar.snapshot.expanded != open_:
            sidebar.toggle()
        if open_:
            drawer.begin_shimmer()
        else:
            drawer.end_shimmer()
        page.update()
        page.run_task(open_drawer if open_ else close_drawer)

    def on_open() -> None:
        set_drawer_open(True)

    def on_dismiss() -> None:
        set_drawer_open(False)

    def on_search() -> None:
        show_snackbar(TOAST_COMING_SOON)

    def on_open_settings() -> None:
        show_snackbar(TOAST_COMING_SOON)

    def on_edit() -> None:
        if edit_mode is None:
            return
        if edit_mode.active:
            page.run_task(edit_mode.save)
        else:
            edit_mode.activate()
            page.update()

    def on_status_refresh() -> None:
        # The strip's refresh icon reloads the sessions AND the status in one
        # batched pass: one tap => one ``refresh_all`` (no polling, no echo).
        page.run_task(refresh_all)

    def apply_workdir_notice(peers: list[str]) -> None:
        """Render the banner (first time) or the discreet indicator (after)."""
        notice = workdir_notice.evaluate(displayed_session, peers)
        chat.composer.apply_workdir_notice(
            notice.peers,
            show_banner=notice.show_banner,
            show_indicator=notice.show_indicator,
        )

    async def refresh_workdir_notice() -> None:
        """Ask the API for same-workdir peers and update the composer notice.

        The core owns the intersection (R-WD-01); this only renders it. It is a
        fast loopback call and never serializes turns (R-FLET-08): evaluated at
        send time and after a turn/switch to keep it in sync.
        """
        try:
            response = await gateway.workdir_peers(displayed_session)
        except GatewayError:
            logger.debug("workdir_peers no disponible", extra={"event": "flet_peers_failed"})
            return
        apply_workdir_notice(list(response.peers))

    async def refresh_all() -> None:
        # Show the distinct "loading" strip while the loads are in flight.
        chat.set_status(None, loading=True)
        page.update()
        snapshot = await sidebar.load()
        drawer.render(snapshot)
        if snapshot.model:
            chat.set_model(snapshot.model)
        if snapshot.workdir:
            chat.set_workdir(snapshot.workdir)
        status_snapshot = await status_strip.load()
        chat.set_status(status_snapshot)
        await refresh_workdir_notice()
        page.update()

    async def refresh_after_select() -> None:
        """Refresh only the strip + captions after a switch (no re-list)."""
        chat.set_status(None, loading=True)
        page.update()
        snapshot = sidebar.snapshot
        drawer.render(snapshot)
        if snapshot.model:
            chat.set_model(snapshot.model)
        if snapshot.workdir:
            chat.set_workdir(snapshot.workdir)
        status_snapshot = await status_strip.load()
        chat.set_status(status_snapshot)
        await refresh_workdir_notice()
        page.update()

    def sync_composer() -> None:
        """Derive the composer state from the DISPLAYED session (R-UI-01/R-FLET-07).

        ``busy`` comes from the server's ``/v1/sidebar`` rows (so a turn started by
        another client is mirrored) ORed with the live SSE tracker (so the button
        flips the instant an event lands).
        """
        row_busy = any(
            (session.name or session.adopted_name) == displayed_session and session.busy
            for session in sidebar.snapshot.sessions
        )
        running = row_busy or composer_running(active_turns, CONVERSATION_ID, displayed_session)
        chat.composer.set_running(running)
        chat.composer.set_busy(running)

    def mount_session(name: str, messages: Iterable[Message]) -> None:
        """Mount ``name``'s isolated column and render its history (R-UI-03/05)."""
        nonlocal displayed_session
        displayed_session = name

        def _after_mount() -> None:
            sync_composer()
            page.update()

        mount_session_column(
            name,
            messages,
            registry=registry,
            chat=chat,
            prompt_service=active_turns,
            conversation_id=CONVERSATION_ID,
            after_mount=_after_mount,
        )

    async def _status_limit() -> int | None:
        """Best-effort effective concurrency limit for the busy copy."""
        try:
            snapshot = await gateway.status()
        except GatewayError:
            return None
        return snapshot.max_concurrent_turns

    async def on_send(
        event: ft.Event[ft.TextField] | ft.Event[ft.Container] | None = None,
    ) -> None:
        text = (chat.composer.field.value or "").strip()
        if not text:
            return

        # Capture the origin session NOW: a switch while the turn runs must not
        # re-attribute the send (R-TURN-01) nor retarget the render.
        session_name = displayed_session
        view = registry.view_for(session_name)
        #: Idempotency key: a transport retry reuses the pending id (R-APK-02).
        client_msg_id = client_msg_id_for_send(
            state_store, text=text, session=session_name
        )
        try:
            # Clear the composer and show the user bubble BEFORE the turn so the
            # assistant placeholder (from ``turn.started``) lands below it.
            chat.composer.field.value = ""
            chat.composer.set_busy(True)
            chat.composer.set_running(True)
            chat.reveal_conversation()
            page.update()
            await view.send(text, role="user")

            # R-FLET-08 timing: evaluate the same-workdir peer warning BEFORE the
            # submit so the banner shows AT SEND; it never blocks the turn.
            await refresh_workdir_notice()
            page.update()

            try:
                result = await gateway.submit(
                    text,
                    session=session_name,
                    client_msg_id=client_msg_id,
                )
            except GatewayConflictError as exc:
                # Busy or the distinct-session limit: restore the text and show
                # the copy chosen by ``reason`` (never by text), with Retry-After.
                chat.composer.field.value = text
                limit = await _status_limit() if exc.reason == "concurrency_limit" else None
                await view.send(
                    reason_notice(exc.reason, retry_after=exc.retry_after, limit=limit)
                )
                result = None
            except GatewayError as exc:
                chat.composer.field.value = text
                await view.send(f"❌ Error: `{exc.detail or exc.code}`")
                result = None
            except Exception as exc:
                chat.composer.field.value = text
                await view.send(f"❌ Error inesperado: `{exc}`")
                result = None

            if result is not None:
                # Accepted: the turn is owned by the SERVER and rendered by SSE.
                state_store.clear_pending_send()
                active_turns.add(session_name)
                switcher.invalidate(session_name)
        finally:
            sync_composer()
            page.update()

    async def on_cancel(
        event: ft.Event[ft.TextField] | ft.Event[ft.Container] | None = None,
    ) -> None:
        # Cancel ONLY the displayed session (R-UI-02): switching away never
        # touches another session's in-flight turn.
        try:
            await gateway.cancel(session=displayed_session)
        except GatewayError:
            logger.debug("Cancel no disponible", extra={"event": "flet_cancel_failed"})

    async def select_session(name: str) -> None:
        # The switcher returns ``None`` only for the session the chat is ALREADY
        # showing: just close the drawer, no reload (the user's "way back").
        await select_session_and_mount(
            name,
            switcher=switcher,
            mount=mount_session,
            refresh_after_select=refresh_after_select,
            on_dismiss=on_dismiss,
        )

    def on_select(target: str) -> None:
        page.run_task(select_session, target)

    async def new_chat() -> None:
        nonlocal displayed_session
        await sidebar.new_chat()
        switcher.invalidate()
        switcher.reset_current()
        name = sidebar.snapshot.active_name or "default"
        registry.reset(name)
        displayed_session = name
        chat.set_conversation(registry.column_for(name))
        chat.reset()
        sync_composer()
        await refresh_all()
        on_dismiss()

    def on_new_chat() -> None:
        page.run_task(new_chat)

    async def select_model(model_id: str) -> None:
        await model_selector.select(model_id)
        page.pop_dialog()
        await refresh_all()

    def on_model_select(model_id: str) -> None:
        page.run_task(select_model, model_id)

    def on_model_retry() -> None:
        page.pop_dialog()
        page.run_task(open_model_picker)

    async def open_model_picker() -> None:
        snapshot = await model_selector.load()
        if snapshot is None:
            return
        page.show_dialog(model_picker(snapshot, on_select=on_model_select, on_retry=on_model_retry))

    def on_pick_model() -> None:
        page.run_task(open_model_picker)

    chat = build_chat_screen(
        model=model,
        workdir=workdir,
        cli_mode=OPENCODE_BACKEND == "cli",
        on_toggle=on_open,
        on_open_model=on_pick_model,
        on_new_chat=on_new_chat,
        on_edit=on_edit,
        on_refresh_status=on_status_refresh,
    )

    def on_dismiss_workdir_notice(
        event: ft.Event[ft.IconButton] | None = None,
    ) -> None:
        """Dismiss the banner; a still-present conflict keeps the indicator."""
        workdir_notice.dismiss(displayed_session)
        chat.composer.hide_workdir_banner()
        page.update()

    chat.composer.peer_banner_close.on_click = on_dismiss_workdir_notice
    # Mount the startup session's OWN column (the active handle, or ``default``).
    chat.set_conversation(registry.column_for(displayed_session))

    async def resync_history(*, force: bool) -> bool:
        """Replace any stale partial with the REAL history of the displayed session.

        The server is the source of truth (``GET /v1/conversations/{handle}/messages``).
        ``force`` also wipes a leftover partial when the history is empty
        (reconnect/restart) instead of leaving a frozen snapshot on screen.
        """
        try:
            rows = await gateway.messages(displayed_session, limit=50)
            messages: list[Message] | None = [message_from_dto(row) for row in rows]
        except GatewayError:
            logger.exception(
                "No se pudo cargar el historial",
                extra={"event": "flet_history_failed"},
            )
            messages = None
        column = registry.column_for(displayed_session)
        chat.set_conversation(column)
        if messages:
            render_history(column, messages)
            chat.reveal_conversation()
            switcher.invalidate(displayed_session)
        elif force:
            chat.reset()
        page.update()
        return bool(messages)

    async def reconcile_and_resync(*, force: bool, reset_composer: bool = False) -> None:
        """Re-sync the displayed session with the server after (re)connect.

        The turn is owned by the server, so there is nothing to abort: we ask
        ``/v1/prompts/state`` for the truth, mirror the busy flag into the local
        tracker, then replace any stale partial with the real history (R-FLET-05).
        """
        try:
            state = await gateway.state(displayed_session)
        except GatewayError:
            state = None
        if state is not None and state.busy:
            active_turns.add(displayed_session)
        else:
            active_turns.discard(displayed_session)
        await resync_history(force=force)
        if reset_composer:
            sync_composer()
            page.update()

    async def reconnect() -> None:
        """A page refresh/reconnect: re-sync with the server and reload."""
        await reconcile_and_resync(force=True, reset_composer=True)
        await refresh_all()
        await recover_permissions()

    # ── Permissions over SSE (no core presenter registration) ─────────────
    async def reply_permission(request_id: str, decision: PermissionDecision) -> bool:
        """Answer a permission over ``/v1``; the SSE ``resolved`` pops the modal."""
        try:
            response = await gateway.reply_permission(request_id, decision.reply)
        except GatewayError:
            logger.debug("reply_permission falló", extra={"event": "flet_perm_reply_failed"})
            return False
        return response.accepted

    permission_presenter = FletPermissionPresenter(page, resolve=reply_permission)
    #: The SSE ``permission.resolved`` event pops the dialog; the button reply
    #: itself does NOT pop (the server confirms via the stream).

    async def recover_permissions() -> None:
        """Recover pending permissions after a (re)connect (R-FLET-04)."""
        try:
            pending = await gateway.list_permissions()
        except GatewayError:
            return
        for item in pending:
            await permission_presenter.show(_permission_request_from_dto(item))

    async def on_permission_asked(payload: Mapping[str, Any]) -> None:
        await permission_presenter.show(request_from_event(payload))

    async def on_permission_resolved(payload: Mapping[str, Any]) -> None:
        await permission_presenter.resolve(
            str(payload.get("request_id") or ""), decision_from_event(payload)
        )

    async def on_turn(event: Event) -> None:
        """Render a ``turn.*`` SSE event into the ORIGIN session's column."""
        event_type = event.type
        session_name = event.session_name or displayed_session
        turn_id = event.turn_id or ""
        payload = event.payload
        view = registry.view_for(session_name)
        key = (session_name, turn_id)

        if event_type == "turn.started":
            active_turns.add(session_name)
            turn_progress[key] = await view.start_progress()
        elif event_type == "turn.delta":
            if payload.get("kind") != "text":
                return
            delta = payload.get("delta")
            if not isinstance(delta, str) or not delta:
                return
            handle = turn_progress.get(key)
            if handle is None:
                handle = await view.start_progress()
                turn_progress[key] = handle
            await handle.delta(delta)
            # The throttle owns ``page.update()`` for streamed deltas.
            return
        elif event_type == "turn.progress":
            handle = turn_progress.get(key)
            if handle is None:
                handle = await view.start_progress()
                turn_progress[key] = handle
            await handle.update(str(payload.get("text") or view.strings.processing))
        elif event_type == "turn.text":
            text = str(payload.get("text") or "")
            if text:
                handle = turn_progress.get(key)
                if handle is not None and handle.streaming:
                    await handle.show_final(text)
                else:
                    await view.send(text)
        elif event_type == "turn.completed":
            handle = turn_progress.pop(key, None)
            if handle is not None:
                await handle.finish(str(payload.get("text") or view.strings.completed))
            active_turns.discard(session_name)
            switcher.invalidate(session_name)
            await refresh_all()
        elif event_type == "turn.cancelled":
            handle = turn_progress.pop(key, None)
            if handle is not None:
                await handle.error(str(payload.get("text") or view.strings.cancelled))
            active_turns.discard(session_name)
            await refresh_all()
        elif event_type == "turn.error":
            handle = turn_progress.pop(key, None)
            detail = payload.get("detail") or payload.get("text") or view.strings.error
            if handle is not None:
                await handle.error(str(detail))
            active_turns.discard(session_name)
            await refresh_all()

        if session_name == displayed_session:
            sync_composer()
            page.update()

    async def on_resync(event: Event) -> None:
        """A gap/overflow: re-fetch state + history and reload the chrome."""
        await reconcile_and_resync(force=False, reset_composer=True)
        await refresh_all()

    def write_last_event_id(event_id: int) -> None:
        try:
            state_store.set_last_event_id(event_id)
        except OSError:
            logger.warning(
                "No se pudo persistir Last-Event-ID",
                extra={"event": "flet_cursor_persist_failed"},
                exc_info=True,
            )

    cursor_writer = CursorWriteCoalescer(
        write_last_event_id,
        window=CLIENT_CURSOR_FLUSH_SECONDS,
    )

    def persist_last_event_id(event_id: int) -> None:
        """Queue the durable cursor; writes coalesce into one trailing update."""
        cursor_writer.record(event_id)

    pump = FletEventPump(
        gateway,
        on_turn=on_turn,
        on_permission_asked=on_permission_asked,
        on_permission_resolved=on_permission_resolved,
        on_resync=on_resync,
        session=None,
        initial_last_event_id=client_state.last_event_id,
        on_event_id=persist_last_event_id,
    )

    host = ScreenHost(page, chat.control)

    async def show_chat() -> None:
        await host.show(chat.control)

    def on_back() -> None:
        page.run_task(show_chat)

    async def after_explorer_select() -> None:
        """Refresh for the new workdir, load its last session (or a new draft)."""
        await refresh_all()
        target = last_session_name(sidebar.snapshot)
        if target is not None:
            await select_session(target)
        else:
            await new_chat()
        await host.show(chat.control)

    presenter: ExplorerPresenter

    def on_enter(path: Path) -> None:
        page.run_task(presenter.load, path)

    def on_select_path(path: Path) -> None:
        page.run_task(presenter.select, path)

    def on_create(name: str, init_git: bool) -> None:
        page.run_task(presenter.create, name, init_git)

    def on_rename(path: Path, new_name: str) -> None:
        page.run_task(presenter.rename, path, new_name)

    def on_delete(path: Path) -> None:
        page.run_task(presenter.delete, path)

    def on_retry() -> None:
        page.run_task(presenter.retry)

    explorer_screen = build_explorer_screen(
        page,
        on_back=on_back,
        on_select=on_select_path,
        on_enter=on_enter,
        on_create=on_create,
        on_rename=on_rename,
        on_delete=on_delete,
        on_retry=on_retry,
    )
    presenter = ExplorerPresenter(
        explorer,
        explorer_screen,
        on_selected=after_explorer_select,
    )

    async def open_explorer() -> None:
        on_dismiss()
        await presenter.open()
        await host.show(explorer_screen.control)

    def on_open_explorer() -> None:
        page.run_task(open_explorer)

    drawer = build_drawer(
        page,
        initial_snapshot,
        on_toggle=on_dismiss,
        on_select=on_select,
        on_new_chat=on_new_chat,
        on_open_explorer=on_open_explorer,
        on_open_settings=on_open_settings,
        on_search=on_search,
    )

    edit_mode = EditMode(
        drawer=drawer,
        rename=sidebar.rename,
        set_pencil=chat.set_edit_mode,
        refresh=refresh_all,
        show_failure=lambda: rename_failure_notice(page),
    )

    chat.composer.bind(on_send, on_cancel=on_cancel)
    page.add(host.control)
    # A4: ``page.drawer`` MUST be assigned before the first ``show_drawer``;
    # both ``show_drawer``/``close_drawer`` are async in flet 1.0.3.
    page.drawer = drawer.control

    def on_resize(event: ft.PageResizeEvent | None = None) -> None:
        """Keep the 100%-wide drawer and its pinned footer in step (SH-01/A3)."""
        width = event.width if event is not None else page.width
        height = event.height if event is not None else page.height
        if width is not None:
            drawer.set_width(float(width))
        if height is not None:
            drawer.set_height(float(height))
        page.update()

    page.on_resize = on_resize
    page.update()

    await refresh_all()

    # The SSE pump is the ONLY turn transport: it survives disconnects (backoff,
    # Last-Event-ID) and never aborts a running turn (R-FLET-03/05).
    pump_task = asyncio.create_task(pump.run())

    def on_page_disconnect(event: object = None) -> None:
        # A dropped websocket is a transport blip, NOT a turn abort (O9). The SSE
        # pump keeps running; its reconnects recover the truth from the server.
        logger.debug("Flet desconectado", extra={"event": "flet_disconnected"})

    def on_page_close(event: object = None) -> None:
        # Closing the GUI never stops the shared server nor aborts a turn: the
        # server owns the turn and finishes it. Only the local transport stops.
        cursor_writer.flush()
        logger.info(
            "Flet cerrado; el servidor sigue",
            extra={"event": "flet_closed"},
        )
        pump_task.cancel()
        try:
            asyncio.get_running_loop().create_task(session.http.aclose())
        except RuntimeError:
            logger.debug("Loop cerrado", extra={"event": "flet_close_no_loop"})

    def on_page_connect(event: object = None) -> None:
        # Fires on refresh / reconnect (NOT on first open). Re-derive the state
        # from the server; a live turn survives and is simply re-mirrored.
        page.run_task(reconnect)

    def on_app_lifecycle(event: ft.AppLifecycleStateChangeEvent) -> None:
        # Android resume: reconnect SSE from Last-Event-ID so the server replays
        # durable events (or emits resync) without aborting the running turn.
        if event.state == ft.AppLifecycleState.RESUME:
            page.run_task(pump.trigger_reconnect)
        elif event.state in (
            ft.AppLifecycleState.PAUSE,
            ft.AppLifecycleState.HIDE,
            ft.AppLifecycleState.DETACH,
            ft.AppLifecycleState.INACTIVE,
        ):
            # The OS may kill a backgrounded app: flush the coalesced cursor.
            cursor_writer.flush()

    page.on_disconnect = on_page_disconnect
    page.on_close = on_page_close
    page.on_connect = on_page_connect
    page.on_app_lifecycle_state_change = on_app_lifecycle

    # Startup reconciliation: mirror the server's turn state and render the real
    # history instead of an empty/partial screen; recover pending permissions.
    await reconcile_and_resync(force=False, reset_composer=True)
    await recover_permissions()


if __name__ == "__main__":
    ft.run(main)


__all__ = [
    "API_UNAVAILABLE_MESSAGE",
    "CONVERSATION_ID",
    "ClientSession",
    "ExplorerPresenter",
    "client_msg_id_for_send",
    "main",
    "mount_session_column",
    "prepare_client",
    "select_session_and_mount",
]
