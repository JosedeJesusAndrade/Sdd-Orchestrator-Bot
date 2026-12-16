"""Subprocess boundary proof (task 1.7 / ORTOGONALIDAD, G7; R-LEAK-03).

``services/**`` is the frontend-agnostic core: it must never import the API
transport stack (``fastapi``/``uvicorn``/``api``) nor any frontend
(``telegram``/``flet``/``frontends``). The static source scan lives in
``tests/test_core_isolation_boundary.py``; this module probes ``sys.modules``
after importing the composition root.
"""

from __future__ import annotations

from tests.seam_support import ImportProbeCache, loaded_modules

_FORBIDDEN_MODULES = {"fastapi", "uvicorn", "api", "telegram", "flet", "frontends"}


def test_importing_composition_loads_no_transport_modules(
    import_probes: ImportProbeCache,
) -> None:
    result = import_probes.probe(
        "services.composition",
        watch=tuple(sorted(_FORBIDDEN_MODULES)),
    )
    assert result.returncode == 0, result.stderr
    assert loaded_modules(result) == set()
