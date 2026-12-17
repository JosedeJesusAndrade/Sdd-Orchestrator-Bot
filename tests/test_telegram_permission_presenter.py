"""Tests for Telegram permission copy helpers (R-TG-CLI-04).

The per-chat SSE consumer is covered in
``tests/test_telegram_permission_consumer.py``. This file keeps the pure copy
helpers pinned; the legacy broadcast presenter shim is gone.
"""

from __future__ import annotations

from typing import Any

import pytest

from frontends.telegram.permission_presenter import (
    RESULT_CANCELLED,
    RESULT_PERMITTED,
    RESULT_PERMITTED_ALWAYS,
    RESULT_REJECTED,
    RESULT_TIMED_OUT,
    RESULT_TURN_ENDED,
    build_keyboard,
    format_permission_request,
    result_text,
)
from services.permissions import PermissionDecision, PermissionRequest


def _request(
    request_id: str = "per_1",
    *,
    patterns: tuple[str, ...] = ("git commit *",),
    metadata: dict[str, Any] | None = None,
    always: tuple[str, ...] = ("git commit *",),
) -> PermissionRequest:
    return PermissionRequest(
        id=request_id,
        session_id="ses_presenter_test",
        permission="bash",
        patterns=patterns,
        metadata=metadata if metadata is not None else {"command": 'git commit -m "x"'},
        always=always,
        message_id="msg_1",
        call_id="call_1",
    )


def test_format_includes_action_pattern_command_and_always() -> None:
    text = format_permission_request(_request())

    assert text == (
        "🔐 Permiso requerido\n"
        "\n"
        "Acción: bash\n"
        "Patrón: git commit *\n"
        'Comando: git commit -m "x"\n'
        "Siempre: git commit *"
    )


def test_format_lists_multiple_patterns_and_omits_missing_fields() -> None:
    text = format_permission_request(
        _request(patterns=("git commit *", "git push *"), metadata={}, always=())
    )

    assert "Patrones:\n  • git commit *\n  • git push *" in text
    assert "Comando:" not in text
    assert "Siempre:" not in text


def test_keyboard_has_the_three_callback_payloads() -> None:
    keyboard = build_keyboard("per_42")

    assert len(keyboard.inline_keyboard) == 1
    row = keyboard.inline_keyboard[0]
    assert [button.text for button in row] == ["✅ Permitir", "🔁 Siempre", "❌ Rechazar"]
    assert [button.callback_data for button in row] == [
        "perm:per_42:once",
        "perm:per_42:always",
        "perm:per_42:reject",
    ]


@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        (PermissionDecision(reply="once"), RESULT_PERMITTED),
        (PermissionDecision(reply="always"), RESULT_PERMITTED_ALWAYS),
        (PermissionDecision(reply="reject"), RESULT_REJECTED),
        (
            PermissionDecision(reply="reject", message="timeout", timed_out=True),
            RESULT_TIMED_OUT,
        ),
        (
            PermissionDecision(reply="reject", message="cancelled", cancelled=True),
            RESULT_CANCELLED,
        ),
        (
            PermissionDecision(reply="reject", cancelled=True, turn_ended=True),
            RESULT_TURN_ENDED,
        ),
        (
            PermissionDecision(
                reply="reject", message="expired", timed_out=True, cancelled=True
            ),
            RESULT_TIMED_OUT,
        ),
    ],
)
def test_result_text_maps_every_outcome(
    decision: PermissionDecision, expected: str
) -> None:
    assert result_text(decision) == expected
