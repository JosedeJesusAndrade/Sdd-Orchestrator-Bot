"""Telegram callback handler for permission buttons.

The inline keyboard built by ``TelegramPermissionConsumer`` sends
``callback_data="perm:<request_id>:<once|always|reject>"``. This handler parses
and validates the payload, delegates the decision to the gateway
(``GatewayClient.reply_permission``) and answers the callback. It deliberately
does NOT edit the message: the consumer owns the edit and a second one would
race it.

P2: the decision travels through the per-chat ``GatewayClient``; the handler no
longer touches the core ``PermissionRouter`` directly (R-TG-01).
"""

from __future__ import annotations

import logging
from typing import Literal, cast

from telegram import CallbackQuery, Update
from telegram.ext import ContextTypes

from frontends.telegram.container import AppContainer
from gateway.errors import GatewayAuthError, GatewayError
from handlers import authorized
from telegram_config import CONTAINER_KEY
from utils.logging import get_module_logger, log_exception

logger = get_module_logger(__name__)

#: Kept local so importing this handler never pulls in ``gateway.client`` (which
#: imports the DTO module, and therefore ``api``) on the API-off boot path.
Reply = Literal["once", "always", "reject"]

ALREADY_RESOLVED_TOAST = "Ya fue resuelto"
INVALID_CALLBACK_TOAST = "Solicitud inválida"

_TOASTS: dict[str, str] = {
    "once": "✅ Permitido",
    "always": "✅ Permitido (siempre)",
    "reject": "❌ Rechazado",
}
_VALID_REPLIES = frozenset(_TOASTS)


def _get_container(context: ContextTypes.DEFAULT_TYPE) -> AppContainer:
    """Extract the typed AppContainer from PTB context."""
    return cast(AppContainer, context.application.bot_data[CONTAINER_KEY])


async def _answer(query: CallbackQuery, text: str) -> None:
    """Answer the callback, never letting an expired query crash the handler."""
    try:
        await query.answer(text)
    except Exception as e:
        log_exception(
            "permission_callback_answer_failed",
            module=__name__,
            level=logging.DEBUG,
            error_type=type(e).__name__,
        )


def _parse_callback(data: str) -> tuple[str, str] | None:
    """Return ``(request_id, reply)`` for a valid payload, else ``None``."""
    parts = data.split(":", 2)
    if len(parts) != 3 or parts[0] != "perm":
        return None
    _, request_id, reply = parts
    if not request_id or reply not in _VALID_REPLIES:
        return None
    return request_id, reply


@authorized
async def permission_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Resolve a pending permission request from an inline-button click."""
    query = update.callback_query
    if query is None:
        logger.warning(
            "Permission callback received without a callback query",
            extra={"event": "permission_callback_missing_query"},
        )
        return

    data = query.data or ""
    parsed = _parse_callback(data)
    if parsed is None:
        logger.warning(
            "Invalid permission callback payload",
            extra={"event": "permission_callback_invalid", "callback_data": data[:64]},
        )
        await _answer(query, INVALID_CALLBACK_TOAST)
        return

    request_id, reply = parsed
    chat_id = update.effective_chat.id if update.effective_chat else 0
    gateway = _get_container(context).gateway_for(chat_id)
    try:
        response = await gateway.reply_permission(request_id, cast(Reply, reply))
    except GatewayAuthError:
        # Let the shared @authorized wrapper send the actionable token copy.
        raise
    except GatewayError:
        response = None

    if response is None or not response.accepted:
        logger.info(
            "Permission callback ignored: already resolved or unknown",
            extra={"event": "permission_callback_unresolved", "request_id": request_id},
        )
        await _answer(query, ALREADY_RESOLVED_TOAST)
        return

    logger.info(
        "Permission resolved from Telegram",
        extra={
            "event": "permission_callback_resolved",
            "request_id": request_id,
            "reply": reply,
        },
    )
    await _answer(query, _TOASTS[reply])
