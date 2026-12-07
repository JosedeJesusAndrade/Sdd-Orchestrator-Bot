"""Adapter import boundary: ``gateway/http.py`` never touches the core/engine.

``HttpGateway`` is a pure ``/v1`` client (R-GW-06 / D1): it must not import
``services.*``, ``api.*`` internals or the engine. ``InProcessGateway`` is the
ONE adapter allowed to import ``services.*`` (the allowlist, R-PARITY-02).
"""

from __future__ import annotations

from pathlib import Path

from tests.import_scan import imported_modules

_ROOT = Path(__file__).resolve().parent.parent.parent
_HTTP = _ROOT / "gateway" / "http.py"
_EXTRAS = _ROOT / "gateway" / "extras.py"
_IN_PROCESS = _ROOT / "gateway" / "in_process.py"


def test_http_gateway_is_core_api_and_engine_free() -> None:
    forbidden = {"services", "api", "opencode"}
    hits = imported_modules(_HTTP) & forbidden
    assert hits == set(), f"gateway/http.py imports forbidden roots: {sorted(hits)}"


def test_extras_protocol_is_dependency_light() -> None:
    """The extras Protocol is importable by a handler without pulling api/services."""
    forbidden = {"services", "api", "opencode"}
    hits = imported_modules(_EXTRAS) & forbidden
    assert hits == set(), f"gateway/extras.py imports forbidden roots: {sorted(hits)}"


def test_in_process_adapter_is_the_services_allowlist() -> None:
    modules = imported_modules(_IN_PROCESS)
    assert "services" in modules
