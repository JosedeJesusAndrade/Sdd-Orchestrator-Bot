"""The Flet send path goes through ``PromptService.submit`` (G2, R-CORE-01).

``on_send`` is a closure inside ``flet_app.main.main(page)``, so it cannot be
imported and called without starting a live Flet session. This spy therefore
inspects the parsed source: it pins that ``on_send`` calls
``prompt_service.submit(...)`` (with the Flet gate/handler) and no longer
duplicates ``authorize_request`` + ``reconcile`` + ``execute`` inline.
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


def test_flet_on_send_calls_prompt_service_submit() -> None:
    on_send = _on_send()
    submit_calls = _attribute_calls(on_send, "submit")
    assert submit_calls, "on_send must call prompt_service.submit()"

    keywords = {kw.arg for call in submit_calls for kw in call.keywords}
    assert "gate" in keywords
    assert any(
        kw.arg == "handler" and isinstance(kw.value, ast.Constant) and kw.value.value == "flet_on_send"
        for call in submit_calls
        for kw in call.keywords
    )


def test_flet_on_send_passes_the_displayed_session_to_submit() -> None:
    """P1: submit now carries the origin session (cid, session_name, text, view)."""
    submit_calls = _attribute_calls(_on_send(), "submit")
    assert submit_calls
    call = submit_calls[0]

    assert len(call.args) >= 4, "submit(cid, session_name, text, view)"
    session_arg = call.args[1]
    assert isinstance(session_arg, ast.Name)
    assert session_arg.id == "session_name"


def test_flet_on_send_does_not_inline_execute_or_authorize() -> None:
    on_send = _on_send()
    assert not _attribute_calls(on_send, "execute"), "on_send must not call execute directly"
    assert not _name_calls(
        on_send, "authorize_request"
    ), "on_send must not call authorize_request directly"


def test_flet_on_send_keeps_the_busy_notice() -> None:
    on_send = _on_send()
    assert _name_calls(on_send, "busy_notice"), "on_send must keep busy_notice(result.reconcile)"
