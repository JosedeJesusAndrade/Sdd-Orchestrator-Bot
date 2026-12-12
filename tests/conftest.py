"""Shared fixtures for bot tests."""

import json
import os
import tempfile
from pathlib import Path

import pytest

# Redirect logging to a temp file so pytest runs never pollute the
# production bot.log. config.py no longer configures logging at import time
# (imports are side-effect free), but we still set BOT_LOG_FILE BEFORE the
# import and call setup_logger() explicitly: belt-and-suspenders, and the
# suite needs the configured handlers for the end-to-end logging tests.
# Unconditional (not setdefault) so a stray BOT_LOG_FILE exported in the
# developer's environment can never point a test run at the production log.
_TEST_LOG_DIR = Path(tempfile.gettempdir()) / "sdd-bot-tests"
_TEST_LOG_DIR.mkdir(exist_ok=True)
os.environ["BOT_LOG_FILE"] = str(_TEST_LOG_DIR / "bot-test.log")

# Isolate the engine-capacity verdict: a real harness artifact in the working
# tree must never cap the concurrency limit of the test suite. Point the check
# at a guaranteed-missing temp path (tests that need a verdict pass one
# explicitly). Set BEFORE importing core_config: it is read at import time.
_TEST_ENGINE_CAPACITY = _TEST_LOG_DIR / "engine_capacity.json"
_TEST_ENGINE_CAPACITY.unlink(missing_ok=True)
os.environ["API_ENGINE_CAPACITY_PATH"] = str(_TEST_ENGINE_CAPACITY)

# Neutralize the master API switch so a developer's local .env (e.g.
# API_ENABLED=1 to run the server) can never leak into the suite: the
# documented code default is OFF, and load_dotenv() will not overwrite a key
# that already exists in the environment. Set BEFORE importing core_config
# (it reads API_ENABLED at import time). Tests that need the switch on set it
# explicitly — via monkeypatch on the module attr, or a subprocess env override
# in run_python() — so this does not mask them.
os.environ.setdefault("API_ENABLED", "")

# Guarantee a deterministic, non-empty allow-list for the suite even when no
# .env is present (e.g. CI): handler fakes and @authorized depend on at least
# one chat id. core_config loads .env with override=False, so this wins.
os.environ.setdefault("ALLOWED_CHAT_IDS", "123456789")

from core_config import DEFAULT_SESSION_NAME, setup_logger  # noqa: E402

setup_logger()


@pytest.fixture
def tmp_sessions_json():
    """Create a temporary sessions.json for testing."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump({}, f)
        path = f.name
    yield path
    Path(path).unlink(missing_ok=True)


@pytest.fixture
def sample_session_data():
    """Sample sessions.json data for testing."""
    return {
        "123456789": {
            "active": DEFAULT_SESSION_NAME,
            "model": "deepseek/deepseek-v4-pro",
            "sessions": {
                "default": {
                    "id": "ses_TEST123abc",
                    "title": "Test session",
                    "created": "2026-05-19T00:00:00",
                    "last_used": "2026-05-19T01:00:00",
                    "prompt_count": 5,
                }
            },
        }
    }
