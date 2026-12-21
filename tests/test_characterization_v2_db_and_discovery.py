"""Characterization: OpenCode v2 DB, history, stats/schema and discovery.

Hermetic tmp SQLite fixtures cover the v2 schema (``session_v2``,
``session_message``, ``session_part``) unioned with legacy-only rows, overlap
dedupe (v2 wins), inline vs ``session_part`` text storage, visible-only history
and matching counts, directory ms/posix normalization, direct read-only SQLite
with no ``opencode db`` subprocess, sessions stats/schema exploration, and
``opencode session list --format json`` ms-to-display mapping with legacy text
fallback.
"""

from __future__ import annotations

import ast
import json
import logging
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from core_config import INTERNAL_SUBPROCESS_TIMEOUT, OPENCODE_CMD
from opencode import client as opencode_client
from opencode.client import OpenCodeDBError, query_opencode_db
from opencode.db import DB_PATH_ENV, read_sql_sync
from opencode.sessions import OpenCodeSessions
from persistence.sessions import (
    fetch_opencode_sessions,
    invalidate_opencode_sessions_cache,
    parse_opencode_session_list,
)
from services.agent_sessions import Message, MessagePart
from services.opencode_v2.db import (
    build_v2_list_sql,
    build_v2_messages_page_sql,
    build_visible_count_sql,
    build_visible_message_predicate,
    format_session_updated,
    has_v2_tables,
    normalize_v2_message,
    table_exists,
)
from services.session_service import SessionService, default_session_stats
from services.session_store import SessionStore
from tests.characterization_fixtures import (
    V1_SESSION_LIST_OUTPUT,
    V2_DB_CORE_DDL,
    V2_DB_DDL,
    V2_DB_DIRECTORY,
    V2_DB_LEGACY_DDL,
    V2_DB_LEGACY_MESSAGE_ROWS,
    V2_DB_LEGACY_PART_ROWS,
    V2_DB_LEGACY_SESSION_ROWS,
    V2_DB_SESSION_MESSAGE_ROWS,
    V2_DB_SESSION_PART_ROWS,
    V2_DB_SESSION_ROWS,
    V2_SESSION_LIST_OUTPUT,
    V2_SESSION_LIST_PARSED,
)

ROOT = Path(__file__).resolve().parent.parent

_CORE_DDL_WITHOUT_PARTS = """
CREATE TABLE session_v2 (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    parent_id TEXT,
    directory TEXT NOT NULL,
    title TEXT,
    version TEXT,
    agent TEXT,
    model TEXT,
    time_created INTEGER NOT NULL,
    time_updated INTEGER NOT NULL
);
CREATE TABLE session_message (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    type TEXT NOT NULL,
    seq INTEGER NOT NULL,
    time_created INTEGER NOT NULL,
    time_updated INTEGER NOT NULL,
    data TEXT NOT NULL
);
"""


@pytest.fixture(autouse=True)
def _clear_session_list_cache() -> Iterator[None]:
    invalidate_opencode_sessions_cache()
    yield
    invalidate_opencode_sessions_cache()


def _insert_rows(conn: sqlite3.Connection, table: str, rows: list[dict[str, Any]]) -> None:
    for row in rows:
        columns = ", ".join(row)
        placeholders = ", ".join("?" for _ in row)
        conn.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
            tuple(row.values()),
        )


def _make_v2_db(tmp_path: Path, *, include_legacy: bool = True, name: str = "opencode.db") -> Path:
    db_file = tmp_path / name
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(V2_DB_DDL if include_legacy else V2_DB_CORE_DDL)
        _insert_rows(conn, "session_v2", V2_DB_SESSION_ROWS)
        _insert_rows(conn, "session_message", V2_DB_SESSION_MESSAGE_ROWS)
        _insert_rows(conn, "session_part", V2_DB_SESSION_PART_ROWS)
        if include_legacy:
            _insert_rows(conn, "session", V2_DB_LEGACY_SESSION_ROWS)
            _insert_rows(conn, "message", V2_DB_LEGACY_MESSAGE_ROWS)
            _insert_rows(conn, "part", V2_DB_LEGACY_PART_ROWS)
        conn.commit()
    finally:
        conn.close()
    return db_file


