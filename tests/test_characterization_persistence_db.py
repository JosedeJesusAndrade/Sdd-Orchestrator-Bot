"""Characterization: session/DB persistence + v2 SQL/parser semantics.

Covers gaps in ``test_session_parse``/``test_opencode_sessions``/
``test_opencode_db``/``test_session_stats_port``: session-list JSON CLI
invocation, TTL cache/invalidation/failure modes, direct DB path env
resolution, SQL normalization edge cases, direct read-only SQLite error
taxonomy (no ``opencode db``), v2/legacy stats SQL/time/model normalization,
and row-to-message grouping details.

Golden v2 CLI/list output lives in ``tests/characterization_fixtures.py``.
"""

from __future__ import annotations

import logging
import sqlite3
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core_config import INTERNAL_SUBPROCESS_TIMEOUT, OPENCODE_CMD
from opencode import client as opencode_client
from opencode.client import OpenCodeDBError, _normalize_sql, query_opencode_db
from opencode.db import DB_PATH_ENV, default_db_path
from opencode.sessions import _rows_to_messages
from persistence.sessions import (
    fetch_opencode_sessions,
    invalidate_opencode_sessions_cache,
    parse_opencode_session_list,
)
from services.session_service import (
    _ms_to_iso,
    _normalize_model,
    default_session_stats,
)
from tests.characterization_fixtures import (
    V2_SESSION_LIST_OUTPUT,
    V2_SESSION_LIST_PARSED,
)

VALID_SID = "ses_abc123"


@pytest.fixture(autouse=True)
def _clear_session_list_cache() -> Iterator[None]:
    invalidate_opencode_sessions_cache()
    yield
    invalidate_opencode_sessions_cache()


def _completed(argv: list[str], *, returncode: int = 0, stdout: str = "", stderr: str = "") -> Any:
    return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)


# ── persistence.sessions: parser warning + fetch/cache ────────────────


def test_parse_session_list_warns_when_unparseable_output_is_nonempty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        parsed = parse_opencode_session_list("ses_invalid line without time\n")

    assert parsed == []
    events = [getattr(record, "event", "") for record in caplog.records]
    assert "oc_session_parse_empty" in events


async def test_fetch_opencode_sessions_invokes_v2_cli_parses_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        calls.append((argv, kwargs))
        return _completed(argv, stdout=V2_SESSION_LIST_OUTPUT)

    monkeypatch.setattr("persistence.sessions.subprocess.run", fake_run)

    first = await fetch_opencode_sessions()
    second = await fetch_opencode_sessions()

    assert calls[0][0] == [OPENCODE_CMD, "session", "list", "--format", "json"]
    assert calls[0][1]["timeout"] == INTERNAL_SUBPROCESS_TIMEOUT
    assert first == V2_SESSION_LIST_PARSED
    assert second == first
    assert len(calls) == 1

    invalidate_opencode_sessions_cache()
    await fetch_opencode_sessions()
    assert len(calls) == 2


async def test_fetch_opencode_sessions_failures_return_empty_and_are_not_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    mode = {"value": "nonzero"}

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        calls.append(1)
        if mode["value"] == "nonzero":
            return _completed(argv, returncode=3, stderr="boom")
        if mode["value"] == "timeout":
            raise subprocess.TimeoutExpired(cmd="opencode", timeout=1)
        if mode["value"] == "error":
            raise RuntimeError("spawn failed")
        return _completed(argv, stdout=V2_SESSION_LIST_OUTPUT)

    monkeypatch.setattr("persistence.sessions.subprocess.run", fake_run)

    mode["value"] = "nonzero"
    assert await fetch_opencode_sessions() == []
    mode["value"] = "timeout"
    assert await fetch_opencode_sessions() == []
    mode["value"] = "error"
    assert await fetch_opencode_sessions() == []
    mode["value"] = "ok"
    assert len(await fetch_opencode_sessions()) == 2
    assert len(calls) == 4


# ── opencode.db: default path resolution ──────────────────────────────


def test_default_db_path_xdg_then_home_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DB_PATH_ENV, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", "C:/xdg")
    assert default_db_path() == Path("C:/xdg") / "opencode" / "opencode.db"

    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: Path("C:/home")))
    assert default_db_path() == Path("C:/home") / ".local" / "share" / "opencode" / "opencode.db"


# ── opencode.client: SQL normalization + CLI db command/errors ───────


def test_normalize_sql_edge_cases() -> None:
    # Single-line SQL is returned untouched (comments not stripped).
    assert _normalize_sql("SELECT 1 -- comment") == "SELECT 1 -- comment"
    # CRLF + line comment at EOF.
    assert _normalize_sql("SELECT 1\r\nFROM t -- end") == "SELECT 1 FROM t"
    # Unclosed block comment drops the remainder.
    assert _normalize_sql("SELECT /* unterminated\n 2") == "SELECT"
    # Comment markers inside string literals are preserved (newline included).
    assert _normalize_sql("SELECT 'a -- b\nc' FROM t") == "SELECT 'a -- b\nc' FROM t"


