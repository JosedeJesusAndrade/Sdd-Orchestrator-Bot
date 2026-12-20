"""Tests for the defensive ``API_*`` config knobs (task 1.3).

Invalid env values must fall back to their default and log a WARN — never raise,
and never ``SystemExit`` at import time (R-RES-02 contract for core imports).
"""

from __future__ import annotations

import logging

import pytest

import core_config
from api import config as api_config
from tests.seam_support import BatchCase, run_script_batch


def _warn_events(caplog: pytest.LogCaptureFixture) -> list[object]:
    return [
        getattr(record, "event", None)
        for record in caplog.records
        if getattr(record, "event", None) == "config_invalid_default"
    ]


def test_flag_parses_true_and_false_values() -> None:
    assert core_config._flag("1") is True
    assert core_config._flag("true") is True
    assert core_config._flag("yes") is True
    assert core_config._flag("on") is True
    assert core_config._flag("0") is False
    assert core_config._flag("false") is False
    assert core_config._flag("", default=True) is True
    assert core_config._flag(None) is False


def test_int_invalid_falls_back_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        assert core_config._int("not-an-int", 8000) == 8000
    assert _warn_events(caplog)
    assert core_config._int(None, 5) == 5
    assert core_config._int("", 7) == 7
    assert core_config._int("42", 0) == 42


def test_float_invalid_falls_back_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        assert core_config._float("nope", 20.0) == 20.0
    assert _warn_events(caplog)
    assert core_config._float("2.5", 0.0) == 2.5


def test_flag_invalid_falls_back_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        assert core_config._flag("maybe") is False
        assert core_config._flag("maybe", default=True) is True
    assert len(_warn_events(caplog)) == 2


def test_csv_parses_and_drops_blanks() -> None:
    assert core_config._csv("http://a, http://b ,") == ("http://a", "http://b")
    assert core_config._csv("") == ()
    assert core_config._csv(None, ("x",)) == ("x",)


def test_api_defaults() -> None:
    assert core_config.API_ENABLED is False
    assert core_config.API_HOST == "127.0.0.1"
    assert core_config.API_PORT == 8000
    assert core_config.API_PAIRING_TTL == 300
    assert core_config.API_SSE_HEARTBEAT == 20.0
    assert core_config.API_SSE_MAX_BUFFER == 256
    assert core_config.API_SSE_RETRY_MS == 3000
    assert core_config.API_SSE_ALLOW_QUERY_TOKEN is False
    assert core_config.API_TOKENS_PATH == "data/api_tokens.db"
    assert core_config.API_LOCK_PATH == "sessions.json.lock"
    assert core_config.API_MAX_CONCURRENT_TURNS == 3


def test_state_and_event_log_helpers_defaults_and_valid_values() -> None:
    assert core_config.normalize_state_db_path(None) == "data/api_state.db"
    assert core_config.normalize_state_db_path(" /tmp/state.db ") == "/tmp/state.db"
    assert core_config.normalize_event_log_max_events(None) == 512
    assert core_config.normalize_event_log_max_events("10") == 10
    assert core_config.normalize_event_log_max_events("100000") == 100000
    assert core_config.normalize_event_log_ttl_seconds(None) == 86400
    assert core_config.normalize_event_log_ttl_seconds("3600") == 3600
    assert core_config.normalize_event_log_ttl_seconds("31536000") == 31536000


def test_state_and_event_log_invalid_fall_back_and_warn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        assert core_config.normalize_state_db_path("") == "data/api_state.db"
        assert core_config.normalize_state_db_path("   ") == "data/api_state.db"
        for raw in ("0", "100001", "x"):
            assert core_config.normalize_event_log_max_events(raw) == 512
        for raw in ("0", "31536001", "nope"):
            assert core_config.normalize_event_log_ttl_seconds(raw) == 86400
    assert len(_warn_events(caplog)) == 8


def test_stream_delta_flush_ms_defaults_and_valid_values() -> None:
    assert core_config.API_STREAM_DELTA_FLUSH_MS == 50
    assert core_config.normalize_stream_delta_flush_ms(None) == 50
    assert core_config.normalize_stream_delta_flush_ms("0") == 0
    assert core_config.normalize_stream_delta_flush_ms("25") == 25
    assert core_config.normalize_stream_delta_flush_ms("1000") == 1000


