"""E2E gating and capacity isolation fixtures (tasks 5.1 and 5.4).

All tests under ``tests/e2e`` are opt-in: the autouse fixtures skip them unless
``RUN_ENGINE_HARNESS`` is truthy. ``API_ENGINE_CAPACITY_PATH`` is pointed at a
session-scoped temp path and the real ``data/engine_capacity.json`` is
fingerprinted before/after the session to prove it is never touched.
"""

from __future__ import annotations

import os
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e import REAL_ENGINE_CAPACITY_PATH, capacity_snapshot

_SKIP_REASON = "RUN_ENGINE_HARNESS=1 required"
_TRUTHY = {"1", "true", "yes", "on"}


def harness_enabled() -> bool:
    return os.environ.get("RUN_ENGINE_HARNESS", "").strip().lower() in _TRUTHY


@pytest.fixture(scope="session", autouse=True)
def e2e_harness_gate() -> Iterator[None]:
    if not harness_enabled():
        pytest.skip(_SKIP_REASON)
    yield


@pytest.fixture(scope="session", autouse=True)
def e2e_capacity_path() -> Iterator[Path]:
    runner_temp = os.environ.get("RUNNER_TEMP", "").strip()
    base = Path(runner_temp) if runner_temp else Path(tempfile.gettempdir())
    isolated_dir = base / "sdd-bot-e2e"
    isolated_dir.mkdir(parents=True, exist_ok=True)
    capacity_path = (
        isolated_dir / f"engine_capacity-{os.getpid()}-{uuid.uuid4().hex[:8]}.json"
    )
    previous = os.environ.get("API_ENGINE_CAPACITY_PATH")
    os.environ["API_ENGINE_CAPACITY_PATH"] = str(capacity_path)
    try:
        yield capacity_path
    finally:
        if previous is None:
            os.environ.pop("API_ENGINE_CAPACITY_PATH", None)
        else:
            os.environ["API_ENGINE_CAPACITY_PATH"] = previous
        capacity_path.unlink(missing_ok=True)
        capacity_path.with_name("engine_validation_report.json").unlink(missing_ok=True)


@pytest.fixture(scope="session", autouse=True)
def real_engine_capacity_untouched() -> Iterator[None]:
    before = capacity_snapshot(REAL_ENGINE_CAPACITY_PATH)
    yield
    after = capacity_snapshot(REAL_ENGINE_CAPACITY_PATH)
    assert after == before, (
        "tests/e2e modified the real data/engine_capacity.json "
        f"(before={before}, after={after})"
    )
