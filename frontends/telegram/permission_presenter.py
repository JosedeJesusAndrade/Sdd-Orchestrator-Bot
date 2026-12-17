"""Telegram permission consumer over per-chat SSE (Phase 3B / R-TG-CLI-04).

Each Telegram chat owns one :class:`TelegramPermissionConsumer` bound to its
``chat_id``. It renders ``permission.asked`` prompts only to that chat and
edits the original message when ``permission.resolved`` arrives. There is no
broadcast to ``ALLOWED_CHAT_IDS``; replies still travel through
``handlers/permissions.py`` to ``GatewayClient.reply_permission``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup

from utils.logging import get_module_logger, log_exception

logger = get_module_logger(__name__)

CALLBACK_PREFIX = "perm:"
CALLBACK_PATTERN = r"^perm:"

ONCE_LABEL = "✅ Permitir"
ALWAYS_LABEL = "🔁 Siempre"
REJECT_LABEL = "❌ Rechazar"

_ONCE_REPLY = "once"
_ALWAYS_REPLY = "always"
_REJECT_REPLY = "reject"

RESULT_PERMITTED = "✅ Permitido"
RESULT_PERMITTED_ALWAYS = "✅ Permitido (siempre)"
RESULT_REJECTED = "❌ Rechazado"
RESULT_TIMED_OUT = "⏱️ Permiso rechazado automáticamente (timeout)"
RESULT_CANCELLED = "⏹️ Permiso cancelado (turno interrumpido)"
RESULT_TURN_ENDED = "⏹️ Permiso cerrado: el turno terminó antes de que respondieras"

_SentMessage = tuple[int, int, str]
_DEFERRED_LIMIT = 256


@dataclass(frozen=True, slots=True)
class _RequestData:
    id: str
    permission: str
    patterns: tuple[str, ...]
    metadata: Mapping[str, Any]
    always: tuple[str, ...]


def _str_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(str(item) for item in value)
    return ()


def _request_from_object(request: object) -> _RequestData:
    metadata = getattr(request, "metadata", {})
    if not isinstance(metadata, Mapping):
        metadata = {}
    return _RequestData(
        id=str(getattr(request, "id", "") or ""),
        permission=str(getattr(request, "permission", "") or ""),
        patterns=_str_tuple(getattr(request, "patterns", ())),
        metadata=dict(metadata),
        always=_str_tuple(getattr(request, "always", ())),
    )


def _request_from_payload(payload: Mapping[str, Any]) -> _RequestData:
    metadata_raw = payload.get("metadata")
    if isinstance(metadata_raw, Mapping):
        metadata: dict[str, Any] = dict(metadata_raw)
    else:
        summary = payload.get("metadata_summary")
        metadata = {"command": summary} if isinstance(summary, str) and summary else {}
    return _RequestData(
        id=str(payload.get("request_id") or payload.get("id") or ""),
        permission=str(payload.get("permission") or ""),
        patterns=_str_tuple(payload.get("patterns")),
        metadata=metadata,
        always=_str_tuple(payload.get("always")),
    )


def format_permission_request(request: object) -> str:
    """Render the request as a short, plain-text, mobile-friendly message."""
    data = _request_from_object(request)
    lines = ["🔐 Permiso requerido", "", f"Acción: {data.permission}"]

    if len(data.patterns) == 1:
        lines.append(f"Patrón: {data.patterns[0]}")
    elif data.patterns:
        lines.append("Patrones:")
        lines.extend(f"  • {pattern}" for pattern in data.patterns)

    command = data.metadata.get("command")
    if isinstance(command, str) and command:
        lines.append(f"Comando: {command}")

    if data.always:
        lines.append(f"Siempre: {', '.join(data.always)}")

    return "\n".join(lines)


def result_text(decision: object) -> str:
    """Return the one-line outcome appended by ``resolve``."""
    if bool(getattr(decision, "turn_ended", False)):
        return RESULT_TURN_ENDED
    if bool(getattr(decision, "timed_out", False)):
        return RESULT_TIMED_OUT
    if bool(getattr(decision, "cancelled", False)):
        return RESULT_CANCELLED
    reply = getattr(decision, "reply", "")
    if reply == _REJECT_REPLY:
        return RESULT_REJECTED
    if reply == _ALWAYS_REPLY:
        return RESULT_PERMITTED_ALWAYS
    return RESULT_PERMITTED


def result_text_for_payload(payload: Mapping[str, Any]) -> str:
    """Return the outcome copy for a ``permission.resolved`` SSE payload."""
    via = payload.get("via")
    if via == "turn_ended":
        return RESULT_TURN_ENDED
    if bool(payload.get("timed_out")) or via == "timeout":
        return RESULT_TIMED_OUT
    if via == "cancel":
        return RESULT_CANCELLED
    reply = payload.get("reply")
    if reply == _REJECT_REPLY:
        return RESULT_REJECTED
    if reply == _ALWAYS_REPLY:
        return RESULT_PERMITTED_ALWAYS
    return RESULT_PERMITTED


def build_keyboard(request_id: str) -> InlineKeyboardMarkup:
    """Build the three-button inline keyboard for a request id."""
    buttons = [
        InlineKeyboardButton(
            label,
            callback_data=f"{CALLBACK_PREFIX}{request_id}:{reply}",
        )
        for label, reply in (
            (ONCE_LABEL, _ONCE_REPLY),
            (ALWAYS_LABEL, _ALWAYS_REPLY),
            (REJECT_LABEL, _REJECT_REPLY),
        )
    ]
    return InlineKeyboardMarkup([buttons])


class TelegramPermissionConsumer:
    """Per-chat SSE permission consumer (no broadcast)."""

    def __init__(self, bot: Bot, chat_id: int) -> None:
        self._bot = bot
        self._chat_id = chat_id
        self._sent: dict[str, _SentMessage] = {}
        self._showing: set[str] = set()
        self._resolved: set[str] = set()
        self._deferred: dict[str, tuple[str, str]] = {}

    @property
    def chat_id(self) -> int:
        return self._chat_id

    async def handle_asked(self, payload: Mapping[str, Any]) -> None:
        """Handle a ``permission.asked`` SSE payload for this chat."""
        request = _request_from_payload(payload)
        if not request.id:
            return
        if (
            request.id in self._sent
            or request.id in self._showing
            or request.id in self._resolved
        ):
            return
        await self._show(request.id, format_permission_request(request))

    async def show(self, request: object) -> None:
        """Render a pending permission request to this consumer's chat."""
        data = _request_from_object(request)
        if not data.id:
            return
        if data.id in self._sent or data.id in self._showing or data.id in self._resolved:
            return
        await self._show(data.id, format_permission_request(request))

    async def handle_pending(self, requests: Sequence[object]) -> None:
        """Render pending requests recovered via ``list_permissions``."""
        for request in requests:
            await self.show(request)

    async def reconcile(self, snapshot: object) -> None:
        """Display pending permissions carried in a resync snapshot."""
        permissions = getattr(snapshot, "permissions", ())
        if isinstance(permissions, Sequence):
            await self.handle_pending(permissions)

    async def handle_resolved(self, payload: Mapping[str, Any]) -> None:
        """Apply a ``permission.resolved`` SSE payload to the sent message."""
        request_id = payload.get("request_id") or payload.get("id")
        if not isinstance(request_id, str) or not request_id:
            return
        outcome = result_text_for_payload(payload)
        reply = str(payload.get("reply") or "")
        await self._resolve(request_id, outcome, reply)

    async def resolve(self, request_id: str, decision: object) -> None:
        """Resolve a request using a decision object (compatibility)."""
        outcome = result_text(decision)
        reply = str(getattr(decision, "reply", ""))
        await self._resolve(request_id, outcome, reply)

    async def _show(self, request_id: str, text: str) -> None:
        keyboard = build_keyboard(request_id)
        self._showing.add(request_id)
        sent_ok = False
        try:
            message = await self._bot.send_message(
                chat_id=self._chat_id,
                text=text,
                reply_markup=keyboard,
            )
            self._sent[request_id] = (self._chat_id, message.message_id, text)
            sent_ok = True
            logger.info(
                "Permission prompt sent",
                extra={
                    "event": "permission_prompt_sent",
                    "request_id": request_id,
                    "chats": 1,
                    "chat_id": self._chat_id,
                },
            )
            logger.info(
                "Permission presenter show",
                extra={
                    "event": "permission_presenter_show",
                    "presenter": "telegram",
                    "request_id": request_id,
                    "chats": 1,
                    "configured_chats": 1,
                    "chat_id": self._chat_id,
                },
            )
        except Exception as exc:
            logger.warning(
                "Permission prompt could not be sent",
                extra={
                    "event": "permission_prompt_send_failed",
                    "request_id": request_id,
                    "chat_id": self._chat_id,
                    "error_type": type(exc).__name__,
                },
            )
        finally:
            self._showing.discard(request_id)
            deferred = self._deferred.pop(request_id, None)
            if deferred is not None:
                outcome, reply = deferred
                if sent_ok:
                    sent = self._sent.pop(request_id, None)
                    if sent is not None:
                        await self._apply_resolution(request_id, [sent], outcome, reply)
                else:
                    self._log_resolved(request_id, reply, 0)

    async def _resolve(self, request_id: str, outcome: str, reply: str) -> None:
        if request_id in self._showing:
            self._defer(request_id, outcome, reply)
            return
        sent = self._sent.pop(request_id, None)
        if sent is None:
            self._log_resolved(request_id, reply, 0)
            return
        await self._apply_resolution(request_id, [sent], outcome, reply)

    def _defer(self, request_id: str, outcome: str, reply: str) -> None:
        if request_id not in self._deferred and len(self._deferred) >= _DEFERRED_LIMIT:
            dropped = next(iter(self._deferred))
            self._deferred.pop(dropped)
            logger.warning(
                "Permission deferred map is full; dropping the oldest resolution",
                extra={
                    "event": "permission_resolve_deferred_overflow",
                    "request_id": dropped,
                    "limit": _DEFERRED_LIMIT,
                },
            )
        self._deferred[request_id] = (outcome, reply)
        logger.info(
            "Permission resolution deferred until the prompt is sent",
            extra={
                "event": "permission_resolve_deferred",
                "presenter": "telegram",
                "request_id": request_id,
                "reply": reply,
                "chat_id": self._chat_id,
            },
        )

    async def _apply_resolution(
        self,
        request_id: str,
        sent: list[_SentMessage],
        outcome: str,
        reply: str,
    ) -> None:
        self._resolved.add(request_id)
        empty_keyboard = InlineKeyboardMarkup([])
        for chat_id, message_id, original_text in sent:
            try:
                await self._bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=f"{original_text}\n\n{outcome}",
                    reply_markup=empty_keyboard,
                )
            except Exception as exc:
                log_exception(
                    "permission_prompt_edit_failed",
                    module=__name__,
                    level=logging.DEBUG,
                    request_id=request_id,
                    chat_id=chat_id,
                    error_type=type(exc).__name__,
                )
        self._log_resolved(request_id, reply, len(sent))

    def _log_resolved(self, request_id: str, reply: str, sent_messages: int) -> None:
        logger.info(
            "Permission presenter resolve",
            extra={
                "event": "permission_presenter_resolve",
                "presenter": "telegram",
                "request_id": request_id,
                "reply": reply,
                "sent_messages": sent_messages,
                "chat_id": self._chat_id,
            },
        )


