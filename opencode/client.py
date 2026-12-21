"""OpenCode CLI client for running prompts and managing sessions."""

import asyncio
import re
from pathlib import Path
from typing import Any

from core_config import INTERNAL_SUBPROCESS_TIMEOUT
from utils.logging import get_module_logger

logger = get_module_logger(__name__)


class OpenCodeDBError(RuntimeError):
    """Raised by ``query_opencode_db`` when a caller opts into hard failures."""


def _normalize_sql(sql: str) -> str:
    """Flatten multi-line SQL into a single line.

    Kept as a pure helper for backward compatibility and direct-callers/tests:
    whitespace inside single-quoted literals is preserved verbatim (``''`` is
    treated as an escaped quote), and line / block comments are dropped because
    collapsing a ``--`` comment into one line would swallow the rest of the
    statement.
    """
    if "\n" not in sql and "\r" not in sql:
        return sql

    parts: list[str] = []
    pending_space = False
    in_string = False
    index = 0
    length = len(sql)
    while index < length:
        char = sql[index]

        if in_string:
            parts.append(char)
            if char == "'":
                if index + 1 < length and sql[index + 1] == "'":
                    parts.append("'")
                    index += 2
                    continue
                in_string = False
            index += 1
            continue

        if char == "'":
            if pending_space and parts:
                parts.append(" ")
            pending_space = False
            in_string = True
            parts.append(char)
            index += 1
            continue

        if char == "-" and index + 1 < length and sql[index + 1] == "-":
            newline = sql.find("\n", index + 2)
            index = length if newline == -1 else newline
            pending_space = True
            continue

        if char == "/" and index + 1 < length and sql[index + 1] == "*":
            comment_end = sql.find("*/", index + 2)
            index = length if comment_end == -1 else comment_end + 2
            pending_space = True
            continue

        if char.isspace():
            pending_space = True
            index += 1
            continue

        if pending_space and parts:
            parts.append(" ")
        pending_space = False
        parts.append(char)
        index += 1

    return "".join(parts)


async def query_opencode_db(
    sql: str,
    allowed_pattern: str | None = None,
    *,
    raise_on_error: bool = False,
    timeout: float | None = None,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Execute a read-only SQL query directly against the OpenCode SQLite file.

    OpenCode v2 removed the ``opencode db`` CLI command, so this wrapper keeps
    its signature/error contract but always reads SQLite directly in read-only
    mode (``mode=ro``) via :func:`opencode.db.read_sql_sync` in an executor
    thread. It never spawns a subprocess.

    Args:
        sql: The SQL to execute. Normalized with :func:`_normalize_sql` for
            compatibility. Callers that interpolate untrusted values MUST
            validate/escape them first.
        allowed_pattern: Optional guard applied to the identifier in
            ``WHERE <ident> = '<word>'``. It cannot understand aliased
            predicates; new callers should validate locally instead.
        raise_on_error: When true, failures raise ``OpenCodeDBError`` instead of
            logging and returning an empty list. Default preserves the historic
            best-effort behavior.
        timeout: Per-call timeout in seconds. ``None`` uses
            ``INTERNAL_SUBPROCESS_TIMEOUT``.
        db_path: Optional SQLite path override (tests/custom installs). ``None``
            uses :func:`opencode.db.default_db_path`.
    """
    from opencode.db import default_db_path, read_sql_sync

    effective_timeout = INTERNAL_SUBPROCESS_TIMEOUT if timeout is None else timeout
    normalized_sql = _normalize_sql(sql)
    if allowed_pattern:
        match = re.search(r'WHERE\s+(\w+)\s*=\s*[\'"](\w+)[\'"]', normalized_sql)
        if match:
            identifier = match.group(2)
            if not re.match(allowed_pattern, identifier):
                logger.warning(
                    "Blocked unsafe SQL query",
                    extra={
                        "event": "sql_blocked",
                        "sql_preview": normalized_sql[:100].replace("\n", " "),
                    },
                )
                if raise_on_error:
                    raise OpenCodeDBError("Blocked unsafe SQL query")
                return []
    path = Path(db_path) if db_path is not None else default_db_path()
    try:
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(
            None,
            lambda: read_sql_sync(normalized_sql, path, timeout=effective_timeout),
        )
        return await asyncio.wait_for(future, timeout=effective_timeout)
    except OpenCodeDBError as e:
        logger.warning(
            "DB query failed",
            extra={
                "event": "db_query_failed",
                "error_type": type(e).__name__,
                "error": str(e)[:100],
            },
        )
        if raise_on_error:
            raise
        return []
    except TimeoutError as e:
        logger.warning(
            "DB query timed out",
            extra={"event": "db_query_failed", "timeout_s": effective_timeout},
        )
        if raise_on_error:
            raise OpenCodeDBError(f"DB query timed out after {effective_timeout}s") from e
        return []
    except Exception as e:
        logger.warning(
            "DB query error",
            extra={
                "event": "db_query_error",
                "error_type": type(e).__name__,
            },
            exc_info=True,
        )
        if raise_on_error:
            raise OpenCodeDBError(f"DB query error ({type(e).__name__}): {e}") from e
        return []