def test_stream_delta_flush_ms_invalid_falls_back_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        for raw in ("-1", "1001", "x", ""):
            assert core_config.normalize_stream_delta_flush_ms(raw) == 50
    assert len(_warn_events(caplog)) == 4


def test_client_stream_knobs_defaults_and_valid_values() -> None:
    assert core_config.FLET_STREAM_MAX_FPS == 20
    assert core_config.TELEGRAM_STREAM_EDIT_INTERVAL_S == 1.0
    assert core_config.normalize_flet_stream_max_fps(None) == 20
    assert core_config.normalize_flet_stream_max_fps("1") == 1
    assert core_config.normalize_flet_stream_max_fps("60") == 60
    assert core_config.normalize_telegram_stream_edit_interval_s(None) == 1.0
    assert core_config.normalize_telegram_stream_edit_interval_s("0.05") == 0.05
    assert core_config.normalize_telegram_stream_edit_interval_s("30") == 30.0


def test_client_stream_knobs_invalid_fall_back_and_warn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        for raw in ("0", "61", "x", ""):
            assert core_config.normalize_flet_stream_max_fps(raw) == 20
        for raw in ("0", "0.01", "31", "x", ""):
            assert core_config.normalize_telegram_stream_edit_interval_s(raw) == 1.0
    assert len(_warn_events(caplog)) == 9


def test_max_concurrent_turns_valid_range_is_accepted() -> None:
    # 1..8 are valid; unset (None) keeps the default silently.
    assert core_config.normalize_max_concurrent_turns("1") == 1
    assert core_config.normalize_max_concurrent_turns("8") == 8
    assert core_config.normalize_max_concurrent_turns(None) == 3


def test_max_concurrent_turns_invalid_falls_back_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        # 0 and 9 are out of range; "x" is not an int. All -> default 3 + WARN.
        for raw in ("0", "9", "x"):
            assert core_config.normalize_max_concurrent_turns(raw) == 3
    assert len(_warn_events(caplog)) == 3


def test_api_config_reexports_match_core() -> None:
    assert api_config.API_PORT == core_config.API_PORT
    assert api_config.API_HOST == core_config.API_HOST
    settings = api_config.ApiSettings.from_config()
    assert settings.port == core_config.API_PORT
    assert settings.enabled == core_config.API_ENABLED
    assert settings.sse_max_buffer == core_config.API_SSE_MAX_BUFFER
    assert api_config.API_STATE_DB == core_config.API_STATE_DB
    assert api_config.API_STREAM_DELTA_FLUSH_MS == core_config.API_STREAM_DELTA_FLUSH_MS
    assert api_config.API_EVENT_LOG_MAX_EVENTS == core_config.API_EVENT_LOG_MAX_EVENTS
    assert api_config.API_EVENT_LOG_TTL_SECONDS == core_config.API_EVENT_LOG_TTL_SECONDS
    assert settings.state_db_path == core_config.API_STATE_DB
    assert settings.stream_delta_flush_ms == core_config.API_STREAM_DELTA_FLUSH_MS
    assert settings.event_log_max_events == core_config.API_EVENT_LOG_MAX_EVENTS
    assert settings.event_log_ttl_seconds == core_config.API_EVENT_LOG_TTL_SECONDS
    # The effective limit is owned by the core/PromptService; ApiSettings no
    # longer stores a (misleading) configured value.
    assert not hasattr(settings, "max_concurrent_turns")
    assert isinstance(settings.cors_origins, tuple)


def test_import_with_invalid_env_never_exits() -> None:
    """A bogus API_* value must degrade to the default, not crash the import."""
    env: dict[str, str | None] = {
        "API_PORT": "not-a-port",
        "API_ENABLED": "maybe",
        "API_SSE_HEARTBEAT": "x",
    }
    script = (
        "import core_config\n"
        "print(core_config.API_PORT)\n"
        "print(core_config.API_ENABLED)\n"
        "print(core_config.API_SSE_HEARTBEAT)\n"
    )
    result = run_script_batch([BatchCase(id="probe", script=script, env=env)])["probe"]
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines == ["8000", "False", "20.0"]
