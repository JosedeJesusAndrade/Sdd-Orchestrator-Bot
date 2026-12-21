"""Unit tests for SessionService (Fase B).

Covers the observable behavior of merge/discover/adopt/delete/enrich plus
the B14 cache-invalidation contract for every mutating operation.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from services.agent_sessions import ConversationSummary, InvalidSessionIdError
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.session_service import (
    DeleteOutcome,
    DiscoveredSession,
    InvalidSessionNameError,
    InvalidSessionTargetError,
    SessionListSnapshot,
    SessionNotDiscoveredError,
    SessionService,
)
from services.session_store import (
    SessionExistsError,
    SessionInfo,
    SessionNotFoundError,
    SessionStore,
)
from tests.conversation_keys import conv


def _session(
    name: str = "default",
    real_id: str | None = None,
    prompt_count: int = 0,
    title: str | None = None,
    *,
    workdir: str | None = None,
    last_used: str | None = None,
    is_active: bool = False,
) -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=title or name,
        created="2026-05-19T00:00:00+00:00",
        last_used=last_used,
        prompt_count=prompt_count,
        is_active=is_active,
        workdir=workdir,
    )


class FakeCatalog:
    """Catalog double: only the real ids in ``sessions`` exist."""

    def __init__(self, sessions: list[ConversationSummary] | None = None) -> None:
        self.by_id = {s.real_id: s for s in sessions or []}
        self.calls: list[str] = []

    async def get_session(self, real_id: str) -> ConversationSummary | None:
        self.calls.append(real_id)
        return self.by_id.get(real_id)


def _summary(real_id: str, title: str = "Adopted title") -> ConversationSummary:
    return ConversationSummary(
        real_id=real_id,
        title=title,
        created_at=1,
        updated_at=2,
        message_count=0,
        directory="C:/project",
        agent="build",
    )


class FakeStore:
    """In-memory SessionStore double that records every mutation."""

    def __init__(self, sessions: list[SessionInfo] | None = None) -> None:
        self.sessions = list(sessions or [])
        self.created: list[tuple[Any, str]] = []
        self.created_workdirs: list[str | None] = []
        self.created_last_used: list[str | None] = []
        self.updated_ids: list[tuple[Any, str]] = []
        self.updated_titles: list[tuple[Any, str, str]] = []
        self.deleted: list[tuple[Any, str]] = []
        self.switched: list[tuple[Any, str]] = []
        self.delete_real_id: str | None = None

    async def list_sessions(self, conversation_id: Any) -> list[SessionInfo]:
        return list(self.sessions)

    async def get_session(self, conversation_id: Any, name: str) -> SessionInfo | None:
        return next((s for s in self.sessions if s.name == name), None)

    async def get_active_session(self, conversation_id: Any) -> SessionInfo | None:
        return next((s for s in self.sessions if s.is_active), None)

    async def create_session(
        self,
        conversation_id: Any,
        name: str,
        *,
        workdir: str | None = None,
        last_used: str | None = None,
    ) -> SessionInfo:
        info = _session(name, workdir=workdir, last_used=last_used, is_active=True)
        self.sessions = [replace(s, is_active=False) for s in self.sessions]
        self.sessions.append(info)
        self.created.append((conversation_id, name))
        self.created_workdirs.append(workdir)
        self.created_last_used.append(last_used)
        return info

    async def switch_session(self, conversation_id: Any, name: str) -> SessionInfo:
        self.switched.append((conversation_id, name))
        self.sessions = [replace(s, is_active=(s.name == name)) for s in self.sessions]
        return next(s for s in self.sessions if s.name == name)

    async def update_session_id(self, conversation_id: Any, real_id: str) -> None:
        self.updated_ids.append((conversation_id, real_id))

    async def update_session_id_for(self, conversation_id: Any, name: str, real_id: str) -> bool:
        target = next((s for s in self.sessions if s.name == name), None)
        if target is None or target.real_id is not None:
            return False
        if any(s.real_id == real_id for s in self.sessions if s.name != name):
            return False
        self.sessions = [
            replace(s, real_id=real_id) if s.name == name else s for s in self.sessions
        ]
        self.updated_ids.append((conversation_id, real_id))
        return True

    async def update_session_title(self, conversation_id: Any, name: str, title: str) -> None:
        self.updated_titles.append((conversation_id, name, title))

    async def delete_session(self, conversation_id: Any, name: str) -> str | None:
        self.deleted.append((conversation_id, name))
        self.sessions = [s for s in self.sessions if s.name != name]
        return self.delete_real_id

    async def prune_session(self, conversation_id: Any, name: str) -> str | None:
        target = next((s for s in self.sessions if s.name == name), None)
        self.deleted.append((conversation_id, name))
        self.sessions = [s for s in self.sessions if s.name != name]
        return target.real_id if target is not None else None


class FixedResolver:
    """Minimal ``EffectiveWorkdir`` double returning one fixed path."""

    def __init__(self, path: str) -> None:
        self._path = path
        self.calls: list[Any] = []

    async def resolve(self, conversation_id: Any) -> WorkdirResolution:
        self.calls.append(conversation_id)
        return WorkdirResolution(
            path=Path(self._path),
            source=WorkdirSource.SETTING,
            mismatch=False,
        )


def _service(store: FakeStore, *, resolver: FixedResolver | None = None) -> SessionService:
    return SessionService(cast(SessionStore, store), effective_workdir=cast(Any, resolver))


@pytest.fixture
def invalidations(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    calls: list[bool] = []
    monkeypatch.setattr(
        "persistence.sessions.invalidate_opencode_sessions_cache",
        lambda: calls.append(True),
    )
    return calls


def _patch_fetch(monkeypatch: pytest.MonkeyPatch, sessions: list[dict[str, Any]]) -> list[bool]:
    calls: list[bool] = []

    async def fake_fetch() -> list[dict[str, Any]]:
        calls.append(True)
        return sessions

    monkeypatch.setattr("persistence.sessions.fetch_opencode_sessions", fake_fetch)
    return calls


# ── list_with_discovered ───────────────────────────────────────────────


async def test_list_with_discovered_merges_stored_and_discovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeStore([_session("mine", "ses_1", 3), _session("fresh", None)])
    _patch_fetch(
        monkeypatch,
        [
            {"id": "ses_1", "title": "Mine", "updated": "10:00"},
            {"id": "ses_2", "title": "Two", "updated": "11:00"},
            {"id": "ses_9"},
        ],
    )

    snapshot = await _service(store).list_with_discovered(conv(42))

    assert isinstance(snapshot, SessionListSnapshot)
    assert [s.name for s in snapshot.sessions] == ["mine", "fresh"]
    assert snapshot.unadopted == (
        DiscoveredSession(id="ses_2", title="Two", updated="11:00"),
        DiscoveredSession(id="ses_9", title="ses_9"),
    )


async def test_list_with_discovered_without_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore([_session("mine", "ses_1")])
    _patch_fetch(monkeypatch, [])

    snapshot = await _service(store).list_with_discovered(conv(42))

    assert [s.name for s in snapshot.sessions] == ["mine"]
    assert snapshot.unadopted == ()


async def test_list_with_discovered_swallows_discovery_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeStore([_session("mine", "ses_1")])

    async def failing_fetch() -> list[dict[str, Any]]:
        raise RuntimeError("opencode missing")

    monkeypatch.setattr("persistence.sessions.fetch_opencode_sessions", failing_fetch)

    snapshot = await _service(store).list_with_discovered(conv(42))

    assert [s.name for s in snapshot.sessions] == ["mine"]
    assert snapshot.unadopted == ()


# ── discover ───────────────────────────────────────────────────────────


async def test_discover_annotates_adoption_status(monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeStore([_session("mine", "ses_1", 7)])
    _patch_fetch(
        monkeypatch,
        [
            {"id": "ses_1", "title": "One", "updated": "10:00"},
            {"id": "ses_2"},
        ],
    )

    discovered = await _service(store).discover(conv(42))

    assert discovered == [
        DiscoveredSession(
            id="ses_1",
            title="One",
            updated="10:00",
            adopted_name="mine",
            prompt_count=7,
        ),
        DiscoveredSession(id="ses_2", title="ses_2", adopted_name=None, prompt_count=0),
    ]


async def test_discover_returns_empty_without_opencode_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_fetch(monkeypatch, [])

    assert await _service(FakeStore()).discover(conv(42)) == []


async def test_list_discovered_returns_raw_sessions_without_adoption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S7: startup discovery goes through the service, no bot annotation."""
    _patch_fetch(
        monkeypatch,
        [
            {"id": "ses_1", "title": "One", "updated": "10:00"},
            {"id": "ses_2"},
        ],
    )

    discovered = await _service(FakeStore()).list_discovered()

    assert discovered == [
        DiscoveredSession(id="ses_1", title="One", updated="10:00"),
        DiscoveredSession(id="ses_2", title="ses_2"),
    ]


