"""Static wiring tests for the P1b API-client integration in ``flet_app/main.py``.

``main()`` cannot be imported without a live Flet session, so these inspect the
parsed source to pin the wiring: same-workdir peers come from ``/v1/workdir/peers``
(evaluated AT SEND, before submit), drafts/busy derive from the sidebar, and the
busy copy is chosen by ``reason`` (never by text).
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


def test_workdir_peers_is_queried_from_the_gateway() -> None:
    refresh = _function(_tree(), "refresh_workdir_notice")
    assert _attribute_calls(refresh, "workdir_peers"), (
        "refresh_workdir_notice must ask the gateway for workdir_peers"
    )


def test_on_send_evaluates_the_workdir_notice_before_submit() -> None:
    on_send = _function(_tree(), "on_send")
    # The banner must be evaluated AT SEND: before submit so it appears
    # immediately, not only after the turn completes.
    refresh_lines = [call.lineno for call in _name_calls(on_send, "refresh_workdir_notice")]
    submit_lines = [call.lineno for call in _attribute_calls(on_send, "submit")]
    assert refresh_lines, "on_send must evaluate the workdir notice at send time"
    assert submit_lines, "on_send must submit the prompt"
    assert min(refresh_lines) < min(submit_lines), (
        "the workdir notice must be evaluated BEFORE submit"
    )
    # The intersection lives on the server (never recomputed inline).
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


def test_busy_copy_is_chosen_by_reason_with_retry_after() -> None:
    calls = _name_calls(_function(_tree(), "on_send"), "reason_notice")
    assert calls
    keywords = {kw.arg for call in calls for kw in call.keywords}
    assert "retry_after" in keywords
    assert "limit" in keywords


def test_after_explorer_select_loads_the_last_session_or_a_new_chat() -> None:
    after = _function(_tree(), "after_explorer_select")
    # The new workdir's LAST session (server list order) must be mounted, with a
    # fresh draft as the empty-workdir fallback.
    assert _name_calls(after, "last_session_name"), (
        "after_explorer_select must resolve the last session of the new workdir"
    )
    assert _name_calls(after, "select_session") or _name_calls(after, "new_chat"), (
        "after_explorer_select must select a session or create a draft"
    )
    # The snapshot must be refreshed BEFORE it is inspected.
    refresh_lines = [call.lineno for call in _name_calls(after, "refresh_all")]
    last_lines = [call.lineno for call in _name_calls(after, "last_session_name")]
    assert refresh_lines and last_lines
    assert min(refresh_lines) < min(last_lines)
