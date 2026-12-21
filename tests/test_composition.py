"""Fase A: tests for the shared composition root (``services/composition.py``).

Covers:
  - ``build_prompt_stack()`` returns a ``CoreStack`` with the expected fields
    and types, wired to a ``SessionStore``.
  - The ``"opencode"`` provider registration actually happens — this closes a
    real coverage gap: the registration used to be untested (see
    ``foundation/testing`` #425).
  - ``start_time`` is honored / defaults to ~now.
  - The PTB-free guarantee for ``services.composition`` lives in
    ``tests/test_core_isolation_boundary.py``.
"""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

import pytest

from opencode.sessions import OpenCodeSessions
from persistence.sessions import (
    fetch_opencode_sessions,
    invalidate_opencode_sessions_cache,
)
from services.agent_sessions import ConversationSummary
from services.ai_provider_factory import AIProviderFactory
from services.composition import CoreStack, build_prompt_stack
from services.conversations_service import ConversationsService
from services.effective_workdir import EffectiveWorkdir
from services.model_catalog import OpenCodeModelCatalog
from services.opencode_cli_backend import OpenCodeCLIBackend
from services.opencode_server import OpenCodeServerClient, OpenCodeServerManager
from services.opencode_server_backend import OpenCodeServerBackend
from services.permission_router import PermissionRouter
from services.permissions import NoOpPermissionPort
from services.prompt_service import PromptService
from services.session_service import SessionService, default_session_stats
from services.session_store import SessionStore
from tests.conversation_keys import conv

# ── Shape / typing ────────────────────────────────────────────────────


