"""The Flet send path goes through ``GatewayClient.submit`` (R-FLET-01/06).

``on_send`` is a closure inside ``flet_app.main.main(page)``, so it cannot be
imported and called without starting a live Flet session. This spy inspects the
parsed source: it pins that ``on_send`` submits through the gateway with a
``client_msg_id`` and NEVER builds the core or calls the old inline pipeline.
"""

from __future__ import annotations

import ast
from pathlib import Path

_MAIN = Path(__file__).resolve().parent.parent / "flet_app" / "main.py"


def _on_send() -> ast.AsyncFunctionDef:
    tree = ast.parse(_MAIN.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "on_send":
            return node
    raise AssertionError("on_send not found in flet_app/main.py")


def _attribute_calls(node: ast.AST, attr: str) -> list[ast.Call]:
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == attr
    ]


def _name_calls(node: ast.AST, name: str) -> list[ast.Call]:
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == name
    ]


def test_flet_on_send_calls_gateway_submit() -> None:
    on_send = _on_send()
    submit_calls = _attribute_calls(on_send, "submit")
    assert submit_calls, "on_send must call gateway.submit()"


def test_flet_on_send_passes_session_and_client_msg_id() -> None:
    submit_calls = _attribute_calls(_on_send(), "submit")
    assert submit_calls
    keywords = {kw.arg for call in submit_calls for kw in call.keywords}
    assert "session" in keywords, "submit must target the origin session"
    assert "client_msg_id" in keywords, "submit must carry the idempotency key"


def test_flet_on_send_does_not_build_the_core_or_run_inline() -> None:
    on_send = _on_send()
    assert not _attribute_calls(on_send, "execute"), "on_send must not execute a turn inline"
    assert not _name_calls(on_send, "authorize_request")
    assert not _name_calls(on_send, "build_prompt_stack")
    source = ast.unparse(on_send)
    assert "AllowAllGate" not in source


def test_flet_on_send_uses_the_reason_based_conflict_copy() -> None:
    on_send = _on_send()
    assert _name_calls(on_send, "reason_notice"), "409 copy must be chosen by reason"
