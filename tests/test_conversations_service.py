"""Tests for ConversationsService: the history/bot-state composer."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from services.agent_sessions import (
    ConversationSummary,
    InvalidSessionIdError,
    Message,
)
from services.conversations_service import ConversationHistoryError, ConversationsService
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.session_service import SessionNotDiscoveredError, SessionService
from services.session_store import SessionInfo, SessionNotFoundError, SessionStore
from tests.conversation_keys import conv


def _summary(real_id: str, title: str = "Title", updated: int = 100) -> ConversationSummary:
    return ConversationSummary(
        real_id=real_id,
        title=title,
        created_at=1,
        updated_at=updated,
        message_count=2,
        directory="C:/project",
        agent="build",
    )


def _session(
    name: str,
    real_id: str | None = None,
    is_active: bool = False,
    prompt_count: int = 0,
) -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="2026-05-19T00:00:00+00:00",
        last_used=None,
        prompt_count=prompt_count,
        is_active=is_active,
    )


class FakeAgentSessions:
    def __init__(
        self,
        summaries: list[ConversationSummary] | None = None,
        messages: list[Message] | None = None,
    ) -> None:
        self.summaries = list(summaries or [])
        self.messages_result = list(messages or [])
        self.list_calls: list[dict[str, Any]] = []
        self.message_calls: list[dict[str, Any]] = []

    async def list_sessions(
        self, directory: str | None = None, limit: int = 50
    ) -> list[ConversationSummary]:
        self.list_calls.append({"directory": directory, "limit": limit})
        return list(self.summaries)

    async def get_messages(
        self, real_id: str, limit: int = 50, before: int | None = None
    ) -> list[Message]:
        self.message_calls.append({"real_id": real_id, "limit": limit, "before": before})
        return list(self.messages_result)

    async def count_sessions(self, directory: str | None = None) -> int:
        return len(self.summaries)


class FakeStore:
    def __init__(self, sessions: list[SessionInfo] | None = None) -> None:
        self.sessions = list(sessions or [])
        self.created: list[tuple[Any, str]] = []
        self.updated_ids: list[tuple[Any, str]] = []
        self.updated_titles: list[tuple[Any, str, str]] = []
        self.switched: list[tuple[Any, str]] = []
        self.pruned: list[str] = []

    async def list_sessions(self, conversation_id: Any) -> list[SessionInfo]:
        return list(self.sessions)

    async def prune_session(self, conversation_id: Any, name: str) -> str | None:
        target = next((s for s in self.sessions if s.name == name), None)
        self.sessions = [s for s in self.sessions if s.name != name]
        self.pruned.append(name)
        return target.real_id if target is not None else None

    async def get_active_session(self, conversation_id: Any) -> SessionInfo | None:
        return next((session for session in self.sessions if session.is_active), None)

    async def get_model(self, conversation_id: Any) -> str:
        return "deepseek/deepseek-flash"

    async def create_session(self, conversation_id: Any, name: str) -> SessionInfo:
        info = _session(name)
        self.sessions.append(info)
        self.created.append((conversation_id, name))
        return info

    async def switch_session(self, conversation_id: Any, name: str) -> SessionInfo:
        self.switched.append((conversation_id, name))
        return next(s for s in self.sessions if s.name == name)

    async def update_session_id(self, conversation_id: Any, real_id: str) -> None:
        self.updated_ids.append((conversation_id, real_id))

    async def update_session_id_for(
        self, conversation_id: Any, name: str, real_id: str
    ) -> bool:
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


class FakeCatalog:
    def __init__(self, summaries: list[ConversationSummary]) -> None:
        self.by_id = {summary.real_id: summary for summary in summaries}
        self.calls: list[str] = []

    async def get_session(self, real_id: str) -> ConversationSummary | None:
        self.calls.append(real_id)
        return self.by_id.get(real_id)


class FakeResolver:
    """Minimal ``EffectiveWorkdir`` double returning a fixed directory."""

    def __init__(self, directory: str) -> None:
        self._directory = Path(directory)
        self.calls: list[Any] = []

    async def resolve(self, conversation_id: Any) -> WorkdirResolution:
        self.calls.append(conversation_id)
        return WorkdirResolution(
            path=self._directory,
            source=WorkdirSource.SETTING,
            mismatch=False,
        )


class FakePromptState:
    """Minimal ``PromptService`` double for the sidebar state."""

    def __init__(self, running: bool) -> None:
        self._running = running

    def is_running(self, conversation_id: Any, session_name: str) -> bool:
        return self._running

    def any_running(self, conversation_id: Any) -> bool:
        return self._running


def _service(
    agent: FakeAgentSessions,
    store: FakeStore,
    *,
    catalog: FakeCatalog | None = None,
    resolver: FakeResolver | None = None,
    prompt_service: FakePromptState | None = None,
) -> ConversationsService:
    session_service = SessionService(cast(SessionStore, store), catalog=catalog)
    return ConversationsService(
        agent,
        session_service,
        cast(SessionStore, store),
        effective_workdir=cast(Any, resolver),
        prompt_service=cast(Any, prompt_service),
    )


# ── list_conversations ─────────────────────────────────────────────────


async def test_list_merges_active_and_adopted_state() -> None:
    agent = FakeAgentSessions([_summary("ses_1"), _summary("ses_2")])
    store = FakeStore(
        [
            _session("mine", "ses_1", is_active=True),
            _session("orphan", "ses_gone"),
        ]
    )

    result = await _service(agent, store).list_conversations(conv(42))

    assert [summary.real_id for summary in result] == ["ses_1", "ses_2"]
    assert result[0].adopted_name == "mine"
    assert result[0].is_active is True
    assert result[1].adopted_name is None
    assert result[1].is_active is False


async def test_list_only_returns_conversations_visible_in_the_agent() -> None:
    agent = FakeAgentSessions([_summary("ses_1")])
    store = FakeStore([_session("only-in-store", "ses_2", is_active=True)])

    result = await _service(agent, store).list_conversations(conv(42))

    assert [summary.real_id for summary in result] == ["ses_1"]
    assert result[0].is_active is False


async def test_list_does_not_use_the_directory_argument() -> None:
    agent = FakeAgentSessions([])

    await _service(agent, FakeStore()).list_conversations(conv(42))

    assert agent.list_calls == [{"directory": None, "limit": 50}]


async def test_list_scopes_history_to_the_resolved_workdir() -> None:
    agent = FakeAgentSessions([])
    resolver = FakeResolver("C:/wA")

    await _service(agent, FakeStore(), resolver=resolver).list_conversations(conv(42))

    assert agent.list_calls == [{"directory": str(Path("C:/wA")), "limit": 50}]
    assert resolver.calls == [conv(42)]


class _ScopedAgent:
    """Agent double that returns a different history per directory."""

    def __init__(self, by_directory: dict[str, list[ConversationSummary]]) -> None:
        self._by_directory = by_directory
        self.list_calls: list[dict[str, Any]] = []

    async def list_sessions(
        self, directory: str | None = None, limit: int = 50
    ) -> list[ConversationSummary]:
        self.list_calls.append({"directory": directory, "limit": limit})
        return list(self._by_directory.get(str(directory), []))


async def test_list_returns_only_the_sessions_of_each_workdir() -> None:
    agent = _ScopedAgent(
        {
            str(Path("C:/wA")): [_summary("ses_a")],
            str(Path("C:/wB")): [_summary("ses_b")],
        }
    )
    store = FakeStore()

    in_a = await _service(
        cast(Any, agent), store, resolver=FakeResolver("C:/wA")
    ).list_conversations(conv(42))
    in_b = await _service(
        cast(Any, agent), store, resolver=FakeResolver("C:/wB")
    ).list_conversations(conv(42))

    assert [s.real_id for s in in_a] == ["ses_a"]
    assert [s.real_id for s in in_b] == ["ses_b"]


async def test_list_wraps_history_failures_in_a_typed_error() -> None:
    class _ExplodingAgent:
        async def list_sessions(
            self, directory: str | None = None, limit: int = 50
        ) -> list[ConversationSummary]:
            raise RuntimeError("db down")

    with pytest.raises(ConversationHistoryError):
        await _service(cast(Any, _ExplodingAgent()), FakeStore()).list_conversations(conv(42))


# ── open ───────────────────────────────────────────────────────────────


async def test_open_switches_when_the_real_id_is_already_adopted() -> None:
    store = FakeStore([_session("mine", "ses_1")])
    agent = FakeAgentSessions()
    catalog = FakeCatalog([_summary("ses_1", title="Ignored")])

    name = await _service(agent, store, catalog=catalog).open(conv(42), "ses_1", "Ignored")

    assert name == "mine"
    assert store.switched == [(conv(42), "mine")]
    assert store.created == []
    assert catalog.calls == []


async def test_open_adopts_with_a_slug_when_new() -> None:
    store = FakeStore()
    agent = FakeAgentSessions()
    catalog = FakeCatalog([_summary("ses_new", title="Saludo desde la app Flet")])

    name = await _service(agent, store, catalog=catalog).open(
        conv(42), "ses_new", "Saludo desde la app Flet"
    )

    assert name == "saludo-desde-la-app-flet"
    assert store.created == [(conv(42), name)]
    assert store.updated_ids == [(conv(42), "ses_new")]
    assert store.updated_titles == [(conv(42), name, "Saludo desde la app Flet")]
    assert catalog.calls == ["ses_new"]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Canción de otoño", "cancion-de-otono"),
        ("  Hola, mundo!  ", "hola-mundo"),
        ("a" * 40, "a" * 30),
    ],
)
async def test_open_slugifies_titles(title: str, expected: str) -> None:
    store = FakeStore()
    catalog = FakeCatalog([_summary("ses_new", title=title)])

    name = await _service(FakeAgentSessions(), store, catalog=catalog).open(
        conv(42), "ses_new", title
    )

    assert name == expected


async def test_open_falls_back_to_the_id_when_the_title_has_no_ascii() -> None:
    store = FakeStore()
    catalog = FakeCatalog([_summary("ses_ABCDEF", title="¡¡!!")])

    name = await _service(FakeAgentSessions(), store, catalog=catalog).open(
        conv(42), "ses_ABCDEF", "¡¡!!"
    )

    assert name == "ses-abcdef"


async def test_open_resolves_slug_collisions() -> None:
    store = FakeStore(
        [
            _session("saludo", "ses_a"),
            _session("saludo-2", "ses_b"),
        ]
    )
    catalog = FakeCatalog([_summary("ses_c", title="Saludo")])

    name = await _service(FakeAgentSessions(), store, catalog=catalog).open(
        conv(42), "ses_c", "Saludo"
    )

    assert name == "saludo-3"
    assert store.created == [(conv(42), "saludo-3")]


async def test_open_rejects_invalid_real_ids_before_touching_state() -> None:
    store = FakeStore()
    catalog = FakeCatalog([])

    with pytest.raises(InvalidSessionIdError):
        await _service(FakeAgentSessions(), store, catalog=catalog).open(
            conv(42), "ses_!!!", "Title"
        )

    assert store.created == []
    assert store.switched == []
    assert catalog.calls == []


async def test_open_propagates_unknown_catalog_ids() -> None:
    store = FakeStore()
    catalog = FakeCatalog([])

    with pytest.raises(SessionNotDiscoveredError):
        await _service(FakeAgentSessions(), store, catalog=catalog).open(
            conv(42), "ses_missing", "Title"
        )

    assert store.created == []


# ── messages ───────────────────────────────────────────────────────────


async def test_messages_delegates_arguments_to_the_agent() -> None:
    expected = [Message(id="m1", role="user", text="hi", timestamp=1)]
    agent = FakeAgentSessions(messages=expected)

    result = await _service(agent, FakeStore()).messages(conv(42), "ses_1", limit=5, before=100)

    assert result == expected
    assert agent.message_calls == [{"real_id": "ses_1", "limit": 5, "before": 100}]


async def test_messages_wraps_history_failures_in_a_typed_error() -> None:
    class _ExplodingAgent:
        async def get_messages(
            self, real_id: str, limit: int = 50, before: int | None = None
        ) -> list[Message]:
            raise RuntimeError("db down")

    with pytest.raises(ConversationHistoryError):
        await _service(cast(Any, _ExplodingAgent()), FakeStore()).messages(conv(42), "ses_1")


async def test_messages_logs_the_original_exception_before_wrapping(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """S3: the underlying bug is logged with its traceback, not just masked as 503."""

    class _ExplodingAgent:
        async def get_messages(
            self, real_id: str, limit: int = 50, before: int | None = None
        ) -> list[Message]:
            raise RuntimeError("db down")

    logger_name = "opencode_bot.swallowed.services.conversations_service"
    with (
        caplog.at_level(logging.WARNING, logger=logger_name),
        pytest.raises(ConversationHistoryError),
    ):
        await _service(cast(Any, _ExplodingAgent()), FakeStore()).messages(conv(42), "ses_1")

    records = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "conversation_messages_failed"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    # The ORIGINAL exception (not the wrapping ConversationHistoryError) is logged.
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], RuntimeError)
    assert str(record.exc_info[1]) == "db down"


# ── sidebar (O2) ───────────────────────────────────────────────────────


async def test_sidebar_composes_the_fused_snapshot_in_one_call() -> None:
    agent = FakeAgentSessions([_summary("ses_1")])
    store = FakeStore([_session("mine", "ses_1", is_active=True)])

    snapshot = await _service(
        agent,
        store,
        resolver=FakeResolver("C:/wA"),
        prompt_service=FakePromptState(True),
    ).sidebar(conv(42))

    assert [item.real_id for item in snapshot.sessions] == ["ses_1"]
    assert snapshot.active_real_id == "ses_1"
    assert snapshot.workdir == str(Path("C:/wA"))
    assert snapshot.model == "deepseek/deepseek-flash"
    assert snapshot.state == "running"
    assert snapshot.profile_name


async def test_sidebar_reports_idle_without_a_running_turn() -> None:
    agent = FakeAgentSessions([_summary("ses_1")])
    store = FakeStore([_session("mine", "ses_1", is_active=True)])

    snapshot = await _service(
        agent, store, prompt_service=FakePromptState(False)
    ).sidebar(conv(42))

    assert snapshot.state == "idle"

# -- merge (drafts + dedupe) --------------------------------------------


async def test_list_conversations_merges_drafts_and_dedupes() -> None:
    agent = FakeAgentSessions([_summary("ses_1"), _summary("ses_1")])
    store = FakeStore(
        [
            _session("mine", "ses_1", is_active=True),
            # A draft survives pruning when it already has a prompt (failed turn).
            _session("chat-2", None, prompt_count=1),
        ]
    )

    result = await _service(agent, store).list_conversations(conv(42))

    assert [item.real_id for item in result] == [None, "ses_1"]
    assert result[0].name == "chat-2"
    assert result[0].pending is True
    assert result[1].name == "mine"
    assert result[1].pending is False


# -- resolve_target -----------------------------------------------------


async def test_resolve_target_by_handle_or_real_id() -> None:
    store = FakeStore([_session("mine", "ses_1")])
    service = _service(FakeAgentSessions(), store)

    by_name = await service.resolve_target(conv(42), "mine")
    by_real = await service.resolve_target(conv(42), "ses_1")

    assert by_name.name == "mine"
    assert by_real.name == "mine"

    with pytest.raises(SessionNotFoundError):
        await service.resolve_target(conv(42), "ghost")


# -- open by handle -----------------------------------------------------


async def test_open_by_handle_activates_draft() -> None:
    store = FakeStore([_session("chat-2", None, is_active=True)])
    agent = FakeAgentSessions()

    name = await _service(agent, store).open(conv(42), "chat-2", "ignored")

    assert name == "chat-2"
    assert store.switched == [(conv(42), "chat-2")]
    assert store.created == []


# -- messages by handle -------------------------------------------------


async def test_messages_draft_returns_empty() -> None:
    store = FakeStore([_session("chat-4", None)])
    agent = FakeAgentSessions(
        messages=[Message(id="m1", role="user", text="hi", timestamp=1)]
    )

    result = await _service(agent, store).messages(conv(42), "chat-4")

    assert result == []
    assert agent.message_calls == []


async def test_messages_unknown_handle_404() -> None:
    store = FakeStore()

    with pytest.raises(SessionNotFoundError):
        await _service(FakeAgentSessions(), store).messages(conv(42), "ghost")


# -- sidebar per session ------------------------------------------------


async def test_sidebar_reports_pending_busy_and_active_name() -> None:
    agent = FakeAgentSessions([_summary("ses_1")])
    store = FakeStore(
        [
            _session("mine", "ses_1", is_active=True),
            _session("chat-2", None, prompt_count=1),
        ]
    )

    snapshot = await _service(
        agent, store, prompt_service=FakePromptState(True)
    ).sidebar(conv(42))

    assert snapshot.active_name == "mine"
    rows = {item.real_id: item for item in snapshot.sessions}
    assert rows["ses_1"].busy is True
    assert rows[None].busy is True
    assert rows[None].pending is True


async def test_sidebar_prunes_abandoned_empty_drafts() -> None:
    agent = FakeAgentSessions([])
    store = FakeStore(
        [
            _session("chat-2", None, is_active=True),
            _session("chat-9", None),
        ]
    )

    snapshot = await _service(agent, store).sidebar(conv(42))

    assert store.pruned == ["chat-9"]
    assert [(item.name, item.pending) for item in snapshot.sessions] == [
        ("chat-2", True)
    ]


async def test_list_dedupes_legacy_duplicate_real_ids_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = FakeAgentSessions([_summary("ses_dup")])
    store = FakeStore(
        [
            _session("alpha", "ses_dup", is_active=False, prompt_count=1),
            _session("beta", "ses_dup", is_active=True, prompt_count=5),
        ]
    )

    with caplog.at_level(
        logging.WARNING, logger="opencode_bot.services.conversations_service"
    ):
        result = await _service(agent, store).list_conversations(conv(42))

    assert [summary.real_id for summary in result] == ["ses_dup"]
    # The active binding wins the dedupe deterministically.
    assert result[0].name == "beta"
    warnings = [
        record
        for record in caplog.records
        if getattr(record, "event", "") == "session_real_id_duplicate"
    ]
    assert len(warnings) == 1
    assert getattr(warnings[0], "kept_name", None) == "beta"
    assert getattr(warnings[0], "dropped_name", None) == "alpha"
