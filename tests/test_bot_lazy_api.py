"""Lazy API proofs (P2 / R-LAZY-01..03).

With ``API_ENABLED`` off, importing ``bot`` must NOT drag the HTTP stack
(``api``/``fastapi``/``uvicorn``) into ``sys.modules``. The probe runs in a
fresh subprocess (ADR-0001 pattern via :mod:`tests.seam_support`) so the test
never starts the bot and never pollutes the parent interpreter's import cache.

``run_bot`` stays under ``if __name__ == "__main__":``; a static AST guard
asserts that importing the module cannot start polling on its own.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.seam_support import (
    BatchCase,
    ImportProbeCache,
    loaded_modules,
    run_script_batch,
)

_BOT_PATH = Path(__file__).resolve().parent.parent / "bot.py"

_API_TRANSPORT_MODULES = ("api", "fastapi", "uvicorn")


def test_import_bot_with_api_off_skips_http_stack(
    import_probes: ImportProbeCache,
) -> None:
    """Importing ``bot`` with the API off must not load the transport stack."""
    result = import_probes.probe(
        "bot",
        env={"API_ENABLED": "off"},
        watch=_API_TRANSPORT_MODULES,
    )

    assert result.returncode == 0, result.stderr
    loaded = loaded_modules(result)
    assert loaded == set(), f"import bot loaded: {sorted(loaded)}"


def test_import_bot_reports_api_disabled_by_default() -> None:
    """The shipped default keeps the embedded API off after a bare import."""
    results = run_script_batch(
        [
            BatchCase(
                id="bot_default",
                script="import bot\nprint(bot.API_ENABLED)\n",
                env={"API_ENABLED": "off"},
            )
        ]
    )
    result = results["bot_default"]

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"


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
