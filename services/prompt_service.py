"""PromptService: execute OpenCode prompts, manage output, track state.

Architecture rationale:
  The old _process_prompt() was a 273-line monolithic function inside
  handlers/messages.py. It handled:
    - Session sync (JSON load/save, in-memory dicts)
    - Model resolution (3 fallback sources)
    - Subprocess execution (Popen, timeout, cancel)
    - Response formatting (filter, clean, escape, split)
    - Message delivery (send, edit, fallback)
    - Session ID capture

  This violated SRP (Single Responsibility Principle) and made the code
  untestable — you couldn't test the execution logic without a Telegram bot.

  PromptService solves this by:
    - Delegating session I/O to SessionStore
    - Delegating message delivery to a ChatView (frontend-agnostic)
    - Focusing ONLY on orchestration: build the command, run it,
      route the output to the right delivery method
    - Encapsulating process state (running tasks, cancel flags)

  Why a class?
    - Stateful: tracks running tasks per conversation_id
    - Injectable: SessionStore + AIProviderFactory in constructor;
      a per-conversation ChatView is passed to execute()
    - Testable: mock the backend and verify behavior

  Week 4: AIProviderFactory replaces direct AIBackend. Per-chat settings
  (provider, timeout, workdir) read from SessionStore. Factory resolves
  the correct backend per provider.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from core_config import (
    DEFAULT_MODEL,
    DEFAULT_SESSION_NAME,
    OPENCODE_TIMEOUT,
    PROGRESS_UPDATE_INTERVAL,
    normalize_max_concurrent_turns,
)
from services.agent_sessions import Message, MessagePart, is_valid_real_id
from services.chat_view import DeltaHandle, SessionBindable
from services.concurrency import (
    ConcurrencyPolicy,
    GlobalLimitPolicy,
    PerClientCapPolicy,
)
from services.effective_workdir import env_fallback_workdir
from services.frontend_gate import authorize_request
from services.session_store import SessionNotFoundError
from utils.logging import get_module_logger, log_exception

if TYPE_CHECKING:
    from services.ai_backend import AIBackend
    from services.ai_provider_factory import ProviderFactoryPort
    from services.chat_view import ChatView, ConversationKey, CoreStrings, ProgressHandle
    from services.effective_workdir import EffectiveWorkdir
    from services.frontend_gate import FrontendGate
    from services.opencode_server.client import OpenCodeServerClient
    from services.session_service import SessionService
    from services.session_store import SessionInfo, SessionStorePort

logger = get_module_logger(__name__)

#: Server status types that mean a turn is still in flight.
_BUSY_STATUSES = frozenset({"busy", "retry"})

#: Why a turn was rejected by the concurrency guard (R-LIMIT-01/02).
#:
#: An OPEN type on purpose: the built-in reasons are exported as the constants
#: below, but a NEW reason can be added by registering a copy builder on the
#: frontend side without editing a closed ``Literal`` here (OCP). The 409
#: contract values remain ``session_busy`` and ``concurrency_limit``.
BusyReason = str

#: The same session already holds a turn.
SESSION_BUSY: BusyReason = "session_busy"
#: The GLOBAL (or per-client sub-cap) concurrency budget is exhausted.
CONCURRENCY_LIMIT: BusyReason = "concurrency_limit"

#: Bounded hard-cleanup attempts for a stale/orphaned turn. A single accepted
#: A best-effort interrupt (``POST /api/session/{id}/interrupt``) is NOT proof of
#: idle: the server can keep reporting ``busy``
#: while the turn unwinds (or ignore the abort). Each attempt re-checks the
#: server status; a small linear backoff separates the retries.
DEFAULT_STALE_ABORT_ATTEMPTS = 3
DEFAULT_STALE_ABORT_BACKOFF_S = 1.0


def new_turn_id() -> str:
    """Return a fresh opaque turn identifier for traceability (R-RES-02).

    This is the SINGLE generator of turn ids shared by every transport: the API
    router seeds the in-flight view with it and ``InProcessGateway`` returns the
    core-produced id, so HTTP and in-process submissions report the same format
    (``turn_<16hex>``).
    """
    return f"turn_{uuid.uuid4().hex[:16]}"


class PromptAlreadyRunningError(Exception):
    """Raised when a prompt is already running for a session."""


@dataclass(frozen=True, slots=True)
class SessionTurnKey:
    """Identity of a *turn*: a client conversation plus a bot session name.

    ``ConversationKey`` alone identifies the CLIENT (its settings, auth and
    workdir ownership). A turn belongs to a bot SESSION (handle ``chat-N`` /
    ``default``), so every per-turn map is keyed by this pair (R-TURN-01/03).
    """

    conversation_id: ConversationKey
    session_name: str

    def __post_init__(self) -> None:
        """Reject a blank session handle at construction (F-P5)."""
        if not self.session_name or not self.session_name.strip():
            raise ValueError(
                "SessionTurnKey.session_name must be a non-empty, non-blank string"
            )


@dataclass(frozen=True, slots=True)
class TurnContext:
    """Immutable snapshot captured at submit time (R-TURN-03/04).

    It governs persistence, render and abort of the turn: a later switch of the
    active session, settings or workdir never mutates an in-flight turn. Settings
    stay client-level (K2) and are snapshotted here.
    """

    conversation_id: ConversationKey
    session_name: str
    real_id: str | None
    workdir: str | None
    model: str
    provider: str
    agent: str
    timeout: int | str
    turn_id: str | None = None

    def __post_init__(self) -> None:
        """Validate the frozen invariants at construction (F-P5)."""
        if not self.session_name or not self.session_name.strip():
            raise ValueError(
                "TurnContext.session_name must be a non-empty, non-blank string"
            )
        if not self.model or not str(self.model).strip():
            raise ValueError("TurnContext.model must be a non-empty string")
        if (
            isinstance(self.timeout, (int, float))
            and not isinstance(self.timeout, bool)
            and self.timeout <= 0
        ):
            raise ValueError("TurnContext.timeout must be positive")


@dataclass(frozen=True)
class ReconcileResult:
    """Outcome of a server-side state reconciliation.

    ``busy`` is the LOCAL truth to cache after a hard cleanup. A stale busy turn
    (server busy, no local task) is aborted AND the server status re-checked; if
    it does not go idle after the bounded retries the local flag is RESET anyway
    (never keep the UI busy forever) and the residual server state is logged as
    an ERROR. So a stale/orphaned turn is never left blocking the UI.
    """

    session_id: str | None = None
    server_status: str | None = None
    aborted_stale: bool = False
    busy: bool = False


@dataclass(frozen=True)
class SubmissionResult:
    """Outcome of :meth:`PromptService.submit` (G2, R-CORE-01).

    ``accepted`` is False when the gate denied the request or the session is
    genuinely busy after reconciliation. ``busy`` distinguishes the busy case
    from a denial so a frontend can keep its existing busy-notice behavior;
    ``reconcile`` carries that server truth so the copy stays identical.
    """

    accepted: bool
    busy: bool = False
    session_id: str | None = None
    server_status: str | None = None
    aborted_stale: bool = False
    reconcile: ReconcileResult | None = None
    turn_id: str | None = None
    #: When ``busy`` is True, the machine reason for the rejection (P2):
    #: ``"session_busy"`` (same session already running) or
    #: ``"concurrency_limit"`` (distinct-session limit reached). ``None`` for a
    #: non-busy result (and for old callers that only set ``busy=True``).
    reason: BusyReason | None = None


class PromptService:
    """Orchestrate the lifecycle of an OpenCode prompt execution.

    Responsibilities:
      1. Check if a prompt is already running (no double-execution)
      2. Resolve model + session from SessionStore
      3. Build and execute the opencode CLI command
      4. Capture the session ID on first run
      5. Format and deliver the response via a ChatView
      6. Track prompt counts
      7. Support cancellation

    The frontend is abstracted behind ``ChatView``: this service never
    imports PTB and never touches a ``message_id``.
    """

    def __init__(
        self,
        session_store: SessionStorePort,
        provider_factory: ProviderFactoryPort,
        *,
        effective_workdir: EffectiveWorkdir | None = None,
        session_service: SessionService | None = None,
        server_client: OpenCodeServerClient | None = None,
        stale_abort_attempts: int = DEFAULT_STALE_ABORT_ATTEMPTS,
        stale_abort_backoff_s: float = DEFAULT_STALE_ABORT_BACKOFF_S,
        max_concurrent_turns: int = 1,
        parallel_enabled: bool = False,
        per_client_max_turns: int | None = None,
        concurrency_policy: ConcurrencyPolicy | None = None,
    ) -> None:
        self._store = session_store
        self._factory = provider_factory
        # Injected by ``build_prompt_stack``. Optional only so unit tests can
        # build a PromptService in isolation; production always passes it.
        self._effective_workdir = effective_workdir
        # SS-01: ensures a bot session exists BEFORE the first prompt so the
        # OpenCode ``real_id`` it returns has somewhere to be persisted.
        self._session_service = session_service
        # Resilience: the SERVER is the source of truth for the busy state. The
        # client is ``None`` with the CLI backend (or when reconciling is not
        # supported), in which case in-memory state is all we have.
        self._server_client = server_client
        # Bounded hard-cleanup of a stale turn: attempts are re-checked against
        # the server status and separated by a small linear backoff.
        self._stale_abort_attempts = max(1, stale_abort_attempts)
        self._stale_abort_backoff_s = max(0.0, stale_abort_backoff_s)

        # Effective concurrency policy (P1b). ``server`` admits up to the
        # process-wide GLOBAL limit of DISTINCT sessions; ``cli`` is serial (1).
        # Normalize through the single shared clamp (R-LIMIT-01).
        self._effective_global_limit = normalize_max_concurrent_turns(
            max_concurrent_turns
        )
        self._parallel_enabled = parallel_enabled

        # Admission is delegated to an injectable policy (OCP). The default is
        # the GLOBAL limit; the optional per-client sub-cap is layered as a
        # decorator so it is enabled/removed by wiring, never by editing this
        # service (R-LIMIT-06). A caller can also inject a completely different
        # policy without touching PromptService.
        if concurrency_policy is not None:
            self._concurrency_policy: ConcurrencyPolicy = concurrency_policy
        else:
            base_policy: ConcurrencyPolicy = GlobalLimitPolicy(
                self._effective_global_limit
            )
            if per_client_max_turns is not None:
                base_policy = PerClientCapPolicy(base_policy, per_client_max_turns)
            self._concurrency_policy = base_policy

        # P1 maps are keyed PER SESSION (SessionTurnKey), not per client, so a
        # turn belongs to the bot session that started it even when Flet
        # multiplexes every session under one ``flet:local`` key.
        self._running: dict[SessionTurnKey, asyncio.Task[Any]] = {}
        # Turns accepted by the guard but not yet registered in ``_running``
        # (the inline Flet path populates ``_running`` only once ``execute``
        # starts, after awaits). Reserved atomically with the guard so two
        # concurrent submits cannot both pass for the same slot (R-CONC-01).
        self._reserved: set[SessionTurnKey] = set()
        # Cancel flags (set by cancel() before the process terminates).
        self._cancel: set[SessionTurnKey] = set()
        # Turns aborted because the UI went away. Their exception is an
        # EXPECTED abort, so it is logged as INFO (prompt_aborted), never as a
        # real prompt_error.
        self._disconnect_aborted: set[SessionTurnKey] = set()
        # Last server-reported busy state per session (resilience). Kept in sync
        # by ``reconcile`` so ``is_running`` reflects the server even after the
        # local task (and its memory) is gone.
        self._server_busy: dict[SessionTurnKey, bool] = {}
        # Per-session backend instances (F3). One session = one backend = one
        # process, so cancel(cid, name) can only ever touch that session's
        # process. Lifetime == the running prompt: created in execute(), dropped
        # in its finally. Bounded by concurrently running prompts.
        self._backends: dict[SessionTurnKey, AIBackend] = {}

    # ── Public API ──────────────────────────────────────────────────

    def is_running(self, conversation_id: ConversationKey, session_name: str) -> bool:
        """Check if THIS session's turn is executing.

        Derived from the SERVER's last known state as well as the local task:
        after a crash/restart the local task is gone, but a stale busy turn on
        the server must still be treated as running until it is aborted.
        """
        return self.is_local_running(conversation_id, session_name) or self._server_busy.get(
            SessionTurnKey(conversation_id, session_name), False
        )

    def is_local_running(self, conversation_id: ConversationKey, session_name: str) -> bool:
        """True only when THIS process owns a live task for the named session."""
        return SessionTurnKey(conversation_id, session_name) in self._running

    def running_sessions(self, conversation_id: ConversationKey) -> frozenset[str]:
        """Names of this client's sessions that are running (local or server)."""
        names: set[str] = set()
        for key in self._running:
            if key.conversation_id == conversation_id:
                names.add(key.session_name)
        for key, busy in self._server_busy.items():
            if key.conversation_id == conversation_id and busy:
                names.add(key.session_name)
        return frozenset(names)

    def any_running(self, conversation_id: ConversationKey) -> bool:
        """True when ANY session of this client has a turn in flight."""
        return bool(self.running_sessions(conversation_id))

    def active_session_names(self, conversation_id: ConversationKey) -> frozenset[str]:
        """Names of this client's sessions with a running OR reserved turn.

        Unlike :meth:`running_sessions`, this also includes a just-accepted turn
        whose reservation has not yet registered its task (``_reserved``). It is
        the candidate set for ``workdir_peers`` so a reserved peer counts
        (R-WORKDIR-01).
        """
        return frozenset(key.session_name for key in self.active_keys(conversation_id))

    def active_keys(self, conversation_id: ConversationKey) -> set[SessionTurnKey]:
        """Session keys with a turn in flight for this client (truth union).

        A session is active when it has a local task (``_running``), the server
        reported it busy (``_server_busy``) or it holds a pending reservation
        (``_reserved``, accepted but not yet registered). Including the server
        truth means a stale server turn still occupies a slot until aborted.
        """
        active: set[SessionTurnKey] = {
            key for key in self._running if key.conversation_id == conversation_id
        }
        active.update(
            key
            for key, busy in self._server_busy.items()
            if key.conversation_id == conversation_id and busy
        )
        active.update(
            key for key in self._reserved if key.conversation_id == conversation_id
        )
        return active

    def active_turns(self, conversation_id: ConversationKey) -> int:
        """Number of this client's sessions with an active or reserved turn."""
        return len(self.active_keys(conversation_id))

    def _global_active_keys(self) -> set[SessionTurnKey]:
        """Process-wide union of every active turn across ALL sessions (P1b).

        The union of local tasks (``_running``), pending reservations
        (``_reserved``) and server-reported busy sessions (``_server_busy`` where
        the flag is ``True``), independent of which frontend (API/Telegram/Flet)
        started the turn. Counting ONLY ``is True`` means a stale entry
        reconciled back to idle never over-counts or blocks another session
        (R-LIMIT-05). This is the ONE source reused by the gauge and the guard.
        """
        active: set[SessionTurnKey] = set(self._running) | set(self._reserved)
        active.update(key for key, busy in self._server_busy.items() if busy)
        return active

    def total_active_turns(self) -> int:
        """Process-wide count of active turns across EVERY conversation.

        Backed by :meth:`_global_active_keys`, so the ``active_turns`` gauge stays
        process-wide even when Flet runs in-process (R-OBS-01 / R-LIMIT-05).
        """
        return len(self._global_active_keys())

    def _concurrency_guard(
        self, _conversation_id: ConversationKey, target: SessionTurnKey
    ) -> BusyReason | None:
        """Decide whether ``target`` may start now via the injected policy.

        The policy is evaluated over the GLOBAL active set (R-LIMIT-01/02), so
        the ceiling is shared by every client and session. The decision is
        synchronous so the caller can reserve the slot in the same event-loop
        tick (R-LIMIT-02). ``_conversation_id`` is kept for call-site
        compatibility; the policy is conversation-agnostic (the optional
        per-client sub-cap inspects ``target.conversation_id`` itself).
        """
        return self._concurrency_policy.evaluate(
            self._global_active_keys(), target
        )

    @property
    def max_concurrent_turns(self) -> int:
        """Effective GLOBAL limit for DISTINCT concurrent sessions (P1b)."""
        return self._effective_global_limit

    @property
    def parallel_enabled(self) -> bool:
        """True only on the ``server`` backend (``cli`` is serial)."""
        return self._parallel_enabled

    async def _capture_turn_context(
        self,
        conversation_id: ConversationKey,
        session_name: str,
        turn_id: str | None = None,
    ) -> TurnContext:
        """Snapshot everything a turn needs BEFORE it runs (R-TURN-03/04).

        Resolves the ORIGIN session by name (never ``active``), its ``real_id``,
        the client-level settings and the per-session effective workdir.

        An explicit, non-empty ``session_name`` MUST exist: an unknown handle
        raises :class:`SessionNotFoundError` instead of silently running the turn
        on the active session (F-P1 defense in depth). Only a missing/blank name
        falls back to (and ensures) the active session.
        """
        if session_name and session_name.strip():
            session: SessionInfo | None = await self._store.get_session(
                conversation_id, session_name
            )
            if session is None:
                raise SessionNotFoundError(session_name)
        else:
            session = None
            if self._session_service is not None:
                session = await self._session_service.ensure_active(conversation_id)
            if session is None:
                session = await self._store.get_active_session(conversation_id)

        resolved_name = session.name if session is not None else session_name
        origin_name = resolved_name.strip() or DEFAULT_SESSION_NAME
        real_id = session.real_id if session is not None else None
        model = await self._store.get_model(conversation_id)
        if not model or not str(model).strip():
            # F-P5: TurnContext rejects an empty model; fall back to the default.
            model = DEFAULT_MODEL
        provider = await self._store.get_chat_setting(conversation_id, "provider", "opencode")
        agent = await self._store.get_chat_setting(
            conversation_id, "agent", "sdd-orchestrator"
        )
        timeout = await self._store.get_chat_setting(
            conversation_id, "timeout", OPENCODE_TIMEOUT
        )
        if (
            isinstance(timeout, (int, float))
            and not isinstance(timeout, bool)
            and timeout <= 0
        ):
            # F-P5: a non-positive timeout is invalid; fall back to the default.
            timeout = OPENCODE_TIMEOUT
        workdir = await self._resolve_workdir_for(conversation_id, origin_name)
        return TurnContext(
            conversation_id=conversation_id,
            session_name=origin_name,
            real_id=real_id,
            workdir=workdir,
            model=model,
            provider=provider,
            agent=agent,
            timeout=timeout,
            turn_id=turn_id or new_turn_id(),
        )

    async def submit_active(
        self,
        conversation_id: ConversationKey,
        prompt_text: str,
        view: ChatView,
        *,
        gate: FrontendGate | None = None,
        handler: str = "submit_active",
        background: bool = False,
    ) -> SubmissionResult:
        """Submit a prompt to the client's ACTIVE session via :meth:`submit`.

        Single convenience seam for frontends that do not resolve the session
        themselves (Telegram text/voice/open). It ONLY resolves the active
        handle and DELEGATES: authorize -> capture -> reconcile -> guard ->
        execute all live in :meth:`submit`, so the frontend never re-implements
        a phase (R-PIPE-01). A blank name (no active session yet) bootstraps the
        default session inside ``submit``'s capture step.

        ``gate`` defaults to ``None`` because the PTB ``@authorized`` decorator
        already authenticated the request.
        """
        session = await self._store.get_active_session(conversation_id)
        session_name = session.name if session is not None else ""
        return await self.submit(
            conversation_id,
            session_name,
            prompt_text,
            view,
            gate=gate,
            handler=handler,
            background=background,
        )

    async def submit(
        self,
        conversation_id: ConversationKey,
        session_name: str,
        prompt_text: str,
        view: ChatView,
        *,
        gate: FrontendGate | None = None,
        handler: str = "submit",
        background: bool = False,
        turn_id: str | None = None,
    ) -> SubmissionResult:
        """Single entry point: authorize → capture → reconcile → guard → execute.

        Encapsulates the whole pre-send sequence so every frontend shares ONE
        path (G2, R-CORE-01). The ORIGIN context is captured FIRST, then the
        target session is reconciled (hard-cleaning an orphan) and the
        concurrency guard is applied before any execution.
        """
        if gate is not None and not authorize_request(gate, conversation_id, handler):
            return SubmissionResult(accepted=False)

        # Capture the origin context FIRST: everything below uses this snapshot,
        # so a switch while reconcile/execute runs cannot re-attribute the turn.
        ctx = await self._capture_turn_context(conversation_id, session_name, turn_id)

        result = await self.reconcile(conversation_id, ctx.session_name)
        if result.busy:
            # The named session is genuinely busy on the server: same-session
            # rejection (R-CONC-01 / R-API-08).
            return SubmissionResult(
                accepted=False,
                busy=True,
                reason=SESSION_BUSY,
                session_id=result.session_id,
                server_status=result.server_status,
                aborted_stale=result.aborted_stale,
                reconcile=result,
                turn_id=ctx.turn_id,
            )

        key = SessionTurnKey(conversation_id, ctx.session_name)
        # Guard + reserve in the SAME tick (no await between them) so two
        # concurrent submits can never both claim the last slot (R-CONC-01).
        reason = self._concurrency_guard(conversation_id, key)
        if reason is not None:
            return SubmissionResult(
                accepted=False,
                busy=True,
                reason=reason,
                session_id=result.session_id,
                server_status=result.server_status,
                aborted_stale=result.aborted_stale,
                reconcile=result,
                turn_id=ctx.turn_id,
            )
        self._reserved.add(key)

        reconciled = SubmissionResult(
            accepted=True,
            session_id=result.session_id,
            server_status=result.server_status,
            aborted_stale=result.aborted_stale,
            reconcile=result,
            turn_id=ctx.turn_id,
        )

        if not background:
            try:
                await self.execute(ctx, prompt_text, view)
            finally:
                # ``execute`` releases the reservation in its own ``finally``;
                # this is the defensive release for a failure before that block.
                self._reserved.discard(key)
            return reconciled

        task = asyncio.create_task(self.execute(ctx, prompt_text, view))
        # Register BEFORE the task starts so ``is_running``/``cancel`` see it
        # immediately. ``execute`` recognizes its own task (identity check) and
        # does not treat this pre-registration as a double execution.
        self._running[key] = task

        def _on_done(done: asyncio.Task[Any]) -> None:
            self._clear_background_task(key, done)

        task.add_done_callback(_on_done)
        return reconciled

    def _clear_background_task(
        self, key: SessionTurnKey, task: asyncio.Task[Any]
    ) -> None:
        """Consume a background task outcome and drop a stale registration.

        ``execute`` already pops ``_running`` and releases ``_reserved`` in its
        ``finally``; this is the safety net for a failure that happens before
        that block (a store error) and it retrieves the exception so asyncio
        never warns about an un-awaited task.
        """
        if self._running.get(key) is task:
            self._running.pop(key, None)
        self._reserved.discard(key)
        if not task.cancelled():
            task.exception()

    async def reconcile(
        self, conversation_id: ConversationKey, session_name: str
    ) -> ReconcileResult:
        """Reconcile the NAMED session with the SERVER's session status.

        The memory (``_running``) is lost on a crash/restart, so the server is
        asked whether the session is still busy. When it is busy but no local
        task owns it, the turn is an orphan: it is aborted so the next prompt is
        not queued/frozen behind it.
        """
        key = SessionTurnKey(conversation_id, session_name)
        session = await self._store.get_session(conversation_id, session_name)
        if session is None or not session.real_id:
            self._server_busy.pop(key, None)
            return ReconcileResult()

        session_id = session.real_id
        # A reserved-but-not-yet-registered turn counts as local running: it is
        # an accepted turn of THIS session, never a stale orphan to abort
        # (R-CANCEL-02).
        local_running = self.is_local_running(
            conversation_id, session_name
        ) or key in self._reserved
        if self._server_client is None:
            self._server_busy[key] = local_running
            return ReconcileResult(session_id=session_id, busy=local_running)

        workdir = await self._resolve_workdir_for(conversation_id, session_name)
        try:
            status = await self._server_client.get_session_status(session_id, directory=workdir)
        except Exception as exc:
            # Never let a status probe break the UI; keep the local truth.
            logger.warning(
                "No se pudo consultar el estado de la sesión; se usa el estado local",
                extra={
                    "event": "opencode_reconcile_status_failed",
                    "session_id": session_id,
                    "session_name": session_name,
                    "error_type": type(exc).__name__,
                },
            )
            self._server_busy[key] = local_running
            return ReconcileResult(session_id=session_id, busy=local_running)

        busy = status in _BUSY_STATUSES
        aborted = False
        if busy and not local_running:
            # Orphaned turn: the UI is gone (or restarted) but the server keeps
            # the session busy forever. FORCE it idle — do not merely mark it.
            # ``_hard_cleanup_stale_turn`` aborts, RE-CHECKS the server status,
            # retries a bounded number of times and, if the server never goes
            # idle, resets the local flag so the UI is never stuck. Both the
            # startup reconcile and the pre-send reconcile go through here.
            aborted, busy = await self._hard_cleanup_stale_turn(session_id, workdir)

        self._server_busy[key] = busy
        logger.info(
            "Estado de sesión reconciliado con el servidor",
            extra={
                "event": "opencode_session_reconciled",
                "session_id": session_id,
                "session_name": session_name,
                "server_status": status,
                "local_running": local_running,
                "aborted_stale": aborted,
                "busy": busy,
            },
        )
        return ReconcileResult(
            session_id=session_id,
            server_status=status,
            aborted_stale=aborted,
            busy=busy,
        )

    async def _hard_cleanup_stale_turn(
        self, session_id: str, workdir: str | None
    ) -> tuple[bool, bool]:
        """FORCE an orphaned turn idle, re-checking the server after each abort.

        A successful interrupt request only means it was ACCEPTED: the
        server can keep reporting ``busy`` while the turn unwinds (or ignore the
        abort). Trusting that single reply is what left sessions stuck for hours
        (``aborted_stale=True`` yet busy until a manual restart). So after every
        abort the server STATUS IS RE-CHECKED and the abort retried a bounded
        number of times with a small linear backoff.

        Returns ``(aborted, busy)`` where ``busy`` is the LOCAL truth to cache.
        When the server never confirms ``idle`` the local flag is RESET to False
        anyway — the UI must never stay stuck — and the residual server state is
        logged as an ERROR (the one place this resilience layer reports a real
        failure).
        """
        aborted = False
        last_status: str | None = None
        for attempt in range(1, self._stale_abort_attempts + 1):
            if await self._abort_session(session_id, workdir):
                aborted = True
            last_status = await self._probe_status(session_id, workdir)
            if last_status is not None and last_status not in _BUSY_STATUSES:
                return aborted, False
            if attempt < self._stale_abort_attempts:
                await asyncio.sleep(self._stale_abort_backoff_s * attempt)

        logger.error(
            "El turno huérfano sigue ocupado tras el abort; se resetea el estado local",
            extra={
                "event": "opencode_stale_abort_failed",
                "session_id": session_id,
                "server_status": last_status,
                "abort_attempts": self._stale_abort_attempts,
                "aborted": aborted,
            },
        )
        return aborted, False

    async def _probe_status(self, session_id: str, workdir: str | None) -> str | None:
        """Best-effort status re-check; ``None`` means "could not confirm"."""
        if self._server_client is None:
            return None
        try:
            return await self._server_client.get_session_status(session_id, directory=workdir)
        except Exception as exc:
            log_exception(
                "opencode_reconcile_status_recheck_failed",
                module=__name__,
                level=logging.DEBUG,
                session_id=session_id,
                error_type=type(exc).__name__,
            )
            return None

    async def abort_session(
        self, conversation_id: ConversationKey, session_name: str
    ) -> bool:
        """Best-effort abort of the NAMED session's turn on the server.

        Returns True when the abort was requested. Used on disconnect so a
        closing UI does not leave a busy turn behind.
        """
        if self._server_client is None:
            return False
        session = await self._store.get_session(conversation_id, session_name)
        if session is None or not session.real_id:
            return False
        workdir = await self._resolve_workdir_for(conversation_id, session_name)
        aborted = await self._abort_session(session.real_id, workdir)
        if aborted:
            self._server_busy[SessionTurnKey(conversation_id, session_name)] = False
        return aborted

    async def abort_on_disconnect(
        self, conversation_id: ConversationKey, session_name: str
    ) -> bool:
        """Handle the UI going away: stop that SESSION's turn AND clear the server.

        A hard disconnect may end the event loop before the backend's scheduled
        abort runs, so the session is aborted directly here as well. Idempotent:
        aborting an already idle session is a harmless no-op.

        This is an EXPECTED user action, so it is logged at INFO as
        ``prompt_aborted`` (reason=disconnect) — the ERROR stream stays reserved
        for real prompt failures (``prompt_error``).
        """
        from utils.logging import mask_conversation_key

        key = SessionTurnKey(conversation_id, session_name)
        was_running = self.is_local_running(conversation_id, session_name)
        if was_running:
            # Mark BEFORE cancelling: the prompt task may unwind and raise; that
            # exception must be classified as an expected abort, not a failure.
            self._disconnect_aborted.add(key)
            self.cancel(conversation_id, session_name)
        aborted = await self.abort_session(conversation_id, session_name)
        if was_running or aborted:
            logger.info(
                "Turno abortado por desconexión de la interfaz",
                extra={
                    "event": "prompt_aborted",
                    "reason": "disconnect",
                    "chat_id_masked": mask_conversation_key(conversation_id),
                    "session_name": session_name,
                    "aborted_server": aborted,
                },
            )
        return aborted

    async def load_server_history(
        self,
        conversation_id: ConversationKey,
        session_name: str,
        *,
        limit: int = 50,
    ) -> list[Message] | None:
        """Fetch the REAL history for the NAMED session from the server.

        ``None`` means "not available" (no server client or transport failure);
        a draft without a ``real_id`` returns ``[]`` — an empty conversation is
        legitimate, never an error (R-SESS-04).
        """
        if self._server_client is None:
            return None
        session = await self._store.get_session(conversation_id, session_name)
        if session is None or not session.real_id:
            return []
        workdir = await self._resolve_workdir_for(conversation_id, session_name)
        try:
            raw = await self._server_client.get_messages(
                session.real_id, limit=limit, directory=workdir
            )
        except Exception as exc:
            logger.warning(
                "No se pudo cargar el historial desde el servidor",
                extra={
                    "event": "opencode_history_sync_failed",
                    "session_id": session.real_id,
                    "session_name": session_name,
                    "error_type": type(exc).__name__,
                },
            )
            return None
        return _messages_from_server(raw)

    async def _resolve_workdir_for(
        self, conversation_id: ConversationKey, session_name: str
    ) -> str | None:
        if self._effective_workdir is None:
            return None
        try:
            resolved = await self._effective_workdir.resolve_for(conversation_id, session_name)
        except Exception:
            log_exception(
                "resilience_workdir_resolve_failed",
                module=__name__,
                level=logging.DEBUG,
            )
            return None
        return str(resolved.path)

    async def _abort_session(self, session_id: str, workdir: str | None) -> bool:
        if self._server_client is None:
            return False
        try:
            return await self._server_client.abort(session_id, directory=workdir)
        except Exception:
            log_exception(
                "opencode_resilience_abort_failed",
                module=__name__,
                level=logging.WARNING,
                session_id=session_id,
            )
            return False

    def cancel(self, conversation_id: ConversationKey, session_name: str) -> bool:
        """Request cancellation of the NAMED session's running prompt.

        Returns True if there was a prompt to cancel, False otherwise.
        Cancellation is asynchronous — the prompt may take a moment to actually
        stop after this returns.
        """
        key = SessionTurnKey(conversation_id, session_name)
        if key not in self._running:
            # A turn reserved by ``submit`` but not yet registered in
            # ``_running`` still exists: flag it so ``execute`` aborts as soon
            # as it starts (R-CANCEL-01). Return True — there IS a turn.
            if key in self._reserved:
                self._cancel.add(key)
                return True
            return False
        self._cancel.add(key)
        # F3: cancel ONLY this session's backend. Never touch another session's
        # process.
        backend = self._backends.get(key)
        if backend is not None:
            try:
                backend.cancel()
            except Exception as e:
                log_exception(
                    "backend_cancel_failed",
                    module=__name__,
                    level=logging.WARNING,
                    error_type=type(e).__name__,
                )
        return True

    async def increment_prompt_count(
        self, conversation_id: ConversationKey, session_name: str
    ) -> int:
        """Increment the ORIGIN session's prompt count (not the active one)."""
        try:
            return await self._store.increment_prompt_count_for(
                conversation_id, session_name
            )
        except Exception as e:
            logger.warning(
                "Failed to increment prompt count",
                extra={
                    "event": "prompt_count_error",
                    "chat_id": conversation_id,
                    "session_name": session_name,
                    "error_type": type(e).__name__,
                },
                exc_info=True,
            )
            return 0

    async def execute(
        self,
        ctx: TurnContext,
        prompt_text: str,
        view: ChatView,
    ) -> str:
        """Execute a prompt for the captured turn context.

        The context is FROZEN: persistence, render and abort use ``ctx`` only,
        never the (possibly switched) active session. Logs carry
        ``session_name``/``session_id``/``turn_id`` for traceability (R-RES-02).

        Returns the raw stdout output from OpenCode.

        Raises:
            PromptAlreadyRunningError: if this session already has a running prompt.
        """
        from utils.logging import mask_conversation_key

        conversation_id = ctx.conversation_id
        session_name = ctx.session_name
        key = SessionTurnKey(conversation_id, session_name)

        current = asyncio.current_task()
        if key in self._running and self._running[key] is not current:
            raise PromptAlreadyRunningError(
                f"Session {session_name} already has a running prompt"
            )

        masked_cid = mask_conversation_key(conversation_id)
        start_time = time.monotonic()
        model = ctx.model
        trace: dict[str, Any] = {
            "session_name": session_name,
            "session_id": ctx.real_id,
            "turn_id": ctx.turn_id,
        }
        resolved_session_id: str | None = ctx.real_id

        def remember_session_id(session_id: str | None) -> None:
            """Track the ``ses_...`` created mid-turn and bind it to the view."""
            nonlocal resolved_session_id
            if not session_id or not is_valid_real_id(session_id):
                return
            if session_id == resolved_session_id:
                return
            resolved_session_id = session_id
            trace["session_id"] = session_id
            if isinstance(view, SessionBindable):
                try:
                    view.bind_session_id(session_id)
                except Exception:
                    logger.warning(
                        "Failed to bind created session id to view",
                        extra={
                            "event": "session_id_view_bind_failed",
                            "session_name": session_name,
                            "session_id": session_id,
                            "turn_id": ctx.turn_id,
                        },
                    )

        logger.info(
            "Prompt started",
            extra={
                "event": "prompt_start",
                "chat_id_masked": masked_cid,
                "model": model,
                **trace,
            },
        )

        try:
            task = asyncio.current_task()
            if task is not None:
                self._running[key] = task

            # Count the accepted turn ONCE, on acceptance (success or failure):
            # a failed turn still counts so its draft is never pruned (R-SESS-03).
            await self.increment_prompt_count(conversation_id, session_name)

            self._log_prompt(conversation_id, prompt_text, model)

            # 2. Open the "Processing..." placeholder. The VIEW owns the text
            # (strings.processing); the core passes no copy (item 4).
            handle = await view.start_progress()

            # F3: one backend instance per session, created before the ticker
            # decision so a live-progress backend can replace the ticker.
            backend = await self._create_backend(key, ctx.provider)
            live_progress = getattr(backend, "supports_live_progress", False)
            # Additive delta seam: only live backends receive ``on_delta`` AND
            # only when the progress handle actually implements ``DeltaHandle``
            # (older frontends/doubles keep working untouched).
            on_delta: Callable[[str], Awaitable[None]] | None = (
                handle.delta
                if live_progress and isinstance(handle, DeltaHandle)
                else None
            )

            progress_task: asyncio.Task[Any] | None = None
            if not live_progress:
                progress_task = asyncio.create_task(self._update_progress(handle, view.strings))

            # Check if cancelled during setup (before backend execution)
            if key in self._cancel:
                # Stop the periodic updater BEFORE painting the terminal state.
                # Otherwise it would keep ticking and overwrite the cancelled
                # text with the elapsed-time progress text.
                if progress_task is not None:
                    await self._stop_progress(progress_task)
                await handle.error(view.strings.cancelled)
                return ""

            # 3. Execute OpenCode via AI backend
            try:
                result = await self._execute_prompt(
                    ctx,
                    prompt_text,
                    view.source_label,
                    backend=backend,
                    on_progress=handle.update if live_progress else None,
                    on_delta=on_delta,
                    on_session_id=remember_session_id,
                )
            except Exception as exc:
                # A typed backend failure (stream stalled, execution.failed, ...)
                # must replace the live placeholder instead of leaving it on
                # the processing text forever. The error is re-raised so the
                # caller logs it.
                with contextlib.suppress(Exception):
                    await handle.error(view.strings.error.format(error=exc))
                raise
            finally:
                if progress_task is not None:
                    await self._stop_progress(progress_task)

            # Persist the OpenCode session id BEFORE delivery: a cancelled or
            # failed delivery must never drop it. Idempotent with the sink.
            await self.persist_session_id(
                conversation_id,
                session_name,
                result.get("session_id"),
                turn_id=ctx.turn_id,
            )
            remember_session_id(result.get("session_id"))

            # 4. Deliver response
            await self._deliver_response(
                ctx, result, handle, view, session_id=resolved_session_id
            )

            stdout: str = result["stdout"]
            return stdout

        except Exception as exc:
            elapsed = time.monotonic() - start_time
            trace["session_id"] = resolved_session_id
            if key in self._disconnect_aborted:
                # The UI went away and we aborted on purpose. Any exception here
                # (a dead page rejecting the final edit, the aborted stream, ...)
                # is an EXPECTED abort, not a prompt failure: log INFO, and keep
                # ``prompt_error`` for real failures only.
                logger.info(
                    "Prompt abortado por desconexión de la interfaz",
                    extra={
                        "event": "prompt_aborted",
                        "reason": "disconnect",
                        "chat_id_masked": masked_cid,
                        "model": model,
                        "duration_s": round(elapsed, 3),
                        "error_type": type(exc).__name__,
                        **trace,
                    },
                )
            else:
                logger.error(
                    "Prompt failed",
                    extra={
                        "event": "prompt_error",
                        "chat_id_masked": masked_cid,
                        "model": model,
                        "duration_s": round(elapsed, 3),
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        **trace,
                    },
                )
            raise
        else:
            elapsed = time.monotonic() - start_time
            logger.info(
                "Prompt complete",
                extra={
                    "event": "prompt_complete",
                    "chat_id_masked": masked_cid,
                    "model": model,
                    "duration_s": round(elapsed, 3),
                    **trace,
                },
            )
        finally:
            self._running.pop(key, None)
            # Release the concurrency reservation (idempotent with submit's
            # defensive release). This is what frees the slot for the next turn.
            self._reserved.discard(key)
            self._cancel.discard(key)
            self._disconnect_aborted.discard(key)
            # The server reports idle (or will after the backend's abort); drop
            # the cached busy flag so the UI does not stay on the stop button.
            self._server_busy.pop(key, None)
            # Release this session's backend so the instance count stays bounded
            # by live executions (F3). The process is already gone by now; the
            # object holds no state worth keeping.
            self._backends.pop(key, None)

    # ── Internal: AI backend execution ──────────────────────────────

    async def _create_backend(
        self, key: SessionTurnKey, provider: str
    ) -> AIBackend:
        """Build a fresh backend for this session and cache it under its key.

        F3: one backend instance per session. Stored BEFORE the cancel check so a
        cancel arriving during setup targets *this* session's backend (and, if
        the process has not started yet, at worst cancels a process-less
        instance — a harmless no-op). The provider comes from the frozen
        ``TurnContext`` (never re-read from the live settings).
        """
        backend = self._factory.create(provider)
        self._backends[key] = backend
        return backend

    async def _execute_prompt(
        self,
        ctx: TurnContext,
        prompt: str,
        source_label: str = "",
        *,
        backend: AIBackend,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        on_session_id: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute the prompt using ONLY the frozen :class:`TurnContext`.

        Model, provider, agent, timeout, workdir and ``real_id`` all come from
        the context snapshot; a settings/session change during the turn cannot
        alter it (R-TURN-03/04).

        Returns a dict with keys: stdout, stderr, returncode, cancelled.
        """
        key = SessionTurnKey(ctx.conversation_id, ctx.session_name)
        workdir = ctx.workdir
        if workdir is None:
            workdir = str(env_fallback_workdir())

        # Install the early-persist sink so the id is stored the instant the
        # backend creates the session (a cancelled turn must not lose it).
        self._install_session_id_sink(backend, ctx, on_captured=on_session_id)

        # Check if cancelled during setup (before subprocess)
        if key in self._cancel:
            return {
                "stdout": "",
                "stderr": "",
                "returncode": 0,
                "cancelled": True,
                "session_id": None,
                "permission_reply_not_accepted": False,
            }

        # ``on_progress``/``on_delta`` are only forwarded when not None so
        # older test doubles/fakes without the keyword keep working and the
        # CLI backend never receives a delta callback.
        if on_progress is None and on_delta is None:
            result = await backend.execute(
                prompt=prompt,
                model=ctx.model,
                session_id=ctx.real_id,
                agent=ctx.agent,
                workdir=str(workdir),
                source_label=source_label,
                timeout=cast("float | None", ctx.timeout),
            )
        elif on_delta is None:
            result = await backend.execute(
                prompt=prompt,
                model=ctx.model,
                session_id=ctx.real_id,
                agent=ctx.agent,
                workdir=str(workdir),
                source_label=source_label,
                timeout=cast("float | None", ctx.timeout),
                on_progress=on_progress,
            )
        elif on_progress is None:
            result = await backend.execute(
                prompt=prompt,
                model=ctx.model,
                session_id=ctx.real_id,
                agent=ctx.agent,
                workdir=str(workdir),
                source_label=source_label,
                timeout=cast("float | None", ctx.timeout),
                on_delta=on_delta,
            )
        else:
            result = await backend.execute(
                prompt=prompt,
                model=ctx.model,
                session_id=ctx.real_id,
                agent=ctx.agent,
                workdir=str(workdir),
                source_label=source_label,
                timeout=cast("float | None", ctx.timeout),
                on_progress=on_progress,
                on_delta=on_delta,
            )
        return {
            "stdout": result.stdout,
            "stderr": result.stderr,
            "returncode": result.returncode,
            "cancelled": key in self._cancel or result.cancelled,
            "session_id": result.session_id,
            "permission_reply_not_accepted": result.permission_reply_not_accepted,
        }

    def _install_session_id_sink(
        self,
        backend: AIBackend,
        ctx: TurnContext,
        *,
        on_captured: Callable[[str], None] | None = None,
    ) -> None:
        """Wire the backend's early-persist hook when it supports one.

        Backends that can report the id before the turn ends (the server and
        the CLI) persist it through :meth:`persist_session_id`, attributed to
        the ORIGIN session in ``ctx``. Doubles without ``set_session_id_sink``
        are left untouched, so their behavior is unchanged.
        """
        from services.ai_backend import SessionIdSinkBackend

        if not isinstance(backend, SessionIdSinkBackend):
            return

        async def sink(session_id: str) -> None:
            if on_captured is not None:
                on_captured(session_id)
            await self.persist_session_id(
                ctx.conversation_id,
                ctx.session_name,
                session_id,
                turn_id=ctx.turn_id,
            )

        backend.set_session_id_sink(sink)

    # ── Internal: response delivery ─────────────────────────────────

    async def _deliver_response(
        self,
        ctx: TurnContext,
        result: dict[str, Any],
        handle: ProgressHandle,
        view: ChatView,
        *,
        session_id: str | None = None,
    ) -> None:
        """Format and send the OpenCode response, or show an error.

        UI copy comes exclusively from ``view.strings``. Rendering uses the
        ORIGIN ``TurnContext`` only (the view already belongs to that session).
        """
        from formatting.markdown import _assemble_response, clean_opencode_output

        strings = view.strings

        # Handle cancellation
        if result["cancelled"]:
            await handle.error(strings.cancelled)
            return

        # Handle hard errors (non-zero exit + empty stdout, or errors via stderr)
        has_error = result["returncode"] != 0 or (result["stderr"] and not result["stdout"].strip())
        if has_error:
            error_text = clean_opencode_output(
                result["stderr"] or result["stdout"] or "Unknown error"
            )
            await handle.error(strings.error.format(error=error_text[:500]))
            return

        # Process and format the response
        cleaned = clean_opencode_output(result["stdout"])
        response = _assemble_response(cleaned, result["stderr"])

        if not response.strip():
            if result["returncode"] != 0:
                response = strings.error_code_no_output.format(code=result["returncode"])
            else:
                response = strings.completed_no_output

        # A permission decision the server never accepted must be VISIBLE: the
        # agent may still be waiting, so a silent success marker would be a lie.
        not_accepted = bool(result.get("permission_reply_not_accepted"))
        if not_accepted:
            response = f"{response}\n\n{strings.permission_not_accepted_notice}"

        # Prepend new-session header for brand-new sessions (origin ctx)
        if ctx.real_id is None and ctx.session_name:
            response = strings.new_session.format(name=ctx.session_name) + response

        # Track whether we actually delivered content
        is_success = result["returncode"] == 0

        # Send formatted response via the view. ``response_sent`` is True
        # only when the WHOLE response reached the user (F8): a partially
        # delivered response is a failure for status purposes.
        response_sent = await view.send(response)

        from utils.logging import mask_conversation_key

        delivered_session_id = (
            session_id or result.get("session_id") or ctx.real_id
        )
        logger.info(
            "OpenCode response delivered",
            extra={
                "event": "opencode_response_delivered",
                "chat_id_masked": mask_conversation_key(ctx.conversation_id),
                "session_name": ctx.session_name,
                "session_id": delivered_session_id,
                "turn_id": ctx.turn_id,
                "response_length": len(response),
                "delivered": response_sent,
            },
        )

        # Always reach a terminal state — the placeholder must never be left
        # stuck on the processing text. Before F8, an undelivered response
        # called NEITHER finish NOR error, so the placeholder message lived
        # forever.
        if response_sent and is_success and not not_accepted:
            try:
                await handle.finish(strings.completed)
            except Exception:
                log_exception(
                    "completion_edit_failed",
                    module=__name__,
                    level=logging.DEBUG,
                )
        elif response_sent and not_accepted:
            await handle.error(strings.permission_not_accepted)
        elif not response_sent:
            await handle.error(strings.delivery_failed)
        else:
            # Defensive: a non-successful result that still delivered content.
            # Unreachable today (non-zero exit is handled above) but keeps the
            # placeholder from sticking if that changes.
            await handle.error(strings.error_code.format(code=result["returncode"]))

    async def persist_session_id(
        self,
        conversation_id: ConversationKey,
        session_name: str,
        real_id: str | None,
        *,
        turn_id: str | None = None,
    ) -> None:
        """Persist the real OpenCode session ID to its ORIGIN session (R-TURN-01/02).

        Attributed by ``session_name`` — never by "active at write time". The
        store write is idempotent and de-duplicated, so the early sink and the
        pre-delivery write are both harmless. ``session_id_captured`` is logged
        ONLY when the binding was actually written.
        """
        if not real_id:
            return

        if not is_valid_real_id(real_id):
            # F-P3: never persist a malformed id and never emit a false-positive
            # ``session_id_captured`` for it.
            logger.warning(
                "Ignoring malformed OpenCode session id",
                extra={
                    "event": "session_id_rejected",
                    "session_name": session_name,
                    "session_id": real_id,
                    "turn_id": turn_id,
                },
            )
            return

        bound = await self._store.update_session_id_for(
            conversation_id, session_name, real_id
        )
        if not bound:
            return

        from utils.logging import mask_conversation_key

        logger.info(
            "Captured OpenCode session ID",
            extra={
                "event": "session_id_captured",
                "chat_id_masked": mask_conversation_key(conversation_id),
                "session_name": session_name,
                "session_id": real_id,
                "turn_id": turn_id,
            },
        )

    # ── Internal: logging ───────────────────────────────────────────

    def _log_prompt(self, conversation_id: ConversationKey, prompt: str, model: str) -> None:
        """Log the incoming prompt (with credential redaction).

        Phase 2 logging: structured `event=prompt_received` with chat_id_masked,
        model, prompt_length, and (truncated) preview. Credentials in the
        prompt are replaced with `[REDACTED]` before logging.
        """
        from utils.logging import mask_conversation_key

        truncated = prompt[:100] + "..." if len(prompt) > 100 else prompt
        safe_prompt = truncated
        for pattern in ["sk-", "Bearer ", "-----BEGIN", "token=", "secret="]:
            if pattern.lower() in safe_prompt.lower():
                safe_prompt = "[REDACTED - possible credential]"
                break
        logger.info(
            "Prompt received",
            extra={
                "event": "prompt_received",
                "chat_id_masked": mask_conversation_key(conversation_id),
                "model": model,
                "prompt_length": len(prompt),
                "preview": safe_prompt,
            },
        )

    @staticmethod
    async def _stop_progress(progress_task: asyncio.Task[Any]) -> None:
        """Cancel the periodic progress updater and await its termination.

        Called on EVERY path that reaches a terminal state (normal
        completion and the pre-execution cancel early return) so a stray
        ``update()`` can never overwrite the terminal cancelled/completed text.
        """
        progress_task.cancel()
        # Cancelled by us on purpose — collecting the CancelledError is
        # expected, not an error.
        with contextlib.suppress(asyncio.CancelledError):
            await progress_task

    async def _update_progress(self, handle: ProgressHandle, strings: CoreStrings) -> None:
        start = time.monotonic()
        try:
            while True:
                await asyncio.sleep(PROGRESS_UPDATE_INTERVAL)
                elapsed = int(time.monotonic() - start)
                await handle.update(strings.processing_elapsed.format(elapsed=elapsed))
        except asyncio.CancelledError:
            # _update_progress is the periodic "(Ns)" editor; cancel propagation
            # is how the prompt loop stops it — expected, not a failure.
            pass
        except Exception:
            log_exception(
                "progress_update_failed",
                module=__name__,
                level=logging.DEBUG,
            )


def _messages_from_server(raw: list[dict[str, Any]]) -> list[Message]:
    """Map normalized v2 history records to renderable ``Message``s.

    ``OpenCodeServerClient.get_messages`` normalizes ``GET /api/session/{id}/message``
    into neutral ``[{"info": {...}, "parts": [...]}]`` records; only ``text``
    parts of a message with a known role are visible. Reasoning, tool and step
    parts are intentionally dropped: they are not conversation turns.
    """
    messages: list[Message] = []
    for item in raw:
        info = item.get("info")
        if not isinstance(info, dict):
            continue
        role = info.get("role")
        if not isinstance(role, str) or not role:
            continue
        texts: list[str] = []
        parts: list[MessagePart] = []
        raw_parts = item.get("parts")
        if isinstance(raw_parts, list):
            for raw_part in raw_parts:
                if not isinstance(raw_part, dict) or raw_part.get("type") != "text":
                    continue
                text = raw_part.get("text")
                if isinstance(text, str) and text.strip():
                    texts.append(text)
                    parts.append(MessagePart(type="text", text=text))
        joined = "\n\n".join(texts)
        if not joined.strip():
            continue
        message_id = info.get("id")
        created = info.get("time")
        timestamp = 0
        if isinstance(created, dict):
            raw_created = created.get("created")
            if isinstance(raw_created, int):
                timestamp = raw_created
        messages.append(
            Message(
                id=message_id if isinstance(message_id, str) else "",
                role=role,
                text=joined,
                timestamp=timestamp,
                parts=tuple(parts),
            )
        )
    return messages
