"""
OpenCode Telegram Bot Bridge
Runs as a daemon on Windows, receives Telegram prompts and executes
them via OpenCode CLI. All MCPs and SDD orchestrator are available.
Supports model switching (/model), prompt cancellation (/cancel),
and enhanced session status (/status).
"""

import asyncio
import contextlib
import logging
import signal
import sys
import time
from datetime import UTC, datetime
from typing import Any

from telegram.error import NetworkError, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from core_config import (
    API_ENABLED,
    API_HOST,
    API_LOCK_PATH,
    API_PORT,
    DEFAULT_MODEL,
    EXPLORE_DB,
    OPENAI_API_KEY,
    OPENCODE_BACKEND,
    OPENCODE_TIMEOUT,
    OPENCODE_WORKDIR,
    setup_logger,
)
from telegram_config import (
    ALLOWED_CHAT_IDS,
    CONNECTIVITY_CHECK_INTERVAL,
    CONNECTIVITY_FIRST_CHECK_DELAY,
    CONTAINER_KEY,
    GATE_KEY,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_MAX_MESSAGE_LENGTH,
    load_telegram_config,
)

# FIRST action of the entry point: attach console + file handlers. Importing
# the library modules above has no logging side effects (config never calls
# setup_logger() at import), so this must happen before any code that logs.
setup_logger()

from frontends.telegram.adapter import TelegramAdapter  # noqa: E402
from frontends.telegram.container import AppContainer  # noqa: E402
from frontends.telegram.gate import TelegramGate  # noqa: E402
from frontends.telegram.message_sender import MessageSender  # noqa: E402
from frontends.telegram.permission_presenter import TelegramPermissionPresenter  # noqa: E402
from handlers.admin import session_preview_command, test_md_command  # noqa: E402
from handlers.ci import pr_command, update_command, wdir_command  # noqa: E402
from handlers.commands import (  # noqa: E402
    cancel_command,
    config_command,
    health_command,
    help_command,
    model_command,
    new_command,
    open_command,
    start_command,
    status_command,
)
from handlers.messages import handle_message, handle_voice  # noqa: E402
from handlers.permissions import permission_callback  # noqa: E402
from handlers.sessions import session_command  # noqa: E402
from services.composition import CoreStack, build_prompt_stack  # noqa: E402
from services.process_guard import (  # noqa: E402
    SessionStoreLockedError,
    SingleProcessGuard,
)
from services.server_lifecycle import (  # noqa: E402
    log_startup_failure,
    start_server_or_exit,
    stop_server_lifecycle,
)
from utils.logging import get_module_logger, log_exception  # noqa: E402

# Literal "bot" (not __name__): this module runs as "__main__", which would
# produce the unhelpful logger name "opencode_bot.__main__".
logger = get_module_logger("bot")


