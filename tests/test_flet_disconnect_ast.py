"""Pin the no-abort policy for the Flet API client (R-FLET-05 / O9).

``on_page_disconnect`` / ``on_page_close`` are closures inside
``flet_app.main.main(page)``. With Flet as a pure ``/v1`` client the turn is
owned by the SERVER, so a disconnect or close must NOT arm a grace timer nor
abort anything — the SSE pump reconnects with ``Last-Event-ID``. This AST test
pins that policy on the parsed source.
"""

from __future__ import annotations

import ast
from pathlib import Path

_MAIN = Path(__file__).resolve().parent.parent / "flet_app" / "main.py"


def _tree() -> ast.Module:
    return ast.parse(_MAIN.read_text(encoding="utf-8"))


def _function(name: str) -> ast.FunctionDef:
    for node in ast.walk(_tree()):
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


def _attribute_calls(node: ast.AST, attr: str) -> list[ast.Call]:
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == attr
    ]


def test_on_page_disconnect_does_not_abort_or_run_task() -> None:
    handler = _function("on_page_disconnect")
    source = ast.unparse(handler)
    assert "DisconnectGuard" not in source
    assert "abort" not in source
    assert not _attribute_calls(handler, "run_task")


def test_on_page_close_stops_the_pump_without_aborting() -> None:
    handler = _function("on_page_close")
    source = ast.unparse(handler)
    assert "DisconnectGuard" not in source
    assert "abort" not in source
    # The local SSE transport is cancelled on close.
    assert _attribute_calls(handler, "cancel")


def test_main_never_registers_a_core_permission_presenter() -> None:
    source = ast.unparse(_tree())
    assert "permission_router" not in source
    assert "add_presenter" not in source
