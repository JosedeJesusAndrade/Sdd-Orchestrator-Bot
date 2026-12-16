"""Tests for the explicit ALLOWED_CHAT_IDS fail-fast (core-isolation item 3a).

The fail-fast moved OUT of import time. Merely importing ``telegram_config``
must succeed even with an empty/invalid allow-list; only the explicit
``load_telegram_config()`` call (owned by the entry points) exits with code 1.
"""

import pytest

from telegram_config import parse_allowed_chat_ids
from tests.seam_support import BatchCase, run_script_batch


def test_parse_single_id() -> None:
    assert parse_allowed_chat_ids("123") == [123]


def test_parse_csv_with_whitespace() -> None:
    assert parse_allowed_chat_ids(" 1 , 2 ,3 ") == [1, 2, 3]


def test_parse_empty_returns_empty_list() -> None:
    assert parse_allowed_chat_ids("") == []
    assert parse_allowed_chat_ids("   ,  ") == []


def test_parse_non_numeric_raises_value_error() -> None:
    with pytest.raises(ValueError):
        parse_allowed_chat_ids("abc")


_IMPORT = "import telegram_config"
_LOAD = "from telegram_config import load_telegram_config; load_telegram_config()"
_RAW_VALUES = ("not-a-number", "")


def _cases(script: str) -> list[BatchCase]:
    return [
        BatchCase(
            id=f"raw-{index}",
            script=script,
            env={"ALLOWED_CHAT_IDS": raw},
        )
        for index, raw in enumerate(_RAW_VALUES)
    ]


def test_import_telegram_config_defers_invalid_and_empty_values() -> None:
    """Importing the view must NEVER fail fast (no import-time SystemExit)."""
    results = run_script_batch(_cases(_IMPORT))
    for index in range(len(_RAW_VALUES)):
        result = results[f"raw-{index}"]
        assert result.returncode == 0, result.stderr


def test_invalid_allow_list_exits_with_code_1_on_load() -> None:
    results = run_script_batch(_cases(_LOAD))
    for index in range(len(_RAW_VALUES)):
        result = results[f"raw-{index}"]
        assert result.returncode == 1
        # Fail-fast must stay visible even though setup_logger() was never called
        # (import has no logging side effects): the message goes to stderr.
        assert "ALLOWED_CHAT_IDS inválido" in result.stderr
