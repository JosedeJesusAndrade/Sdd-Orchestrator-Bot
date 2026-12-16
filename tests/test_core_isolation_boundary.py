"""Boundary proof for core-isolation item 1 (Phase 2).

``services/`` is the frontend-agnostic core: importing any of its modules must
leave ``telegram``/``flet``/``frontends`` out of ``sys.modules``, and the
package source must contain no ``telegram`` or ``frontends`` import at all.
``frontends.telegram`` is the adapter layer and is expected to load Telegram.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.import_scan import find_import_offenders
from tests.seam_support import ImportProbeCache, ProbeResult, loaded_modules

_SERVICES_DIR = Path(__file__).resolve().parent.parent / "services"

_CORE_MODULES = (
    "services.composition",
    "services.chat_view",
    "services.prompt_service",
    "services.session_service",
    "services.settings_service",
    "services.workdir_service",
    "services.session_commands",
    "services.pull_request_service",
    "services.transcription_service",
    "formatting.markdown",
)

# Independent scenarios in one batch child: the core group imports its modules
# sequentially without a purge between them (the assertion is that none of
# them loads a frontend); the Telegram adapter is a separate scenario.
_PROBE_CASES: dict[str, tuple[str, ...]] = {
    "frontends_telegram": ("frontends.telegram",),
    "core_modules": _CORE_MODULES,
}


@pytest.fixture(scope="module")
def probes(import_probes: ImportProbeCache) -> dict[str, ProbeResult]:
    return import_probes.probe_batch(_PROBE_CASES)


def test_frontends_telegram_loads_telegram(probes: dict[str, ProbeResult]) -> None:
    result = probes["frontends_telegram"]
    assert result.returncode == 0, result.stderr
    assert "telegram" in loaded_modules(result)


def test_core_modules_are_ptb_free(probes: dict[str, ProbeResult]) -> None:
    result = probes["core_modules"]
    assert result.returncode == 0, result.stderr or result.error
    loaded = loaded_modules(result)
    assert loaded == set(), f"{_CORE_MODULES} imported {sorted(loaded)}"


def test_services_package_imports_no_frontends_or_transport() -> None:
    forbidden = {"telegram", "flet", "frontends", "api", "fastapi", "uvicorn"}
    offenders = find_import_offenders(_SERVICES_DIR, forbidden)

    assert offenders == [], "services/ must stay frontend-agnostic:\n" + "\n".join(offenders)
