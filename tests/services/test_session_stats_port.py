"""SessionService C3 stats port + pre-SQL validation (R-PORT-01, R-PORT-04, T5.6).

The ``session_stats`` callable is an injected seam; ``enrich`` must validate the
``real_id`` BEFORE calling it, and the default implementation must re-validate
before any SQL so untrusted ids never reach a query.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from services.session_service import (
    SessionService,
    default_session_stats,
)
from services.session_store import SessionStore
from tests.conversation_keys import conv

_INVALID_IDS = [None, "", "bad id", "bad-id", "drop;table", "'; DROP TABLE x; --"]
_VALID_ID = "ses_abc123"


def _service(*, session_stats: Any = None, fetch_sessions: Any = None) -> SessionService:
    return SessionService(
        cast(SessionStore, object()),
        session_stats=session_stats,
        fetch_sessions=fetch_sessions,
    )


# ── enrich validates BEFORE the injected callable ─────────────────────


@pytest.mark.parametrize("real_id", _INVALID_IDS)
async def test_invalid_real_id_never_calls_the_stats_callable(real_id: str | None) -> None:
    calls: list[str] = []

    async def stats(candidate: str) -> dict[str, Any]:
        calls.append(candidate)
        return {"message_count": 1}

    assert await _service(session_stats=stats).enrich(real_id) == {}
    assert calls == []


async def test_valid_real_id_delegates_to_the_stats_callable() -> None:
    calls: list[str] = []

    async def stats(candidate: str) -> dict[str, Any]:
        calls.append(candidate)
        return {"message_count": 7}

    assert await _service(session_stats=stats).enrich(_VALID_ID) == {"message_count": 7}
    assert calls == [_VALID_ID]


# ── default callable validates before SQL ─────────────────────────────


@pytest.mark.parametrize("real_id", ["bad id", "bad-id", "drop;table", "'; --"])
async def test_default_stats_runs_zero_sql_for_invalid_ids(
    monkeypatch: pytest.MonkeyPatch, real_id: str
) -> None:
    queries: list[str] = []

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        queries.append(sql)
        return []

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    assert await default_session_stats(real_id) == {}
    assert queries == []


async def test_default_stats_queries_a_valid_id(monkeypatch: pytest.MonkeyPatch) -> None:
    queries: list[str] = []

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        queries.append(sql)
        if "COUNT(*)" in sql:
            return [{"count": 3}]
        return [{"time_created": None, "model": None}]

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    result = await default_session_stats(_VALID_ID)

    assert result == {"message_count": 3}
    data_queries = [sql for sql in queries if "sqlite_master" not in sql]
    assert len(data_queries) == 2
    assert all(_VALID_ID in sql for sql in data_queries)
    assert len(queries) == 3


# ── defaults preserved when nothing is injected ───────────────────────


async def test_default_callables_are_wired_when_not_injected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opencode import client as opencode_client
    from persistence import sessions as persistence_sessions

    store = SessionStore(tmp_path / "sessions.json")
    service = SessionService(store)

    async def fake_fetch() -> list[dict[str, Any]]:
        return [{"id": "ses_1", "title": "T", "updated": ""}]

    monkeypatch.setattr(persistence_sessions, "fetch_opencode_sessions", fake_fetch)
    discovered = await service.discover(conv(1))
    assert [item.id for item in discovered] == ["ses_1"]

    invalidated: list[bool] = []
    monkeypatch.setattr(
        persistence_sessions,
        "invalidate_opencode_sessions_cache",
        lambda: invalidated.append(True),
    )
    await service.create(conv(1), "chat")
    assert invalidated == [True]

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        if "COUNT(*)" in sql:
            return [{"count": 4}]
        return [{"time_created": None, "model": None}]

    monkeypatch.setattr(opencode_client, "query_opencode_db", fake_query)
    assert await service.enrich(_VALID_ID) == {"message_count": 4}


async def test_default_session_stats_exposes_a_public_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S2: the public default is the one wired when nothing is injected."""
    calls: list[str] = []

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        calls.append(sql)
        if "COUNT(*)" in sql:
            return [{"count": 5}]
        return []

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    assert await default_session_stats(_VALID_ID) == {"message_count": 5}
    assert await _service().enrich(_VALID_ID) == {"message_count": 5}
    data_calls = [sql for sql in calls if "sqlite_master" not in sql]
    assert len(data_calls) == 4
    assert len(calls) == 6
