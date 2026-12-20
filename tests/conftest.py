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

# Isolate the API state SQLite database: tests that build an app with default
# settings must never create/touch the real ``data/api_state.db`` in the repo.
# Set BEFORE importing core_config (it is read at import time).
_TEST_STATE_DB = _TEST_LOG_DIR / "api_state.db"
_TEST_STATE_DB.unlink(missing_ok=True)
os.environ["API_STATE_DB"] = str(_TEST_STATE_DB)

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

from tests.pyramid_classification import category_for_nodeid  # noqa: E402
from tests.pyramid_metrics_core import (  # noqa: E402
    CATEGORY_MARKERS,
    PYRAMID_COUNTS_KEY,
)
from tests.seam_support import ImportProbeCache  # noqa: E402


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    session: pytest.Session,
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    for item in items:
        categories = [m for m in item.iter_markers() if m.name in CATEGORY_MARKERS]
        if len(categories) > 1:
            names = ", ".join(sorted(m.name for m in categories))
            raise pytest.UsageError(
                f"{item.nodeid} has multiple category markers ({names}); "
                "exactly one category marker is required"
            )
        if not categories:
            category = category_for_nodeid(item.nodeid)
            item.add_marker(getattr(pytest.mark, category)())
        if item.get_closest_marker("e2e") is not None:
            harness = os.environ.get("RUN_ENGINE_HARNESS", "").strip().lower()
            if harness not in {"1", "true", "yes", "on"}:
                item.add_marker(pytest.mark.skip(reason="RUN_ENGINE_HARNESS=1 required"))

    counts = dict.fromkeys(CATEGORY_MARKERS, 0)
    for item in items:
        category_names = [
            m.name for m in item.iter_markers() if m.name in CATEGORY_MARKERS
        ]
        if len(category_names) == 1:
            counts[category_names[0]] += 1
    config.stash[PYRAMID_COUNTS_KEY] = counts


@pytest.fixture(scope="session")
def import_probes() -> ImportProbeCache:
    """Session-scoped cache of batched import-boundary probe results."""
    return ImportProbeCache()


@pytest.fixture
def tmp_sessions_json(tmp_path: Path) -> Path:
    """Create a temporary sessions.json for testing."""
    path = tmp_path / "sessions.json"
    path.write_text(json.dumps({}), encoding="utf-8")
    return path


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
