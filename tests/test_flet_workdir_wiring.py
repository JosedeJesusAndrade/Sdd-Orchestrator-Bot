"""Static wiring tests for the P2.3 UI integration in ``flet_app/main.py``.

``main()`` cannot be imported without a live Flet session, so these inspect the
parsed source to pin the wiring: the workdir warning is evaluated AT SEND (before
the inline submit, so the banner appears immediately instead of only after the
turn completes), the CLI badge follows ``core.backend`` and the busy copy is
chosen by ``reason`` with the effective limit.
"""

from __future__ import annotations

import ast
from pathlib import Path

_MAIN = Path(__file__).resolve().parent.parent / "flet_app" / "main.py"


def _tree() -> ast.Module:
    return ast.parse(_MAIN.read_text(encoding="utf-8"))


def _function(tree: ast.Module, name: str) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in flet_app/main.py")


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


def test_workdir_peers_is_queried_from_the_core() -> None:
    refresh = _function(_tree(), "refresh_workdir_notice")
    calls = _attribute_calls(refresh, "workdir_peers")
    assert calls, "refresh_workdir_notice must ask the core for workdir_peers"


def test_on_send_evaluates_the_workdir_notice_before_submit() -> None:
    on_send = _function(_tree(), "on_send")
    # The banner must be evaluated AT SEND: before the (inline) submit so it
    # appears immediately, not only after the turn completes.
    refresh_lines = [call.lineno for call in _name_calls(on_send, "refresh_workdir_notice")]
    submit_lines = [call.lineno for call in _attribute_calls(on_send, "submit")]
    assert refresh_lines, "on_send must evaluate the workdir notice at send time"
    assert submit_lines, "on_send must submit the prompt"
    assert min(refresh_lines) < min(submit_lines), (
        "the workdir notice must be evaluated BEFORE submit"
    )
    # The intersection still lives in the core (never recomputed inline).
    assert not _attribute_calls(on_send, "workdir_peers")
    assert not _attribute_calls(on_send, "evaluate")


def test_workdir_notice_uses_the_first_occurrence_state_machine() -> None:
    tree = _tree()
    assert _attribute_calls(_function(tree, "apply_workdir_notice"), "evaluate")
    state_calls = [
        call
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "WorkdirPeerNoticeState"
    ]
    assert state_calls, "main must create a WorkdirPeerNoticeState"


def test_cli_badge_follows_the_backend() -> None:
    calls = [
        call
        for call in ast.walk(_tree())
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "build_chat_screen"
    ]
    assert calls
    cli_mode = next(kw for call in calls for kw in call.keywords if kw.arg == "cli_mode")
    assert isinstance(cli_mode.value, ast.Compare)
    assert "cli" in ast.unparse(cli_mode.value)


def test_busy_notice_gets_the_effective_limit() -> None:
    calls = _name_calls(_function(_tree(), "on_send"), "busy_notice")
    assert calls
    keywords = {kw.arg for call in calls for kw in call.keywords}
    assert "max_concurrent_turns" in keywords
