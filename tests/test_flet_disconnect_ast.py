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


def test_main_disconnect_handlers_and_permissions_policy() -> None:
    disconnect = _function("on_page_disconnect")
    disconnect_source = ast.unparse(disconnect)
    assert "DisconnectGuard" not in disconnect_source
    assert "abort" not in disconnect_source
    assert not _attribute_calls(disconnect, "run_task")

    close = _function("on_page_close")
    close_source = ast.unparse(close)
    assert "DisconnectGuard" not in close_source
    assert "abort" not in close_source
    # The local SSE transport is cancelled on close.
    assert _attribute_calls(close, "cancel")

    main_source = ast.unparse(_tree())
    assert "permission_router" not in main_source
    assert "add_presenter" not in main_source
