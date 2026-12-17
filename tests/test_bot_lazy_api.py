"""Lazy imports and split guards for ``bot.py`` (Phase 4).

The bot is a pure HTTP/SSE client: importing it must not drag the HTTP stack
(``api``/``fastapi``/``uvicorn``), the core owner modules, or the concrete HTTP
gateway into ``sys.modules``. Heavy runtime pieces are imported lazily inside
``run_bot`` / ``build_bot_runtime``. A static AST guard proves the bot source
has no core construction, single-process guard, embedded API or server lifecycle
symbols, and ``run_bot`` stays under ``if __name__ == "__main__":``.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.seam_support import (
    ImportProbeCache,
    loaded_modules,
)

_ROOT = Path(__file__).resolve().parent.parent
_BOT_PATH = _ROOT / "bot.py"
_API_MAIN_PATH = _ROOT / "api_main.py"

_PRODUCTION_SCAN_FILES = (
    _BOT_PATH,
    _API_MAIN_PATH,
    *sorted((_ROOT / "handlers").rglob("*.py")),
    *sorted((_ROOT / "frontends" / "telegram").rglob("*.py")),
    *sorted((_ROOT / "gateway").glob("*.py")),
)

_IN_PROCESS_ALLOWED = {(_ROOT / "gateway" / "in_process.py").resolve()}
_LEGACY_PRESENTER_ALLOWED = {
    (_ROOT / "frontends" / "telegram" / "permission_presenter.py").resolve(),
    (_ROOT / "frontends" / "telegram" / "__init__.py").resolve(),
}

_BOT_FORBIDDEN_RUNTIME = (
    "api",
    "fastapi",
    "uvicorn",
    "services.composition",
    "services.process_guard",
    "services.server_lifecycle",
    "gateway.in_process",
    "gateway.http",
    "frontends.telegram.token_store",
)

_FORBIDDEN_MODULES = {
    "api",
    "services.composition",
    "services.process_guard",
    "services.server_lifecycle",
    "services.session_store",
    "gateway.in_process",
    "gateway.http",
}

_FORBIDDEN_SYMBOLS = {
    "build_prompt_stack",
    "SingleProcessGuard",
    "run_api",
    "start_server_lifecycle",
    "stop_server_lifecycle",
    "_start_api",
    "_stop_api",
    "InProcessGateway",
    "TelegramPermissionPresenter",
    "install_api_on_loop",
}

_REQUIRED_HTTP_CLIENT_SYMBOLS = {
    "API_BASE_URL",
    "http_gateway_factory",
    "build_chat_pipeline",
    "ChatTokenStore",
    "wait_for_api",
    "TelegramTurnView",
}


def test_import_bot_skips_http_stack_and_core_ownership(
    import_probes: ImportProbeCache,
) -> None:
    """Importing ``bot`` must stay lazy for the HTTP stack and core owners."""
    result = import_probes.probe("bot", watch=_BOT_FORBIDDEN_RUNTIME)

    assert result.returncode == 0, result.stderr
    loaded = loaded_modules(result)
    assert loaded == set(), f"import bot loaded: {sorted(loaded)}"


def _imported_module_names(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
    return modules


def _referenced_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.name)
    return names


def test_bot_source_has_no_core_or_embedded_api_symbols() -> None:
    tree = ast.parse(_BOT_PATH.read_text(encoding="utf-8"), filename=str(_BOT_PATH))
    modules = _imported_module_names(tree)
    forbidden_modules = sorted(
        module
        for module in modules
        if module in _FORBIDDEN_MODULES or module.startswith("api.")
    )
    assert forbidden_modules == [], f"bot.py imports forbidden modules: {forbidden_modules}"

    names = _referenced_names(tree)
    offenders = sorted(_FORBIDDEN_SYMBOLS & names)
    assert offenders == [], f"bot.py still references: {offenders}"

    missing = sorted(_REQUIRED_HTTP_CLIENT_SYMBOLS - names)
    assert missing == [], f"bot.py is missing HTTP client wiring symbols: {missing}"


def test_api_main_source_has_no_telegram_or_flet_imports() -> None:
    tree = ast.parse(
        _API_MAIN_PATH.read_text(encoding="utf-8"), filename=str(_API_MAIN_PATH)
    )
    modules = _imported_module_names(tree)
    forbidden = sorted(
        module
        for module in modules
        if module.split(".")[0] in {"telegram", "flet", "frontends", "handlers"}
    )
    assert forbidden == [], f"api_main.py imports frontend modules: {forbidden}"
    names = _referenced_names(tree)
    assert {"InProcessGateway", "TelegramPermissionPresenter"} & names == set()


def test_production_modules_do_not_use_in_process_gateway_or_legacy_presenter() -> None:
    in_process_offenders: list[str] = []
    presenter_offenders: list[str] = []
    for path in _PRODUCTION_SCAN_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules = _imported_module_names(tree)
        names = _referenced_names(tree)
        if (
            "InProcessGateway" in names or "gateway.in_process" in modules
        ) and path.resolve() not in _IN_PROCESS_ALLOWED:
            in_process_offenders.append(str(path.relative_to(_ROOT)))
        if (
            "TelegramPermissionPresenter" in names
            and path.resolve() not in _LEGACY_PRESENTER_ALLOWED
        ):
            presenter_offenders.append(str(path.relative_to(_ROOT)))
    assert in_process_offenders == [], (
        "production modules reference InProcessGateway:\n"
        + "\n".join(in_process_offenders)
    )
    assert presenter_offenders == [], (
        "production modules reference TelegramPermissionPresenter:\n"
        + "\n".join(presenter_offenders)
    )


def test_run_bot_is_guarded_by_main() -> None:
    """``asyncio.run(run_bot())`` lives inside the ``__main__`` guard (T3.4)."""
    tree = ast.parse(_BOT_PATH.read_text(encoding="utf-8"), filename=str(_BOT_PATH))

    guarded = False
    for node in tree.body:
        if isinstance(node, ast.If) and _is_main_guard(node.test) and _runs_run_bot(node):
            guarded = True

    assert guarded, "run_bot() must only run under `if __name__ == '__main__':`"


def _is_main_guard(test: ast.expr) -> bool:
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def _runs_run_bot(node: ast.If) -> bool:
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "run"
            and isinstance(func.value, ast.Name)
            and func.value.id == "asyncio"
            and child.args
            and _refers_to_run_bot(child.args[0])
        ):
            return True
    return False


def _refers_to_run_bot(arg: ast.expr) -> bool:
    """Match both ``asyncio.run(run_bot())`` and ``asyncio.run(run_bot)``."""
    if isinstance(arg, ast.Name):
        return arg.id == "run_bot"
    if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name):
        return arg.func.id == "run_bot"
    return False