async def test_query_opencode_db_direct_sqlite_shape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = tmp_path / "opencode.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("CREATE TABLE sample (answer INTEGER)")
        conn.execute("INSERT INTO sample VALUES (1)")
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setenv(DB_PATH_ENV, str(db_file))

    def fail_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("opencode db subprocess must not be invoked")

    monkeypatch.setattr(subprocess, "run", fail_run)
    assert not hasattr(opencode_client, "subprocess")

    rows = await query_opencode_db("SELECT answer FROM sample", timeout=5)

    assert rows == [{"answer": 1}]


async def test_query_opencode_db_failure_modes_best_effort_vs_strict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = tmp_path / "opencode.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("CREATE TABLE sample (answer INTEGER)")
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setenv(DB_PATH_ENV, str(tmp_path / "missing.db"))
    assert await query_opencode_db("SELECT 1") == []
    with pytest.raises(OpenCodeDBError):
        await query_opencode_db("SELECT 1", raise_on_error=True)

    monkeypatch.setenv(DB_PATH_ENV, str(db_file))
    assert await query_opencode_db("SELECT * FROM missing_table") == []
    with pytest.raises(OpenCodeDBError):
        await query_opencode_db("SELECT * FROM missing_table", raise_on_error=True)

    def timed_out(sql: str, db_path: Path, *, timeout: float = 5.0) -> list[dict[str, Any]]:
        raise TimeoutError("timed out")

    monkeypatch.setattr("opencode.db.read_sql_sync", timed_out)
    assert await query_opencode_db("SELECT 1") == []
    with pytest.raises(OpenCodeDBError, match="timed out"):
        await query_opencode_db("SELECT 1", raise_on_error=True)


async def test_query_opencode_db_allowed_pattern_blocks_before_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_read(sql: str, db_path: Path, *, timeout: float = 5.0) -> list[dict[str, Any]]:
        calls.append(sql)
        return []

    monkeypatch.setattr("opencode.db.read_sql_sync", fake_read)
    sql = "SELECT * FROM t WHERE x = 'unsafe'"
    allowed = r"^safe$"

    assert await query_opencode_db(sql, allowed_pattern=allowed) == []
    with pytest.raises(OpenCodeDBError, match="Blocked"):
        await query_opencode_db(sql, allowed_pattern=allowed, raise_on_error=True)
    assert calls == []


# ── SessionService stats/time/model normalization ──────────────────────


async def test_default_session_stats_v2_sql_and_value_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries: list[tuple[str, dict[str, Any]]] = []

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        queries.append((sql, kwargs))
        if "sqlite_master" in sql:
            return [
                {"name": "session_v2"},
                {"name": "session_message"},
                {"name": "session_part"},
                {"name": "session"},
                {"name": "message"},
                {"name": "part"},
            ]
        if "FROM session_message sm" in sql:
            return [{"count": "5"}]
        if "FROM session_v2" in sql:
            return [
                {
                    "time_created": 1_700_000_000_000,
                    "model": '{"providerID":"deepseek","id":"deepseek-flash"}',
                }
            ]
        return []

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    stats = await default_session_stats(VALID_SID)

    expected_iso = datetime.fromtimestamp(1_700_000_000, tz=UTC).isoformat()
    assert stats == {
        "message_count": "5",
        "created_at": expected_iso,
        "model": "deepseek/deepseek-flash",
    }
    queries_sql = [sql for sql, _ in queries]
    assert len(queries) == 3
    count_sql = next(sql for sql in queries_sql if "FROM session_message sm" in sql)
    session_sql = next(sql for sql in queries_sql if "FROM session_v2" in sql)
    assert f"sm.session_id = '{VALID_SID}'" in count_sql
    assert "session_part" in count_sql
    assert f"FROM session_v2 WHERE id = '{VALID_SID}'" in session_sql
    assert all(kwargs["raise_on_error"] is True for _, kwargs in queries)


def test_ms_to_iso_and_normalize_model_variants() -> None:
    assert _ms_to_iso(0) == "1970-01-01T00:00:00+00:00"
    assert _ms_to_iso("1700000000000") == datetime.fromtimestamp(1_700_000_000, tz=UTC).isoformat()
    assert _ms_to_iso(None) is None
    assert _ms_to_iso(True) is None
    assert _ms_to_iso("not-a-number") is None
    assert _ms_to_iso(10**20) is None

    assert _normalize_model({"providerID": "p", "id": "m"}) == "p/m"
    assert _normalize_model('{"providerID":"p","id":"m"}') == "p/m"
    assert _normalize_model('{"providerID":"p"}') is None
    assert _normalize_model("") is None
    assert _normalize_model(None) is None
    assert _normalize_model("deepseek/flash") == "deepseek/flash"
    assert _normalize_model('"loose"') == "loose"


def test_rows_to_messages_uses_first_row_metadata_and_defaults() -> None:
    messages = _rows_to_messages(
        [
            {
                "message_id": "m1",
                "role": 123,
                "message_time": None,
                "part_type": None,
                "text": "A",
            },
            {
                "message_id": "m1",
                "role": "user",
                "message_time": 5,
                "part_type": "text",
                "text": "B",
            },
        ]
    )

    assert len(messages) == 1
    message = messages[0]
    assert message.id == "m1"
    assert message.role == ""
    assert message.timestamp == 0
    assert message.text == "A\n\nB"
    assert [part.type for part in message.parts] == ["text", "text"]
