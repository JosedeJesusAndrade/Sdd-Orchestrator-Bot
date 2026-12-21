"""Pure mapping and SQL builders for the OpenCode v2 SQLite schema.

The v2 engine stores authoritative sessions in ``session_v2`` and messages/parts in
``session_message``/``session_part``; legacy ``session``/``message``/``part`` rows may
still be present for older data. This module converts raw rows to domain objects and
builds read-only SQL that prefers v2 rows while unioning legacy-only rows. It performs
no I/O (stdlib + pure dataclasses only).
"""

from __future__ import annotations

import json
import math
import posixpath
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from services.agent_sessions import Message, MessagePart

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def sql_quote(value: str) -> str:
    """Escape a literal for single-quoted SQL interpolation."""
    return value.replace("'", "''")


def clamp_limit(limit: int) -> int:
    """Clamp a message/page limit to the supported 1..200 range."""
    return max(1, min(MAX_LIMIT, int(limit)))


def normalize_directory(directory: str | Path) -> str:
    """Normalize a directory to a canonical forward-slash posix form.

    Backslashes are converted to slashes, trailing slashes are dropped and
    ``.``/``..`` segments are collapsed (matching :meth:`Path.as_posix` on the
    resolved workdirs) without touching an empty value.
    """
    text = str(directory).replace("\\", "/")
    if not text:
        return ""
    return posixpath.normpath(text)


def table_exists(tables: Iterable[object] | sqlite3.Connection, name: str) -> bool:
    """Return whether ``name`` exists in sqlite_master rows or a connection."""
    if isinstance(tables, sqlite3.Connection):
        rows = tables.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return any(row and row[0] == name for row in rows)
    for row in tables:
        if isinstance(row, str) and row == name:
            return True
        if isinstance(row, Mapping) and cast(Mapping[str, Any], row).get("name") == name:
            return True
    return False


def has_v2_tables(tables: Iterable[object] | sqlite3.Connection) -> bool:
    """Both ``session_v2`` and ``session_message`` are required for the v2 path."""
    return table_exists(tables, "session_v2") and table_exists(tables, "session_message")


