"""Unit coverage for the v2 engine validation harness configuration.

The opt-in e2e wrapper runs the script as a subprocess in a clean environment.
These unit tests load the script in-process to pin the password resolution
contract: the resolved ``core_config.OPENCODE_PASSWORD`` (preferred
``OPENCODE_PASSWORD``, legacy ``OPENCODE_SERVER_PASSWORD`` fallback) is used
for both the manager and the client, the raw legacy symbol is not read by the
harness, and a missing resolved password skips before any server work.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

import core_config
from services.opencode_server.manager import OpenCodeServerManager, ServerConfig

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_HARNESS_SCRIPT = PROJECT_ROOT / "scripts" / "engine_validation.py"


def _load_harness() -> ModuleType:
    name = "engine_validation_harness_test_module"
    spec = importlib.util.spec_from_file_location(name, _HARNESS_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def _build_manager(module: ModuleType) -> OpenCodeServerManager:
    factory = cast(Callable[[], OpenCodeServerManager], cast(Any, module)._build_manager)
    return factory()


def _manager_password(manager: OpenCodeServerManager) -> str:
    config = cast(ServerConfig, cast(Any, manager)._config)
    return config.password


def test_env_password_preferred_wins_and_legacy_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENCODE_PASSWORD", raising=False)
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", "legacy-env")
    assert core_config.resolve_opencode_password() == "legacy-env"

    monkeypatch.setenv("OPENCODE_PASSWORD", "preferred-env")
    assert core_config.resolve_opencode_password() == "preferred-env"

    monkeypatch.setenv("OPENCODE_PASSWORD", "")
    assert core_config.resolve_opencode_password() == "legacy-env"


def test_harness_uses_resolved_preferred_password_not_raw_legacy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_harness()
    monkeypatch.setattr(core_config, "OPENCODE_PASSWORD", "preferred-resolved")
    monkeypatch.setattr(core_config, "OPENCODE_SERVER_PASSWORD", "legacy-raw")

    manager = _build_manager(module)

    assert _manager_password(manager) == "preferred-resolved"


def test_harness_uses_resolved_legacy_fallback_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _load_harness()
    monkeypatch.setattr(core_config, "OPENCODE_PASSWORD", "legacy-resolved")
    monkeypatch.setattr(core_config, "OPENCODE_SERVER_PASSWORD", "legacy-raw")

    manager = _build_manager(module)

    assert _manager_password(manager) == "legacy-resolved"


def test_harness_skips_before_building_manager_without_resolved_password(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    module = _load_harness()
    monkeypatch.setenv("RUN_ENGINE_HARNESS", "1")
    monkeypatch.setenv("ENGINE_HARNESS_WORKDIR", str(tmp_path))
    monkeypatch.setattr(core_config, "OPENCODE_PASSWORD", "")
    monkeypatch.setattr(core_config, "OPENCODE_SERVER_PASSWORD", "legacy-raw")

    def fail_build() -> OpenCodeServerManager:
        raise AssertionError("harness must skip before building the manager")

    dynamic = cast(Any, module)
    dynamic._build_manager = fail_build
    run_harness = cast(Callable[[], Coroutine[Any, Any, object]], dynamic.run_harness)
    skip_error = cast(type[Exception], dynamic.HarnessSkipError)

    with pytest.raises(skip_error) as exc_info:
        asyncio.run(run_harness())

    message = str(exc_info.value)
    assert "OPENCODE_PASSWORD" in message
    assert "OPENCODE_SERVER_PASSWORD" in message
