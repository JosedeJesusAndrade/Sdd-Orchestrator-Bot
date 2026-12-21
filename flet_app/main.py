"""Shared Flet UI entry point — a pure ``/v1`` client (APK + dev workshop).

This module is the single shared UI code used by the Android APK (primary
interface) and the dev-only desktop/web workshop; there is no fork. ``flet run``
is a workshop-only workflow: ``run_workshop.bat`` sets
``FLET_APP_RUNTIME=workshop`` so the dev workshop keeps ``.env``/loopback. The
shipped product is the APK built via ``[tool.flet]``/``docs/flet-apk.md``.

The app is a THIN client of the API: it neither builds the core graph nor opens
a second ``SessionStore``. Runtime is detected (APK vs workshop): on the APK the
in-app onboarding/Settings exchange ``POST /v1/pairing/exchange`` and persist
token/config/state under ``FLET_APP_STORAGE_DATA``; the workshop keeps its
loopback ``/v1/pairing/code`` flow. History is migrated from the legacy
``flet:local`` key to ``api:{client_id}``, and everything reads/writes through
:class:`gateway.http.HttpGateway`:

* REST for sidebar / conversations / messages / models / settings / workdir / status;
* an SSE pump (:class:`flet_app.data.event_pump.FletEventPump`) for turns and
  permissions, which RECONNECTS with backoff and NEVER aborts a running turn
  (O9 / R-FLET-05);
* permissions answered over ``/v1/permissions`` instead of a core presenter.

Everything is async on Flet's single event loop — never ``page.run_thread``.
"""

from __future__ import annotations