def test_build_prompt_stack_returns_core_stack(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    assert isinstance(core, CoreStack)
    assert isinstance(core.session_store, SessionStore)
    assert isinstance(core.provider_factory, AIProviderFactory)
    assert isinstance(core.prompt_service, PromptService)
    assert isinstance(core.session_service, SessionService)
    assert isinstance(core.agent_sessions, OpenCodeSessions)
    assert isinstance(core.conversations_service, ConversationsService)
    assert isinstance(core.start_time, float)


def test_prompt_service_is_wired_to_the_core_pieces(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    # The PromptService must share the SAME store/factory held by CoreStack,
    # so both frontends drive one graph.
    assert core.prompt_service._store is core.session_store
    assert core.prompt_service._factory is core.provider_factory


def test_core_stack_is_frozen(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    with pytest.raises(dataclasses.FrozenInstanceError):
        core.start_time = 0.0  # type: ignore[misc]


async def test_session_service_gets_the_history_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")
    assert isinstance(core.agent_sessions, OpenCodeSessions)

    calls: list[str] = []
    summary = ConversationSummary(
        real_id="ses_1",
        title="Adoptada",
        created_at=0,
        updated_at=0,
        message_count=0,
        directory="",
        agent="",
    )

    async def fake_get_session(real_id: str) -> ConversationSummary | None:
        calls.append(real_id)
        return summary

    monkeypatch.setattr(core.agent_sessions, "get_session", fake_get_session)
    cid = conv(1)

    await core.session_service.adopt(cid, "ses_1", "adoptada")

    assert calls == ["ses_1"]
    stored = await core.session_store.get_session(cid, "adoptada")
    assert stored is not None
    assert stored.real_id == "ses_1"
    assert stored.title == "Adoptada"


async def test_conversations_service_shares_the_core_pieces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        workdir=str(tmp_path),
    )
    cid = conv(1)
    await core.session_store.create_session(cid, "viejo")
    await core.session_store.create_session(cid, "activo")

    directories: list[str | None] = []
    summary = ConversationSummary(
        real_id="ses_9",
        title="Engine",
        created_at=1,
        updated_at=2,
        message_count=0,
        directory=str(tmp_path),
        agent="",
    )

    async def fake_list_sessions(
        directory: str | None = None, limit: int = 50
    ) -> list[ConversationSummary]:
        directories.append(directory)
        return [summary]

    monkeypatch.setattr(core.agent_sessions, "list_sessions", fake_list_sessions)

    rows = await core.conversations_service.list_conversations(cid)

    assert directories == [str(tmp_path)]
    assert [row.name for row in rows if row.pending] == ["activo"]
    assert any(row.real_id == "ses_9" for row in rows)


async def test_effective_workdir_resolver_is_built_on_the_core_seams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        workdir=str(project),
    )

    assert isinstance(core.effective_workdir, EffectiveWorkdir)
    assert core.effective_workdir.fallback == project

    setting_cid = conv(1)
    setting_dir = tmp_path / "setting"
    await core.session_store.set_chat_setting(setting_cid, "workdir", str(setting_dir))
    resolved = await core.effective_workdir.resolve(setting_cid)
    assert resolved.path == setting_dir

    catalog_cid = conv(2)
    await core.session_store.create_session(catalog_cid, "default")
    await core.session_store.update_session_id_for(catalog_cid, "default", "ses_1")
    catalog_dir = tmp_path / "catalog"
    summary = ConversationSummary(
        real_id="ses_1",
        title="Catalog",
        created_at=0,
        updated_at=0,
        message_count=0,
        directory=str(catalog_dir),
        agent="",
    )
    seen: list[str] = []

    async def fake_get_session(real_id: str) -> ConversationSummary | None:
        seen.append(real_id)
        return summary

    monkeypatch.setattr(core.agent_sessions, "get_session", fake_get_session)
    resolved_for = await core.effective_workdir.resolve_for(catalog_cid, "default")

    assert seen == ["ses_1"]
    assert resolved_for.path == catalog_dir


def test_effective_workdir_is_injected_into_the_four_consumers(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    resolver = core.effective_workdir
    assert core.prompt_service._effective_workdir is resolver
    assert core.conversations_service._effective_workdir is resolver
    assert core.status_service._effective_workdir is resolver
    assert core.status_service._agent_sessions is core.agent_sessions
    assert core.session_service._effective_workdir is resolver


async def test_model_catalog_is_wired_to_the_core_seams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    assert isinstance(core.model_catalog, OpenCodeModelCatalog)
    assert core.server_client is not None
    cid = conv(1)
    await core.session_store.set_model(cid, "prov/model-a")
    payload: dict[str, object] = {
        "providers": [
            {
                "id": "prov",
                "name": "Prov",
                "activation": "enabled",
            }
        ],
        "models": [
            {
                "id": "model-a",
                "modelID": "model-a",
                "providerID": "prov",
                "name": "Model A",
                "type": "chat",
                "enabled": True,
                "status": "active",
                "capabilities": {"output": ["text"]},
            }
        ],
    }
    calls: list[bool] = []

    async def fake_list_providers() -> dict[str, object]:
        calls.append(True)
        return payload

    monkeypatch.setattr(core.server_client, "list_providers", fake_list_providers)

    snapshot = await core.model_catalog.list(cid)

    assert calls == [True]
    assert snapshot.source == "http"
    assert snapshot.degraded is False
    assert [option.id for option in snapshot.options] == ["prov/model-a"]
    assert snapshot.options[0].is_default is True


def test_model_catalog_skips_http_without_a_server_client(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json", backend="cli")

    assert [source.name for source in core.model_catalog._sources] == ["skip", "cli", "aliases"]


async def test_sessions_directory_is_injected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import opencode.sessions as opencode_sessions

    project = tmp_path / "project"
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        sessions_directory=project,
    )

    agent = core.agent_sessions
    assert isinstance(agent, OpenCodeSessions)
    sqls: list[str] = []

    async def fake_direct(
        sql: str,
        **kwargs: object,
    ) -> list[dict[str, object]]:
        sqls.append(sql)
        return []

    monkeypatch.setattr(opencode_sessions, "query_opencode_db", fake_direct)

    assert await agent.list_sessions() == []
    assert any(f"s.directory = '{project.as_posix()}'" in sql for sql in sqls)


# ── Provider registration (previously-untested coverage gap) ───────────


def test_opencode_provider_is_registered(tmp_path: Path) -> None:
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        backend="cli",
    )

    assert core.provider_factory.list_providers() == ["opencode"]
    backend = core.provider_factory.create("opencode")
    assert isinstance(backend, OpenCodeCLIBackend)


def test_default_provider_resolves_to_opencode_backend(tmp_path: Path) -> None:
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        backend="cli",
    )

    # create() with no provider name must fall back to the default provider,
    # which was registered as OpenCodeCLIBackend.
    assert isinstance(core.provider_factory.create(), OpenCodeCLIBackend)


