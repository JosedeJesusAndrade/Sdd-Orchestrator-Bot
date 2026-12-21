"""Pure normalization of OpenCode v2 message history payloads.

``GET /api/session/{id}/message`` returns ``{data: Session.Message.Info[],
cursor: ...}``. The rest of the bot consumes neutral, v1-shaped records
``{"info": {...}, "parts": [{"type": "text", "text": ...}]}`` through the
existing ``_messages_from_server`` / ``_assistant_text`` mapping, so this module
keeps that seam stable while dropping reasoning/tool/system/synthetic items.
"""

from __future__ import annotations

from typing import Any, cast


class MessagePayloadError(ValueError):
    """Raised when the message-list envelope or one of its items is malformed."""


def _optional_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _timestamp_ms(item: dict[str, Any]) -> int:
    raw_time = item.get("time")
    if not isinstance(raw_time, dict):
        return 0
    raw_created = raw_time.get("created")
    if isinstance(raw_created, int) and not isinstance(raw_created, bool):
        return raw_created
    return 0


def _visible_parts(item: dict[str, Any], kind: str) -> list[dict[str, str]]:
    if kind == "user":
        text = item.get("text")
        if isinstance(text, str) and text.strip():
            return [{"type": "text", "text": text}]
        return []
    if kind == "assistant":
        content = item.get("content")
        if not isinstance(content, list):
            return []
        parts: list[dict[str, str]] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") != "text":
                continue
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                parts.append({"type": "text", "text": text})
        return parts
    return []


def normalize_messages_payload(
    payload: object,
    *,
    order: str = "asc",
) -> list[dict[str, Any]]:
    """Return neutral visible records for a v2 ``{data, cursor}`` payload.

    ``order`` documents the request page order; the returned list preserves the
    server page order (the client requests ``asc`` by default).
    """
    del order  # request-order hint only; server page order is preserved
    if not isinstance(payload, dict):
        raise MessagePayloadError("La respuesta de mensajes no es un objeto JSON.")
    raw_data = payload.get("data")
    if not isinstance(raw_data, list):
        raise MessagePayloadError("La respuesta de mensajes no incluye una lista 'data'.")

    records: list[dict[str, Any]] = []
    for raw_item in raw_data:
        if not isinstance(raw_item, dict):
            raise MessagePayloadError("La respuesta de mensajes contiene un elemento inválido.")
        item: dict[str, Any] = cast(dict[str, Any], raw_item)
        raw_type = item.get("type")
        kind = raw_type if isinstance(raw_type, str) and raw_type else None
        if kind is None:
            raw_role = item.get("role")
            kind = raw_role if isinstance(raw_role, str) and raw_role else None
        if kind not in ("user", "assistant"):
            continue
        parts = _visible_parts(item, kind)
        if not parts:
            continue
        records.append(
            {
                "info": {
                    "id": _optional_str(item.get("id")),
                    "role": kind,
                    "time": {"created": _timestamp_ms(item)},
                },
                "parts": parts,
            }
        )
    return records