class TelegramPermissionPresenter:
    """Deprecated compatibility shim for legacy in-process wiring.

    Broadcast to every allowed chat was removed (R-TG-CLI-04). The HTTP client
    uses one :class:`TelegramPermissionConsumer` per chat. This shim only
    forwards when constructed with a single chat id so existing imports keep
    working until Phase 4 removes the core presenter registration.
    """

    def __init__(self, bot: Bot, chat_ids: Sequence[int] | int) -> None:
        ids = [chat_ids] if isinstance(chat_ids, int) else list(chat_ids)
        if len(ids) == 1:
            self._consumer: TelegramPermissionConsumer | None = TelegramPermissionConsumer(
                bot, ids[0]
            )
        else:
            self._consumer = None
            logger.warning(
                "Legacy broadcast permission presenter disabled; configure per-chat consumers",
                extra={
                    "event": "permission_presenter_broadcast_disabled",
                    "configured_chats": len(ids),
                },
            )

    async def show(self, request: object) -> None:
        if self._consumer is not None:
            await self._consumer.show(request)

    async def resolve(self, request_id: str, decision: object) -> None:
        if self._consumer is not None:
            await self._consumer.resolve(request_id, decision)


__all__ = [
    "CALLBACK_PATTERN",
    "CALLBACK_PREFIX",
    "RESULT_CANCELLED",
    "RESULT_PERMITTED",
    "RESULT_PERMITTED_ALWAYS",
    "RESULT_REJECTED",
    "RESULT_TIMED_OUT",
    "RESULT_TURN_ENDED",
    "TelegramPermissionConsumer",
    "TelegramPermissionPresenter",
    "build_keyboard",
    "format_permission_request",
    "result_text",
    "result_text_for_payload",
]