def _iso_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).isoformat()


# ── v2 list/count/get_session union + normalization ────────────────────


async def test_v2_list_union_dedupes_orders_and_normalizes_directory(tmp_path: Path) -> None:
    db_file = _make_v2_db(tmp_path)
    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)

    listed = await sessions.list_sessions()

    assert [item.real_id for item in listed] == [
        "ses_overlap",
        "ses_v2only",
        "ses_v2root1",
        "ses_legacyonly",
    ]
    assert [item.title for item in listed] == [
        "V2 title wins",
        "V2 only",
        "V2 root",
        "Legacy only",
    ]
    assert [item.agent for item in listed] == ["v2-agent", "", "build", "plan"]
    assert [item.directory for item in listed] == [V2_DB_DIRECTORY] * 4
    assert [item.message_count for item in listed] == [0, 1, 4, 1]
    assert await sessions.count_sessions() == 4

    limited = await sessions.list_sessions(limit=1)
    assert [item.real_id for item in limited] == ["ses_overlap"]

    native = await OpenCodeSessions("C:/unused", db_path=db_file).list_sessions(
        directory="C:\\Workspace\\Demo"
    )
    assert [item.real_id for item in native] == [item.real_id for item in listed]
    assert (
        await OpenCodeSessions("C:/unused", db_path=db_file).count_sessions(
            directory="C:\\Workspace\\Demo"
        )
        == 4
    )
    trailing = await OpenCodeSessions("C:/unused", db_path=db_file).list_sessions(
        directory="C:/Workspace/./Demo/"
    )
    assert [item.real_id for item in trailing] == [item.real_id for item in listed]

    overlap = await sessions.get_session("ses_overlap")
    assert overlap is not None
    assert overlap.title == "V2 title wins"
    assert overlap.updated_at == 7000
    legacy_only = await sessions.get_session("ses_legacyonly")
    assert legacy_only is not None
    assert legacy_only.directory == V2_DB_DIRECTORY
    assert await sessions.get_session("ses_child") is None
    other = await sessions.get_session("ses_other")
    assert other is not None and other.real_id == "ses_other"
    assert await sessions.get_session("ses_missing") is None


# ── v2 history: visible text, part fallback, legacy-only union ─────────


async def test_v2_history_visible_text_union_and_counts_parity(tmp_path: Path) -> None:
    db_file = _make_v2_db(tmp_path)
    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)

    messages = await sessions.get_messages("ses_v2root1", limit=50)

    assert [message.id for message in messages] == [
        "msg_v2_user1",
        "msg_v2_a1",
        "msg_v2_a2",
        "msg_legacy_only1",
    ]
    assert [message.role for message in messages] == [
        "user",
        "assistant",
        "assistant",
        "assistant",
    ]
    assert [message.text for message in messages] == [
        "Hola v2",
        "Inicio\n\nFinal",
        "Parte uno\n\nParte dos",
        "Legacy only",
    ]
    assert [message.timestamp for message in messages] == [100, 200, 300, 400]
    assert messages[0].parts == (MessagePart(type="text", text="Hola v2"),)
    assert messages[1].parts == (
        MessagePart(type="text", text="Inicio"),
        MessagePart(type="text", text="Final"),
    )
    assert messages[2].parts == (
        MessagePart(type="text", text="Parte uno"),
        MessagePart(type="text", text="Parte dos"),
    )
    joined = "\n".join(message.text for message in messages)
    assert "oculto" not in joined
    assert "razonamiento privado" not in joined
    assert "LEGACY SHOULD NOT WIN" not in joined
    assert "system hidden" not in joined
    assert "solo" not in joined

    summary = await sessions.get_session("ses_v2root1")
    assert summary is not None
    assert summary.message_count == len(messages) == 4
    listed = next(item for item in await sessions.list_sessions() if item.real_id == "ses_v2root1")
    assert listed.message_count == 4