import asyncio
import contextlib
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
from flet_app.core.layout import (  # noqa: E402
    Viewport,
    drawer_width,
    viewport_from_page,
)
from flet_app.core.navigation import ScreenHost  # noqa: E402
from flet_app.data.effects import SerialEffectScheduler  # noqa: E402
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
from flet_app.data.message_pager import (  # noqa: E402
    MAX_LOADED_MESSAGES,
    MESSAGE_PAGE_SIZE,
    MessagePager,
)
from flet_app.data.model_selector import ModelSelectorController  # noqa: E402
from flet_app.data.session_switch import (  # noqa: E402
    MAX_CACHED_SESSIONS as SWITCHER_MAX_SESSIONS,
)
from flet_app.data.session_switch import (  # noqa: E402
    MAX_MESSAGES_PER_SESSION,
    SessionSwitcher,
    SwitchResult,
)
from flet_app.data.sidebar import SidebarController, last_session_name  # noqa: E402
from flet_app.data.sidebar_snapshot import SidebarSnapshotCache  # noqa: E402
from flet_app.data.status_strip import StatusStripController  # noqa: E402
from flet_app.edit_mode import EditMode, rename_failure_notice  # noqa: E402
from flet_app.flet_chat_view import (  # noqa: E402
    FletProgressHandle,
    message_control,
    render_history,
)
from flet_app.flet_permission_presenter import (  # noqa: E402
    FletPermissionPresenter,
    decision_from_event,
    request_from_event,
)
from flet_app.keys import flet_key  # noqa: E402
from flet_app.onboarding import (  # noqa: E402
    OnboardingRequiredError,
    complete_onboarding,
    exchange_pairing_code,
    onboarding_error_message,
    resolve_bootstrap,
)
from flet_app.resilience import WorkdirPeerNoticeState, reason_notice  # noqa: E402
from flet_app.runtime import (  # noqa: E402
    FletAppRuntime,
    LifecycleAction,
    detect_runtime,
    lifecycle_action,
)
from flet_app.screens.chat_screen import build_chat_screen  # noqa: E402
from flet_app.screens.explorer_screen import build_explorer_screen  # noqa: E402
from flet_app.screens.onboarding_screen import (  # noqa: E402
    build_onboarding_screen,
)
from flet_app.screens.settings_screen import (  # noqa: E402
    SettingsScreen,
    build_settings_screen,
)
from flet_app.session_views import (  # noqa: E402
    MAX_CACHED_SESSIONS as REGISTRY_MAX_SESSIONS,
)
from flet_app.session_views import (  # noqa: E402
    ActiveTurns,
    SessionViewRegistry,
    composer_running,
)
from flet_app.startup import (  # noqa: E402
    ChromeState,
    StartupState,
    load_startup_state,
    refresh_chrome,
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
from gateway.client_config import LocalConfigStore, resolve_config_path  # noqa: E402
from gateway.errors import (  # noqa: E402
    GatewayAuthError,
    GatewayConflictError,
    GatewayError,
)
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


def _clear_persisted_cursor(state_store: LocalClientStateStore | None = None) -> None:
    """Best-effort removal of the persisted SSE resume cursor."""
    store = state_store if state_store is not None else LocalClientStateStore(
        resolve_client_state_path()
    )
    try:
        store.clear_last_event_id()
    except OSError:
        logger.warning(
            "No se pudo limpiar Last-Event-ID",
            extra={"event": "flet_cursor_clear_failed"},
            exc_info=True,
        )


# ── Client bootstrap: pairing + identity migration ─────────────────────


@dataclass
class ClientSession:
    """The assembled ``/v1`` client plus the transport it borrows."""

    gateway: HttpGateway
    http: httpx.AsyncClient
    credentials: ClientCredentials
    base_url: str = ""


async def prepare_client(
    *,
    base_url: str | None = None,
    store: LocalTokenStore | None = None,
    http: httpx.AsyncClient | None = None,
    source: str = "flet:local",
    runtime: FletAppRuntime | None = None,
    pairing_code: str | None = None,
    config_store: LocalConfigStore | None = None,
) -> ClientSession:
    """Pair/configure, persist, build the gateway and migrate history.

    R-CFG-01..05 / R-FLET-09:
    * APK: URL must be valid HTTPS (no loopback). Without credentials or a
      pairing code it raises :class:`OnboardingRequiredError` (no automatic
      ``/v1/pairing/code``); with a code it calls ONLY
      ``POST /v1/pairing/exchange`` and persists URL + token.
    * WORKSHOP: keeps the dev loopback flow — a missing token auto-requests a
      pairing code and exchanges it.
    * Both reuse a preseeded token without re-pairing.

    Extracted from :func:`main` so the startup contract is unit-testable without
    a live Flet session. ``http`` is injectable for tests (an ASGI/Mock
    transport); otherwise a real ``httpx.AsyncClient`` is created and returned so
    the caller can close it when the app exits.
    """
    resolved_runtime = runtime if runtime is not None else detect_runtime()
    token_store = store if store is not None else LocalTokenStore(resolve_token_path())
    resolved_config_store = (
        config_store if config_store is not None else LocalConfigStore(resolve_config_path())
    )
    plan = resolve_bootstrap(
        runtime=resolved_runtime,
        config_store=resolved_config_store,
        token_store=token_store,
        explicit_base_url=base_url,
    )
    credentials = plan.credentials
    resolved_base_url = plan.base_url

    if resolved_base_url is None:
        raise OnboardingRequiredError(
            "API URL required for onboarding",
            needs_url=True,
            needs_pairing=credentials is None,
        )

    if resolved_runtime is FletAppRuntime.APK and credentials is None:
        clean_code = (pairing_code or "").strip()
        if not clean_code:
            raise OnboardingRequiredError(
                "pairing code required for APK onboarding",
                needs_url=False,
                needs_pairing=True,
            )
        client = (
            http
            if http is not None
            else httpx.AsyncClient(base_url=resolved_base_url, timeout=HTTP_TIMEOUT)
        )
        try:
            result = await complete_onboarding(
                raw_url=resolved_base_url,
                code=clean_code,
                runtime=resolved_runtime,
                http=client,
                config_store=resolved_config_store,
                token_store=token_store,
            )
            credentials = result.credentials
            resolved_base_url = result.base_url
        except Exception:
            if http is None:
                await client.aclose()
            raise
    else:
        client = (
            http
            if http is not None
            else httpx.AsyncClient(base_url=resolved_base_url, timeout=HTTP_TIMEOUT)
        )

    if resolved_runtime is FletAppRuntime.WORKSHOP and credentials is None:
        pairing = PairingClient(client, store=token_store)
        issued = await pairing.request_code()
        credentials = await pairing.pair(issued.code)

    if credentials is None:  # pragma: no cover - defensive (handled above)
        if http is None:
            await client.aclose()
        raise OnboardingRequiredError("client credentials required")

    gateway = HttpGateway(client, credentials_provider(credentials))
    try:
        # Idempotent on the server: a no-op once the target bucket is non-empty.
        await gateway.migrate_identity(source)
    except Exception:
        if http is None:
            await client.aclose()
        raise
    return ClientSession(
        gateway=gateway,
        http=client,
        credentials=credentials,
        base_url=resolved_base_url,
    )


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

    def set_conversation(self, column: ft.ListView) -> None: ...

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


async def main(
    page: ft.Page,
    *,
    session: ClientSession | None = None,
    runtime: FletAppRuntime | None = None,
    config_store: LocalConfigStore | None = None,
    initial_error: str | None = None,
    force_onboarding: bool = False,
) -> None:
    page.title = "SDD Orchestrator"
    page.padding = 0
    page.bgcolor = DS.colors.background
    page.theme_mode = ft.ThemeMode.DARK

    resolved_runtime = runtime if runtime is not None else detect_runtime()
    resolved_config_store = (
        config_store if config_store is not None else LocalConfigStore(resolve_config_path())
    )
    token_store = LocalTokenStore(resolve_token_path())

    async def show_onboarding(
        *,
        initial_url: str = "",
        needs_pairing: bool = True,
        error: str | None = None,
    ) -> None:
        async def submit_onboarding(raw_url: str, code: str | None) -> None:
            onboarding_screen.set_loading(True)
            try:
                await complete_onboarding(
                    raw_url=raw_url,
                    code=code,
                    runtime=resolved_runtime,
                    config_store=resolved_config_store,
                    token_store=token_store,
                )
                prepared = await prepare_client(
                    runtime=resolved_runtime,
                    store=token_store,
                    config_store=resolved_config_store,
                )
            except Exception as exc:
                onboarding_screen.set_error(onboarding_error_message(exc))
                return
            page.clean()
            await main(
                page,
                session=prepared,
                runtime=resolved_runtime,
                config_store=resolved_config_store,
            )

        onboarding_screen = build_onboarding_screen(
            page,
            runtime=resolved_runtime,
            initial_url=initial_url,
            needs_pairing=needs_pairing,
            on_submit=lambda raw_url, code: page.run_task(submit_onboarding, raw_url, code),
            initial_error=error,
        )
        page.add(onboarding_screen.control)
        page.update()

    if session is None:
        plan = resolve_bootstrap(
            runtime=resolved_runtime,
            config_store=resolved_config_store,
            token_store=token_store,
        )
        if force_onboarding or (
            resolved_runtime is FletAppRuntime.APK
            and (plan.needs_url or plan.needs_pairing)
        ):
            await show_onboarding(
                initial_url=plan.base_url or "",
                needs_pairing=plan.credentials is None,
                error=initial_error,
            )
            return
        try:
            session = await prepare_client(
                runtime=resolved_runtime,
                store=token_store,
                config_store=resolved_config_store,
            )
        except OnboardingRequiredError as exc:
            await show_onboarding(
                initial_url=plan.base_url or "",
                needs_pairing=not (plan.credentials is not None and exc.needs_url),
                error=initial_error,
            )
            return
        except GatewayAuthError as exc:
            token_store.clear()
            _clear_persisted_cursor()
            await show_onboarding(
                initial_url=plan.base_url or "",
                needs_pairing=True,
                error=onboarding_error_message(exc),
            )
            return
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

    assert session is not None
    gateway: GatewayClient = session.gateway

    # ── Data sources over the gateway (controllers stay untouched, OCP) ──
    sidebar_cache = SidebarSnapshotCache(gateway)
    conversations_source = GatewayConversationsSource(gateway, cache=sidebar_cache)
    session_state_source = GatewaySessionStateSource(gateway, cache=sidebar_cache)
    workdir_summary_source = GatewayWorkdirSummarySource(gateway, cache=sidebar_cache)
    status_source = GatewayStatusSource(gateway)
    model_source = GatewayModelSource(gateway)
    workdir_source = GatewayWorkdirSource(gateway)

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
        rows = await gateway.messages(name, limit=MESSAGE_PAGE_SIZE)
        return [message_from_dto(row) for row in rows]

    # Switching skips the active session and caches each session's history, so a
    # tap costs zero history reads after the first visit (BUG #2). The cache is
    # bounded (LRU 8 sessions x last 50 messages, D9).
    switcher = SessionSwitcher(
        sidebar,
        load_history,
        max_sessions=SWITCHER_MAX_SESSIONS,
        max_messages=MAX_MESSAGES_PER_SESSION,
    )

    initial_snapshot = await sidebar.load()
    model = initial_snapshot.model or DEFAULT_MODEL
    workdir = initial_snapshot.workdir or str(workdir_source.roots()[0])
    edit_mode: EditMode | None = None

    #: Frontend-local running tracker + the stable handle whose conversation is
    #: currently mounted and being composed.
    active_turns = ActiveTurns()
    displayed_session: str = initial_snapshot.active_name or "default"
    #: Bounded history window for the displayed session (R-MEM-01).
    pager = MessagePager()

    def registry_protected(name: str) -> bool:
        """Never evict the displayed session or one with a live turn (D9)."""
        return name == displayed_session or active_turns.is_local_running(
            CONVERSATION_ID, name
        )

    # Per-session render models: one ListView + one FletChatView per session
    # handle, bounded LRU (8). Only the displayed session's conversation is
    # mounted at a time, so a background turn writes into a detached control
    # (R-UI-03/05). Evicting drops the view/control; returning reloads history.
    registry = SessionViewRegistry(
        page,
        max_sessions=REGISTRY_MAX_SESSIONS,
        protected=registry_protected,
        on_evict=switcher.invalidate,
    )
    #: First-occurrence workdir warning state, keyed by the displayed session.
    workdir_notice = WorkdirPeerNoticeState()
    #: Progress handle per (session, turn), created from ``turn.started``.
    turn_progress: dict[tuple[str, str], FletProgressHandle] = {}
    #: Optional resume cursor + pending idempotency key in writable storage.
    state_store = LocalClientStateStore(resolve_client_state_path())
    client_state = state_store.load()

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
    #: True once a durable event advanced the cursor after the last reset, so
    #: the deferred resync effect never clears freshly-recorded ids.
    cursor_advanced_since_reset = False

    def reset_cursor() -> None:
        """Reset the in-memory and persisted SSE cursor after resync/auth."""
        nonlocal cursor_advanced_since_reset
        cursor_writer.reset()
        _clear_persisted_cursor(state_store)
        cursor_advanced_since_reset = False

    def persist_last_event_id(event_id: int) -> None:
        """Queue the durable cursor; writes coalesce into one trailing update."""
        nonlocal cursor_advanced_since_reset
        cursor_advanced_since_reset = True
        cursor_writer.record(event_id)

    #: Background tasks owned by this shell (the SSE pump) so re-pair/restart
    #: can stop the old client before rebuilding the UI.
    shell_tasks: list[asyncio.Task[None]] = []
    auth_handling = False

    async def restart_shell(
        *,
        force_onboarding: bool = False,
        error: str | None = None,
    ) -> None:
        """Tear down the current client and rebuild from onboarding/Settings."""
        while shell_tasks:
            task = shell_tasks.pop()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        try:
            await session.http.aclose()
        except Exception:
            logger.debug("No se pudo cerrar el cliente HTTP", extra={"event": "flet_http_close_failed"})
        page.clean()
        await main(
            page,
            runtime=resolved_runtime,
            config_store=resolved_config_store,
            initial_error=error,
            force_onboarding=force_onboarding,
        )

    async def handle_auth_failure(exc: BaseException | None = None) -> None:
        """401/revoked token: clear credentials and return to onboarding/re-pair."""
        nonlocal auth_handling
        if auth_handling:
            return
        auth_handling = True
        try:
            token_store.clear()
            reset_cursor()
            await restart_shell(
                error=onboarding_error_message(exc) if exc is not None else None
            )
        finally:
            auth_handling = False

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
        page.run_task(open_settings)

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
        except GatewayAuthError as exc:
            await handle_auth_failure(exc)
            return
        except GatewayError:
            logger.debug("workdir_peers no disponible", extra={"event": "flet_peers_failed"})
            return
        apply_workdir_notice(list(response.peers))

    def render_chrome(chrome: ChromeState) -> None:
        """Apply a chrome refresh result to the drawer/header/strip/notice."""
        snapshot = chrome.sidebar
        drawer.render(snapshot)
        if snapshot.model:
            chat.set_model(snapshot.model)
        if snapshot.workdir:
            chat.set_workdir(snapshot.workdir)
        chat.set_status(chrome.status)
        apply_workdir_notice(list(chrome.peers))

    async def refresh_all(*, invalidate: bool = True) -> None:
        # Show the distinct "loading" strip while the loads are in flight.
        chat.set_status(None, loading=True)
        page.update()
        chrome = await refresh_chrome(
            gateway,
            sidebar,
            status_strip,
            displayed_session,
            invalidate=invalidate,
        )
        render_chrome(chrome)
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
        raw = await asyncio.gather(
            status_strip.load(),
            gateway.workdir_peers(displayed_session),
            return_exceptions=True,
        )
        status_result = raw[0]
        peers_result = raw[1]
        status_snapshot = (
            None if isinstance(status_result, BaseException) else status_result
        )
        chat.set_status(status_snapshot)
        if not isinstance(peers_result, BaseException):
            apply_workdir_notice(list(peers_result.peers))
        page.update()

    def clear_turn_progress(session: str | None = None) -> None:
        """Drop stale progress handles and turn tracking (all or one session).

        Cancels each throttled handle (no trailing refresh), removes its dict
        entry and clears the matching ``active_turns`` flag. Invoked at resync
        start, new_chat/reset and page close (R-MEM-03 / D9).
        """
        keys = [
            key for key in turn_progress if session is None or key[0] == session
        ]
        for key in keys:
            handle = turn_progress.pop(key, None)
            if handle is not None:
                handle.cancel()
        if session is None:
            active_turns.clear()
        else:
            active_turns.discard(session)

    def _load_more_control() -> ft.Control:
        """The 'Cargar más' row prepended when older history exists."""

        async def _handle_click(_event: object = None) -> None:
            await load_more_history()

        return ft.Row(
            controls=[
                ft.TextButton(
                    content=ft.Text(value="Cargar más"),
                    on_click=_handle_click,
                )
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            data="load-more",
        )

    def _attach_load_more(column: ft.ListView) -> None:
        """Keep exactly one load-more row at the top when ``has_more``."""
        stale = [
            control
            for control in column.controls
            if getattr(control, "data", None) == "load-more"
        ]
        for control in stale:
            column.controls.remove(control)
        if pager.has_more:
            column.controls.insert(0, _load_more_control())

    def render_pager_history(column: ft.ListView) -> None:
        """Render the bounded window plus the optional load-more trigger."""
        render_history(column, pager.messages)
        _attach_load_more(column)

    async def load_more_history() -> None:
        """Fetch the page just older than ``pager.messages`` (R-MEM-01)."""
        before = pager.before_cursor
        if not pager.has_more or before is None:
            return
        if active_turns.is_local_running(CONVERSATION_ID, displayed_session):
            return
        try:
            rows = await gateway.messages(
                displayed_session,
                limit=MESSAGE_PAGE_SIZE,
                before=before,
            )
        except GatewayAuthError as exc:
            await handle_auth_failure(exc)
            return
        except GatewayError:
            logger.debug(
                "No se pudo cargar historial anterior",
                extra={"event": "flet_history_older_failed"},
            )
            return
        messages = [message_from_dto(row) for row in rows]
        known_ids = {message.id for message in pager.messages}
        pager.merge_older(messages, max_loaded=MAX_LOADED_MESSAGES)
        column = registry.column_for(displayed_session)
        chat.set_conversation(column)
        stale = [
            existing
            for existing in column.controls
            if getattr(existing, "data", None) == "load-more"
        ]
        for existing in stale:
            column.controls.remove(existing)
        older = [message for message in pager.messages if message.id not in known_ids]
        older_controls: list[ft.Control] = []
        for message in older:
            rendered = message_control(message)
            if rendered is not None:
                older_controls.append(rendered)
        if older_controls:
            column.controls[0:0] = older_controls
        if pager.has_more:
            column.controls.insert(0, _load_more_control())
        chat.reveal_conversation()
        page.update()

    dispatcher = SerialEffectScheduler()
    dispatcher.start()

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
        """Mount ``name``'s isolated conversation and render its history (R-UI-03/05)."""
        nonlocal displayed_session
        displayed_session = name
        history = tuple(messages)
        running = active_turns.is_local_running(CONVERSATION_ID, name)
        pager.clear()
        pager.merge_newer(list(history), limit=MESSAGE_PAGE_SIZE)

        def _after_mount() -> None:
            if not running:
                _attach_load_more(registry.column_for(name))
            sync_composer()
            page.update()

        mount_session_column(
            name,
            history,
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
            # assistant placeholder (from ``turn.started``) lands below it. The
            # append is batched into the single update below (R-MEM-01).
            chat.composer.field.value = ""
            chat.composer.set_busy(True)
            chat.composer.set_running(True)
            chat.reveal_conversation()
            await view.send(text, role="user", update=False)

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
            except GatewayAuthError as exc:
                chat.composer.field.value = text
                await handle_auth_failure(exc)
                return
            except GatewayConflictError as exc:
                # Busy or the distinct-session limit: restore the text and show
                # the copy chosen by ``reason`` (never by text), with Retry-After.
                chat.composer.field.value = text
                limit = await _status_limit() if exc.reason == "concurrency_limit" else None
                await view.send(
                    reason_notice(exc.reason, retry_after=exc.retry_after, limit=limit),
                    update=False,
                )
                result = None
            except GatewayError as exc:
                chat.composer.field.value = text
                await view.send(
                    f"❌ Error: `{exc.detail or exc.code}`", update=False
                )
                result = None
            except Exception as exc:
                chat.composer.field.value = text
                await view.send(f"❌ Error inesperado: `{exc}`", update=False)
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
        clear_turn_progress(name)
        pager.clear()
        displayed_session = name
        chat.set_conversation(registry.column_for(name))
        chat.reset()
        sync_composer()
        await refresh_all(invalidate=False)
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
            rows = await gateway.messages(displayed_session, limit=MESSAGE_PAGE_SIZE)
            messages: list[Message] | None = [message_from_dto(row) for row in rows]
        except GatewayAuthError as exc:
            await handle_auth_failure(exc)
            return False
        except GatewayError:
            logger.exception(
                "No se pudo cargar el historial",
                extra={"event": "flet_history_failed"},
            )
            messages = None
        column = registry.column_for(displayed_session)
        chat.set_conversation(column)
        if messages:
            pager.clear()
            pager.merge_newer(messages, limit=MESSAGE_PAGE_SIZE)
            render_pager_history(column)
            chat.reveal_conversation()
            switcher.invalidate(displayed_session)
        elif force:
            pager.clear()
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
        except GatewayAuthError as exc:
            await handle_auth_failure(exc)
            return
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

    # ── Permissions over SSE (no core presenter registration) ─────────────
    async def reply_permission(request_id: str, decision: PermissionDecision) -> bool:
        """Answer a permission over ``/v1``; the SSE ``resolved`` pops the modal."""
        try:
            response = await gateway.reply_permission(request_id, decision.reply)
        except GatewayAuthError as exc:
            page.run_task(handle_auth_failure, exc)
            return False
        except GatewayError:
            logger.debug("reply_permission falló", extra={"event": "flet_perm_reply_failed"})
            return False
        return response.accepted

    permission_presenter = FletPermissionPresenter(page, resolve=reply_permission)
    #: The SSE ``permission.resolved`` event pops the dialog; the button reply
    #: itself does NOT pop (the server confirms via the stream).

    async def apply_startup_state(state: StartupState) -> None:
        """Render one consolidated startup/reconnect snapshot into the shell."""
        render_chrome(
            ChromeState(sidebar=state.sidebar, status=state.status, peers=state.peers)
        )
        if state.busy:
            active_turns.add(displayed_session)
        else:
            active_turns.discard(displayed_session)
        column = registry.column_for(displayed_session)
        chat.set_conversation(column)
        pager.clear()
        pager.merge_newer(list(state.messages), limit=MESSAGE_PAGE_SIZE)
        pager.has_more = state.has_more_history
        if pager.messages:
            render_pager_history(column)
            chat.reveal_conversation()
            switcher.invalidate(displayed_session)
        else:
            chat.reset()
        sync_composer()
        for pending in state.permissions:
            await permission_presenter.show(_permission_request_from_dto(pending))
        page.update()

    async def reconnect() -> None:
        """A page refresh/reconnect: re-sync with the server and reload."""
        try:
            state = await load_startup_state(
                gateway,
                sidebar,
                status_strip,
                displayed_session,
                invalidate=True,
            )
        except GatewayAuthError as exc:
            await handle_auth_failure(exc)
            return
        await apply_startup_state(state)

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
            turn_progress[key] = await view.start_progress(update=False)
        elif event_type == "turn.delta":
            if payload.get("kind") != "text":
                return
            delta = payload.get("delta")
            if not isinstance(delta, str) or not delta:
                return
            handle = turn_progress.get(key)
            if handle is None:
                handle = await view.start_progress(update=False)
                turn_progress[key] = handle
            await handle.delta(delta)
            # The throttle owns ``page.update()`` for streamed deltas.
            return
        elif event_type == "turn.progress":
            handle = turn_progress.get(key)
            if handle is None:
                handle = await view.start_progress(update=False)
                turn_progress[key] = handle
            await handle.update(
                str(payload.get("text") or view.strings.processing), update=False
            )
        elif event_type == "turn.text":
            text = str(payload.get("text") or "")
            if text:
                handle = turn_progress.get(key)
                if handle is not None and handle.streaming:
                    await handle.show_final(text, update=False)
                else:
                    await view.send(text, update=False)
        elif event_type == "turn.completed":
            handle = turn_progress.pop(key, None)
            if handle is not None:
                await handle.finish(
                    str(payload.get("text") or view.strings.completed), update=False
                )
            active_turns.discard(session_name)
            switcher.invalidate(session_name)
            dispatcher.submit("refresh", refresh_all)
        elif event_type == "turn.cancelled":
            handle = turn_progress.pop(key, None)
            if handle is not None:
                await handle.error(
                    str(payload.get("text") or view.strings.cancelled), update=False
                )
            active_turns.discard(session_name)
            switcher.invalidate(session_name)
            dispatcher.submit("refresh", refresh_all)
        elif event_type == "turn.error":
            handle = turn_progress.pop(key, None)
            detail = payload.get("detail") or payload.get("text") or view.strings.error
            if handle is not None:
                await handle.error(str(detail), update=False)
            active_turns.discard(session_name)
            switcher.invalidate(session_name)
            dispatcher.submit("refresh", refresh_all)

        if session_name == displayed_session:
            sync_composer()
            page.update()

    async def resync_effect() -> None:
        """Authoritative resync: clear stale progress, reconcile, refresh."""
        if not cursor_advanced_since_reset:
            reset_cursor()
        clear_turn_progress()
        await reconcile_and_resync(force=False, reset_composer=True)
        await refresh_all()

    async def on_resync(event: Event) -> None:
        """A gap/overflow: re-fetch state + history and reload the chrome."""
        await resync_effect()

    pump = FletEventPump(
        gateway,
        on_turn=on_turn,
        on_permission_asked=on_permission_asked,
        on_permission_resolved=on_permission_resolved,
        on_resync=on_resync,
        session=None,
        initial_last_event_id=client_state.last_event_id,
        on_event_id=persist_last_event_id,
        on_cursor_reset=reset_cursor,
        effect_scheduler=dispatcher,
        on_auth_error=handle_auth_failure,
    )

    host = ScreenHost(page, chat.control)

    async def show_chat() -> None:
        await host.show(chat.control)

    def on_back() -> None:
        page.run_task(show_chat)

    settings_screen: SettingsScreen

    async def settings_save_url(raw_url: str) -> None:
        """Persist a new API URL for the existing token (URL-only, no re-pair)."""
        settings_screen.set_loading(True)
        try:
            await complete_onboarding(
                raw_url=raw_url,
                code=None,
                runtime=resolved_runtime,
                config_store=resolved_config_store,
                token_store=token_store,
            )
        except Exception as exc:
            settings_screen.set_error(onboarding_error_message(exc))
            return
        await restart_shell()

    async def settings_repair(raw_url: str, code: str) -> None:
        """Exchange a fresh pairing code (exchange-only) and rebuild the client."""
        settings_screen.set_loading(True)
        try:
            await exchange_pairing_code(
                raw_url=raw_url,
                code=code,
                runtime=resolved_runtime,
                config_store=resolved_config_store,
                token_store=token_store,
            )
        except Exception as exc:
            settings_screen.set_error(onboarding_error_message(exc))
            return
        reset_cursor()
        await restart_shell()

    async def settings_disconnect() -> None:
        """Clear token + config and return to onboarding."""
        token_store.clear()
        resolved_config_store.clear()
        reset_cursor()
        await restart_shell(force_onboarding=True)

    settings_screen = build_settings_screen(
        page,
        runtime=resolved_runtime,
        current_url=session.base_url,
        client_id=session.credentials.client_id,
        on_save_url=lambda raw_url: page.run_task(settings_save_url, raw_url),
        on_repair=lambda raw_url, code: page.run_task(settings_repair, raw_url, code),
        on_disconnect=lambda: page.run_task(settings_disconnect),
        on_back=on_back,
    )

    async def open_settings() -> None:
        on_dismiss()
        settings_screen.set_state(session.base_url, session.credentials.client_id)
        settings_screen.set_error(None)
        await host.show(settings_screen.control)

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
        try:
            await workdir_source.prime()
        except GatewayError:
            logger.warning(
                "No se pudieron leer los roots del workdir",
                extra={"event": "flet_roots_failed"},
            )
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

    def apply_layout(viewport: Viewport) -> None:
        """Propagate the viewport to the drawer policy and responsive screens (D10)."""
        drawer.set_width(drawer_width(viewport))
        drawer.set_height(viewport.height)
        chat.apply_viewport(viewport)
        explorer_screen.apply_viewport(viewport)

    def on_resize(event: ft.PageResizeEvent | None = None) -> None:
        """Keep the drawer width policy and paddings in step on resize (SH-01/A3)."""
        viewport = viewport_from_page(page)
        if event is not None:
            width = event.width if event.width is not None else viewport.width
            height = event.height if event.height is not None else viewport.height
            viewport = Viewport(
                width=float(width),
                height=float(height),
                top_inset=viewport.top_inset,
                bottom_inset=viewport.bottom_inset,
                keyboard_inset=viewport.keyboard_inset,
            )
        apply_layout(viewport)
        page.update()

    def on_media_change(event: ft.PageMediaData | None = None) -> None:
        """React to inset/rotation/keyboard media changes (R-UI-01)."""
        apply_layout(viewport_from_page(page))
        page.update()

    apply_layout(viewport_from_page(page))
    page.on_resize = on_resize
    page.on_media_change = on_media_change
    page.update()

    startup_state = await load_startup_state(
        gateway, sidebar, status_strip, displayed_session
    )
    await apply_startup_state(startup_state)

    # The SSE pump is the ONLY turn transport: it survives disconnects (backoff,
    # Last-Event-ID) and never aborts a running turn (R-FLET-03/05).
    pump_task = asyncio.create_task(pump.run())
    shell_tasks.append(pump_task)

    def on_page_disconnect(event: object = None) -> None:
        # A dropped websocket is a transport blip, NOT a turn abort (O9). The SSE
        # pump keeps running; its reconnects recover the truth from the server.
        logger.debug("Flet desconectado", extra={"event": "flet_disconnected"})

    def on_page_close(event: object = None) -> None:
        # Closing the GUI never stops the shared server nor aborts a turn: the
        # server owns the turn and finishes it. Only the local transport stops.
        clear_turn_progress()
        cursor_writer.flush()
        logger.info(
            "Flet cerrado; el servidor sigue",
            extra={"event": "flet_closed"},
        )
        pump_task.cancel()
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(dispatcher.close())
            loop.create_task(session.http.aclose())
        except RuntimeError:
            logger.debug("Loop cerrado", extra={"event": "flet_close_no_loop"})

    def on_page_connect(event: object = None) -> None:
        # Fires on refresh / reconnect (NOT on first open). Re-derive the state
        # from the server; a live turn survives and is simply re-mirrored.
        page.run_task(reconnect)

    async def handle_foreground() -> None:
        # Foreground (RESUME/SHOW/RESTART): wake the pump and reconnect from
        # Last-Event-ID (the foreground equivalent of trigger_reconnect), then
        # converge via one coalesced resync effect.
        try:
            await pump.resume()
        except Exception:
            logger.warning(
                "No se pudo reanudar el SSE",
                extra={"event": "flet_resume_failed"},
                exc_info=True,
            )
        dispatcher.submit("resync", resync_effect)

    def on_app_lifecycle(event: ft.AppLifecycleStateChangeEvent) -> None:
        # PAUSE/HIDE/DETACH/INACTIVE -> flush cursor + sleep SSE; RESUME/SHOW/
        # RESTART -> foreground reconnect + resync. Unknown states are ignored.
        action = lifecycle_action(event.state)
        if action is LifecycleAction.PAUSE:
            cursor_writer.flush()
            page.run_task(pump.pause)
        elif action in (LifecycleAction.RESUME, LifecycleAction.RECONCILE):
            page.run_task(handle_foreground)

    page.on_disconnect = on_page_disconnect
    page.on_close = on_page_close
    page.on_connect = on_page_connect
    page.on_app_lifecycle_state_change = on_app_lifecycle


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
