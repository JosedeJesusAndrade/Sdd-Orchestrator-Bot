"""CI/CD handlers — PR creation, self-update, and project switching.

P2: the handlers drive the per-chat gateway. ``/pr`` and ``/update`` are
Telegram-only extras served by the in-process adapter; ``/wdir`` uses the
project presets (also an extra) and renders through a frontend view. No
``services.*`` domain import remains here (R-TG-01/02/03).
"""

from __future__ import annotations

from typing import cast

from telegram import Update
from telegram.ext import ContextTypes

from frontends.telegram.ci_view import format_listing, format_pr_error, format_switch
from frontends.telegram.container import AppContainer
from gateway.extras import TelegramExtras
from handlers import authorized
from handlers._guards import require_chat
from telegram_config import CONTAINER_KEY
from utils.logging import get_module_logger


def _get_container(context: ContextTypes.DEFAULT_TYPE) -> AppContainer:
    """Extract the typed AppContainer from PTB context."""
    return cast(AppContainer, context.application.bot_data[CONTAINER_KEY])


@authorized
async def pr_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Create a GitHub PR: /pr <title>

    Thin adapter: parse the title, delegate to the gateway extras (which runs the
    ``PullRequestService``) and render the outcome/error copy.
    """
    chat_id = require_chat(update).id
    container = _get_container(context)
    sender = container.message_sender
    extras = cast(TelegramExtras, container.gateway_for(chat_id))

    title = " ".join(context.args) if context.args else "Update from Telegram"
    branch_name = await extras.new_branch_name(title)

    await sender.send_plain(chat_id, f"📦 Creando PR: *{title[:80]}*...\nRama: `{branch_name}`")

    outcome = await extras.create_pull_request(title, branch_name)

    if outcome.nothing_to_commit:
        await sender.send_plain(chat_id, "⚠️ No hay cambios para commitear.")
        return
    if outcome.error_stage is not None:
        await sender.send_plain(
            chat_id, format_pr_error(outcome.error_stage, outcome.error_detail)
        )
        return

    await sender.send_plain(
        chat_id,
        f"✅ PR creada exitosamente.\n\n📝 *Título:* {outcome.title[:100]}\n"
        f"🔗 {outcome.url or outcome.output[:200]}",
    )


@authorized
async def update_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Self-restart the bot: /update

    Triggers a GRACEFUL shutdown with exit code 42; the launcher babysitter
    detects the code and restarts. The trigger itself is an in-process extra so
    the handler does not touch ``application.bot_data`` directly.
    """
    chat_id = require_chat(update).id
    container = _get_container(context)
    sender = container.message_sender
    extras = cast(TelegramExtras, container.gateway_for(chat_id))

    await sender.send_plain(
        chat_id, "🔄 Recibido. Iniciando apagado controlado...\nEl bot volverá en ~5 segundos."
    )

    logger = get_module_logger(__name__)
    logger.info(
        "Auto-restart requested",
        extra={
            "event": "auto_restart",
            "exit_code": 42,
        },
    )

    await extras.trigger_update()


@authorized
async def wdir_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """List or switch OpenCode workdir: /wdir [project]

    Thin adapter: parse the args, delegate to the gateway extras (project
    presets) and render the returned snapshot/result.
    """
    chat_id = require_chat(update).id
    container = _get_container(context)
    sender = container.message_sender
    extras = cast(TelegramExtras, container.gateway_for(chat_id))

    if not context.args:
        text = format_listing(await extras.wdir_list())
    else:
        text = format_switch(await extras.wdir_switch(" ".join(context.args)))

    await sender.send_plain(chat_id, text)
