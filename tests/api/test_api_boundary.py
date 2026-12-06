"""Static + subprocess boundary proof (task 1.7 / ORTOGONALIDAD, G7; R-LEAK-03).

``services/**`` is the frontend-agnostic core: it must never import the API
transport stack (``fastapi``/``uvicorn``/``api``) nor any frontend
(``telegram``/``flet``/``frontends``). This test guards that line both
statically (AST import scan) and by inspecting ``sys.modules`` after importing
the composition root.
"""

from __future__ import annotations

from pathlib import Path

from tests.import_scan import find_import_offenders
from tests.seam_support import run_python

_SERVICES_DIR = Path(__file__).resolve().parent.parent / "services"

_FORBIDDEN_MODULES = {"fastapi", "uvicorn", "api", "telegram", "flet", "frontends"}


def test_services_source_has_no_transport_or_frontend_imports() -> None:
    offenders = find_import_offenders(_SERVICES_DIR, _FORBIDDEN_MODULES)
    assert offenders == [], "services/ must stay transport/frontend agnostic:\n" + "\n".join(
        offenders
    )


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
