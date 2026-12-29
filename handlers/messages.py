"""Message handlers: text prompts and voice messages.

P2: the handler talks to the per-chat ``GatewayClient`` (an ``InProcessGateway``
fixed to ``telegram:{chat_id}``) instead of the core services. Voice
transcription is a Telegram-only extra on the in-process adapter; the prompt
itself goes through ``GatewayClient.submit`` with ``TelegramChatView`` as the
``TurnView`` so progress-by-edit is preserved (R-TG-01/02, R-TG-03).

The Whisper call still lives in ``services/transcription_service.py`` and is
reached through ``extras.transcribe``; this module keeps only the Telegram
download and temp-file cleanup.
"""

from __future__ import annotations

import logging
import os
import tempfile
from datetime import timedelta
from typing import cast

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from frontends.telegram.busy_copy import copy_for_denial, copy_for_reason
from frontends.telegram.container import AppContainer, resolve_turn_view
from frontends.telegram.formatting import ensure_markdown_v2
from gateway.errors import GatewayAuthError, GatewayConflictError, GatewayForbiddenError
from gateway.extras import TelegramExtras
from handlers import authorized
from handlers._guards import require_chat, require_message, require_text
from locales import get_strings
from telegram_config import CONTAINER_KEY
from utils.logging import get_module_logger, log_exception, mask_chat_id

logger = get_module_logger(__name__)


def _get_container(context: ContextTypes.DEFAULT_TYPE) -> AppContainer:
    """Extract the typed AppContainer from PTB context."""
    return cast(AppContainer, context.application.bot_data[CONTAINER_KEY])


@authorized
async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle voice messages: transcribe and process as prompt."""
    chat_id = require_chat(update).id
    msg = require_message(update)
    container = _get_container(context)
    extras = cast(TelegramExtras, container.gateway_for(chat_id))

    voice = msg.voice
    if not voice:
        return

    # PTB types ``Voice.duration`` as ``int | datetime.timedelta``. Comparing a
    # timedelta with an int raises TypeError, so normalize defensively.
    raw_duration = voice.duration
    duration = raw_duration.total_seconds() if isinstance(raw_duration, timedelta) else raw_duration
    if duration < 1:
        await msg.reply_text("El audio es muy corto, no se detectó voz.")
        return

    progress_msg = await msg.reply_text("\U0001f3a4 Transcribiendo audio...")

    temp_path = None
    try:
        file = await voice.get_file()
        with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
            temp_path = tmp.name
        await file.download_to_drive(temp_path)

        assert temp_path is not None
        with open(temp_path, "rb") as audio_file:
            audio_bytes = audio_file.read()
        text = await extras.transcribe(audio_bytes, "audio.ogg")

        if not text:
            await progress_msg.edit_text(
                "\u274c No pude transcribir el audio. Intenta de nuevo o escribe el prompt."
            )
            return

        snippet = text[:200] + ("..." if len(text) > 200 else "")
        await progress_msg.edit_text(
            ensure_markdown_v2(f"\U0001f3a4 *Transcripción:* {snippet}"),
            parse_mode=ParseMode.MARKDOWN_V2,
        )

        await container.gateway_for(chat_id).submit(
            text, view=resolve_turn_view(container, chat_id)
        )

    except GatewayConflictError as error:
        await progress_msg.edit_text(copy_for_reason(error.reason, get_strings()))
    except GatewayForbiddenError:
        await progress_msg.edit_text(copy_for_denial(get_strings()))
    except GatewayAuthError:
        # Let the shared @authorized wrapper send the actionable token copy.
        raise
    except Exception as e:
        # Why extra={} here? The bare "%s" formatter above meant we lost the
        # machine-readable event index and any correlated fields (chat_id,
        # error_type). The voice path is high-signal for diagnosing audio
        # pipeline issues, so capture the exception type explicitly so we can
        # grep for `event=voice_handler_error error_type=...` later.
        logger.error(
            "Voice handler error",
            extra={
                "event": "voice_handler_error",
                "chat_id_masked": mask_chat_id(chat_id),
                "error_type": type(e).__name__,
                "error": str(e),
            },
        )
        try:
            await progress_msg.edit_text("\u274c Error al procesar el audio. Intenta de nuevo.")
        except Exception:
            log_exception(
                "voice_error_edit_failed",
                module=__name__,
                level=logging.DEBUG,
            )
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except Exception:
                log_exception(
                    "voice_temp_cleanup_failed",
                    module=__name__,
                    level=logging.WARNING,
                )


@authorized
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle a text prompt through ``GatewayClient.submit``.

    A busy/limit rejection is reported from the typed ``reason``; a denial maps
    to the generic denial copy. ``@authorized`` already gated the chat.
    """
    chat_id = require_chat(update).id
    msg = require_message(update)
    container = _get_container(context)

    prompt = require_text(msg).strip()
    if not prompt:
        return

    gateway = container.gateway_for(chat_id)
    try:
        await gateway.submit(prompt, view=resolve_turn_view(container, chat_id))
    except GatewayConflictError as error:
        await msg.reply_text(copy_for_reason(error.reason, get_strings()))
    except GatewayForbiddenError:
        await msg.reply_text(copy_for_denial(get_strings()))
