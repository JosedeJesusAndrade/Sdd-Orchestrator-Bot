"""OpenCode implementation of the read-only agent-session seam.

Every query goes through ``self._query``, which reads the OpenCode SQLite file
directly in read-only mode (``mode=ro``) via :func:`query_opencode_db` (no CLI
subprocess). When the v2 tables (``session_v2`` + ``session_message``) exist,
reads prefer those tables, union legacy-only rows and dedupe by id preferring
v2; legacy-only databases and rows use the unchanged legacy SQL/mapping. SQL is
interpolated because SQLite has no parameter binding here: every ``real_id`` is
validated with :func:`is_valid_real_id` and every interpolated string is
quote-escaped with the SQL-standard ``''`` rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core_config import BASE_DIR
from opencode.client import query_opencode_db
from services.agent_sessions import (
    ConversationSummary,
    InvalidSessionIdError,
    Message,
    MessagePart,
    is_valid_real_id,
)
from services.opencode_v2.db import (
    build_v2_count_sql,
    build_v2_get_session_sql,
    build_v2_legacy_messages_sql,
    build_v2_list_sql,
    build_v2_messages_page_sql,
    clamp_limit,
    has_v2_tables,
    normalize_directory,
    normalize_v2_message,
    sql_quote,
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
HISTORY_QUERY_TIMEOUT = 20.0

_TABLES_SQL = "SELECT name FROM sqlite_master WHERE type = 'table'"

# ── SQL builders (pure; exercised directly against a tmp sqlite DB) ────


def _sql_quote(value: str) -> str:
    """Escape a literal for single-quoted SQL interpolation."""
    return value.replace("'", "''")


def _clamp_limit(limit: int) -> int:
    return max(1, min(MAX_LIMIT, limit))


def _build_list_sql(directory: str, limit: int = DEFAULT_LIMIT) -> str:
    return (
        "SELECT s.id AS real_id, "
        "s.title AS title, "
        "s.time_created AS created_at, "
        "s.time_updated AS updated_at, "
        "(SELECT COUNT(*) FROM message m WHERE m.session_id = s.id) AS message_count, "
        "s.directory AS directory, "
        "s.agent AS agent "
        "FROM session s "
        "WHERE s.parent_id IS NULL "
        f"AND s.directory = '{_sql_quote(directory)}' "
        "ORDER BY s.time_updated DESC "
        f"LIMIT {_clamp_limit(limit)}"
    )


def _build_count_sql(directory: str) -> str:
    return (
        "SELECT COUNT(*) AS session_count "
        "FROM session s "
        "WHERE s.parent_id IS NULL "
        f"AND s.directory = '{_sql_quote(directory)}'"
    )


def _build_messages_sql(real_id: str, limit: int = DEFAULT_LIMIT, before: int | None = None) -> str:
    before_clause = f"\n      AND m.time_created < {int(before)}" if before is not None else ""
    return (
        "WITH page AS (\n"
        "    SELECT m.id, m.time_created, m.data\n"
        "    FROM message m\n"
        f"    WHERE m.session_id = '{_sql_quote(real_id)}'\n"
        "      AND EXISTS (\n"
        "          SELECT 1 FROM part tp\n"
        "          WHERE tp.message_id = m.id\n"
        "            AND json_extract(tp.data, '$.type') = 'text'\n"
        "      )"
        f"{before_clause}\n"
        "    ORDER BY m.time_created DESC, m.id DESC\n"
        f"    LIMIT {_clamp_limit(limit)}\n"
        ")\n"
        "SELECT page.id AS message_id,\n"
        "       page.time_created AS message_time,\n"
        "       json_extract(page.data, '$.role') AS role,\n"
        "       p.id AS part_id,\n"
        "       p.time_created AS part_time,\n"
        "       json_extract(p.data, '$.type') AS part_type,\n"
        "       json_extract(p.data, '$.text') AS text\n"
        "FROM page\n"
        "JOIN part p ON p.message_id = page.id\n"
        "WHERE json_extract(p.data, '$.type') = 'text'\n"
        "ORDER BY page.time_created, page.id, p.time_created, p.id"
    )


def _build_get_session_sql(real_id: str) -> str:
    return (
        "SELECT s.id AS real_id, "
        "s.title AS title, "
        "s.time_created AS created_at, "
        "s.time_updated AS updated_at, "
        "(SELECT COUNT(*) FROM message m WHERE m.session_id = s.id) AS message_count, "
        "s.directory AS directory, "
        "s.agent AS agent "
        "FROM session s "
        f"WHERE s.id = '{_sql_quote(real_id)}' "
        "AND s.parent_id IS NULL "
        "LIMIT 1"
    )


# ── Row mapping ────────────────────────────────────────────────────────


def _to_summary(row: dict[str, Any]) -> ConversationSummary:
    return ConversationSummary(
        real_id=str(row.get("real_id") or ""),
        title=str(row.get("title") or ""),
        created_at=int(row.get("created_at") or 0),
        updated_at=int(row.get("updated_at") or 0),
        message_count=int(row.get("message_count") or 0),
        directory=normalize_directory(str(row.get("directory") or "")),
        agent=str(row.get("agent") or ""),
    )


def _rows_to_messages(rows: list[dict[str, Any]]) -> list[Message]:
    """Group ordered part rows into messages, preserving SQL order."""
    grouped: dict[str, tuple[str, int, list[MessagePart]]] = {}

    for row in rows:
        message_id = row.get("message_id")
        if message_id is None:
            continue
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            continue

        key = str(message_id)
        entry = grouped.get(key)
        if entry is None:
            role = row.get("role")
            timestamp = row.get("message_time")
            entry = (
                str(role) if isinstance(role, str) else "",
                int(timestamp or 0),
                [],
            )
            grouped[key] = entry

        part_type = row.get("part_type")
        entry[2].append(
            MessagePart(
                type=str(part_type) if isinstance(part_type, str) else "text",
                text=text,
            )
        )

    return [
        Message(
            id=message_id,
            role=role,
            text="\n\n".join(part.text for part in parts),
            timestamp=timestamp,
            parts=tuple(parts),
        )
        for message_id, (role, timestamp, parts) in grouped.items()
    ]


def _table_names(rows: list[dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for row in rows:
        name = row.get("name")
        if isinstance(name, str) and name:
            names.add(name)
    return names


# ── Implementation ─────────────────────────────────────────────────────


class OpenCodeSessions:
    """Read-only OpenCode history source backed by ``opencode.db``."""

    def __init__(
        self,
        default_directory: str | Path = BASE_DIR,
        *,
        direct: bool = False,
        db_path: str | Path | None = None,
    ) -> None:
        self._default_directory = Path(default_directory)
        # Retained for call-site/API compatibility: both paths now read SQLite
        # directly (OpenCode v2 has no database CLI command).
        self._direct = direct
        self._db_path = Path(db_path) if db_path is not None else None

    def _directory(self, directory: str | None) -> str:
        return normalize_directory(directory or self._default_directory)

    @staticmethod
    def _validate(real_id: str) -> None:
        if not is_valid_real_id(real_id):
            raise InvalidSessionIdError(real_id)

    async def _query(self, sql: str) -> list[dict[str, Any]]:
        """Run a read-only history query directly against SQLite."""
        return await query_opencode_db(
            sql,
            raise_on_error=True,
            timeout=HISTORY_QUERY_TIMEOUT,
            db_path=self._db_path,
        )

    async def _tables(self) -> set[str]:
        return _table_names(await self._query(_TABLES_SQL))

    async def list_sessions(
        self, directory: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> list[ConversationSummary]:
        target_directory = self._directory(directory)
        tables = await self._tables()
        if has_v2_tables(tables):
            sql = build_v2_list_sql(
                target_directory,
                limit,
                include_legacy="session" in tables,
                include_legacy_messages={"message", "part"} <= tables,
                include_session_part="session_part" in tables,
            )
        else:
            sql = _build_list_sql(target_directory, limit)
        rows = await self._query(sql)
        return [_to_summary(row) for row in rows]

    async def count_sessions(self, directory: str | None = None) -> int:
        """Exact, uncapped count (the list page caps at :data:`MAX_LIMIT`)."""
        target_directory = self._directory(directory)
        tables = await self._tables()
        if has_v2_tables(tables):
            sql = build_v2_count_sql(target_directory, include_legacy="session" in tables)
        else:
            sql = _build_count_sql(target_directory)
        rows = await self._query(sql)
        if not rows:
            return 0
        return int(rows[0].get("session_count") or 0)

    async def get_messages(
        self, real_id: str, limit: int = DEFAULT_LIMIT, before: int | None = None
    ) -> list[Message]:
        self._validate(real_id)
        clamped_limit = clamp_limit(limit)
        tables = await self._tables()
        if not has_v2_tables(tables):
            sql = _build_messages_sql(real_id, clamped_limit, before)
            rows = await self._query(sql)
            return _rows_to_messages(rows)
        return await self._get_v2_messages(real_id, clamped_limit, before, tables)

    async def _v2_parts_for_rows(
        self, rows: list[dict[str, Any]]
    ) -> dict[str, list[dict[str, Any]]]:
        message_ids: list[str] = []
        for row in rows:
            if row.get("type") != "assistant":
                continue
            message_id = row.get("id")
            if isinstance(message_id, str) and message_id and message_id not in message_ids:
                message_ids.append(message_id)
        if not message_ids:
            return {}
        id_list = ", ".join(f"'{sql_quote(message_id)}'" for message_id in message_ids)
        part_rows = await self._query(
            "SELECT message_id, ordinal, type, data FROM session_part "
            f"WHERE message_id IN ({id_list}) AND type = 'text' "
            "ORDER BY message_id, ordinal"
        )
        grouped: dict[str, list[dict[str, Any]]] = {}
        for part_row in part_rows:
            message_id = part_row.get("message_id")
            if isinstance(message_id, str) and message_id:
                grouped.setdefault(message_id, []).append(part_row)
        return grouped

    async def _get_v2_messages(
        self,
        real_id: str,
        limit: int,
        before: int | None,
        tables: set[str],
    ) -> list[Message]:
        include_parts = "session_part" in tables
        page_size = clamp_limit(max(limit * 4, 50))
        entries: dict[str, tuple[tuple[int, int, str], Message]] = {}
        offset = 0
        while len(entries) < limit:
            rows = await self._query(
                build_v2_messages_page_sql(real_id, page_size, before, offset=offset)
            )
            if not rows:
                break
            parts_by_message = await self._v2_parts_for_rows(rows) if include_parts else {}
            for row in rows:
                message_id = row.get("id")
                if not isinstance(message_id, str) or not message_id:
                    continue
                message = normalize_v2_message(row, parts_by_message.get(message_id, []))
                if message is None:
                    continue
                seq_value = row.get("seq")
                seq = (
                    seq_value
                    if isinstance(seq_value, int) and not isinstance(seq_value, bool)
                    else 0
                )
                entries[message_id] = ((message.timestamp, seq, message_id), message)
                if len(entries) >= limit:
                    break
            if len(rows) < page_size:
                break
            offset += len(rows)

        if {"message", "part"} <= tables:
            legacy_rows = await self._query(build_v2_legacy_messages_sql(real_id, before))
            for message in _rows_to_messages(legacy_rows):
                entries.setdefault(message.id, ((message.timestamp, 0, message.id), message))

        ordered = [message for _, message in sorted(entries.values(), key=lambda item: item[0])]
        if len(ordered) > limit:
            ordered = ordered[-limit:]
        return ordered

    async def get_session(self, real_id: str) -> ConversationSummary | None:
        self._validate(real_id)
        tables = await self._tables()
        if has_v2_tables(tables):
            sql = build_v2_get_session_sql(
                real_id,
                include_legacy="session" in tables,
                include_legacy_messages={"message", "part"} <= tables,
                include_session_part="session_part" in tables,
            )
        else:
            sql = _build_get_session_sql(real_id)
        rows = await self._query(sql)
        return _to_summary(rows[0]) if rows else None
