"""MessageSender: unified Telegram message delivery with formatting support.

Architecture rationale:
  Previously, every handler called `send_telegram_mdv2` (formatting/markdown.py)
  directly. That function:
    - Mixed formatting logic (escape/clean) with delivery logic (bot.send_message)
    - Duplicated try/catch fallback patterns across 4+ call sites
    - Had no abstraction for "reply" vs "send" vs "edit"

  MessageSender centralizes ALL message delivery. Handlers no longer know
  about ParseMode, markdown escaping, or fallback logic — they just call
  `sender.send_formatted(chat_id, text)`.

  Why a class (not functions)?
    - Holds the BotPort instance, avoiding repeated param passing
    - Testable: inject a mock BotPort
    - Single place for logging/error handling policy

  The Bot-API chunk size is INJECTED (``max_message_length`` from
  ``telegram_config``) so the core holds no Telegram limits.
"""

from __future__ import annotations

import logging
from typing import Protocol

from frontends.telegram.bot_port import BotPort, MessageInfo
from frontends.telegram.formatting import ensure_markdown_v2, split_message, strip_markdown_v2
from utils.logging import get_module_logger, log_exception

logger = get_module_logger(__name__)


class MessageSenderPort(Protocol):
    """Structural contract for the delivery surface used by TelegramChatView."""

    async def send_formatted(self, chat_id: int, text: str) -> list[MessageInfo]: ...

    async def send_plain(self, chat_id: int, text: str) -> MessageInfo | None: ...

    async def edit_message(
        self, chat_id: int, message_id: int, text: str
    ) -> MessageInfo | None: ...


class MessageSender:
    """Unified message sending for Telegram.

    Handles MarkdownV2 formatting with automatic plain-text fallback
    and long-message splitting. All handlers use this instead of
    calling context.bot.send_message() directly.
    """

    def __init__(self, bot: BotPort, *, max_message_length: int) -> None:
        """Initialize with a BotPort implementation.

        Args:
            bot: A BotPort implementation (e.g., TelegramAdapter).
            max_message_length: Bot-API chunk size, injected from
                ``telegram_config.TELEGRAM_MAX_MESSAGE_LENGTH``.
        """
        self._bot = bot
        self._max_message_length = max_message_length

    async def send_formatted(self, chat_id: int, text: str) -> list[MessageInfo]:
        """Send text with MarkdownV2 formatting.

        Auto-splits long messages. Falls back to plain text if MDV2 fails.
        Returns the list of successfully sent MessageInfo objects.

        F8: when fewer fragments land than were produced, emit a
        ``delivery_partial`` event with ``sent``/``total`` so partial
        deliveries are observable. The caller (ChatView) interprets an
        incomplete list as a failed delivery.
        """
        fragments = split_message(text, self._max_message_length)
        messages: list[MessageInfo] = []
        for fragment in fragments:
            msg = await self._send_mdv2_with_fallback(chat_id, fragment)
            if msg is not None:
                messages.append(msg)
        if len(messages) < len(fragments):
            logger.warning(
                "Partial delivery",
                extra={
                    "event": "delivery_partial",
                    "chat_id": chat_id,
                    "sent": len(messages),
                    "total": len(fragments),
                },
            )
        return messages

    async def send_plain(self, chat_id: int, text: str) -> MessageInfo | None:
        """Send a plain text message (no formatting, no escaping)."""
        try:
            return await self._bot.send_message(chat_id=chat_id, text=text)
        except Exception as e:
            logger.error(
                "Failed to send plain message",
                extra={
                    "event": "send_plain_error",
                    "chat_id": chat_id,
                    "error_type": type(e).__name__,
                },
                exc_info=True,
            )
            return None

    async def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
    ) -> MessageInfo | None:
        """Edit an existing message without ever deleting it on failure.

        Preview/text is truncated to the Bot-API chunk size so an edit never
        fails for length; a transient edit failure is logged and the existing
        bubble is kept (a later edit or the authoritative ``turn.text``
        reconciles it).
        """
        preview = text[: self._max_message_length]
        try:
            return await self._bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=preview,
            )
        except Exception:
            log_exception(
                "message_edit_failed",
                module=__name__,
                level=logging.WARNING,
            )
            return None

    # ── Internal ────────────────────────────────────────────────────

    async def _send_mdv2_with_fallback(
        self,
        chat_id: int,
        text: str,
    ) -> MessageInfo | None:
        """Try MarkdownV2, fall back to stripped plain text.

        This is the CANONICAL owner of the formatting fallback (F4): the
        transport (``BotPort``/``TelegramAdapter``) is now a pure passthrough
        that raises on failure, so this method is the single place that
        implements "try formatted, then plain". It drives the transport for
        BOTH attempts and owns both logical events:

          - ``mdv2_first_attempt_failed`` (DEBUG) — the formatted send failed
          - ``mdv2_fallback_error`` (ERROR) — the plain retry also failed

        Telegram's MarkdownV2 parser is strict — a single unescaped character
        in the wrong place rejects the entire message. ``ensure_markdown_v2``
        escapes literal reserved characters while preserving intentional
        entities, so ordinary text (including AI output with ``(``, ``!``,
        ``.``, ``-``, ...) is accepted on the first attempt. Genuinely invalid
        markup still falls back to a stripped plain-text retry.
        """
        mdv2 = ensure_markdown_v2(text)
        try:
            return await self._bot.send_message(
                chat_id=chat_id,
                text=mdv2,
                parse_mode="MarkdownV2",
            )
        except Exception as exc:
            # Expected recovery path for genuinely malformed markup: keep the
            # event in the swallowed namespace, but avoid a noisy traceback.
            logging.getLogger(f"opencode_bot.swallowed.{__name__}").debug(
                "mdv2_first_attempt_failed",
                extra={
                    "event": "mdv2_first_attempt_failed",
                    "error_type": type(exc).__name__,
                },
            )
            clean = strip_markdown_v2(mdv2)
            try:
                return await self._bot.send_message(chat_id=chat_id, text=clean)
            except Exception as e:
                logger.error(
                    "MDV2 fallback failed",
                    extra={
                        "event": "mdv2_fallback_error",
                        "chat_id": chat_id,
                        "error_type": type(e).__name__,
                    },
                    exc_info=True,
                )
                return None