async def test_explore_schema_reports_tables_and_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S7: the DB schema explorer lives in the service, not the entry point."""

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        if "sqlite_master" in sql:
            return [{"name": "session"}, {"name": "message"}]
        if "session" in sql:
            return [{"name": "id"}, {"name": "time_created"}]
        return [{"name": "id"}, {"name": "session_id"}]

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    schema = await _service(FakeStore()).explore_schema()

    assert schema == {
        "session": ["id", "time_created"],
        "message": ["id", "session_id"],
    }


# ── adopt ──────────────────────────────────────────────────────────────


async def test_adopt_valid_session_updates_store_and_invalidates_cache(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore()
    _patch_fetch(monkeypatch, [{"id": "ses_abc", "title": "Adopted title"}])

    await _service(store).adopt(conv(42), "ses_abc", "mine")

    assert store.created == [(conv(42), "mine")]
    assert store.updated_ids == [(conv(42), "ses_abc")]
    assert store.updated_titles == [(conv(42), "mine", "Adopted title")]
    assert invalidations == [True]


async def test_adopt_unknown_id_raises_without_store_mutation(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore()
    fetch_calls = _patch_fetch(monkeypatch, [])

    with pytest.raises(SessionNotDiscoveredError) as exc:
        await _service(store).adopt(conv(42), "ses_missing", "mine")

    assert exc.value.real_id == "ses_missing"
    assert fetch_calls == [True]
    assert store.created == []
    assert invalidations == []


@pytest.mark.parametrize("name", ["", "bad name", "bad.name", "x" * 31])
async def test_adopt_invalid_name_raises_before_discovery(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    store = FakeStore()
    fetch_calls = _patch_fetch(monkeypatch, [{"id": "ses_abc", "title": "t"}])

    with pytest.raises(InvalidSessionNameError) as exc:
        await _service(store).adopt(conv(42), "ses_abc", name)

    assert exc.value.name == name
    assert fetch_calls == []
    assert store.created == []


async def test_adopt_duplicate_name_raises_without_mutation(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore([_session("mine", "ses_old")])
    _patch_fetch(monkeypatch, [{"id": "ses_new", "title": "New"}])

    with pytest.raises(SessionExistsError):
        await _service(store).adopt(conv(42), "ses_new", "mine")

    assert store.created == []
    assert store.updated_ids == []
    assert store.updated_titles == []
    assert invalidations == []


async def test_adopt_with_catalog_accepts_sessions_outside_the_cli_list(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore()
    catalog = FakeCatalog([_summary("ses_outside", title="Older session")])
    fetch_calls = _patch_fetch(monkeypatch, [])

    service = SessionService(cast(SessionStore, store), catalog=catalog)
    await service.adopt(conv(42), "ses_outside", "old-one")

    assert catalog.calls == ["ses_outside"]
    assert fetch_calls == []
    assert store.created == [(conv(42), "old-one")]
    assert store.updated_ids == [(conv(42), "ses_outside")]
    assert store.updated_titles == [(conv(42), "old-one", "Older session")]
    assert invalidations == [True]


async def test_adopt_with_catalog_unknown_id_raises_without_mutation(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore()
    catalog = FakeCatalog([])
    fetch_calls = _patch_fetch(monkeypatch, [])

    service = SessionService(cast(SessionStore, store), catalog=catalog)
    with pytest.raises(SessionNotDiscoveredError) as exc:
        await service.adopt(conv(42), "ses_missing", "mine")

    assert exc.value.real_id == "ses_missing"
    assert catalog.calls == ["ses_missing"]
    assert fetch_calls == []
    assert store.created == []
    assert invalidations == []


async def test_adopt_without_catalog_keeps_the_cli_validation(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore()
    fetch_calls = _patch_fetch(monkeypatch, [{"id": "ses_from_cli", "title": "From CLI"}])

    await _service(store).adopt(conv(42), "ses_from_cli", "mine")

    assert fetch_calls == [True]
    assert store.created == [(conv(42), "mine")]
    assert store.updated_titles == [(conv(42), "mine", "From CLI")]


# ── adopt real_id dedupe (F-P2 / R-TURN-02) ────────────────────────────


async def test_adopt_same_real_id_same_name_is_idempotent(
    invalidations: list[bool],
) -> None:
    store = FakeStore()
    catalog = FakeCatalog([_summary("ses_dup")])
    service = SessionService(cast(SessionStore, store), catalog=catalog)

    await service.adopt(conv(42), "ses_dup", "alpha")
    await service.adopt(conv(42), "ses_dup", "alpha")

    assert [(s.name, s.real_id) for s in store.sessions] == [("alpha", "ses_dup")]
    # The second adopt created no second binding for the same real id.
    assert store.created == [(conv(42), "alpha")]


async def test_adopt_real_id_bound_to_another_name_conflicts(
    invalidations: list[bool],
) -> None:
    store = FakeStore()
    catalog = FakeCatalog([_summary("ses_dup")])
    service = SessionService(cast(SessionStore, store), catalog=catalog)

    await service.adopt(conv(42), "ses_dup", "alpha")

    with pytest.raises(SessionExistsError):
        await service.adopt(conv(42), "ses_dup", "beta")

    # Only one handle carries the real id; the conflicting adopt wrote nothing.
    assert [(s.name, s.real_id) for s in store.sessions] == [("alpha", "ses_dup")]
    assert store.created == [(conv(42), "alpha")]


# ── resolve_or_active (F-P1 / P-O1) ───────────────────────────────────


async def test_resolve_or_active_uses_active_when_omitted() -> None:
    store = FakeStore([_session("default", is_active=True)])

    session = await _service(store).resolve_or_active(conv(42), None)

    assert session.name == "default"


async def test_resolve_or_active_rejects_blank() -> None:
    store = FakeStore([_session("default", is_active=True)])

    with pytest.raises(InvalidSessionTargetError):
        await _service(store).resolve_or_active(conv(42), "   ")


async def test_resolve_or_active_by_name_strips_whitespace() -> None:
    store = FakeStore([_session("chat-1", "ses_1"), _session("default", is_active=True)])

    session = await _service(store).resolve_or_active(conv(42), "  chat-1 ")

    assert session.name == "chat-1"


async def test_resolve_or_active_unknown_name_is_not_found() -> None:
    store = FakeStore([_session("chat-1", "ses_1")])

    with pytest.raises(SessionNotFoundError):
        await _service(store).resolve_or_active(conv(42), "chat-99")


async def test_resolve_or_active_by_real_id_returns_canonical_handle() -> None:
    store = FakeStore([_session("chat-1", "ses_live")])

    session = await _service(store).resolve_or_active(conv(42), "ses_live")

    assert session.name == "chat-1"


async def test_resolve_or_active_rejects_malformed_real_id() -> None:
    store = FakeStore([_session("chat-1", "ses_1")])

    with pytest.raises(InvalidSessionIdError):
        await _service(store).resolve_or_active(conv(42), "ses_!!")


async def test_resolve_or_active_unknown_real_id_is_not_found() -> None:
    store = FakeStore([_session("chat-1", "ses_1")])

    with pytest.raises(SessionNotFoundError):
        await _service(store).resolve_or_active(conv(42), "ses_missing")


# ── ensure_active / new_chat ───────────────────────────────────────────
async def test_ensure_active_returns_the_active_session(invalidations: list[bool]) -> None:
    store = FakeStore([_session("default", is_active=True)])
    service = _service(store)

    session = await service.ensure_active(conv(42))

    assert session.name == "default"
    assert store.created == []
    assert store.switched == []
    assert invalidations == []


async def test_ensure_active_activates_an_existing_default(
    invalidations: list[bool],
) -> None:
    store = FakeStore([_session("default"), _session("chat-1")])
    service = _service(store)

    session = await service.ensure_active(conv(42))

    assert session.name == "default"
    assert store.created == []
    assert store.switched == [(conv(42), "default")]
    assert invalidations == []


async def test_ensure_active_creates_the_default_when_missing(
    invalidations: list[bool],
) -> None:
    store = FakeStore([_session("chat-1")])
    service = _service(store)

    session = await service.ensure_active(conv(42))

    assert session.name == "default"
    assert session.is_active is True
    assert store.created == [(conv(42), "default")]
    assert store.switched == []
    assert invalidations == []


async def test_ensure_active_creates_default_on_a_fresh_key(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    service = SessionService(store)

    session = await service.ensure_active(conv(12345))

    assert session.name == "default"
    assert session.is_active is True
    assert [s.name for s in await store.list_sessions(conv(12345))] == ["default"]


async def test_ensure_active_is_idempotent(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    service = SessionService(store)

    await service.ensure_active(conv(12345))
    await service.ensure_active(conv(12345))

    assert [s.name for s in await store.list_sessions(conv(12345))] == ["default"]


async def test_ensure_active_activates_an_existing_default_in_the_real_store(
    tmp_path: Path,
) -> None:
    path = tmp_path / "sessions.json"
    payload = {
        "telegram:1": {
            "sessions": {
                "default": {
                    "id": None,
                    "title": "default",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 0,
                },
                "chat-1": {
                    "id": "ses_1",
                    "title": "chat-1",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 0,
                },
            }
        }
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    store = SessionStore(path)
    service = SessionService(store)

    session = await service.ensure_active(conv("telegram:1"))

    assert session.name == "default"
    assert session.is_active is True
    active = await store.get_active_session(conv("telegram:1"))
    assert active is not None and active.name == "default"


async def test_ensure_active_returns_the_active_session_from_the_real_store(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    await store.create_session(conv(12345), "chat-1")
    service = SessionService(store)

    session = await service.ensure_active(conv(12345))

    assert session.name == "chat-1"
    assert [s.name for s in await store.list_sessions(conv(12345))] == ["chat-1"]


async def test_new_chat_creates_chat_1_when_empty(invalidations: list[bool]) -> None:
    store = FakeStore()

    session = await _service(store).new_chat(conv(42))

    assert session.name == "chat-1"
    assert session.real_id is None
    assert session.prompt_count == 0
    assert session.last_used is not None
    assert store.created == [(conv(42), "chat-1")]
    assert store.created_last_used == [session.last_used]
    assert invalidations == [True]


async def test_new_chat_uses_the_smallest_free_chat_n(invalidations: list[bool]) -> None:
    # Sessions with a prompt survive the lazy draft-prune in ``new_chat``.
    store = FakeStore([_session("chat-1", prompt_count=1), _session("chat-3", prompt_count=1)])

    session = await _service(store).new_chat(conv(42))

    assert session.name == "chat-2"
    assert store.created == [(conv(42), "chat-2")]
    assert invalidations == [True]


async def test_new_chat_prunes_abandoned_empty_drafts_first(
    invalidations: list[bool],
) -> None:
    # Empty, non-active drafts are pruned before the next ``chat-N`` is chosen.
    store = FakeStore([_session("chat-1"), _session("chat-3")])

    session = await _service(store).new_chat(conv(42))

    assert session.name == "chat-1"
    assert {name for _cid, name in store.deleted} == {"chat-1", "chat-3"}
    assert invalidations == [True]


async def test_new_chat_stamps_the_effective_workdir(invalidations: list[bool]) -> None:
    store = FakeStore()
    resolver = FixedResolver("C:/wA")

    session = await _service(store, resolver=resolver).new_chat(conv(42))

    assert store.created_workdirs == [str(Path("C:/wA"))]
    assert session.workdir == str(Path("C:/wA"))
    assert resolver.calls == [conv(42)]


# ── prune_empty_drafts (R-SESS-03) ────────────────────────────────────


async def test_prune_removes_abandoned_empty_drafts(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    service = SessionService(store)
    await store.create_session(conv(42), "chat-1")  # becomes non-active, empty
    await store.create_session(conv(42), "chat-2")  # active, empty

    pruned = await service.prune_empty_drafts(conv(42))

    assert pruned == ["chat-1"]
    names = {s.name for s in await store.list_sessions(conv(42))}
    assert names == {"chat-2"}


async def test_prune_keeps_a_draft_with_a_prompt(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    service = SessionService(store)
    await store.create_session(conv(42), "chat-1")
    await store.create_session(conv(42), "chat-2")  # active
    await store.increment_prompt_count_for(conv(42), "chat-1")

    pruned = await service.prune_empty_drafts(conv(42))

    assert pruned == []
    names = {s.name for s in await store.list_sessions(conv(42))}
    assert names == {"chat-1", "chat-2"}


async def test_prune_keeps_the_active_empty_draft(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    service = SessionService(store)
    await store.create_session(conv(42), "chat-1")  # active, empty

    pruned = await service.prune_empty_drafts(conv(42))

    assert pruned == []
    names = {s.name for s in await store.list_sessions(conv(42))}
    assert names == {"chat-1"}


async def test_prune_keeps_a_bound_draft_without_prompts(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.json")
    service = SessionService(store)
    await store.create_session(conv(42), "chat-1")
    await store.create_session(conv(42), "chat-2")  # active
    await store.update_session_id_for(conv(42), "chat-1", "ses_bound")

    pruned = await service.prune_empty_drafts(conv(42))

    assert pruned == []
    names = {s.name for s in await store.list_sessions(conv(42))}
    assert names == {"chat-1", "chat-2"}


# ── delete ─────────────────────────────────────────────────────────────


async def test_delete_keeps_opencode_history_and_returns_the_outcome(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore([_session("mine", "ses_1")])
    store.delete_real_id = "ses_1"
    exec_calls: list[tuple[Any, ...]] = []

    async def fake_exec(*args: Any, **kwargs: Any) -> None:
        exec_calls.append(args)

    # Patch the real asyncio module: the service must NOT spawn any
    # ``opencode session delete`` subprocess, but a stray call would show up.
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    outcome = await _service(store).delete(conv(42), "mine")

    assert outcome == DeleteOutcome(
        deleted_name="mine",
        opencode_kept=True,
        opencode_id="ses_1",
    )
    assert store.deleted == [(conv(42), "mine")]
    assert store.sessions == []
    assert exec_calls == []
    assert invalidations == [True]


async def test_delete_without_real_id_keeps_history_and_reports_none(
    monkeypatch: pytest.MonkeyPatch, invalidations: list[bool]
) -> None:
    store = FakeStore([_session("mine", None)])
    exec_calls: list[tuple[Any, ...]] = []

    async def fake_exec(*args: Any, **kwargs: Any) -> None:
        exec_calls.append(args)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    outcome = await _service(store).delete(conv(42), "mine")

    assert outcome == DeleteOutcome(deleted_name="mine", opencode_kept=True, opencode_id=None)
    assert store.deleted == [(conv(42), "mine")]
    assert exec_calls == []
    assert invalidations == [True]


# ── enrich ─────────────────────────────────────────────────────────────


async def test_enrich_uses_real_columns_and_normalizes_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries: list[tuple[str, dict[str, Any]]] = []

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        queries.append((sql, kwargs))
        if "COUNT(*)" in sql:
            return [{"count": 12}]
        return [
            {
                "time_created": 1779148800000,
                "model": '{"id":"deepseek-v4-pro","providerID":"deepseek","variant":"max"}',
            }
        ]

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    data = await _service(FakeStore()).enrich("ses_123")

    assert data == {
        "message_count": 12,
        "created_at": "2026-05-19T00:00:00+00:00",
        "model": "deepseek/deepseek-v4-pro",
    }
    data_queries = [(sql, kwargs) for sql, kwargs in queries if "sqlite_master" not in sql]
    assert len(data_queries) == 2
    session_sql = next(sql for sql, _ in data_queries if "FROM session" in sql)
    assert "time_created" in session_sql
    assert "created_at" not in session_sql
    assert all(kwargs["raise_on_error"] is True for _, kwargs in queries)


async def test_enrich_without_db_rows_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    assert await _service(FakeStore()).enrich("ses_123") == {}


async def test_enrich_tolerates_a_null_or_unparseable_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        if "COUNT(*)" in sql:
            return [{"count": 1}]
        return [{"time_created": None, "model": "not-json"}]

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    data = await _service(FakeStore()).enrich("ses_123")

    assert data == {"message_count": 1, "model": "not-json"}


async def test_enrich_tolerates_a_model_without_provider_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        if "COUNT(*)" in sql:
            return [{"count": 1}]
        return [{"time_created": 0, "model": '{"variant":"max"}'}]

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    data = await _service(FakeStore()).enrich("ses_123")

    assert data == {
        "message_count": 1,
        "created_at": "1970-01-01T00:00:00+00:00",
    }


@pytest.mark.parametrize("real_id", [None, "", "bad id", "bad-id", "drop;table"])
async def test_enrich_skips_ids_that_fail_the_db_pattern(
    monkeypatch: pytest.MonkeyPatch, real_id: str | None
) -> None:
    calls: list[str] = []

    async def fake_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        calls.append(sql)
        return []

    monkeypatch.setattr("opencode.client.query_opencode_db", fake_query)

    assert await _service(FakeStore()).enrich(real_id) == {}
    assert calls == []


async def test_enrich_swallows_db_errors_at_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_query(sql: str, **kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError("db down")

    logged: list[dict[str, Any]] = []

    def fake_log(event: str, **fields: Any) -> None:
        logged.append({"event": event, **fields})

    monkeypatch.setattr("opencode.client.query_opencode_db", failing_query)
    monkeypatch.setattr("services.session_service.log_exception", fake_log)

    assert await _service(FakeStore()).enrich("ses_123") == {}
    assert logged == [
        {
            "event": "oc_db_enrich_failed",
            "module": "services.session_service",
            "level": logging.WARNING,
            "real_id": "ses_123",
        }
    ]


# ── create / switch (B14 cache invalidation) ───────────────────────────


async def test_create_delegates_and_invalidates_cache(invalidations: list[bool]) -> None:
    store = FakeStore()

    session = await _service(store).create(conv(42), "new-session")

    assert session.name == "new-session"
    assert store.created == [(conv(42), "new-session")]
    assert invalidations == [True]


async def test_switch_delegates_and_invalidates_cache(invalidations: list[bool]) -> None:
    store = FakeStore([_session("mine", "ses_1"), _session("other", "ses_2")])

    session = await _service(store).switch(conv(42), "other")

    assert session.name == "other"
    assert store.switched == [(conv(42), "other")]
    assert invalidations == [True]


# ── rename (the additive services change, EM-03) ───────────────────────


async def test_rename_resolves_name_from_real_id_and_persists(
    invalidations: list[bool],
) -> None:
    store = FakeStore([_session("mine", "ses_1", title="chat-1")])

    result = await _service(store).rename(conv(42), "ses_1", "  Mi proyecto  ")

    assert result is not None
    assert result.name == "mine"
    assert result.real_id == "ses_1"
    assert result.title == "Mi proyecto"
    assert store.updated_titles == [(conv(42), "mine", "Mi proyecto")]
    assert invalidations == []


async def test_rename_unknown_or_unbound_id_is_a_silent_none() -> None:
    store = FakeStore([_session("mine", "ses_1", title="chat-1"), _session("empty", None)])
    service = _service(store)

    assert await service.rename(conv(42), "ses_orphan", "Nuevo") is None
    assert await service.rename(conv(42), "", "Nuevo") is None
    assert store.updated_titles == []


async def test_rename_blank_title_is_a_silent_none() -> None:
    store = FakeStore([_session("mine", "ses_1", title="chat-1")])

    assert await _service(store).rename(conv(42), "ses_1", "   ") is None
    assert store.updated_titles == []


async def test_rename_is_idempotent_for_the_same_title(invalidations: list[bool]) -> None:
    store = FakeStore([_session("mine", "ses_1", title="Mi proyecto")])

    result = await _service(store).rename(conv(42), "ses_1", "Mi proyecto")

    assert result is not None
    assert result.title == "Mi proyecto"
    assert store.updated_titles == []
    assert invalidations == []


async def test_rename_survives_a_store_restart(tmp_path: Path) -> None:
    path = tmp_path / "sessions.json"
    payload = {
        "telegram:1": {
            "active": "chat-1",
            "sessions": {
                "chat-1": {
                    "id": "ses_1",
                    "title": "chat-1",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 0,
                }
            },
        }
    }
    path.write_text(json.dumps(payload), encoding="utf-8")

    service = SessionService(SessionStore(path))
    result = await service.rename(conv("telegram:1"), "ses_1", "Mi proyecto")

    assert result is not None
    assert result.title == "Mi proyecto"

    restarted = SessionStore(path)  # a fresh instance is an app restart
    sessions = await restarted.list_sessions(conv("telegram:1"))
    assert [(s.name, s.title) for s in sessions] == [("chat-1", "Mi proyecto")]


# ── C3 injected callables (R-PORT-01, T5.7) ───────────────────────────


async def test_injected_callables_are_used_by_the_service() -> None:
    store = FakeStore()
    fetched: list[bool] = []
    invalidated: list[bool] = []

    async def fetch() -> list[dict[str, Any]]:
        fetched.append(True)
        return []

    def invalidate() -> None:
        invalidated.append(True)

    service = SessionService(
        cast(SessionStore, store),
        fetch_sessions=fetch,
        invalidate_sessions_cache=invalidate,
    )

    await service.discover(conv(42))
    await service.create(conv(42), "x")

    assert fetched == [True]
    assert invalidated == [True]