async def test_v2_history_tail_limit_and_before_cursor(tmp_path: Path) -> None:
    db_file = _make_v2_db(tmp_path)
    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)

    tail = await sessions.get_messages("ses_v2root1", limit=2)
    assert [message.id for message in tail] == ["msg_v2_a2", "msg_legacy_only1"]

    before = await sessions.get_messages("ses_v2root1", limit=50, before=400)
    assert [message.id for message in before] == ["msg_v2_user1", "msg_v2_a1", "msg_v2_a2"]

    earlier = await sessions.get_messages("ses_v2root1", limit=50, before=200)
    assert [message.id for message in earlier] == ["msg_v2_user1"]

    clamped = await sessions.get_messages("ses_v2root1", limit=999)
    assert len(clamped) == 4


# ── v2-only schema / missing parts / legacy fallback ───────────────────


async def test_v2_only_schema_without_legacy_tables(tmp_path: Path) -> None:
    db_file = _make_v2_db(tmp_path, include_legacy=False)
    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)

    listed = await sessions.list_sessions()

    assert [item.real_id for item in listed] == ["ses_overlap", "ses_v2only", "ses_v2root1"]
    assert [item.message_count for item in listed] == [0, 1, 3]
    assert await sessions.count_sessions() == 3
    messages = await sessions.get_messages("ses_v2root1")
    assert [message.id for message in messages] == ["msg_v2_user1", "msg_v2_a1", "msg_v2_a2"]


async def test_v2_schema_without_session_part_uses_inline_only(tmp_path: Path) -> None:
    db_file = tmp_path / "no_parts.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(_CORE_DDL_WITHOUT_PARTS)
        session_rows = [row for row in V2_DB_SESSION_ROWS if row["id"] == "ses_v2root1"]
        message_rows = [
            row
            for row in V2_DB_SESSION_MESSAGE_ROWS
            if row["id"] in {"msg_v2_user1", "msg_v2_a1", "msg_v2_a2"}
        ]
        _insert_rows(conn, "session_v2", session_rows)
        _insert_rows(conn, "session_message", message_rows)
        conn.commit()
    finally:
        conn.close()

    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)

    listed = await sessions.list_sessions()
    assert [item.real_id for item in listed] == ["ses_v2root1"]
    assert listed[0].message_count == 2
    messages = await sessions.get_messages("ses_v2root1")
    assert [message.id for message in messages] == ["msg_v2_user1", "msg_v2_a1"]


async def test_legacy_only_db_fallback_preserves_legacy_behavior(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(V2_DB_LEGACY_DDL)
        legacy_sessions = [
            {**row, "directory": V2_DB_DIRECTORY}
            for row in V2_DB_LEGACY_SESSION_ROWS
            if row["id"] != "ses_overlap"
        ]
        legacy_messages = [
            row for row in V2_DB_LEGACY_MESSAGE_ROWS if row["id"] == "msg_legacy_sess_user"
        ]
        legacy_parts = [
            row for row in V2_DB_LEGACY_PART_ROWS if row["id"] == "prt_legacy_sess_user"
        ]
        _insert_rows(conn, "session", legacy_sessions)
        _insert_rows(conn, "message", legacy_messages)
        _insert_rows(conn, "part", legacy_parts)
        conn.commit()
    finally:
        conn.close()

    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)
    listed = await sessions.list_sessions()
    assert [item.real_id for item in listed] == ["ses_legacyonly"]
    assert listed[0].directory == V2_DB_DIRECTORY
    assert listed[0].message_count == 1
    assert await sessions.count_sessions() == 1
    messages = await sessions.get_messages("ses_legacyonly")
    assert [(message.id, message.text) for message in messages] == [
        ("msg_legacy_sess_user", "Desde legacy")
    ]
    summary = await sessions.get_session("ses_legacyonly")
    assert summary is not None and summary.title == "Legacy only"


# ── stats / schema / read-only / no opencode db ────────────────────────


