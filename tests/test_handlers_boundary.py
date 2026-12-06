"""Boundary proof: Telegram handlers never import infrastructure (R-LEAK-01/03).

``handlers/**`` is adapter code. It must reach infrastructure exclusively through
container services, so it may import ``services.*`` but never the low-level
``persistence`` or ``opencode`` packages. The scan is AST-based: comments and
strings that merely mention those names are ignored.
"""

from __future__ import annotations

from pathlib import Path

from tests.import_scan import find_import_offenders

_HANDLERS_DIR = Path(__file__).resolve().parent.parent / "handlers"

_FORBIDDEN_INFRA = {"persistence", "opencode"}


def test_handlers_do_not_import_persistence_or_opencode() -> None:
    offenders = find_import_offenders(_HANDLERS_DIR, _FORBIDDEN_INFRA)
    assert offenders == [], (
        "handlers/ must reach infra via services, not direct imports:\n" + "\n".join(offenders)
    )