# ── Transport selection (server vs cli) ───────────────────────────────


def test_server_backend_is_the_default(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    assert core.backend == "server"
    assert isinstance(core.server_manager, OpenCodeServerManager)
    assert isinstance(core.server_client, OpenCodeServerClient)
    assert isinstance(core.provider_factory.create("opencode"), OpenCodeServerBackend)


def test_server_selection_is_lazy_and_does_not_spawn(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    assert core.server_manager is not None
    assert core.server_manager.is_owned is False


def test_cli_selection_has_no_server_pieces(tmp_path: Path) -> None:
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        backend="cli",
    )

    assert core.backend == "cli"
    assert core.server_manager is None
    assert core.server_client is None


def test_injected_server_client_is_wired_into_the_backend(tmp_path: Path) -> None:
    sentinel = object()
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        server_client=sentinel,  # type: ignore[arg-type]
    )

    assert core.server_client is sentinel
    backend = core.provider_factory.create("opencode")
    assert isinstance(backend, OpenCodeServerBackend)
    assert backend._client is sentinel


def test_invalid_backend_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="OPENCODE_BACKEND"):
        build_prompt_stack(
            sessions_path=tmp_path / "sessions.json",
            backend="nope",
        )


# ── Permission router wiring ──────────────────────────────────────────


def test_server_mode_builds_a_permission_router(tmp_path: Path) -> None:
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        permission_timeout=42,
    )

    router = core.permission_router
    assert isinstance(router, PermissionRouter)
    assert core.permission_port is router
    assert router.pending_count == 0
    assert router._timeout == 42

    backend = core.provider_factory.create("opencode")
    assert isinstance(backend, OpenCodeServerBackend)
    handler = backend._permission_handler
    assert handler is not None
    assert getattr(handler, "__self__", None) is router


def test_injected_permission_port_is_wired_without_a_router(tmp_path: Path) -> None:
    port = NoOpPermissionPort()
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        permission_port=port,
    )

    assert core.permission_port is port
    assert core.permission_router is None

    backend = core.provider_factory.create("opencode")
    assert isinstance(backend, OpenCodeServerBackend)
    handler = backend._permission_handler
    assert handler is not None
    assert getattr(handler, "__self__", None) is port


def test_cli_selection_has_no_permission_router(tmp_path: Path) -> None:
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        backend="cli",
    )

    assert core.permission_port is None
    assert core.permission_router is None


# ── start_time ownership ──────────────────────────────────────────────


def test_explicit_start_time_is_honored(tmp_path: Path) -> None:
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json", start_time=123.0)

    assert core.start_time == 123.0


def test_start_time_defaults_to_now(tmp_path: Path) -> None:
    before = time.time()
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")
    after = time.time()

    assert before <= core.start_time <= after


# ── PTB-free guarantee ────────────────────────────────────────────────


def test_session_service_gets_injected_infra_callables(tmp_path: Path) -> None:
    """R-PORT-01: composition injects the concrete infra into SessionService."""
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    service = core.session_service
    assert service._fetch_sessions is fetch_opencode_sessions
    assert service._session_stats is default_session_stats
    assert service._invalidate is invalidate_opencode_sessions_cache


def test_health_service_gets_injected_fetch_sessions(tmp_path: Path) -> None:
    """R-PORT-01: composition injects the concrete fetcher into HealthService."""
    core = build_prompt_stack(sessions_path=tmp_path / "sessions.json")

    assert core.health_service._fetch_sessions is fetch_opencode_sessions