def _load_json_object(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(cast(Mapping[str, Any], value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return {}
        if isinstance(parsed, Mapping):
            return dict(cast(Mapping[str, Any], parsed))
    return {}


def _optional_ms(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            try:
                return int(float(text))
            except ValueError:
                return None
    return None


def _message_timestamp(row: Mapping[str, Any], data: Mapping[str, Any]) -> int:
    timestamp = _optional_ms(row.get("time_created"))
    if timestamp is not None and timestamp != 0:
        return timestamp
    time_obj = data.get("time")
    if isinstance(time_obj, Mapping):
        nested = _optional_ms(cast(Mapping[str, Any], time_obj).get("created"))
        if nested is not None:
            return nested
    return timestamp or 0


def _inline_text_parts(data: Mapping[str, Any]) -> list[MessagePart]:
    content = data.get("content")
    if not isinstance(content, list):
        return []
    parts: list[MessagePart] = []
    for item in content:
        if not isinstance(item, Mapping):
            continue
        entry = cast(Mapping[str, Any], item)
        if entry.get("type") != "text":
            continue
        text = entry.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(MessagePart(type="text", text=text))
    return parts


def _part_text_parts(part_rows: Sequence[Mapping[str, Any]]) -> list[MessagePart]:
    ordered: list[tuple[int, int, str]] = []
    for index, part_row in enumerate(part_rows):
        if not isinstance(part_row, Mapping):
            continue
        row = part_row
        data = _load_json_object(row.get("data"))
        part_type = row.get("type") or data.get("type")
        if part_type != "text":
            continue
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        ordinal = row.get("ordinal")
        sort_key = (
            int(ordinal) if isinstance(ordinal, int) and not isinstance(ordinal, bool) else index
        )
        ordered.append((sort_key, index, text))
    ordered.sort(key=lambda item: (item[0], item[1]))
    return [MessagePart(type="text", text=text) for _, _, text in ordered]


def normalize_v2_message(
    row: Mapping[str, Any], part_rows: Sequence[Mapping[str, Any]]
) -> Message | None:
    """Map one ``session_message`` row (plus its parts) to a visible ``Message``.

    Only user text and assistant ``type == "text"`` content survive. Inline
    ``data.content`` is preferred; when it yields no visible text, ``session_part``
    rows of type ``text`` ordered by ordinal are used instead. Reasoning, tool,
    system, idle, compaction, skill, shell, synthetic and switched records are
    dropped, as are blank messages.
    """
    message_id = row.get("id")
    if not isinstance(message_id, str) or not message_id:
        return None
    message_type = row.get("type")
    if message_type not in ("user", "assistant"):
        return None

    data = _load_json_object(row.get("data"))
    if message_type == "user":
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        parts = [MessagePart(type="text", text=text)]
        role = "user"
    else:
        parts = _inline_text_parts(data)
        if not parts:
            parts = _part_text_parts(part_rows)
        if not parts:
            return None
        role = "assistant"

    return Message(
        id=message_id,
        role=role,
        text="\n\n".join(part.text for part in parts),
        timestamp=_message_timestamp(row, data),
        parts=tuple(parts),
    )


def _json_text_trim(alias: str, path: str = "$.text") -> str:
    return (
        f"trim(COALESCE(CASE WHEN json_valid({alias}.data) "
        f"THEN json_extract({alias}.data, '{path}') ELSE NULL END, ''))"
    )


def _json_type(alias: str) -> str:
    return (
        f"trim(COALESCE(CASE WHEN json_valid({alias}.data) "
        f"THEN json_extract({alias}.data, '$.type') ELSE NULL END, ''))"
    )


def _legacy_part_text_predicate(alias: str = "lp") -> str:
    return f"({_json_type(alias)} = 'text' AND {_json_text_trim(alias)} <> '')"


def build_visible_message_predicate(table_alias: str = "sm", *, include_parts: bool = True) -> str:
    """SQL predicate (JSON1) for visible v2 messages on ``table_alias``."""
    alias = table_alias
    user = f"({alias}.type = 'user' AND {_json_text_trim(alias)} <> '')"
    inline_content = (
        f"CASE WHEN json_valid({alias}.data) "
        f"THEN COALESCE(json_extract({alias}.data, '$.content'), '[]') ELSE '[]' END"
    )
    inline = (
        f"EXISTS (SELECT 1 FROM json_each({inline_content}) AS je "
        "WHERE json_extract(je.value, '$.type') = 'text' "
        "AND trim(COALESCE(json_extract(je.value, '$.text'), '')) <> '')"
    )
    if include_parts:
        parts = (
            "EXISTS (SELECT 1 FROM session_part sp "
            f"WHERE sp.message_id = {alias}.id AND sp.type = 'text' "
            f"AND {_json_text_trim('sp')} <> '')"
        )
        assistant = f"({alias}.type = 'assistant' AND ({inline} OR {parts}))"
    else:
        assistant = f"({alias}.type = 'assistant' AND {inline})"
    return f"({user} OR {assistant})"


def _directory_match(alias: str, directory: str) -> str:
    normalized = normalize_directory(directory)
    return f"REPLACE({alias}.directory, char(92), '/') = '{sql_quote(normalized)}' COLLATE NOCASE"


def _v2_message_count_expression(
    session_alias: str,
    *,
    include_legacy_messages: bool,
    include_session_part: bool,
) -> str:
    predicate = build_visible_message_predicate("sm", include_parts=include_session_part)
    v2_count = (
        "(SELECT COUNT(*) FROM session_message sm "
        f"WHERE sm.session_id = {session_alias}.id AND {predicate})"
    )
    if not include_legacy_messages:
        return v2_count
    legacy_count = (
        "(SELECT COUNT(*) FROM message lm WHERE lm.session_id = "
        f"{session_alias}.id AND NOT EXISTS (SELECT 1 FROM session_message sm2 "
        "WHERE sm2.id = lm.id) AND EXISTS (SELECT 1 FROM part lp "
        f"WHERE lp.message_id = lm.id AND {_legacy_part_text_predicate('lp')}))"
    )
    return f"({v2_count} + {legacy_count})"


def build_v2_list_sql(
    directory: str,
    limit: int = DEFAULT_LIMIT,
    *,
    include_legacy: bool = True,
    include_legacy_messages: bool = True,
    include_session_part: bool = True,
) -> str:
    """Union v2 root sessions with legacy-only root sessions for ``directory``."""
    count_expr = _v2_message_count_expression(
        "s",
        include_legacy_messages=include_legacy_messages,
        include_session_part=include_session_part,
    )
    v2_branch = (
        "SELECT s.id AS real_id, "
        "COALESCE(s.title, '') AS title, "
        "s.time_created AS created_at, "
        "s.time_updated AS updated_at, "
        f"{count_expr} AS message_count, "
        "REPLACE(s.directory, char(92), '/') AS directory, "
        "COALESCE(s.agent, '') AS agent "
        "FROM session_v2 s "
        "WHERE s.parent_id IS NULL "
        f"AND {_directory_match('s', directory)}"
    )
    branches = [v2_branch]
    if include_legacy:
        if include_legacy_messages:
            legacy_count = "(SELECT COUNT(*) FROM message lm WHERE lm.session_id = s.id)"
        else:
            legacy_count = "0"
        legacy_branch = (
            "SELECT s.id AS real_id, "
            "COALESCE(s.title, '') AS title, "
            "s.time_created AS created_at, "
            "s.time_updated AS updated_at, "
            f"{legacy_count} AS message_count, "
            "REPLACE(s.directory, char(92), '/') AS directory, "
            "COALESCE(s.agent, '') AS agent "
            "FROM session s "
            "WHERE s.parent_id IS NULL "
            f"AND {_directory_match('s', directory)} "
            "AND s.id NOT IN (SELECT id FROM session_v2)"
        )
        branches.append(legacy_branch)
    union = " UNION ALL ".join(branches)
    return f"{union} ORDER BY updated_at DESC LIMIT {clamp_limit(limit)}"


def build_v2_count_sql(directory: str, *, include_legacy: bool = True) -> str:
    """Exact root-session count for a directory across v2 and legacy-only rows."""
    branches = [
        "SELECT s.id FROM session_v2 s WHERE s.parent_id IS NULL "
        f"AND {_directory_match('s', directory)}"
    ]
    if include_legacy:
        branches.append(
            "SELECT s.id FROM session s WHERE s.parent_id IS NULL "
            f"AND {_directory_match('s', directory)} "
            "AND s.id NOT IN (SELECT id FROM session_v2)"
        )
    inner = " UNION ALL ".join(branches)
    return f"SELECT COUNT(*) AS session_count FROM ({inner})"


def build_v2_get_session_sql(
    real_id: str,
    *,
    include_legacy: bool = True,
    include_legacy_messages: bool = True,
    include_session_part: bool = True,
) -> str:
    """Lookup one root session, preferring the ``session_v2`` row."""
    quoted_id = sql_quote(real_id)
    count_expr = _v2_message_count_expression(
        "s",
        include_legacy_messages=include_legacy_messages,
        include_session_part=include_session_part,
    )
    v2_branch = (
        "SELECT s.id AS real_id, COALESCE(s.title, '') AS title, "
        "s.time_created AS created_at, s.time_updated AS updated_at, "
        f"{count_expr} AS message_count, "
        "REPLACE(s.directory, char(92), '/') AS directory, "
        "COALESCE(s.agent, '') AS agent "
        "FROM session_v2 s "
        f"WHERE s.id = '{quoted_id}' AND s.parent_id IS NULL"
    )
    branches = [v2_branch]
    if include_legacy:
        if include_legacy_messages:
            legacy_count = "(SELECT COUNT(*) FROM message lm WHERE lm.session_id = s.id)"
        else:
            legacy_count = "0"
        legacy_branch = (
            "SELECT s.id AS real_id, COALESCE(s.title, '') AS title, "
            "s.time_created AS created_at, s.time_updated AS updated_at, "
            f"{legacy_count} AS message_count, "
            "REPLACE(s.directory, char(92), '/') AS directory, "
            "COALESCE(s.agent, '') AS agent "
            "FROM session s "
            f"WHERE s.id = '{quoted_id}' AND s.parent_id IS NULL "
            "AND s.id NOT IN (SELECT id FROM session_v2)"
        )
        branches.append(legacy_branch)
    union = " UNION ALL ".join(branches)
    return f"SELECT * FROM ({union}) LIMIT 1"


def build_v2_messages_page_sql(
    real_id: str,
    limit: int = DEFAULT_LIMIT,
    before: int | None = None,
    *,
    offset: int = 0,
) -> str:
    """Page ``session_message`` rows (newest first) for Python-side normalization."""
    before_clause = f" AND sm.time_created < {int(before)}" if before is not None else ""
    safe_offset = max(0, int(offset))
    return (
        "SELECT sm.id AS id, sm.session_id AS session_id, sm.type AS type, "
        "sm.seq AS seq, sm.time_created AS time_created, sm.data AS data "
        "FROM session_message sm "
        f"WHERE sm.session_id = '{sql_quote(real_id)}' "
        "AND sm.type IN ('user', 'assistant')"
        f"{before_clause} "
        "ORDER BY sm.time_created DESC, sm.seq DESC, sm.id DESC "
        f"LIMIT {clamp_limit(limit)} OFFSET {safe_offset}"
    )


def build_v2_legacy_messages_sql(real_id: str, before: int | None = None) -> str:
    """Visible legacy-part messages whose ids are absent from ``session_message``."""
    before_clause = f" AND m.time_created < {int(before)}" if before is not None else ""
    return (
        "SELECT m.id AS message_id, m.time_created AS message_time, "
        "json_extract(m.data, '$.role') AS role, "
        "p.id AS part_id, p.time_created AS part_time, "
        "json_extract(p.data, '$.type') AS part_type, "
        "json_extract(p.data, '$.text') AS text "
        "FROM message m "
        "JOIN part p ON p.message_id = m.id "
        f"WHERE m.session_id = '{sql_quote(real_id)}' "
        "AND NOT EXISTS (SELECT 1 FROM session_message sm WHERE sm.id = m.id) "
        "AND json_extract(p.data, '$.type') = 'text'"
        f"{before_clause} "
        "ORDER BY m.time_created, m.id, p.time_created, p.id"
    )


def build_visible_count_sql(
    real_id: str,
    *,
    include_parts: bool = True,
    include_legacy_messages: bool = True,
) -> str:
    """Count visible domain messages for stats/enrichment (v2 + legacy-only)."""
    quoted_id = sql_quote(real_id)
    predicate = build_visible_message_predicate("sm", include_parts=include_parts)
    branches = [
        "SELECT sm.id AS id FROM session_message sm "
        f"WHERE sm.session_id = '{quoted_id}' AND {predicate}"
    ]
    if include_legacy_messages:
        branches.append(
            "SELECT lm.id AS id FROM message lm "
            f"WHERE lm.session_id = '{quoted_id}' "
            "AND NOT EXISTS (SELECT 1 FROM session_message sm2 WHERE sm2.id = lm.id) "
            "AND EXISTS (SELECT 1 FROM part lp WHERE lp.message_id = lm.id "
            f"AND {_legacy_part_text_predicate('lp')})"
        )
    inner = " UNION ALL ".join(branches)
    return f"SELECT COUNT(*) AS count FROM ({inner})"


def format_session_updated(ms: object, *, now: datetime | None = None) -> str:
    """Format epoch-ms as local ``HH:MM`` or ``HH:MM · D/M/YYYY`` display text."""
    if ms is None or isinstance(ms, bool):
        return ""
    if isinstance(ms, str):
        text = ms.strip()
        if not text:
            return ""
        try:
            numeric = float(text)
        except ValueError:
            return ""
    elif isinstance(ms, (int, float)):
        numeric = float(ms)
    else:
        return ""
    if not math.isfinite(numeric):
        return ""

    try:
        moment = datetime.fromtimestamp(numeric / 1000.0)
    except (OverflowError, OSError, ValueError):
        return ""

    if now is None:
        reference = datetime.now()
    elif now.tzinfo is not None:
        reference = now.astimezone().replace(tzinfo=None)
    else:
        reference = now

    clock = f"{moment.hour:02d}:{moment.minute:02d}"
    if moment.date() == reference.date():
        return clock
    return f"{clock} · {moment.day}/{moment.month}/{moment.year}"
