"""Import-closure guards for the decoupled client contract (R-DEP-01..03).

Hermetic fresh-interpreter probes (clean env via ``seam_support``) plus static
AST scans prove:

* ``contracts.schemas`` is a leaf (stdlib + pydantic + pure service dataclasses);
* ``gateway.dto`` imports the leaf, never ``api``;
* ``api.schemas`` / ``api`` do not load ``api.app`` or the FastAPI stack;
* ``from api import create_app`` still resolves lazily (PEP 562);
* the client entry (``flet_app.main`` and root ``main.py``) never loads the
  server stack (``fastapi``/``starlette``/``uvicorn``/``openai``/``jiter``/
  ``telegram``/``opencode``/``api``/``sqlite3``);
* ``services/**`` stays pure (no frontends, transport, or ``contracts``).
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.import_scan import imported_modules
from tests.seam_support import BatchCase, ProbeResult, run_script_batch

_ROOT = Path(__file__).resolve().parent.parent
_SERVICES_DIR = _ROOT / "services"
_GATEWAY_DTO = _ROOT / "gateway" / "dto.py"
_CONTRACTS_SCHEMAS = _ROOT / "contracts" / "schemas.py"

_SERVER_STACK = (
    "fastapi",
    "starlette",
    "uvicorn",
    "openai",
    "jiter",
    "telegram",
    "opencode",
)

_CONTRACTS_FORBIDDEN = (*_SERVER_STACK, "api", "sqlite3")
_API_SCHEMAS_FORBIDDEN = ("api.app", *_SERVER_STACK, "sqlite3")
_GATEWAY_DTO_FORBIDDEN = (*_SERVER_STACK, "api", "sqlite3")
_CLIENT_FORBIDDEN = (*_SERVER_STACK, "api", "sqlite3")

_ALLOWED_CONTRACT_IMPORT_ROOTS = {
    "__future__",
    "datetime",
    "typing",
    "pydantic",
    "services",
}


def _hits_script(import_block: str, watch: tuple[str, ...]) -> str:
    return (
        "import sys\n"
        f"{import_block}\n"
        f"_watch = {list(watch)!r}\n"
        "_hits = sorted(\n"
        "    name\n"
        "    for name in _watch\n"
        "    if any(m == name or m.startswith(name + '.') for m in sys.modules)\n"
        ")\n"
        "print('HITS=' + ','.join(_hits))\n"
    )


def _probe(cases: list[BatchCase]) -> dict[str, ProbeResult]:
    return run_script_batch(cases)


def _hits(result: ProbeResult) -> set[str]:
    for line in result.stdout.splitlines():
        if line.startswith("HITS="):
            return {name for name in line.removeprefix("HITS=").split(",") if name}
    return set()


def test_contracts_leaf_imports_no_server_stack() -> None:
    results = _probe(
        [
            BatchCase(
                id="contracts",
                script=_hits_script("import contracts.schemas", _CONTRACTS_FORBIDDEN),
            )
        ]
    )
    result = results["contracts"]
    assert result.returncode == 0, result.stderr or result.error
    assert _hits(result) == set(), f"contracts.schemas loaded {sorted(_hits(result))}"


def test_api_schemas_import_does_not_load_api_app_or_server_stack() -> None:
    results = _probe(
        [
            BatchCase(
                id="api_schemas",
                script=_hits_script("import api.schemas", _API_SCHEMAS_FORBIDDEN),
            )
        ]
    )
    result = results["api_schemas"]
    assert result.returncode == 0, result.stderr or result.error
    assert _hits(result) == set(), f"import api.schemas loaded {sorted(_hits(result))}"


def test_gateway_dto_imports_the_leaf_without_loading_api() -> None:
    script = (
        _hits_script("import gateway.dto", _GATEWAY_DTO_FORBIDDEN)
        + "print('LEAF=' + str('contracts.schemas' in sys.modules))\n"
        + "print('API_APP=' + str('api.app' in sys.modules))\n"
    )
    results = _probe([BatchCase(id="gateway_dto", script=script)])
    result = results["gateway_dto"]
    assert result.returncode == 0, result.stderr or result.error
    assert _hits(result) == set(), f"import gateway.dto loaded {sorted(_hits(result))}"
    lines = result.stdout.splitlines()
    assert "LEAF=True" in lines, "gateway.dto must import contracts.schemas"
    assert "API_APP=False" in lines


def test_api_package_is_lazy_and_create_app_still_resolves() -> None:
    lazy_watch = ("api.app", "fastapi", "starlette", "uvicorn", "openai")
    lazy_script = _hits_script("import api", lazy_watch)
    resolve_script = (
        "import sys\n"
        "from api import create_app\n"
        "print('CALLABLE=' + str(callable(create_app)))\n"
        "print('MODULE=' + str(create_app.__module__))\n"
        "print('LOADED=' + str('api.app' in sys.modules))\n"
    )
    results = _probe(
        [
            BatchCase(id="lazy", script=lazy_script),
            BatchCase(id="resolve", script=resolve_script),
        ]
    )
    lazy = results["lazy"]
    assert lazy.returncode == 0, lazy.stderr or lazy.error
    assert _hits(lazy) == set(), f"import api loaded {sorted(_hits(lazy))}"

    resolve = results["resolve"]
    assert resolve.returncode == 0, resolve.stderr or resolve.error
    lines = resolve.stdout.splitlines()
    assert "CALLABLE=True" in lines
    assert "MODULE=api.app" in lines
    assert "LOADED=True" in lines


def test_client_entries_do_not_load_server_stack(tmp_path: Path) -> None:
    env: dict[str, str | None] = {"BOT_LOG_FILE": str(tmp_path / "closure-bot.log")}
    flet_script = _hits_script("import flet_app.main", _CLIENT_FORBIDDEN)
    root_script = (
        _hits_script("import main", _CLIENT_FORBIDDEN)
        + "print('ROOT_MAIN=' + str(callable(main.main)))\n"
    )
    results = _probe(
        [
            BatchCase(id="flet_app_main", script=flet_script, env=env),
            BatchCase(id="root_main", script=root_script, env=env),
        ]
    )
    for case_id in ("flet_app_main", "root_main"):
        result = results[case_id]
        assert result.returncode == 0, result.stderr or result.error
        assert _hits(result) == set(), (
            f"import {case_id} loaded {sorted(_hits(result))}"
        )
    assert "ROOT_MAIN=True" in results["root_main"].stdout.splitlines()


def test_gateway_dto_source_imports_contracts_not_api() -> None:
    modules = imported_modules(_GATEWAY_DTO)
    assert "contracts" in modules, "gateway/dto.py must import the contracts leaf"
    assert "api" not in modules, "gateway/dto.py must not import api"


def _module_level_import_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def test_services_package_stays_pure_and_contract_free() -> None:
    """AST scan: ``services/**`` never imports frontends/transport/contracts.

    ``openai`` is an optional SDK dependency of the voice path: the legacy
    ``WhisperTranscriber`` keeps it as a *function-level* lazy import (so it is
    never loaded at import time). The guard therefore forbids ``openai`` at
    module level everywhere and allows a function-level ``openai`` import ONLY
    in ``services/transcription_service.py``.
    """
    forbidden_anywhere = {
        "flet",
        "telegram",
        "frontends",
        "api",
        "fastapi",
        "starlette",
        "uvicorn",
        "contracts",
    }
    forbidden_at_module_level = forbidden_anywhere | {"openai"}
    offenders: list[str] = []
    lazy_openai: list[str] = []
    for path in sorted(_SERVICES_DIR.rglob("*.py")):
        relative = path.relative_to(_ROOT).as_posix()
        module_roots = _module_level_import_roots(path)
        module_hits = module_roots & forbidden_at_module_level
        if module_hits:
            offenders.append(f"{relative}: module-level {sorted(module_hits)}")
        any_roots = imported_modules(path)
        any_hits = any_roots & forbidden_anywhere
        if any_hits:
            offenders.append(f"{relative}: {sorted(any_hits)}")
        if "openai" in any_roots and "openai" not in module_roots:
            lazy_openai.append(relative)

    assert offenders == [], (
        "services/ must stay pure (no frontends/transport/contracts):\n"
        + "\n".join(offenders)
    )
    assert lazy_openai == ["services/transcription_service.py"], (
        "only the Whisper voice transcriber may lazily import openai: "
        f"{lazy_openai}"
    )


def test_transcription_service_does_not_load_openai_at_import() -> None:
    results = _probe(
        [
            BatchCase(
                id="transcription_service",
                script=_hits_script(
                    "import services.transcription_service", ("openai", "jiter")
                ),
            )
        ]
    )
    result = results["transcription_service"]
    assert result.returncode == 0, result.stderr or result.error
    assert _hits(result) == set(), (
        f"services.transcription_service loaded {sorted(_hits(result))}"
    )


def test_contracts_leaf_has_only_allowed_import_roots() -> None:
    modules = imported_modules(_CONTRACTS_SCHEMAS)
    assert modules <= _ALLOWED_CONTRACT_IMPORT_ROOTS, (
        f"contracts/schemas.py imports stray roots: "
        f"{sorted(modules - _ALLOWED_CONTRACT_IMPORT_ROOTS)}"
    )
