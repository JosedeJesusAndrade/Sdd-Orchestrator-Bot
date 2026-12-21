"""Tolerant SSE framing and OpenCode v2 event normalization.

The live server emits flat JSON frames ``data: {id,created,type,data}\\n\\n``
with ``: heartbeat`` comments, while its OpenAPI schema also documents an
envelope ``data: {event:"<type>", data:<json string|object>}``. Both variants
(plus an optional SSE ``event:`` name) normalize to the same neutral record
consumed by the backend: ``{"id", "type", "session_id", "data"}``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

logger = logging.getLogger(__name__)

_DROPPED_TYPES = frozenset({"server.connected", "server.heartbeat", "heartbeat"})
_DROPPED_PREFIXES = (
    "plugin.",
    "catalog.",
    "reference.",
    "integration.",
    "credential.",
    "models-dev.",
)


@dataclass(frozen=True)
class SSEFrame:
    """One dispatched SSE frame: joined ``data:`` lines plus optional name."""

    data: str
    event: str | None = None


class SSEFrameParser:
    """Incremental SSE line parser (``data:``/``event:``/comments/blank line)."""

    def __init__(self) -> None:
        self._data_lines: list[str] = []
        self._event_name: str | None = None

    def feed_line(self, line: str) -> SSEFrame | None:
        """Consume one line; return a frame only when a blank line dispatches it."""
        if line.endswith("\r"):
            line = line[:-1]
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return None
        if line.startswith("event:"):
            value = line[len("event:") :].strip()
            self._event_name = value or None
            return None
        if line.startswith("data:"):
            value = line[len("data:") :]
            if value.startswith(" "):
                value = value[1:]
            self._data_lines.append(value)
            return None
        # ``id:``/``retry:``/unknown fields are ignored: v2 has no replay.
        return None

    def finish(self) -> SSEFrame | None:
        """Flush a trailing frame at EOF if the stream ended without a blank line."""
        return self._dispatch()

    def _dispatch(self) -> SSEFrame | None:
        if not self._data_lines:
            self._event_name = None
            return None
        data = "\n".join(self._data_lines)
        event_name = self._event_name
        self._data_lines = []
        self._event_name = None
        return SSEFrame(data=data, event=event_name)


def event_session_id(data: Mapping[str, Any]) -> str | None:
    """Extract the session id carried by a v2 event payload (if any)."""
    raw = data.get("sessionID")
    return raw if isinstance(raw, str) and raw else None


def _decode_data(raw_data: object) -> dict[str, Any]:
    if isinstance(raw_data, str):
        try:
            decoded: object = json.loads(raw_data)
        except (json.JSONDecodeError, ValueError):
            return {}
        return cast(dict[str, Any], decoded) if isinstance(decoded, dict) else {}
    if isinstance(raw_data, dict):
        return cast(dict[str, Any], raw_data)
    return {}


def normalize_event(raw: object, *, event_name: str | None = None) -> dict[str, Any] | None:
    """Normalize one raw v2 SSE event, dropping malformed/noise frames."""
    payload_obj: object = raw
    if isinstance(raw, str):
        try:
            payload_obj = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            logger.debug(
                "Malformed SSE event dropped",
                extra={"event": "opencode_sse_event_dropped", "reason": "json"},
            )
            return None
    if not isinstance(payload_obj, dict):
        return None
    payload: dict[str, Any] = cast(dict[str, Any], payload_obj)

    raw_type = payload.get("type")
    event_type = raw_type if isinstance(raw_type, str) and raw_type else None
    if event_type is None:
        raw_envelope_event = payload.get("event")
        if isinstance(raw_envelope_event, str) and raw_envelope_event:
            event_type = raw_envelope_event
    if event_type is None and isinstance(event_name, str) and event_name:
        event_type = event_name
    if event_type is None:
        return None
    if event_type in _DROPPED_TYPES or event_type.startswith(_DROPPED_PREFIXES):
        return None

    data = _decode_data(payload.get("data"))
    raw_id = payload.get("id")
    event_id = raw_id if isinstance(raw_id, str) else ""
    return {
        "id": event_id,
        "type": event_type,
        "session_id": event_session_id(data),
        "data": data,
    }