# ── Connection state tracking ──────────────────────────────────────────
class ConnectionState:
    """Tracks network connectivity to avoid spamming the terminal."""

    def __init__(self) -> None:
        self._connected: bool = True  # assume connected at startup
        self._consecutive_failures: int = 0
        self._first_failure_at: datetime | None = None

    def mark_failure(self, error: Exception) -> None:
        """Register a network failure and log appropriately."""
        self._consecutive_failures += 1
        if self._connected:
            self._connected = False
            self._first_failure_at = datetime.now(UTC)
            logger.warning("=" * 55)
            logger.warning("  ⚠️  CONEXIÓN PERDIDA — sin acceso a internet")
            logger.warning(f"  Motivo: {error.__class__.__name__}")
            logger.warning("  El bot reintentará automáticamente cuando vuelva la red.")
            logger.warning("  No es necesario reiniciar. 😌")
            logger.warning("=" * 55)
        # Every 10th retry, give a quiet ping so you know it's still trying
        elif self._consecutive_failures % 10 == 0:
            elapsed = ""
            if self._first_failure_at:
                delta = datetime.now(UTC) - self._first_failure_at
                mins = int(delta.total_seconds() // 60)
                elapsed = f" (~{mins} min sin conexión)"
            logger.info(
                f"  🔄 Reintentando conexión... (intento {self._consecutive_failures}){elapsed}"
            )

    def mark_recovery(self) -> None:
        """Register that connectivity has been restored."""
        if not self._connected:
            elapsed = ""
            if self._first_failure_at:
                delta = datetime.now(UTC) - self._first_failure_at
                mins = int(delta.total_seconds() // 60)
                secs = int(delta.total_seconds() % 60)
                elapsed = f" (tras {mins} min {secs} s)" if mins > 0 else f" (tras {secs} s)"
            logger.warning("=" * 55)
            logger.warning(f"  ✅ CONEXIÓN RESTABLECIDA{elapsed}")
            logger.warning("  El bot sigue funcionando normalmente.")
            logger.warning("=" * 55)
            self._connected = True
            self._consecutive_failures = 0
            self._first_failure_at = None


_connection_state = ConnectionState()


class _NetworkErrorFilter(logging.Filter):
    """Drops log records containing NetworkError/ConnectError tracebacks.

    Applied to the telegram.ext logger so that the library's internal
    retry-loop tracebacks never reach the console. Our ConnectionState
    handler shows clean banners instead.
    """

    _DROP_PATTERNS = (
        "NetworkError",
        "ConnectError",
        "getaddrinfo failed",
        "Failed run number",  # retry-loop debug spam
    )

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if any(p in msg for p in self._DROP_PATTERNS):
            return False
        # Also check exception info
        if record.exc_info and record.exc_info[1] is not None:
            ex_msg = str(record.exc_info[1])
            if any(p in ex_msg for p in ("NetworkError", "ConnectError", "getaddrinfo")):
                return False
        return True


def _suppress_network_tracebacks() -> None:
    """Suppress python-telegram-bot's noisy internal retry-loop logging.

    IMPORTANT: python-telegram-bot v22.7 uses `get_logger(__name__)` which
    transforms module paths (e.g. ``telegram.ext._updater`` →
    ``telegram.ext.Updater``, ``telegram.ext._utils.networkloop`` →
    ``telegram.ext``).  Targeting the raw module names does NOT work.
    """
    nf = _NetworkErrorFilter()

    # ── telegram.ext.Updater: source of "Exception happened while polling" ──
    # This logger writes at ERROR level via logger.exception() in
    # `default_error_callback` (_updater.py:371).  Must be CRITICAL
    # to suppress, but we also add the filter as a safety net.
    te_updater = logging.getLogger("telegram.ext.Updater")
    te_updater.setLevel(logging.CRITICAL)
    te_updater.addFilter(nf)

    # ── telegram.ext: parent logger used by network_retry_loop ──
    # The retry loop writes DEBUG-level "Failed run number … Retrying"
    # messages.  Set to WARNING to silence those while keeping real
    # errors visible.
    te_root = logging.getLogger("telegram.ext")
    te_root.setLevel(logging.WARNING)
    te_root.addFilter(nf)

    # ── httpx / httpcore noise ──
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


# ── Error handler ──────────────────────────────────────────────────────
async def error_handler(update: object | None, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Global error handler — shows clean terminal output for network issues."""

    error = context.error
    if error is None:
        return

    # ── Network errors: clean friendly message ──
    if isinstance(error, (NetworkError, TimedOut)):
        _connection_state.mark_failure(error)
        return  # don't re-raise; python-telegram-bot retries automatically

    # ── Any other error: log full traceback for debugging ──
    logger.error(
        "Exception while handling an update:",
        exc_info=context.error,
        extra={"event": "unhandled_exception"},
    )


# ── Connectivity monitor (background asyncio task, no extra deps) ──
async def _connectivity_monitor(
    app: Application[Any, Any, Any, Any, Any, Any],
    stop_event: asyncio.Event,
) -> None:
    """Background task: periodically pings Telegram to detect connection loss/recovery.

    Uses a simple asyncio loop instead of JobQueue to avoid the
    ``python-telegram-bot[job-queue]`` dependency (APScheduler).
    """
    await asyncio.sleep(CONNECTIVITY_FIRST_CHECK_DELAY)  # first check after 10s
    while not stop_event.is_set():
        try:
            await app.bot.get_me()
            _connection_state.mark_recovery()
        except (NetworkError, TimedOut):
            _connection_state.mark_failure(RuntimeError("sin conexión a internet"))
        except Exception as e:
            log_exception(
                "connectivity_check_error",
                module="bot",
                level=logging.DEBUG,
                error_type=type(e).__name__,
            )

        # Wait 30s between checks, checking stop_event every second
        for _ in range(CONNECTIVITY_CHECK_INTERVAL):
            if stop_event.is_set():
                return
            await asyncio.sleep(1)


def _log_bot_start() -> None:
    """Self-document the effective run mode at startup.

    The ``backend`` field makes the ``server``/``cli`` selection explicit so a
    silent revert to the rollback mode is visible without inferring it from
    indirect events (e.g. ``permission_presenter_skipped``).
    """
    logger.info(
        "Bot starting",
        extra={
            "event": "bot_start",
            "backend": OPENCODE_BACKEND,
            "workdir": OPENCODE_WORKDIR,
            "timeout": OPENCODE_TIMEOUT,
            "allowed_chats": len(ALLOWED_CHAT_IDS),
            "default_model": DEFAULT_MODEL,
        },
    )


def build_application() -> Application[Any, Any, Any, Any, Any, Any]:
    """Build and configure the Application without running it."""

    # ── Suppress python-telegram-bot's internal traceback spam ──
    # When the network drops, the library's network_retry_loop logs a
    # full traceback on every retry. We handle it cleanly in our error_handler.
    _suppress_network_tracebacks()

    _log_bot_start()
    logger.info("Workdir: %s", OPENCODE_WORKDIR)
    logger.info("Timeout: %ds", OPENCODE_TIMEOUT)
    logger.info("Allowed chats: %d", len(ALLOWED_CHAT_IDS))

    application = Application.builder().token(TELEGRAM_BOT_TOKEN).build()

    # ── Register our clean error handler ──
    application.add_error_handler(error_handler)

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("new", new_command))
    application.add_handler(CommandHandler("model", model_command))
    application.add_handler(CommandHandler("config", config_command))
    application.add_handler(CommandHandler("health", health_command))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CommandHandler("session_preview", session_preview_command))
    application.add_handler(CommandHandler("session", session_command))
    application.add_handler(CommandHandler("open", open_command))
    application.add_handler(CommandHandler("test_md", test_md_command))
    application.add_handler(CommandHandler("pr", pr_command))
    application.add_handler(CommandHandler("update", update_command))
    application.add_handler(CommandHandler("wdir", wdir_command))
    # Permission buttons (built by TelegramPermissionPresenter). The pattern
    # matches only our callback_data, so no other callback is intercepted.
    application.add_handler(CallbackQueryHandler(permission_callback, pattern=r"^perm:"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(MessageHandler(filters.VOICE, handle_voice))

    if not OPENAI_API_KEY:
        logger.warning(
            "Voice handler registered but OPENAI_API_KEY is not set — "
            "voice transcription will be skipped."
        )

    return application


def _start_api(core: CoreStack) -> asyncio.Task[None] | None:
    """Start the embedded HTTP/SSE API on the CURRENT loop iff enabled (7.2).

    ``API_ENABLED`` is OFF by default, so with the default configuration this is
    a no-op and PTB behaves exactly as before. When enabled, uvicorn runs as an
    ``asyncio.Task`` on the same loop as the bot (O12, R-RES-01).

    ``api.main`` (which pulls in ``fastapi``/``uvicorn``) is imported LAZILY
    here, only after the enabled check, so importing ``bot`` with the API off
    never loads the HTTP stack (R-LAZY-01/02).
    """
    if not API_ENABLED:
        logger.info("Embedded API disabled", extra={"event": "api_disabled"})
        return None
    from api import main as api_main

    logger.info(
        "Starting embedded API on the bot loop",
        extra={"event": "api_start", "host": API_HOST, "port": API_PORT},
    )
    return api_main.install_api_on_loop(core)


async def _stop_api(api_task: asyncio.Task[None] | None) -> None:
    """Cancel and await the embedded API task on shutdown (task 7.2).

    The import is deferred to match ``_start_api``: a bot that never enabled the
    API reaches here with ``api_task is None`` and never touches ``api.main``.
    """
    if api_task is None:
        return
    from api import main as api_main

    await api_main.stop_api(api_task)
    logger.info("Embedded API stopped", extra={"event": "api_stop"})


async def run_bot() -> None:
    """Run the bot with proper signal handling for clean shutdown.

    Week 3 refactor: AIBackend + BotPort protocols introduced.
    AppContainer injected via app.bot_data[CONTAINER_KEY] (DI).
    Handlers access services via _get_container(context).
    """
    # Explicit fail-fast (moved out of the old import-time config): validate
    # TELEGRAM ALLOWED_CHAT_IDS before building/polling the app.
    load_telegram_config()

    app = build_application()

    # Auth seam: ``@authorized`` reads this SAME gate from bot_data, so the
    # allow-list check has one source of truth (item 5).
    app.bot_data[GATE_KEY] = TelegramGate(ALLOWED_CHAT_IDS)

    await app.initialize()
    await app.start()

    # ── Single-process guard (Phase 7 / G8, R-RES-02) ──
    # Acquire BEFORE building the core, because constructing the SessionStore is
    # the first touch of sessions.json. A second process (bot.py + api_main.py)
    # gets a clean ``session_store_locked`` failure instead of corrupting state.
    guard = SingleProcessGuard(API_LOCK_PATH)
    try:
        guard.acquire()
    except SessionStoreLockedError as exc:
        logger.critical(
            str(exc),
            extra={"event": "session_store_locked", "lock_path": API_LOCK_PATH},
        )
        await app.stop()
        await app.shutdown()
        raise SystemExit(1) from None

    # ── Build the shared, frontend-agnostic core graph ──
    # Composition root extracted to services/composition.py (Fase A): a second
    # frontend (Flet) reuses this EXACT wiring. start_time now lives in
    # CoreStack so both frontends share uptime semantics.
    core = build_prompt_stack()

    # ── Embedded HTTP/SSE API on the SAME loop (Phase 7 / O12, R-RES-01) ──
    # OFF by default; when enabled, uvicorn runs as a task next to PTB.
    api_task = _start_api(core)

    # ── Permission UI wiring (Phase 4) ──
    # The router only exists in server mode. With OPENCODE_BACKEND=cli it is
    # None, so no presenter is registered and a stale button click answers
    # "Ya fue resuelto" (nothing can be pending).
    if core.permission_router is not None:
        core.permission_router.add_presenter(TelegramPermissionPresenter(app.bot, ALLOWED_CHAT_IDS))
        logger.info(
            "Telegram permission presenter registered",
            extra={
                "event": "permission_presenter_registered",
                "backend": core.backend,
                "chats": len(ALLOWED_CHAT_IDS),
            },
        )
    else:
        logger.info(
            "Permission presenter skipped (backend=%s)",
            core.backend,
            extra={"event": "permission_presenter_skipped", "backend": core.backend},
        )

    # ── Telegram-specific adapters + DI payload ──
    # Only the PTB transport pieces stay here; the provider registration and
    # the SessionStore/PromptService wiring moved into build_prompt_stack().
    bot_port = TelegramAdapter(app.bot)
    message_sender = MessageSender(bot_port, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)

    # ── Per-chat gateway factory (P2) ───────────────────────────────
    # The ONLY adapter that knows the core: handlers depend on the GatewayClient
    # seam (DIP), so a second frontend reuses the contract without touching the
    # handlers. Imported lazily so importing ``bot`` (API off) never pulls the
    # DTO/api module chain into the boot path.
    from frontends.telegram.keys import telegram_key
    from gateway.in_process import InProcessGateway

    def _request_restart() -> None:
        """Signal the shared shutdown loop to exit with code 42 (``/update``)."""
        app.bot_data["exit_code"][0] = 42
        app.bot_data["stop_event"].set()

    def gateway_for(chat_id: int) -> InProcessGateway:
        return InProcessGateway(
            core,
            telegram_key(chat_id),
            connectivity_probe=bot_port,
            update_trigger=_request_restart,
        )

    container = AppContainer(
        gateway_for=gateway_for,
        message_sender=message_sender,
        bot_port=bot_port,
        start_time=core.start_time,
        allowed_chat_ids=ALLOWED_CHAT_IDS,
        default_model=DEFAULT_MODEL,
    )
    app.bot_data[CONTAINER_KEY] = container
    app.bot_data["gateway_for"] = gateway_for
    logger.info(
        "Service layer initialized (SessionStore + MessageSender + PromptService + AppContainer)"
    )

    # ── Server lifecycle (Phase 6) ──────────────────────────────────
    # Server mode: probe/adopt or spawn `opencode serve` and wait until it is
    # healthy BEFORE polling. A missing password raises
    # OpenCodeServerConfigError here, so the bot fails fast instead of
    # accepting updates whose every prompt would fail. The supervisor task
    # keeps the server alive for the whole bot lifetime.
    #
    # CLI mode (core.server_manager is None) skips straight to polling.
    assert app.updater is not None
    updater = app.updater

    async def start_polling() -> None:
        await updater.start_polling()

    async def _shutdown_after_startup_failure() -> None:
        await app.stop()
        await app.shutdown()

    # Catches the BASE error (config + unavailable): a failed spawn/port must
    # also release the Bot API resources and exit 1 without a raw traceback.
    # The log-event mapping lives in ``server_lifecycle`` so it is unit-testable
    # without importing this PTB entry point.
    server_supervisor = await start_server_or_exit(
        core.server_manager,
        start_polling=start_polling,
        shutdown=_shutdown_after_startup_failure,
        on_error=log_startup_failure,
    )

    # ── Shared shutdown event + exit code ───────────────────────────
    # exit_code is a list for mutability (handlers need to set it)
    # exit_code=0 → normal shutdown, exit_code=42 → /update restart
    stop_event = asyncio.Event()
    exit_code = [0]
    app.bot_data["stop_event"] = stop_event
    app.bot_data["exit_code"] = exit_code

    # ── Background connectivity monitor (asyncio task, no extra deps) ──
    connectivity_task = asyncio.create_task(
        _connectivity_monitor(app, stop_event),
        name="connectivity_monitor",
    )
    logger.info("Connectivity monitor started (check interval: 30s)")

    logger.info("Discovering existing OpenCode sessions...")
    discovered = await core.session_service.list_discovered()
    logger.info("Found %d existing OpenCode sessions", len(discovered))
    for session in discovered[:5]:
        logger.info(
            "  %s | %s | %s", session.id, session.title[:50], session.updated
        )

    if EXPLORE_DB:
        logger.info("Exploring OpenCode DB schema...")
        try:
            schema = await core.session_service.explore_schema()
            logger.info(f"OpenCode DB tables: {list(schema)}")
            for table_name, columns in schema.items():
                logger.info(f"  {table_name}: {', '.join(columns)}")
        except Exception as e:
            logger.warning(
                "DB schema exploration failed",
                extra={
                    "event": "db_schema_explore_error",
                    "error_type": type(e).__name__,
                },
                exc_info=True,
            )
    else:
        logger.info("DB schema exploration skipped (set EXPLORE_DB=1 to enable)")

    logger.info("Bot is running. Press Ctrl+C to stop.")

    # ── Startup notification to all allowed chats ──────────────────────
    for cid in ALLOWED_CHAT_IDS:
        try:
            await container.message_sender.send_plain(cid, "Hola, estoy activo y listo \U0001fae1")
            logger.info("Startup notification sent to chat %s", cid)
        except Exception as e:
            logger.warning(
                "Startup notification failed",
                extra={
                    "event": "startup_notify_failed",
                    "chat_id": cid,
                    "error_type": type(e).__name__,
                },
                exc_info=True,
            )

    def signal_handler() -> None:
        logger.info("Received shutdown signal...")
        stop_event.set()

    try:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGINT, signal_handler)
        loop.add_signal_handler(signal.SIGTERM, signal_handler)
    except NotImplementedError:
        signal.signal(signal.SIGINT, lambda s, f: signal_handler())
        signal.signal(signal.SIGTERM, lambda s, f: signal_handler())

    await stop_event.wait()

    logger.info("Shutting down gracefully...")
    # Cancel connectivity monitor task
    connectivity_task.cancel()
    # connectivity_task was cancelled during graceful shutdown (SIGINT/
    # SIGTERM); awaiting it only surfaces the cancellation — silence is
    # correct, it is not an error.
    with contextlib.suppress(asyncio.CancelledError):
        await connectivity_task
    assert app.updater is not None
    await app.updater.stop()
    # Stop the embedded API after PTB stops accepting updates and before the
    # engine is torn down (Phase 7 / R-RES-01).
    await _stop_api(api_task)
    # Cancel the supervisor and stop only the server this bot spawned; an
    # adopted instance is left running on purpose.
    await stop_server_lifecycle(core.server_manager, server_supervisor)
    await app.stop()
    await app.shutdown()
    # Release the single-process guard on clean exit (Phase 7 / R-RES-02).
    guard.release()
    logger.info(
        "Bot stopped",
        extra={
            "event": "bot_stop",
            "exit_code": exit_code[0],
            "uptime_s": round(time.time() - core.start_time, 2),
        },
    )
    sys.exit(exit_code[0])


if __name__ == "__main__":
    # G11: ``nest_asyncio`` is NOT required. This entry point drives PTB via
    # ``initialize``/``start``/``updater.start_polling`` (never PTB's
    # ``run_polling`` convenience, the only place that nests loops), so a single
    # clean loop shared with uvicorn is enough. See tests/api/test_single_loop_covives.py.
    asyncio.run(run_bot())
