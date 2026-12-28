"""Handler package: shared authorization decorator with structured logging.

This module now contains:
  - `@authorized` — decorator that resolves the frontend gate from
    ``bot_data``, delegates the allow-list check to ``is_allowed`` and logs
    every call with structured events (handler_entry, handler_exit,
    unauthorized)

The gate itself is ``TelegramGate`` (backed by ``ALLOWED_CHAT_IDS``); the
request id and the events come from ``services.frontend_gate``, the SAME path
the Flet entry point uses.

Session state has been moved to services/session_store.py (SessionStore).
Process tracking has been moved to services/prompt_service.py (PromptService).
"""

import functools
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Concatenate, ParamSpec, cast

from telegram import Update
from telegram.ext import ContextTypes

from frontends.telegram.keys import telegram_key
from gateway.errors import GatewayAuthError
from handlers._guards import require_chat
from services.frontend_gate import FrontendGate, authorize_request, finish_request
from telegram_config import GATE_KEY
from utils.logging import get_module_logger, mask_chat_id, new_request_id

logger = get_module_logger(__name__)

P = ParamSpec("P")
_TOKEN_MISSING_DEDUP_KEY = "telegram_token_missing_notified_chats"


def token_missing_reply(chat_id: int) -> str:
    """Return the actionable reply for a chat without a usable API token."""
    return (
        "Este chat no tiene un token de API válido (ausente o revocado).\n"
        "Ejecuta en el servidor:\n"
        f"  python scripts\\provision_chat_token.py issue {chat_id}\n"
        "y reinicia el bot para recargar los tokens."
    )


def _mark_token_missing_notified(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    """Return True only the first time a chat is notified in this process."""
    bot_data = context.application.bot_data
    raw = bot_data.get(_TOKEN_MISSING_DEDUP_KEY)
    notified: set[int] = raw if isinstance(raw, set) else set()
    if raw is not notified:
        bot_data[_TOKEN_MISSING_DEDUP_KEY] = notified
    if chat_id in notified:
        return False
    notified.add(chat_id)
    return True


async def _reply_token_missing(update: Update, chat_id: int) -> None:
    """Send the missing-token reply without letting a transport error escape."""
    text = token_missing_reply(chat_id)
    message: Any = getattr(update, "effective_message", None) or getattr(update, "message", None)
    reply_text = getattr(message, "reply_text", None)
    if callable(reply_text):
        try:
            await reply_text(text)
            return
        except Exception as exc:
            logger.warning(
                "No se pudo notificar al chat la falta de token",
                extra={
                    "event": "telegram_token_missing_reply_failed",
                    "chat_id_masked": mask_chat_id(chat_id),
                    "error_type": type(exc).__name__,
                },
            )
    query: Any = getattr(update, "callback_query", None)
    answer = getattr(query, "answer", None)
    if callable(answer):
        try:
            await answer(text)
        except Exception as exc:
            logger.warning(
                "No se pudo responder el callback por falta de token",
                extra={
                    "event": "telegram_token_missing_reply_failed",
                    "chat_id_masked": mask_chat_id(chat_id),
                    "error_type": type(exc).__name__,
                },
            )


def _resolve_gate(context: ContextTypes.DEFAULT_TYPE) -> FrontendGate | None:
    """Return the gate stored by the composition root, if it is valid."""
    gate = context.application.bot_data.get(GATE_KEY)
    if not isinstance(gate, FrontendGate):
        return None
    return gate


def authorized(
    handler: Callable[Concatenate[Update, ContextTypes.DEFAULT_TYPE, P], Awaitable[None]],
) -> Callable[Concatenate[Update, ContextTypes.DEFAULT_TYPE, P], Coroutine[Any, Any, None]]:
    """Decorator: only allow conversations the frontend gate permits.

    Responsibilities (in order):
      1. Extract the Update from positional/keyword args
      2. Resolve the ``FrontendGate`` from ``bot_data[GATE_KEY]``
      3. Mint the opaque ``telegram:{chat_id}`` key
      4. Delegate to ``authorize_request`` (fresh request id + entry log +
         allow-list check — one source of truth with the Flet path)
      5. Time the handler execution and log ``handler_exit`` via
         ``finish_request``

    Event coverage:
      - DEBUG event=handler_entry   at handler start
      - DEBUG event=handler_exit    at handler end (with duration_ms)
      - WARNING event=unauthorized  if the gate denies the conversation
      - WARNING event=telegram_token_missing_user_notified (once per chat) and
        an actionable reply when the handler raises ``GatewayAuthError``
    """

    @functools.wraps(handler)
    async def wrapper(
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> None:
        if update is None:
            # No key exists to authorize, but keep a fresh request id so the
            # diagnostic is correlated like every other handler invocation.
            new_request_id()
            logger.error(
                "Update missing in authorized handler",
                extra={
                    "event": "authorized_missing_update",
                    "handler": handler.__name__,
                },
            )
            return

        gate = _resolve_gate(context)
        if gate is None:
            logger.error(
                "Frontend gate missing from bot_data",
                extra={
                    "event": "authorized_missing_gate",
                    "handler": handler.__name__,
                },
            )
            return

        conversation_id = telegram_key(require_chat(update).id)
        if not authorize_request(gate, conversation_id, handler.__name__):
            return

        start = time.monotonic()
        try:
            return await handler(update, context, *args, **kwargs)
        except GatewayAuthError as exc:
            chat_id = require_chat(update).id
            first = _mark_token_missing_notified(context, chat_id)
            if first:
                logger.warning(
                    "Token de API ausente o revocado para el chat; se notificó al usuario",
                    extra={
                        "event": "telegram_token_missing_user_notified",
                        "handler": handler.__name__,
                        "chat_id_masked": mask_chat_id(chat_id),
                        "error_code": exc.code,
                    },
                )
            else:
                logger.debug(
                    "Reintento con token de API ausente o revocado para el chat",
                    extra={
                        "event": "telegram_token_missing_user_notified_repeat",
                        "handler": handler.__name__,
                        "chat_id_masked": mask_chat_id(chat_id),
                        "error_code": exc.code,
                    },
                )
            await _reply_token_missing(update, chat_id)
        finally:
            finish_request(handler.__name__, conversation_id, start)

    # ``functools.wraps`` wraps ``wrapper`` in ``functools._Wrapped``, which
    # mypy cannot reconcile with the Concatenate/ParamSpec return type; the
    # callable shape is identical, so cast is type-only.
    return cast(
        Callable[Concatenate[Update, ContextTypes.DEFAULT_TYPE, P], Coroutine[Any, Any, None]],
        wrapper,
    )
