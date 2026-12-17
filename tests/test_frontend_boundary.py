"""Static boundary proof: Flet depends on the gateway, not the core/transport
(R-PARITY-02, R-FLET-01, R-GW-06).

Flet is a pure ``/v1`` client: ``flet_app/**`` must not import the transport
stack (``fastapi``/``starlette``/``uvicorn``/``api``), Telegram, or the engine,
and ``flet_app/main.py`` must not build the core graph, register a core
permission presenter or arm the abort guard. Type-only imports of service
DATACLASSES by the pre-existing data controllers (design D9) are allowed; what is
forbidden is constructing/using the core or reaching the engine.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_FLET_DIR = _ROOT / "flet_app"
_MAIN = _FLET_DIR / "main.py"
_HANDLERS_DIR = _ROOT / "handlers"
_GATEWAY_DIR = _ROOT / "gateway"

#: Roots a frontend must never pull in directly.
_FORBIDDEN_ROOTS = {"fastapi", "starlette", "uvicorn", "api", "telegram", "frontends"}

#: Core-construction / engine modules ``main`` must never import.
_FORBIDDEN_MAIN_MODULES = {
    "services.composition",
    "services.frontend_gate",
    "services.server_lifecycle",
    "services.permission_router",
    "services.opencode_server",
    "opencode",
}

#: Symbols that would mean "build the core" or "abort on disconnect" are back.
_FORBIDDEN_MAIN_SYMBOLS = ("build_prompt_stack", "AllowAllGate", "DisconnectGuard")

#: Domain service modules a Telegram handler must reach only THROUGH the gateway
#: (R-TG-01/R-PARITY-02). ``services.frontend_gate`` (auth) and
#: ``services.session_commands`` (pure PTB-free command parser) are contract
#: modules, not domain services.
_FORBIDDEN_HANDLER_MODULES = {
    "services.composition",
    "services.conversations_service",
    "services.health_service",
    "services.permissions",
    "services.prompt_service",
    "services.pull_request_service",
    "services.session_service",
    "services.session_store",
    "services.settings_service",
    "services.status_service",
    "services.transcription_service",
    "services.workdir_service",
}


def _imported_modules(path: Path) -> set[str]:
    """Every imported module (full dotted) of the file, via AST."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            modules.add(node.module)
    return modules


def _roots(modules: set[str]) -> set[str]:
    return {module.split(".")[0] for module in modules}


def test_flet_does_not_import_transport_telegram_or_engine() -> None:
    offenders: list[str] = []
    for path in sorted(_FLET_DIR.rglob("*.py")):
        hits = _roots(_imported_modules(path)) & _FORBIDDEN_ROOTS
        if hits:
            offenders.append(f"{path.relative_to(_ROOT)}: {sorted(hits)}")
    assert offenders == [], "flet_app must stay a /v1 client:\n" + "\n".join(offenders)


def test_main_does_not_construct_the_core_or_engine() -> None:
    modules = _imported_modules(_MAIN)
    hits = sorted(
        module
        for module in modules
        if module in _FORBIDDEN_MAIN_MODULES
        or module.split(".")[0] == "opencode"
    )
    assert hits == [], f"flet_app/main.py imports forbidden modules: {hits}"


def test_main_has_no_core_construction_symbols() -> None:
    source = _MAIN.read_text(encoding="utf-8")
    offenders = [symbol for symbol in _FORBIDDEN_MAIN_SYMBOLS if symbol in source]
    assert offenders == [], f"flet_app/main.py still references {offenders}"


def test_main_uses_the_gateway_seam() -> None:
    source = _MAIN.read_text(encoding="utf-8")
    assert "HttpGateway" in source
    assert "FletEventPump" in source
    assert "GatewayClient" in source


def test_handlers_do_not_import_domain_services() -> None:
    """Telegram handlers reach the core only through the gateway (R-TG-01)."""
    offenders: list[str] = []
    for path in sorted(_HANDLERS_DIR.rglob("*.py")):
        hits = _imported_modules(path) & _FORBIDDEN_HANDLER_MODULES
        if hits:
            offenders.append(f"{path.relative_to(_ROOT)}: {sorted(hits)}")
    assert offenders == [], "handlers must use the gateway, not services:\n" + "\n".join(
        offenders
    )


def test_telegram_ci_view_renders_dtos_without_domain_services() -> None:
    """``ci_view`` renders gateway DTOs, never workdir domain objects (3.1)."""
    modules = _imported_modules(_ROOT / "frontends" / "telegram" / "ci_view.py")
    hits = modules & _FORBIDDEN_HANDLER_MODULES
    assert hits == set(), f"ci_view imports domain services: {sorted(hits)}"


def test_handlers_do_not_import_the_concrete_http_gateway() -> None:
    offenders: list[str] = []
    for path in sorted(_HANDLERS_DIR.rglob("*.py")):
        if "gateway.http" in _imported_modules(path):
            offenders.append(str(path.relative_to(_ROOT)))
    assert offenders == [], f"handlers import concrete HttpGateway: {offenders}"


def test_phase3b_frontend_modules_avoid_core_and_api_imports() -> None:
    forbidden = {"services", "api", "fastapi", "starlette", "uvicorn", "opencode"}
    names = ("event_pump.py", "turn_renderer.py", "permission_presenter.py")
    offenders: list[str] = []
    for name in names:
        path = _ROOT / "frontends" / "telegram" / name
        hits = _roots(_imported_modules(path)) & forbidden
        if hits:
            offenders.append(f"{path.relative_to(_ROOT)}: {sorted(hits)}")
    assert offenders == [], "phase 3B frontend modules import forbidden roots:\n" + "\n".join(
        offenders
    )


def test_only_the_in_process_adapter_imports_services() -> None:
    """Only the in-process adapter (and the error mapper) import services."""
    allowed = {
        (_GATEWAY_DIR / "in_process.py").resolve(),
        (_GATEWAY_DIR / "errors.py").resolve(),
    }
    offenders: list[str] = []
    for path in sorted(_GATEWAY_DIR.rglob("*.py")):
        if path.resolve() in allowed:
            continue
        if "services" in _roots(_imported_modules(path)):
            offenders.append(str(path.relative_to(_ROOT)))
    assert offenders == [], (
        "only gateway/in_process.py may import services:\n" + "\n".join(offenders)
    )
