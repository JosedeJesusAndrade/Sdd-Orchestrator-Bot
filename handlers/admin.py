"""Admin handlers: /test_md, /session_preview.

P2: ``/session_preview`` reads the session list and the OpenCode discovery
through the per-chat ``GatewayClient`` (the ``SessionsCapability``); it no
longer imports the core session service or store (R-TG-01). ``/test_md`` only
exercises ``MessageSender``.
"""

from __future__ import annotations

import logging
from typing import cast

from telegram import Update
from telegram.ext import ContextTypes

from frontends.telegram.container import AppContainer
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
    """Debug: show the bot sessions and the raw OpenCode discovery.

    Both blocks come from the gateway: ``list_sessions`` is the merged snapshot
    (bot rows + not-yet-adopted OpenCode rows) and ``discover_sessions`` is the
    raw OpenCode listing. No ``persistence``/``opencode`` import lives here.
    """
    chat_id = require_chat(update).id
    container = _get_container(context)
    gateway = container.gateway_for(chat_id)

    snapshot = await gateway.list_sessions()

    lines = ["\U0001f4cb *Sesiones del Bot*"]

    if snapshot.sessions:
        for session in snapshot.sessions:
            marker = "\U0001f7e2" if session.is_active else "\u26aa"
            oc_id = (session.real_id or "?")[:20] + "..."
            lines.append(
                f"{marker} *{session.name}* \u2192 `{oc_id}` (prompts: {session.prompt_count})"
            )
    else:
        lines.append("\u26aa No hay sesiones mapeadas a\u00fan")

    lines.append("")
    lines.append("\U0001f4cb *Sesiones OpenCode (raw)*")
    try:
        discovered = await gateway.discover_sessions()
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
