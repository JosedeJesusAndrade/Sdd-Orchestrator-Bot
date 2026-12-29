"""OpenCode Telegram Bot Bridge — pure HTTP/SSE client.

Receives Telegram prompts over PTB and executes them against the ``/v1`` API
(``api_main.py`` owns the core, the single-process guard and the OpenCode
server lifecycle). Each authorized chat gets its own bearer token, HTTP gateway,
SSE pump, turn renderer and permission consumer; ``/update`` restarts only this
process with exit code 42.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import signal
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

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
    API_BASE_URL,
    DEFAULT_MODEL,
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
from gateway.sse import backoff_delay  # noqa: E402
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
from utils.logging import get_module_logger, log_exception, mask_chat_id  # noqa: E402

if TYPE_CHECKING:
    import httpx

    from frontends.telegram.container import ChatPipeline
    from frontends.telegram.token_store import ChatTokenStore
    from gateway.client import GatewayClient, TurnView

# Literal "bot" (not __name__): this module runs as "__main__", which would
# produce the unhelpful logger name "opencode_bot.__main__".
logger = get_module_logger("bot")

#: Bounded startup readiness wait (fail-fast instead of an infinite hang).
API_WAIT_MAX_ATTEMPTS = 12
API_WAIT_BASE_DELAY = 0.5
API_WAIT_MAX_DELAY = 5.0
API_WAIT_JITTER = 0.5


class ApiUnavailableError(RuntimeError):
    """Raised when the API does not answer ``/v1/health`` within the wait budget."""


def request_restart(bot_data: Mapping[str, Any]) -> None:
    """Signal the bot shutdown loop to exit with code 42 (``/update``)."""
    bot_data["exit_code"][0] = 42
    bot_data["stop_event"].set()


async def wait_for_api(
    client: httpx.AsyncClient,
    *,
    max_attempts: int = API_WAIT_MAX_ATTEMPTS,
    base_delay: float = API_WAIT_BASE_DELAY,
    max_delay: float = API_WAIT_MAX_DELAY,
    jitter: float = API_WAIT_JITTER,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rand: Callable[[], float] = random.random,
) -> None:
    """Wait until ``GET /v1/health`` answers 200, retrying with capped backoff.

    The wait is bounded (``max_attempts``) so a missing API fails clearly with
    :class:`ApiUnavailableError` instead of hanging forever; the caller exits
    non-zero. A recovered API within the window lets the bot start normally.
    """
    attempts = max(1, max_attempts)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = await client.get("/v1/health")
            if response.status_code == 200:
                if attempt > 0:
                    logger.info(
                        "API disponible; continuando arranque del bot",
                        extra={
                            "event": "api_ready",
                            "attempts": attempt + 1,
                            "api_base_url": API_BASE_URL,
                        },
                    )
                return
            last_error = RuntimeError(f"HTTP {response.status_code}")
        except Exception as exc:
            last_error = exc
        if attempt >= attempts - 1:
            break
        delay = backoff_delay(
            attempt,
            base=base_delay,
            cap=max_delay,
            jitter=jitter,
            rand=rand,
        )
        logger.warning(
            "API no disponible; reintentando",
            extra={
                "event": "api_unavailable",
                "attempt": attempt + 1,
                "max_attempts": attempts,
                "retry_in": round(delay, 2),
                "api_base_url": API_BASE_URL,
                "error_type": type(last_error).__name__ if last_error else "unknown",
            },
        )
        await sleep(delay)

    logger.critical(
        "No se pudo contactar la API (/v1/health). Inicia api_main.py o revisa "
        "API_BASE_URL antes de iniciar el bot.",
        extra={
            "event": "api_startup_failed",
            "attempts": attempts,
            "api_base_url": API_BASE_URL,
            "error_type": type(last_error).__name__ if last_error else "unknown",
        },
    )
    raise ApiUnavailableError(f"API unavailable at {API_BASE_URL} after {attempts} attempts")


def build_bot_runtime(
    *,
    client: httpx.AsyncClient,
    app: Application[Any, Any, Any, Any, Any, Any],
    message_sender: MessageSender,
    bot_port: TelegramAdapter,
    token_store: ChatTokenStore,
    request_restart: Callable[[], None],
    allowed_chat_ids: Sequence[int],
    start_time: float,
) -> tuple[AppContainer, dict[int, ChatPipeline]]:
    """Build the per-chat HTTP gateways and SSE/turn/permission pipelines.

    A missing chat token is deliberately non-fatal: that chat's SSE pipeline is
    skipped and a ``telegram_token_missing`` warning is logged, so local
    commands (``/help``, ``/start``) keep working while gateway-backed handlers
    reply with the actionable provisioning instructions from ``@authorized``.
    Provision with ``python scripts/provision_chat_token.py issue <chat_id>``
    and restart the bot to load the token.
    """
    from frontends.telegram.container import build_chat_pipeline, http_gateway_factory
    from frontends.telegram.turn_renderer import TelegramTurnView

    gateway_factory = http_gateway_factory(
        client,
        token_store.token_provider,
        connectivity_probe=bot_port,
        update_trigger=request_restart,
    )
    gateways: dict[int, GatewayClient] = {}

    def gateway_for(chat_id: int) -> GatewayClient:
        existing = gateways.get(chat_id)
        if existing is None:
            existing = gateway_factory(chat_id)
            gateways[chat_id] = existing
        return existing

    pipelines: dict[int, ChatPipeline] = {}
    for chat_id in allowed_chat_ids:
        if token_store.get(chat_id) is None:
            logger.warning(
                "No hay token provisionado para el chat; pipeline SSE omitido. "
                "Ejecuta scripts\\provision_chat_token.py issue <chat_id> y reinicia el bot.",
                extra={
                    "event": "telegram_token_missing",
                    "chat_id_masked": mask_chat_id(chat_id),
                },
            )
            continue
        pipelines[chat_id] = build_chat_pipeline(
            chat_id=chat_id,
            gateway=gateway_for(chat_id),
            message_sender=message_sender,
            bot=app.bot,
        )

    turn_view = TelegramTurnView()

    def turn_view_for(_chat_id: int) -> TurnView:
        return cast("TurnView", turn_view)

    container = AppContainer(
        gateway_for=gateway_for,
        message_sender=message_sender,
        bot_port=bot_port,
        start_time=start_time,
        allowed_chat_ids=list(allowed_chat_ids),
        default_model=DEFAULT_MODEL,
        turn_view_for=turn_view_for,
        token_provider_for=token_store.token_provider,
        pump_for=lambda chat_id: pipelines[chat_id].pump,
        renderer_for=lambda chat_id: pipelines[chat_id].renderer,
        permission_consumer_for=lambda chat_id: pipelines[chat_id].permissions,
    )
    return container, pipelines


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
    indirect events.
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
            "api_base_url": API_BASE_URL,
        },
    )


STARTUP_NOTIFICATION_TEXT = "Hola, estoy activo y listo \U0001fae1"


async def notify_startup(message_sender: MessageSender, chat_ids: Sequence[int]) -> None:
    """Notify every allowed chat that the bot is up (plain text, no MarkdownV2)."""
    for cid in chat_ids:
        try:
            await message_sender.send_plain(cid, STARTUP_NOTIFICATION_TEXT)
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
    # Permission buttons (built by the per-chat TelegramPermissionConsumer).
    # The pattern matches only our callback_data, so no other callback is
    # intercepted.
    application.add_handler(CallbackQueryHandler(permission_callback, pattern=r"^perm:"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(MessageHandler(filters.VOICE, handle_voice))

    if not OPENAI_API_KEY:
        logger.warning(
            "Voice handler registered but OPENAI_API_KEY is not set — "
            "voice transcription will be skipped."
        )

    return application


async def run_bot() -> None:
    """Run the Telegram client against the ``/v1`` API with clean shutdown."""
    # Explicit fail-fast (moved out of the old import-time config): validate
    # TELEGRAM ALLOWED_CHAT_IDS before building/polling the app.
    load_telegram_config()

    app = build_application()

    # Auth seam: ``@authorized`` reads this SAME gate from bot_data, so the
    # allow-list check has one source of truth (item 5).
    app.bot_data[GATE_KEY] = TelegramGate(ALLOWED_CHAT_IDS)

    start_time = time.time()
    exit_code = [0]
    stop_event = asyncio.Event()
    app.bot_data["stop_event"] = stop_event
    app.bot_data["exit_code"] = exit_code

    def _request_restart() -> None:
        request_restart(app.bot_data)

    bot_port = TelegramAdapter(app.bot)
    message_sender = MessageSender(bot_port, max_message_length=TELEGRAM_MAX_MESSAGE_LENGTH)

    import httpx

    from frontends.telegram.token_store import ChatTokenStore

    client = httpx.AsyncClient(
        base_url=API_BASE_URL,
        timeout=httpx.Timeout(30, read=None),
    )
    token_store = ChatTokenStore()
    container, pipelines = build_bot_runtime(
        client=client,
        app=app,
        message_sender=message_sender,
        bot_port=bot_port,
        token_store=token_store,
        request_restart=_request_restart,
        allowed_chat_ids=ALLOWED_CHAT_IDS,
        start_time=start_time,
    )
    app.bot_data[CONTAINER_KEY] = container
    app.bot_data["gateway_for"] = container.gateway_for

    try:
        await wait_for_api(client)
    except ApiUnavailableError:
        await client.aclose()
        raise SystemExit(1) from None

    await app.initialize()
    await app.start()

    assert app.updater is not None
    updater = app.updater

    pump_tasks = {
        chat_id: asyncio.create_task(
            pipeline.pump.run(),
            name=f"telegram_event_pump:{chat_id}",
        )
        for chat_id, pipeline in pipelines.items()
    }
    if pipelines:
        logger.info(
            "Telegram SSE pipelines started",
            extra={"event": "telegram_pipelines_started", "chats": len(pipelines)},
        )

    # ── Background connectivity monitor (asyncio task, no extra deps) ──
    connectivity_task = asyncio.create_task(
        _connectivity_monitor(app, stop_event),
        name="connectivity_monitor",
    )
    logger.info("Connectivity monitor started (check interval: 30s)")

    await updater.start_polling()
    logger.info("Bot is running. Press Ctrl+C to stop.")

    # ── Startup notification to all allowed chats ──────────────────────
    await notify_startup(container.message_sender, ALLOWED_CHAT_IDS)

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
    for pipeline in pipelines.values():
        pipeline.pump.stop()
    for task in pump_tasks.values():
        task.cancel()
    for task in pump_tasks.values():
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await updater.stop()
    await app.stop()
    await app.shutdown()
    await client.aclose()
    logger.info(
        "Bot stopped",
        extra={
            "event": "bot_stop",
            "exit_code": exit_code[0],
            "uptime_s": round(time.time() - start_time, 2),
        },
    )
    sys.exit(exit_code[0])


if __name__ == "__main__":
    # G11: ``nest_asyncio`` is NOT required. This entry point drives PTB via
    # ``initialize``/``start``/``updater.start_polling`` (never PTB's
    # ``run_polling`` convenience, the only place that nests loops), so one
    # clean asyncio loop is enough.
    asyncio.run(run_bot())
