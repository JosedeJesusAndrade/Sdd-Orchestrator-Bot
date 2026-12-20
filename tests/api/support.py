"""Shared helpers for the Phase 5 router tests.

Each test builds the real ``create_app`` around a ``SimpleNamespace``-style fake
core and a real ``TokenStore`` on ``tmp_path`` so auth and the JSON/error
plumbing are exercised end to end.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from fastapi.testclient import TestClient

from api.app import create_app
from api.config import ApiSettings
from api.idempotency import IdempotencyStore
from api.keys import mint_conversation_key
from api.tokens import TokenStore
from services.conversation import ConversationKey


def make_settings(tmp_path: Path, *, idempotency_window: float = 600.0) -> ApiSettings:
    """Return settings with isolated SQLite token and state stores."""
    return replace(
        ApiSettings.from_config(),
        tokens_path=str(tmp_path / "tokens.db"),
        state_db_path=str(tmp_path / "api_state.db"),
        idempotency_window=idempotency_window,
    )


def build_client(
    core: object,
    tmp_path: Path,
    *,
    idempotency: IdempotencyStore | None = None,
) -> tuple[TestClient, TokenStore, str, ConversationKey]:
    """Build an authenticated client and return ``(client, store, token, cid)``."""
    settings = make_settings(tmp_path)
    store = TokenStore(settings.tokens_path)
    token, client_id = store.issue()
    app = create_app(
        cast(Any, core),
        settings,
        token_store=store,
        idempotency=idempotency,
    )
    return (
        TestClient(app, client=("127.0.0.1", 50000)),
        store,
        token,
        mint_conversation_key(client_id),
    )


def auth(token: str) -> dict[str, str]:
    """Return the Bearer auth headers for ``token``."""
    return {"Authorization": f"Bearer {token}"}


def fake_core(**services: object) -> SimpleNamespace:
    """Build a fake core graph from arbitrary service doubles.

    The capacity surface consumed by ``create_app``/``/status`` is exposed on
    the core itself (``ConcurrencyStatusSource``); mirror it from a supplied
    ``prompt_service`` double when the test does not set it explicitly, so the
    fakes keep satisfying the typed port.
    """
    prompt_service = services.get("prompt_service")
    services.setdefault("backend", "server")
    services.setdefault("parallel_enabled", getattr(prompt_service, "parallel_enabled", True))
    services.setdefault(
        "max_concurrent_turns", getattr(prompt_service, "max_concurrent_turns", 3)
    )
    return SimpleNamespace(**services)
