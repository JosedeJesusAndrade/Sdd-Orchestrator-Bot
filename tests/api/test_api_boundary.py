"""Static + subprocess boundary proof (task 1.7 / ORTOGONALIDAD, G7).

``services/**`` is the frontend-agnostic core: it must never import the API
transport stack (``fastapi``/``uvicorn``/``api``) nor any frontend
(``telegram``/``flet``/``frontends``). This test guards that line statically and
by inspecting ``sys.modules`` after importing the composition root.
"""

from __future__ import annotations

from pathlib import Path

from tests.seam_support import run_python

_SERVICES_DIR = Path(__file__).resolve().parent.parent / "services"

_FORBIDDEN_PREFIXES = (
    "import fastapi",
    "from fastapi",
    "import uvicorn",
    "from uvicorn",
    "import api",
    "from api",
    "import telegram",
    "from telegram",
    "import flet",
    "from flet",
    "import frontends",
    "from frontends",
)

_FORBIDDEN_MODULES = ("fastapi", "uvicorn", "api", "telegram", "flet", "frontends")


def test_services_source_has_no_transport_or_frontend_imports() -> None:
    offenders: list[str] = []
    for path in sorted(_SERVICES_DIR.rglob("*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(_FORBIDDEN_PREFIXES):
                offenders.append(f"{path}:{lineno}: {stripped}")
    assert offenders == [], "services/ must stay transport/frontend agnostic:\n" + "\n".join(
        offenders
    )


def test_importing_composition_loads_no_transport_modules() -> None:
    script = (
        "import sys\n"
        "import services.composition\n"
        f"hits = [m for m in {_FORBIDDEN_MODULES!r} if m in sys.modules]\n"
        "print(','.join(sorted(hits)))\n"
    )
    result = run_python(script)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""
