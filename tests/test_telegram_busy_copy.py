"""R-PIPE-03: Telegram copy is mapped from ``SubmissionResult.reason``.

The mapper is a registry (reason -> builder). These tests pin the golden busy
copy (byte-identical to the previous Telegram behavior), the new limit copy, the
denial path, and that a NEW reason can be registered without editing the mapper.
"""

from __future__ import annotations

from typing import Any

from frontends.telegram import busy_copy
from frontends.telegram.busy_copy import copy_for, register_busy_copy
from locales import es, get_strings
from services.prompt_service import SubmissionResult


def test_session_busy_matches_the_golden_copy() -> None:
    result = SubmissionResult(accepted=False, busy=True, reason="session_busy")

    assert copy_for(result, get_strings()) == (
        "\u23f3 Ya hay un prompt en proceso. Us\u00e1 /cancel para cancelarlo."
    )
    assert copy_for(result, get_strings()) == es.OPEN_BUSY


def test_concurrency_limit_uses_the_limit_copy() -> None:
    result = SubmissionResult(accepted=False, busy=True, reason="concurrency_limit")

    copy = copy_for(result, get_strings())

    assert copy == es.CONCURRENCY_LIMIT
    assert "API_MAX_CONCURRENT_TURNS" in copy
    assert "API_PER_CLIENT_MAX_CONCURRENT_TURNS" in copy


def test_accepted_has_no_copy() -> None:
    result = SubmissionResult(accepted=True)

    assert copy_for(result, get_strings()) is None


def test_denied_is_informed_with_the_denial_copy() -> None:
    result = SubmissionResult(accepted=False, busy=False)

    assert copy_for(result, get_strings()) == es.PROMPT_DENIED


def test_unknown_busy_reason_falls_back_to_busy_copy() -> None:
    result = SubmissionResult(accepted=False, busy=True, reason="mystery")

    assert copy_for(result, get_strings()) == es.OPEN_BUSY


def test_new_reason_extends_the_registry_without_editing_the_mapper() -> None:
    reason = "quota_exceeded"

    def builder(_result: SubmissionResult, strings: Any) -> str:
        return "quota-copy"

    register_busy_copy(reason, builder)
    try:
        result = SubmissionResult(accepted=False, busy=True, reason=reason)
        assert copy_for(result, get_strings()) == "quota-copy"
    finally:
        busy_copy._BY_REASON.pop(reason, None)
