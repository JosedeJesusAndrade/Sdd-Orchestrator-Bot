"""OCP: frontends depend on the Protocol, not on a concrete adapter.

A new frontend reuses ``GatewayClient``; only the composition root assembles an
adapter (``HttpGateway`` for Flet and for the Telegram per-chat HTTP factory).
This scan fails if a frontend/handler imports a concrete adapter outside its
allowed composition root (R-GW-05 / R-PARITY-02).
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
_SCAN_DIRS = (_ROOT / "flet_app", _ROOT / "frontends", _ROOT / "handlers")
_CONCRETE = ("gateway.http", "gateway.in_process")
#: Composition roots allowed to name a concrete adapter: Flet's entry point and
#: Telegram's per-chat HTTP gateway factory (``bot.py`` itself is not scanned).
_ALLOWED = {
    (_ROOT / "flet_app" / "main.py").resolve(),
    (_ROOT / "frontends" / "telegram" / "container.py").resolve(),
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            modules.add(node.module)
    return modules


def test_frontends_and_handlers_depend_on_the_seam() -> None:
    offenders: list[str] = []
    for root in _SCAN_DIRS:
        for path in sorted(root.rglob("*.py")):
            if path.resolve() in _ALLOWED:
                continue
            hits = {m for m in _imported_modules(path) if m in _CONCRETE}
            if hits:
                offenders.append(f"{path.relative_to(_ROOT)}: {sorted(hits)}")
    assert offenders == [], "frontends must depend on GatewayClient:\n" + "\n".join(offenders)

    handler_offenders: list[str] = []
    for path in sorted((_ROOT / "handlers").rglob("*.py")):
        for module in _imported_modules(path):
            if module.startswith("gateway.") and module.split(".")[1] in {
                "http",
                "in_process",
            }:
                handler_offenders.append(f"{path.relative_to(_ROOT)}: {module}")
    assert handler_offenders == [], "\n".join(handler_offenders)
