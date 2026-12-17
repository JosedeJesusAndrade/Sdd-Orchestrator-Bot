"""Engine-free smoke for the composition/entrypoint path (task 5.3).

Builds the real core graph with ``backend="cli"`` on ``tmp_path`` only (no
``opencode serve``, no subprocess engine, no ``.env``), mounts the real API app
around it and checks the public health surface. Gated by ``RUN_ENGINE_HARNESS=1``
through the e2e fixtures, so it is skipped by default.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.tokens import TokenStore
from services.composition import build_prompt_stack
from tests.api.support import make_settings
from tests.e2e import REAL_ENGINE_CAPACITY_PATH, capacity_snapshot

pytestmark = pytest.mark.e2e


def test_cli_backend_composition_smoke_without_engine(
    tmp_path: Path, e2e_capacity_path: Path
) -> None:
    real_before = capacity_snapshot(REAL_ENGINE_CAPACITY_PATH)
    sessions_path = tmp_path / "sessions.json"

    core = build_prompt_stack(
        sessions_path=sessions_path,
        backend="cli",
        workdir=str(tmp_path),
        sessions_directory=tmp_path,
        server_password="",
        engine_capacity_path=str(e2e_capacity_path),
    )

    assert core.backend == "cli"
    assert core.server_manager is None
    assert core.server_client is None
    assert core.prompt_service.parallel_enabled is False
    assert core.max_concurrent_turns == 1
    assert not e2e_capacity_path.exists()

    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token_store.issue()
    app = create_app(cast(Any, core), settings, token_store=token_store)
    with TestClient(app) as client:
        response = client.get("/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert not e2e_capacity_path.exists()
    assert capacity_snapshot(REAL_ENGINE_CAPACITY_PATH) == real_before


def test_capacity_env_points_at_isolated_temp_path(e2e_capacity_path: Path) -> None:
    real_before = capacity_snapshot(REAL_ENGINE_CAPACITY_PATH)
    configured = Path(os.environ["API_ENGINE_CAPACITY_PATH"])

    assert configured == e2e_capacity_path
    assert configured.resolve() != REAL_ENGINE_CAPACITY_PATH.resolve()
    assert "engine_capacity" in configured.name
    assert capacity_snapshot(REAL_ENGINE_CAPACITY_PATH) == real_before
