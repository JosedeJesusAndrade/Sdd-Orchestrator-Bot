"""Pure parser for ``opencode run --format json`` NDJSON output (OpenCode v2)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from typing import Any, cast

logger = logging.getLogger(__name__)

SESSION_ID_RE = re.compile(r"\bses_[A-Za-z0-9]{8,}\b")


def extract_session_id(raw: str) -> str | None:
    """Best-effort ``ses_...`` id from arbitrary CLI output (drift fallback)."""
    match = SESSION_ID_RE.search(raw)
    return match.group(0) if match else None


def _message_from_error_value(error: object) -> str | None:
    if isinstance(error, str):
        return error or None
    if isinstance(error, Mapping):
        mapping = cast(Mapping[str, Any], error)
        message = mapping.get("message")
        if isinstance(message, str) and message:
            return message
        data = mapping.get("data")
        if isinstance(data, Mapping):
            data_message = cast(Mapping[str, Any], data).get("message")
            if isinstance(data_message, str) and data_message:
                return data_message
    return None


def _error_message_from_event(event: Mapping[str, Any]) -> str | None:
    """Human message from a v2 top-level error or a legacy part error."""
    message = _message_from_error_value(event.get("error"))
    if message is not None:
        return message
    part = event.get("part")
    if isinstance(part, Mapping):
        part_mapping = cast(Mapping[str, Any], part)
        nested = _message_from_error_value(part_mapping.get("error"))
        if nested is not None:
            return nested
        part_message = part_mapping.get("message")
        if isinstance(part_message, str) and part_message:
            return part_message
    event_message = event.get("message")
    if isinstance(event_message, str) and event_message:
        return event_message
    return None


def parse_run_output(raw_stdout: str) -> tuple[str, str | None]:
    """Extract assistant text + sessionID from ``opencode run --format json``.

    The CLI emits NDJSON: one event per line. Each event carries the top-level
    ``sessionID``; assistant text lives in ``part.text`` of ``type == "text"``
    events. The default (non-JSON) format prints each text part followed by a
    newline, so the reconstruction joins parts with ``\\n`` and keeps one
    trailing newline. A top-level ``type == "error"`` event (v2 shape without
    ``part``) contributes its human message when there is no visible text.

    Robustness: if the output is not valid NDJSON (CLI version drift), the raw
    stdout is returned as the response text with the session id recovered by
    the ``ses_...`` regex when present. A prompt that echoes an id could be
    adopted, but this path only runs when JSON parsing failed.
    """
    if not raw_stdout.strip():
        return "", None

    texts: list[str] = []
    error_texts: list[str] = []
    session_id: str | None = None

    try:
        for line in raw_stdout.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            raw_event: object = json.loads(stripped)
            if not isinstance(raw_event, dict):
                raise ValueError("event is not a JSON object")
            event = cast(dict[str, Any], raw_event)

            event_session = event.get("sessionID")
            if not session_id and isinstance(event_session, str) and event_session:
                session_id = event_session

            raw_part = event.get("part")
            part = cast(dict[str, Any], raw_part) if isinstance(raw_part, dict) else None
            if part is not None:
                part_session = part.get("sessionID")
                if not session_id and isinstance(part_session, str) and part_session:
                    session_id = part_session

            event_type = event.get("type")
            if event_type == "text":
                if part is not None:
                    text = part.get("text")
                    if isinstance(text, str):
                        texts.append(text)
            elif event_type == "error":
                message = _error_message_from_event(event)
                if message:
                    error_texts.append(message)
    except (json.JSONDecodeError, ValueError, TypeError):
        logger.warning(
            "Could not parse JSON output; falling back to raw stdout",
            extra={"event": "json_output_parse_failed", "cmd": "opencode"},
        )
        return raw_stdout, extract_session_id(raw_stdout)

    # Parsing succeeded but the event shape may have changed with no id: keep
    # the continuity with the same regex instead of starting cold.
    if not session_id:
        session_id = extract_session_id(raw_stdout)
    if texts:
        return "\n".join(texts) + "\n", session_id
    if error_texts:
        return "\n".join(error_texts) + "\n", session_id
    return "", session_id
