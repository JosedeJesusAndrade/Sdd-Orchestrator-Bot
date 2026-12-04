"""Pin the Flet disconnect/close handler -> helper wiring (W1).

``on_page_disconnect`` and ``on_page_close`` are closures inside
``flet_app.main.main(page)``, so they cannot be imported and called without a
live Flet session. This AST test inspects the parsed source instead and pins
that each handler delegates to its module-level helper and does NOT call
``page.run_task``. Reverting only the handler body back to ``page.run_task``
(while keeping the helpers) therefore fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path

_MAIN = Path(__file__).resolve().parent.parent / "flet_app" / "main.py"


def _handler(name: str) -> ast.FunctionDef:
    tree = ast.parse(_MAIN.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in flet_app/main.py")


def _name_calls(node: ast.AST, name: str) -> list[ast.Call]:
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == name
    ]


def _page_run_task_calls(node: ast.AST) -> list[ast.Call]:
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "run_task"
    ]


def test_on_page_disconnect_delegates_to_the_helper_and_not_run_task() -> None:
    handler = _handler("on_page_disconnect")
    assert _name_calls(
        handler, "_schedule_disconnect_guard"
    ), "on_page_disconnect must call _schedule_disconnect_guard"
    assert not _page_run_task_calls(
        handler
    ), "on_page_disconnect must not call page.run_task"


def test_on_page_close_delegates_to_the_helper_and_not_run_task() -> None:
    handler = _handler("on_page_close")
    assert _name_calls(
        handler, "_schedule_close_guard"
    ), "on_page_close must call _schedule_close_guard"
    assert not _page_run_task_calls(handler), "on_page_close must not call page.run_task"
