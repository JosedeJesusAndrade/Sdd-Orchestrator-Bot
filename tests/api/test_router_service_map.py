"""Router↔service boundary test (task 5.11 / ORTOGONALIDAD).

A static AST check that every REST router is a thin transport: it only reaches
the core through the documented 1:1 services for that router, and it never
imports a frontend or the engine client.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROUTERS_DIR = Path(__file__).resolve().parents[2] / "api" / "routers"

#: Per-router allowlist of ``core.<service>`` collaborators (design §2).
ALLOWED_SERVICES: dict[str, set[str]] = {
    # Phase 2/3 routers (transport-only; no core service access).
    "events.py": set(),
    "pairing.py": set(),
    "admin_tokens.py": set(),
    "conversations.py": {
        # Sidebar fused in the service (O2); open/new/rename stay 1:1.
        "conversations_service",
        "session_service",
    },
    "sessions.py": {"session_service"},
    "prompts.py": {"prompt_service"},
    # Ownership is unified on SessionConvIndex (a dep, not a core service), so
    # the router reaches only the permission router (O3/O4).
    "permissions.py": {"permission_router"},
    "models.py": {"model_catalog", "settings_service"},
    "status.py": {"status_service"},
    # ``workdir_peers`` is a 1:1 transport of ConversationsService.workdir_peers.
    "workdir.py": {"workdir_service", "effective_workdir", "conversations_service"},
    "settings.py": {"settings_service"},
    # Identity migration: 1:1 transport of ``migrate_identity`` over the store.
    "identity.py": {"session_store"},
    # Core-backed Telegram extras: one thin transport per existing service.
    "extras.py": {
        "transcription_service",
        "pull_request_service",
        "session_store",
        "workdir_service",
        "health_service",
    },
    # Phase 8 observability routers (transport-only; helpers take the core).
    "health.py": set(),
    # /metrics pulls the active-turn gauge via the ActiveTurnsSource port.
    "metrics.py": {"prompt_service"},
}

#: Modules a router must never import (transport-only, frontend/engine-free).
FORBIDDEN_IMPORT_PREFIXES = ("telegram", "flet", "flet_app", "opencode")


def _router_files() -> list[Path]:
    return sorted(
        path
        for path in ROUTERS_DIR.glob("*.py")
        if path.name != "__init__.py" and not path.name.startswith("_")
    )


def _decorated_functions(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    functions: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "router"
            ):
                functions.append(node)
                break
    return functions


def _core_services(function: ast.AST) -> set[str]:
    services: set[str] = set()
    for node in ast.walk(function):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "core"
        ):
            services.add(node.attr)
    return services


def _imported_modules(tree: ast.AST) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def test_router_only_uses_its_service_allowlist() -> None:
    for path in _router_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        allowed = ALLOWED_SERVICES[path.name]

        endpoints = _decorated_functions(tree)
        assert endpoints, f"{path.name} declares no endpoints"

        for endpoint in endpoints:
            used = _core_services(endpoint)
            assert used <= allowed, (
                f"{path.name}::{endpoint.name} reaches undeclared services: "
                f"{sorted(used - allowed)}"
            )


def test_router_does_not_import_frontends_or_engine() -> None:
    for path in _router_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _imported_modules(tree):
            assert not module.startswith(FORBIDDEN_IMPORT_PREFIXES), (
                f"{path.name} imports forbidden module {module!r}"
            )
