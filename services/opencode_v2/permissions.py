"""Pure mapping of OpenCode v2 permission requests and replies."""

from __future__ import annotations

from typing import Any, Literal, cast

from services.permissions import PermissionRequest, Reply


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def permission_from_v2(
    raw: object,
    *,
    session_id_fallback: str = "",
) -> PermissionRequest | None:
    """Map a v2 ``Permission.Request`` dict to the internal dataclass."""
    if not isinstance(raw, dict):
        return None
    payload: dict[str, Any] = cast(dict[str, Any], raw)
    request_id = _optional_str(payload.get("id"))
    if request_id is None:
        return None

    raw_session = _optional_str(payload.get("sessionID"))
    session_id = raw_session if raw_session is not None else session_id_fallback
    raw_action = payload.get("action")
    permission = raw_action if isinstance(raw_action, str) else ""
    patterns = _str_tuple(payload.get("resources"))
    always = _str_tuple(payload.get("save"))
    raw_metadata = payload.get("metadata")
    metadata = cast(dict[str, Any], raw_metadata) if isinstance(raw_metadata, dict) else {}
    raw_source = payload.get("source")
    source = cast(dict[str, Any], raw_source) if isinstance(raw_source, dict) else {}
    message = _optional_str(payload.get("message"))

    return PermissionRequest(
        id=request_id,
        session_id=session_id,
        permission=permission,
        patterns=patterns,
        metadata=metadata,
        always=always,
        message_id=_optional_str(source.get("messageID")),
        call_id=_optional_str(source.get("id")),
        message=message,
    )


def decision_for_reply(reply: Reply) -> Literal["once", "always", "reject"]:
    """Map an internal permission reply to the v2 wire ``decision``."""
    if reply == "once":
        return "once"
    if reply == "always":
        return "always"
    if reply == "reject":
        return "reject"
    raise ValueError(f"Decisión de permiso inválida: {reply!r}")


def reply_body(reply: Reply, message: str | None) -> dict[str, str]:
    """Build the v2 reply body: ``{decision, message?}``."""
    body: dict[str, str] = {"decision": decision_for_reply(reply)}
    if message is not None:
        body["message"] = message
    return body