async def test_default_session_stats_v2_and_legacy_direct_sqlite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = _make_v2_db(tmp_path)
    monkeypatch.setenv(DB_PATH_ENV, str(db_file))

    root_stats = await default_session_stats("ses_v2root1")
    assert root_stats == {
        "message_count": 4,
        "created_at": _iso_utc(1000),
        "model": "deepseek/deepseek-flash",
    }
    only_stats = await default_session_stats("ses_v2only")
    assert only_stats == {"message_count": 1, "created_at": _iso_utc(1500)}
    legacy_stats = await default_session_stats("ses_legacyonly")
    assert legacy_stats == {
        "message_count": 1,
        "created_at": _iso_utc(500),
        "model": "legacy/model-x",
    }

    legacy_db = tmp_path / "legacy_stats.db"
    conn = sqlite3.connect(legacy_db)
    try:
        conn.executescript(V2_DB_LEGACY_DDL)
        legacy_sessions = [
            row for row in V2_DB_LEGACY_SESSION_ROWS if row["id"] == "ses_legacyonly"
        ]
        legacy_messages = [
            row for row in V2_DB_LEGACY_MESSAGE_ROWS if row["id"] == "msg_legacy_sess_user"
        ]
        legacy_parts = [
            row for row in V2_DB_LEGACY_PART_ROWS if row["id"] == "prt_legacy_sess_user"
        ]
        _insert_rows(conn, "session", legacy_sessions)
        _insert_rows(conn, "message", legacy_messages)
        _insert_rows(conn, "part", legacy_parts)
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setenv(DB_PATH_ENV, str(legacy_db))
    assert await default_session_stats("ses_legacyonly") == {
        "message_count": 1,
        "created_at": _iso_utc(500),
        "model": "legacy/model-x",
    }

    monkeypatch.setenv(DB_PATH_ENV, str(tmp_path / "missing.db"))
    with pytest.raises(OpenCodeDBError):
        await default_session_stats("ses_legacyonly")


