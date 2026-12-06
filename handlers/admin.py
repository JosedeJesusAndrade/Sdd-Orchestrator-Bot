"""Admin handlers: /test_md, /session_preview.

Architecture change (Week 2→3):
  All handlers now access services via AppContainer from PTB context
  instead of lazy-importing the bot module.
  Direct context.bot.send_message() calls replaced with container.message_sender.
"""

from __future__ import annotations

import logging
from typing import cast

from telegram import Update
from telegram.ext import ContextTypes

from frontends.telegram.container import AppContainer
from frontends.telegram.keys import telegram_key
from handlers import authorized
from handlers._guards import require_chat, require_message
from telegram_config import CONTAINER_KEY
from utils.logging import get_module_logger, log_exception

logger = get_module_logger(__name__)


def _get_container(context: ContextTypes.DEFAULT_TYPE) -> AppContainer:
    """Extract the typed AppContainer from PTB context."""
    return cast(AppContainer, context.application.bot_data[CONTAINER_KEY])


@authorized
async def test_md_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Test command: sends a hardcoded MarkdownV2 message to verify API works."""
    msg = require_message(update)
    chat_id = require_chat(update).id
    container = _get_container(context)

    test_msg = (
        "**bold** _italic_ `inline code`\n"
        "```python\n"
        "def hello():\n"
        "    return 'world'\n"
        "```\n"
        "Plain text with get\\_user variable"
    )

    msgs = await container.message_sender.send_formatted(chat_id, test_msg)
    if msgs:
        await msg.reply_text("Test message sent with MarkdownV2. Check if formatting works.")
    else:
        logger.warning(
            "MarkdownV2 test failed",
            extra={"event": "mdv2_test_failed", "chat_id": chat_id},
        )
        await msg.reply_text("MarkdownV2 test FAILED. Check bot logs for details.")
        await container.message_sender.send_plain(chat_id, test_msg)


@authorized
async def session_preview_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Debug: show session state from the core services (no infra imports).

    Both blocks are resolved through the container: the bot sessions come from
    ``session_service.list_with_discovered`` (+ the active pointer from
    ``session_store``) and the raw OpenCode rows from ``session_service.discover``.
    The handler never imports ``persistence``/``opencode`` directly (R-LEAK-01).
    """
    chat_id = require_chat(update).id
    container = _get_container(context)
    key = telegram_key(chat_id)

    snapshot = await container.session_service.list_with_discovered(key)
    active = await container.session_store.get_active_session(key)
    active_name = active.name if active is not None else None

    lines = ["\U0001f4cb *Sesiones del Bot*"]

    if snapshot.sessions:
        for session in snapshot.sessions:
            marker = (
                "\U0001f7e2"
                if (session.is_active or session.name == active_name)
                else "\u26aa"
            )
            oc_id = (session.real_id or "?")[:20] + "..."
            lines.append(
                f"{marker} *{session.name}* \u2192 `{oc_id}` (prompts: {session.prompt_count})"
            )
    else:
        lines.append("\u26aa No hay sesiones mapeadas a\u00fan")

    lines.append("")
    lines.append("\U0001f4cb *Sesiones OpenCode (raw)*")
    try:
        discovered = await container.session_service.discover(key)
        for oc_session in discovered[:10]:
            lines.append(f"\u2022 `{oc_session.id[:20]}...` {oc_session.title[:40]}")
    except Exception as e:
        log_exception(
            "session_preview_fetch_error",
            module=__name__,
            level=logging.WARNING,
        )
        lines.append(f"\u274c Error: {e}")

    msg = "\n".join(lines)

    # Use MessageSender from container
    await container.message_sender.send_formatted(chat_id, msg)
