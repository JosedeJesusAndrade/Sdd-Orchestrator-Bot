"""Subprocess boundary proof (task 1.7 / ORTOGONALIDAD, G7; R-LEAK-03).

``services/**`` is the frontend-agnostic core: it must never import the API
transport stack (``fastapi``/``uvicorn``/``api``) nor any frontend
(``telegram``/``flet``/``frontends``). The static source scan lives in
``tests/test_core_isolation_boundary.py``; this module probes ``sys.modules``
after importing the composition root.
"""

from __future__ import annotations

from tests.seam_support import run_python

_FORBIDDEN_MODULES = {"fastapi", "uvicorn", "api", "telegram", "flet", "frontends"}


def test_importing_composition_loads_no_transport_modules() -> None:
    script = (
        "import sys\n"
        "import services.composition\n"
        f"hits = [m for m in {tuple(sorted(_FORBIDDEN_MODULES))!r} if m in sys.modules]\n"
        "print(','.join(sorted(hits)))\n"
    )
    result = run_python(script)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""