async def test_explore_schema_v2_direct_sqlite_no_subprocess(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = _make_v2_db(tmp_path)
    conn = sqlite3.connect(db_file)
    try:
        conn.execute('CREATE TABLE "weird-table" (id TEXT)')
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setenv(DB_PATH_ENV, str(db_file))

    def fail_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("subprocess must not be used")

    monkeypatch.setattr(subprocess, "run", fail_run)
    service = SessionService(cast(SessionStore, object()))

    schema = await service.explore_schema()

    assert {"session_v2", "session_message", "session_part"} <= schema.keys()
    assert {"session", "message", "part"} <= schema.keys()
    assert "directory" in schema["session_v2"]
    assert "id" in schema["session_v2"]
    assert "model" in schema["session_v2"]
    assert {"message_id", "ordinal", "type"} <= set(schema["session_part"])
    assert "weird-table" not in schema

    monkeypatch.setenv(DB_PATH_ENV, str(tmp_path / "missing.db"))
    assert await service.explore_schema() == {}


async def test_v2_db_no_opencode_db_subprocess_and_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file = _make_v2_db(tmp_path)
    monkeypatch.setenv(DB_PATH_ENV, str(db_file))

    def fail_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("opencode db must never be invoked")

    monkeypatch.setattr(subprocess, "run", fail_run)
    assert not hasattr(opencode_client, "subprocess")

    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)
    await sessions.list_sessions()
    await sessions.count_sessions()
    await sessions.get_messages("ses_v2root1")
    await sessions.get_session("ses_v2root1")
    await default_session_stats("ses_v2root1")
    await SessionService(cast(SessionStore, object())).explore_schema()
    assert await query_opencode_db("SELECT COUNT(*) AS n FROM session_v2") == [{"n": 5}]

    with pytest.raises(OpenCodeDBError):
        read_sql_sync("DELETE FROM session_v2", db_file)

    for relative in (
        "opencode/client.py",
        "opencode/sessions.py",
        "services/session_service.py",
    ):
        source = (ROOT / relative).read_text(encoding="utf-8")
        tree = ast.parse(source)
        assert not re.search(r'\[\s*OPENCODE_CMD\s*,\s*"db"', source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(alias.name != "subprocess" for alias in node.names), relative
            if isinstance(node, ast.ImportFrom):
                assert node.module != "subprocess", relative
            if isinstance(node, ast.Name):
                assert node.id not in {"subprocess", "OPENCODE_CMD"}, relative


async def test_v2_inbox_and_permission_tables_do_not_leak_history(tmp_path: Path) -> None:
    db_file = _make_v2_db(tmp_path)
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(
            """
            CREATE TABLE session_inbox (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                type TEXT,
                payload TEXT,
                delivery TEXT,
                enqueued_seq INTEGER,
                time_created INTEGER,
                wake_on_restart INTEGER
            );
            CREATE TABLE permission (
                id TEXT PRIMARY KEY,
                project_id TEXT,
                action TEXT,
                resource TEXT,
                time_created INTEGER,
                time_updated INTEGER
            );
            """
        )
        conn.execute(
            "INSERT INTO session_inbox VALUES "
            "('inbox_1','ses_v2root1','user','{\"text\":\"INBOX HIDDEN\"}','pending',1,1,0)"
        )
        conn.execute("INSERT INTO permission VALUES ('perm_1','proj_demo','bash','*',1,1)")
        conn.commit()
    finally:
        conn.close()

    sessions = OpenCodeSessions(V2_DB_DIRECTORY, db_path=db_file)
    messages = await sessions.get_messages("ses_v2root1")
    assert len(messages) == 4
    assert all("INBOX HIDDEN" not in message.text for message in messages)
    summary = await sessions.get_session("ses_v2root1")
    assert summary is not None and summary.message_count == 4


# ── pure DB seam helpers ───────────────────────────────────────────────


def test_pure_db_helpers_table_detection_predicates_and_builders(tmp_path: Path) -> None:
    db_file = _make_v2_db(tmp_path)
    conn = sqlite3.connect(db_file)
    try:
        assert table_exists(conn, "session_v2")
        assert table_exists([{"name": "session_v2"}], "session_v2")
        assert not table_exists({"session_v2"}, "session_message")
        assert has_v2_tables(conn)
        assert has_v2_tables({"session_v2", "session_message"})
        assert not has_v2_tables({"session_v2"})

        predicate = build_visible_message_predicate("sm")
        visible_count = conn.execute(
            "SELECT COUNT(*) FROM session_message sm "
            f"WHERE sm.session_id = 'ses_v2root1' AND {predicate}"
        ).fetchone()
        assert visible_count is not None and visible_count[0] == 3

        listed = conn.execute(build_v2_list_sql(V2_DB_DIRECTORY, 50)).fetchall()
        assert [row[0] for row in listed] == [
            "ses_overlap",
            "ses_v2only",
            "ses_v2root1",
            "ses_legacyonly",
        ]
        page = conn.execute(build_v2_messages_page_sql("ses_v2root1", 50, 400)).fetchall()
        assert [row[0] for row in page] == [
            "msg_v2_blank",
            "msg_v2_hidden",
            "msg_v2_a2",
            "msg_v2_a1",
            "msg_v2_user1",
        ]
        total = conn.execute(build_visible_count_sql("ses_v2root1")).fetchone()
        assert total is not None and total[0] == 4
    finally:
        conn.close()


def test_normalize_v2_message_pure_mapping() -> None:
    user = normalize_v2_message(
        {
            "id": "m_user",
            "type": "user",
            "time_created": 7,
            "data": json.dumps({"text": "Hola", "time": {"created": 5}}),
        },
        [],
    )
    assert user == Message(
        id="m_user",
        role="user",
        text="Hola",
        timestamp=7,
        parts=(MessagePart(type="text", text="Hola"),),
    )

    inline = normalize_v2_message(
        {
            "id": "m_a1",
            "type": "assistant",
            "time_created": 20,
            "data": {
                "content": [
                    {"type": "text", "text": "A"},
                    {"type": "reasoning", "text": "hidden"},
                    {"type": "tool", "name": "bash"},
                    {"type": "text", "text": "B"},
                ]
            },
        },
        [],
    )
    assert inline is not None
    assert inline.text == "A\n\nB"
    assert inline.parts == (
        MessagePart(type="text", text="A"),
        MessagePart(type="text", text="B"),
    )

    part_backed = normalize_v2_message(
        {"id": "m_a2", "type": "assistant", "time_created": 30, "data": {"content": []}},
        [
            {"ordinal": 2, "type": "text", "data": json.dumps({"type": "text", "text": "Dos"})},
            {
                "ordinal": 0,
                "type": "reasoning",
                "data": json.dumps({"type": "reasoning", "text": "hidden"}),
            },
            {"ordinal": 1, "type": "text", "data": json.dumps({"type": "text", "text": "Uno"})},
        ],
    )
    assert part_backed is not None
    assert part_backed.text == "Uno\n\nDos"

    assert (
        normalize_v2_message(
            {"id": "m_hidden", "type": "assistant", "data": {"content": [{"type": "reasoning"}]}},
            [],
        )
        is None
    )
    assert (
        normalize_v2_message(
            {"id": "m_system", "type": "system", "data": {"text": "system"}},
            [],
        )
        is None
    )
    assert (
        normalize_v2_message(
            {
                "id": "m_blank",
                "type": "assistant",
                "data": {"content": [{"type": "text", "text": " "}]},
            },
            [],
        )
        is None
    )
    assert (
        normalize_v2_message({"id": "m_bad_user", "type": "user", "data": {"text": "  "}}, [])
        is None
    )


def test_format_session_updated_same_day_past_and_invalid() -> None:
    now = datetime(2026, 5, 19, 13, 0)
    same_day_ms = int(datetime(2026, 5, 19, 12, 34).timestamp() * 1000)
    past_ms = int(datetime(2026, 5, 18, 11, 30).timestamp() * 1000)

    assert format_session_updated(same_day_ms, now=now) == "12:34"
    assert format_session_updated(past_ms, now=now) == "11:30 · 18/5/2026"
    for invalid in (None, True, False, "", "bad", "nan"):
        assert format_session_updated(invalid, now=now) == ""
    assert format_session_updated(float("inf"), now=now) == ""


# ── discovery: session list --format json + legacy fallback ────────────


def test_parse_session_list_json_ms_display_and_legacy_fallback() -> None:
    assert parse_opencode_session_list(V2_SESSION_LIST_OUTPUT) == V2_SESSION_LIST_PARSED
    assert parse_opencode_session_list(V1_SESSION_LIST_OUTPUT) == [
        {"id": "ses_char0001", "title": "Mi sesión de prueba", "updated": "12:34"},
        {"id": "ses_char0002", "title": "Otra sesión", "updated": "11:30 · 19/5/2026"},
    ]

    missing_ms = json.dumps(
        [
            {"id": "ses_a", "title": "T", "updated": None, "created": 1},
            {"id": "ses_b", "title": 123, "updated": "bad"},
        ]
    )
    assert parse_opencode_session_list(missing_ms) == [
        {"id": "ses_a", "title": "T", "updated": ""},
        {"id": "ses_b", "title": "", "updated": ""},
    ]


def test_parse_session_list_json_empty_warns_and_malformed_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert parse_opencode_session_list("[]") == []
    events = [getattr(record, "event", "") for record in caplog.records]
    assert "oc_session_parse_empty" in events

    malformed = '[{"id": "ses_a", "updated": 1}, "not-an-object"]'
    assert parse_opencode_session_list(malformed) == []


async def test_fetch_opencode_sessions_v2_json_argv_cache_and_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    mode = {"value": "ok"}

    def fake_run(argv: list[str], **kwargs: Any) -> Any:
        calls.append((argv, kwargs))
        if mode["value"] == "fail":
            return subprocess.CompletedProcess(argv, 2, stdout="", stderr="boom")
        return subprocess.CompletedProcess(argv, 0, stdout=V2_SESSION_LIST_OUTPUT, stderr="")

    monkeypatch.setattr("persistence.sessions.subprocess.run", fake_run)
    invalidate_opencode_sessions_cache()

    first = await fetch_opencode_sessions()
    second = await fetch_opencode_sessions()

    assert calls[0][0] == [OPENCODE_CMD, "session", "list", "--format", "json"]
    assert calls[0][1]["timeout"] == INTERNAL_SUBPROCESS_TIMEOUT
    assert first == V2_SESSION_LIST_PARSED
    assert second == first
    assert len(calls) == 1

    invalidate_opencode_sessions_cache()
    mode["value"] = "fail"
    assert await fetch_opencode_sessions() == []
    mode["value"] = "ok"
    assert await fetch_opencode_sessions() == V2_SESSION_LIST_PARSED
    assert len(calls) == 3
